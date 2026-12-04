"""Send by email / Send by mail next to an owner-addressed PDF (owner
2026-12-04, 0.71.0; comms/document_send.py, comms/sendable.py).

Who may and may not send (the page's own permission, scoped querysets with
404 out of scope, cross-owner, the manager, a former owner, one's own
matter, recusal), the chosen-way line, the mail class, the print-and-mail
service versus Paper mail, the document printed as the letter with each
letter's address at the window, printed invitations (the code made only
when printed) and the audit record (ids and counts only). Fictional data."""

from __future__ import annotations

import pytest
from django.core import mail
from django.urls import reverse
from django.utils import timezone

from audit.models import AuditEvent
from comms import document_send, papermail, sendable
from comms.models import Mailing, ProviderMailing, ProviderPiece
from community import services as community
from community.models import ContactProfile, Person, Role
from community.tests.factories import LotFactory, PersonFactory, days_ago, make_member
from compliance import services as compliance
from core.append_only import AppendOnlyError
from core.policy import SYSTEM
from core.scoping import system_access
from core.tests.pdftext import pdf_text

pytestmark = pytest.mark.django_db


def _profile(person, **fields):
    with system_access("t"):
        profile, _ = ContactProfile.objects.get_or_create(person=person)
        for k, v in fields.items():
            setattr(profile, k, v)
        profile.save()


def _mailing(pk=None):
    with system_access("t"):
        return Mailing.objects.get(pk=pk) if pk else Mailing.objects.get()


def _any_mailing() -> bool:
    with system_access("t"):
        return Mailing.objects.exists()


def _person(user):
    with system_access("t"):
        return Person.objects.get(user=user)


@pytest.fixture
def w():
    from community.models import CommunityProfile

    profile = CommunityProfile.get()
    profile.legal_name = "Example Farms HOA"
    profile.letterhead = "Example Farms HOA\n9 Office Park\nAnytown, PA 19380\ninfo@example.com"
    profile.save()
    lot = LotFactory(street_address="7 Example Lane\nAnytown, PA 19380")
    other_lot = LotFactory(street_address="9 Other Lane\nAnytown, PA 19380")
    board = make_member(board=True, email="board@example.test")
    manager = make_member(roles=[Role.MANAGER])
    # Emma: a login, official notices by email.
    emma = make_member(lots=[lot], email="emma@example.test")
    _profile(_person(emma), electronic_notice_consent=True)
    # Nora: on the deed, no login, her own mailing address elsewhere.
    nora = PersonFactory(display_name="Nora Nologin", email="")
    community.record_ownership(person=nora, lot=lot, start_date=days_ago(300), actor=SYSTEM)
    _profile(
        nora,
        mail_to_home=False,
        mail_street="12 Distant Road",
        mail_city="Farville",
        mail_state="NJ",
        mail_zip="08000",
    )
    other = make_member(lots=[other_lot], email="other@example.test")
    v = compliance.report(lot=lot, category="trash", description="Bins at curb", actor=manager)
    v = compliance.VIOLATION.apply(v, "send_notice", actor=manager)
    return {
        "lot": lot,
        "other_lot": other_lot,
        "board": board,
        "manager": manager,
        "emma": emma,
        "nora": nora,
        "other": other,
        "v": v,
        "url": reverse("document_send", args=["violation_notice", v.pk]),
        "page": reverse("violation_detail", args=[v.pk]),
    }


@pytest.fixture
def service(settings, monkeypatch, w):
    from comms import postgrid
    from comms.tests.test_print_mail import TEST_KEY, FakePostGrid
    from core import features
    from operations import services as ops

    settings.POSTGRID_API_KEY = TEST_KEY
    fake = FakePostGrid()
    monkeypatch.setattr(postgrid, "transport", fake)
    features.set_feature("print_mail_service", True, actor=SYSTEM)
    ops.save_category(code="5350", name="Postage", actor=w["board"])
    return fake


# --- The page --------------------------------------------------------------------------------


def test_board_page_shows_both_buttons_and_each_persons_chosen_way(w, client):
    client.force_login(w["board"])
    page = client.get(w["page"]).content.decode()
    assert "Send by email" in page and "Send by mail" in page
    assert "Notice letter" in page  # the download stays
    assert "Nora Nologin&#x27;s chosen way is mail" in page
    emma = _person(w["emma"]).display_name
    assert f"{emma}&#x27;s chosen way is email" in page
    for label in ("First-Class", "Certified + First-Class", "Certified with return receipt"):
        assert label in page


def test_the_owner_sees_the_download_but_no_send_buttons(w, client):
    client.force_login(w["emma"])
    page = client.get(w["page"]).content.decode()
    assert "Send by email" not in page and "Send by mail" not in page


def test_chosen_way_follows_the_notice_choice(w):
    emma = _person(w["emma"])
    assert document_send.chosen_way(emma) == document_send.EMAIL
    _profile(emma, electronic_notice_consent=False)
    assert document_send.chosen_way(emma) == document_send.MAIL
    assert document_send.chosen_way(w["nora"]) == document_send.MAIL


# --- Who may send ----------------------------------------------------------------------------


def test_another_homes_owner_gets_404(w, client):
    client.force_login(w["other"])
    assert client.post(w["url"], {"channel": "email"}).status_code == 404
    assert not mail.outbox


def test_the_owner_of_the_home_may_not_send(w, client):
    client.force_login(w["emma"])
    assert client.post(w["url"], {"channel": "email"}).status_code in (403, 404)
    assert not mail.outbox


def test_get_sends_nothing(w, client):
    client.force_login(w["board"])
    assert client.get(w["url"]).status_code == 405
    assert not mail.outbox


def test_the_manager_may_send_it(w, client):
    client.force_login(w["manager"])
    response = client.post(w["url"], {"channel": "email"})
    assert response.status_code == 302 and response["Location"] == w["page"]
    assert [m.to for m in mail.outbox] == [["emma@example.test"]]


def test_a_former_owner_may_not_send(w, client):
    buyer = PersonFactory(display_name="Bo Buyer")
    community.transfer_lot(
        lot=w["lot"], new_owners=[buyer], transfer_date=timezone.localdate(), actor=SYSTEM
    )
    client.force_login(w["emma"])
    assert client.post(w["url"], {"channel": "email"}).status_code in (403, 404)
    assert not mail.outbox


def test_nobody_sends_on_their_own_matter(w):
    member = make_member(board=True, lots=[w["lot"]], email="member@example.test")
    with pytest.raises(document_send.SendError, match="own matter"):
        document_send.send("violation_notice", str(w["v"].pk), channel="email", actor=member)
    assert not mail.outbox
    assert AuditEvent.objects.filter(outcome="denied", actor=member).exists()


def test_an_unknown_kind_or_id_is_404(w, client):
    client.force_login(w["board"])
    assert (
        client.post(
            reverse("document_send", args=["nothing_here", 1]), {"channel": "email"}
        ).status_code
        == 404
    )
    assert (
        client.post(
            reverse("document_send", args=["violation_notice", 999999]), {"channel": "email"}
        ).status_code
        == 404
    )


# --- Email -----------------------------------------------------------------------------------


def test_email_goes_to_the_addressed_people_with_a_login_only(w):
    result = document_send.send(
        "violation_notice", str(w["v"].pk), channel="email", actor=w["board"]
    )
    assert result["emailed"] == 1
    (message,) = mail.outbox
    assert message.to == ["emma@example.test"]
    name, data, kind = message.attachments[0]
    assert kind == "application/pdf" and data.startswith(b"%PDF")
    assert "Nologin" not in name and "Example" not in name


def test_the_audit_record_has_ids_and_counts_only(w):
    document_send.send("violation_notice", str(w["v"].pk), channel="email", actor=w["board"])
    event = AuditEvent.objects.get(action="document.sent")
    meta = event.metadata
    assert meta["kind"] == "violation_notice" and meta["object_key"] == str(w["v"].pk)
    assert meta["channel"] == "email" and meta["emailed"] == 1
    text = str(meta)
    assert "@" not in text and "Nora" not in text and "Distant" not in text


# --- Mail ------------------------------------------------------------------------------------


def test_mail_without_a_service_waits_in_paper_mail_one_letter_per_address(w):
    result = document_send.send(
        "violation_notice",
        str(w["v"].pk),
        channel="mail",
        mail_class=document_send.FIRST_CLASS,
        actor=w["board"],
    )
    assert result["post"] == "paper" and result["letters"] == 2
    mailing = _mailing(result["mailing_id"])
    assert papermail.document_spec(mailing) == {
        "kind": "violation_notice",
        "key": str(w["v"].pk),
    }
    assert not papermail.certified(mailing)
    assert "ready to print" in document_send.result_message(result)
    with pytest.raises(AppendOnlyError), system_access("t"):
        mailing.delete()


def test_the_document_prints_as_the_letter_with_each_letters_address(w):
    result = document_send.send(
        "violation_notice", str(w["v"].pk), channel="mail", actor=w["board"]
    )
    mailing = _mailing(result["mailing_id"])
    data, pages = papermail.letters_pdf(mailing, duplex=True)
    text = pdf_text(data)
    assert "12 Distant Road" in text and "Notice of covenant violation" in text
    assert pages % 2 == 0
    nora_letter = next(x for x in papermail.letters(mailing) if "Nora" in x["owner_names"])
    one, _n = papermail.one_letter_pdf(mailing, nora_letter)
    assert "12 Distant Road" in pdf_text(one)


@pytest.mark.parametrize(
    "mail_class,certified,receipt",
    [
        (document_send.FIRST_CLASS, False, None),
        (document_send.CERTIFIED, True, False),
        (document_send.CERTIFIED_RECEIPT, True, True),
    ],
)
def test_the_mail_class_is_kept_with_the_mailing(w, mail_class, certified, receipt):
    result = document_send.send(
        "violation_notice", str(w["v"].pk), channel="mail", mail_class=mail_class, actor=w["board"]
    )
    mailing = _mailing(result["mailing_id"])
    assert papermail.certified(mailing) is certified
    assert (mailing.shared_values or {}).get(papermail.RECEIPT) is receipt
    event = AuditEvent.objects.get(action="document.sent")
    assert event.metadata["mail_class"] == mail_class


def test_an_unknown_class_is_refused(w):
    with pytest.raises(document_send.SendError):
        document_send.send(
            "violation_notice",
            str(w["v"].pk),
            channel="mail",
            mail_class="pigeon",
            actor=w["board"],
        )
    assert not _any_mailing()


def test_the_manager_without_paper_mail_would_be_refused(w, monkeypatch):
    from django.core.exceptions import PermissionDenied

    from core import policy

    real = policy.require

    def require(actor, action, *a, **k):
        if action == "mail.print":
            raise PermissionDenied
        return real(actor, action, *a, **k)

    monkeypatch.setattr(document_send, "require", require)
    with pytest.raises(PermissionDenied):
        document_send.send("violation_notice", str(w["v"].pk), channel="mail", actor=w["manager"])


def test_with_the_service_certified_goes_with_a_receipt_and_first_class(w, service):
    result = document_send.send(
        "violation_notice",
        str(w["v"].pk),
        channel="mail",
        mail_class=document_send.CERTIFIED_RECEIPT,
        actor=w["board"],
    )
    assert result["post"] == "service_test"
    with system_access("t"):
        sent = ProviderMailing.objects.get(mailing_id=result["mailing_id"])
        pieces = list(ProviderPiece.objects.filter(provider_mailing=sent))
    copies = sorted((p.copy, p.mailing_class) for p in pieces)
    assert copies.count((ProviderPiece.REGULAR, "first_class")) == 2
    assert copies.count((ProviderPiece.CERTIFIED, "certified_return_receipt")) == 2
    assert "test mode" in document_send.result_message(result)


def test_with_the_service_certified_without_receipt(w, service):
    result = document_send.send(
        "violation_notice",
        str(w["v"].pk),
        channel="mail",
        mail_class=document_send.CERTIFIED,
        actor=w["board"],
    )
    with system_access("t"):
        pieces = list(
            ProviderPiece.objects.filter(provider_mailing__mailing_id=result["mailing_id"])
        )
    assert {p.mailing_class for p in pieces if p.copy == ProviderPiece.CERTIFIED} == {"certified"}


def test_the_page_says_where_mail_goes(w, client, service):
    client.force_login(w["board"])
    page = client.get(w["page"]).content.decode()
    assert "Mail goes through PostGrid in test mode" in page


# --- Other documents --------------------------------------------------------------------------


def test_the_second_notice_defaults_to_certified_with_receipt(w):
    from ledger.models import CollectionCase

    with system_access("t"):
        case = CollectionCase.objects.create(lot=w["lot"], opened_by=w["board"])
    first = sendable.collection_notice(f"{case.pk}-first", w["board"])
    second = sendable.collection_notice(f"{case.pk}-second", w["board"])
    assert first.default_class == document_send.FIRST_CLASS
    assert second.default_class == document_send.CERTIFIED_RECEIPT
    assert second.permission == "collections.manage"
    assert sendable.collection_notice(f"{case.pk}-other", w["board"]) is None
    assert sendable.collection_notice(f"{case.pk}-first", w["other"]) is None  # out of scope


def test_the_arc_decision_letter_goes_to_the_applicant_and_not_by_a_recused_reviewer(w):
    from arc import services as arc
    from arc.models import ArcState

    for key, value in (
        ("arc.review_days", "45"),
        ("arc.appeal_days", "30"),
        ("arc.deemed_approval", "true"),
        ("arc.approvals_required", "1"),
        ("arc.appeal_approvals_required", "1"),
    ):
        community.set_rule(key=key, value=value, citation="Declaration §9.3", actor=SYSTEM)
    reviewer = make_member(roles=[Role.ARC_REVIEWER])
    neighbor_lot = LotFactory()
    recused = make_member(lots=[neighbor_lot], roles=[Role.ARC_REVIEWER])
    req = arc.create_request(lot=w["lot"], title="Fence", description="4 ft", actor=w["emma"])
    arc.ARC.apply(req, "submit", actor=w["emma"])
    arc.set_affected_lots(req, [neighbor_lot], actor=w["manager"])
    req = arc.ARC.apply(req, "accept", actor=w["manager"])
    decision = arc.decide(req, outcome=ArcState.APPROVED, reasons="Fits", actor=reviewer)
    doc = document_send.load("arc_decision", str(decision.pk), reviewer)
    assert doc.people == [_person(w["emma"]).pk]
    result = document_send.send("arc_decision", str(decision.pk), channel="email", actor=reviewer)
    assert result["emailed"] == 1 and mail.outbox[0].to == ["emma@example.test"]
    # A reviewer who owns an affected home is recused: no buttons, refused.
    doc = document_send.load("arc_decision", str(decision.pk), recused)
    assert not document_send.may_send(recused, doc)
    with pytest.raises(document_send.SendError):
        document_send.send("arc_decision", str(decision.pk), channel="email", actor=recused)
    assert len(mail.outbox) == 1


def test_each_kind_uses_its_pages_permission():
    expected = {
        "violation_notice": "violation.manage",
        "collection_notice": "collections.manage",
        "arc_decision": "arc.intake",
        "arc_signoff_form": "arc.intake",
        "resale_certificate": "resale.manage",
        "payment_plan": "payment_plan.prepare",
        "invitation": "invite.send",
    }
    assert set(sendable.KINDS) == set(expected)
    from core import policy

    for action in expected.values():
        assert policy.PERMISSIONS[action]


def test_a_missing_object_is_none_for_every_kind(w):
    for loader in sendable.KINDS.values():
        assert loader("999999", None) is None


# --- Printed invitations -----------------------------------------------------------------------


@pytest.fixture
def letters_on():
    from core import features

    features.set_feature("paper_invitations", True, actor=SYSTEM)


def test_invitation_letters_by_mail_wait_in_paper_mail_and_the_code_is_made_when_printed(
    w, letters_on, client
):
    from accounts import rollout
    from accounts.models import Invitation

    client.force_login(w["board"])
    response = client.post(reverse("rollout_letters_mail"), {"person": [w["nora"].pk]})
    assert response.status_code == 302
    with system_access("t"):
        inv = Invitation.objects.get(person=w["nora"])
    assert not inv.token_hash  # no code until it is printed
    mailing = _mailing()
    assert papermail.document_spec(mailing)["kind"] == "invitation"
    assert not papermail.certified(mailing)
    # A preview makes no code.
    preview, _n = papermail.letters_pdf(mailing, duplex=False, first_only=True)
    with system_access("t"):
        inv.refresh_from_db()
    assert not inv.token_hash and "XXXX-XXXX" in pdf_text(preview)
    # Printing it does, and printing again replaces it.
    papermail.letters_pdf(mailing, duplex=False)
    with system_access("t"):
        inv.refresh_from_db()
    first = inv.token_hash
    assert first and inv.sent_at is not None
    papermail.letters_pdf(mailing, duplex=False)
    with system_access("t"):
        inv.refresh_from_db()
    assert inv.token_hash and inv.token_hash != first
    assert rollout  # imported for the feature


def test_invitation_letters_go_through_the_service_with_one_code(w, letters_on, service):
    from accounts import rollout
    from accounts.models import Invitation

    out = rollout.mail_letters([w["nora"].pk], actor=w["board"])
    assert out["test"] == 1 and len(service.letters()) == 1
    with system_access("t"):
        inv = Invitation.objects.get(person=w["nora"])
    assert inv.token_hash and inv.send_count == 1


def test_invitation_letters_need_paper_mail_and_the_board(w, letters_on, client):
    client.force_login(w["manager"])
    assert client.post(reverse("rollout_letters_mail"), {"person": [w["nora"].pk]}).status_code in (
        403,
        404,
    )
    client.force_login(w["other"])
    assert client.post(reverse("rollout_letters_mail"), {"person": [w["nora"].pk]}).status_code in (
        403,
        404,
    )
    assert not _any_mailing()


def test_an_invitation_is_never_emailed_from_here(w, letters_on):
    from accounts import services as account_services
    from accounts.models import InvitationChannel

    inv = account_services.create_invitation(
        person=w["nora"], actor=w["board"], send_email=False, channel=InvitationChannel.PAPER
    )
    # Not reachable from a page (Http404), and never by email when prepared.
    from django.http import Http404

    with pytest.raises(Http404):
        document_send.send("invitation", str(inv.pk), channel="email", actor=w["board"])
    with pytest.raises(document_send.SendError, match="mail only"):
        document_send.send(
            "invitation", str(inv.pk), channel="email", actor=w["board"], prepared=True
        )
    assert not mail.outbox
