"""Send by email / Send by paper mail next to an owner-addressed PDF (owner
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
from django.core.exceptions import PermissionDenied
from django.http import Http404
from django.urls import reverse
from django.utils import timezone

from audit.models import AuditEvent
from comms import document_send, papermail, sendable
from comms.models import Mailing, ProviderMailing, ProviderPiece
from community import services as community
from community.models import ContactProfile, Person, Role
from community.tests.factories import LotFactory, PersonFactory, days_ago, make_member
from compliance import services as compliance
from core import policy
from core.append_only import AppendOnlyError
from core.policy import SYSTEM
from core.scoping import system_access
from core.tests.pdftext import page_total, pdf_text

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
    yield fake
    # Whatever document a test here sent: the addresses go on its own first page
    # (D-ONE-SHEET), so PostGrid adds none.
    assert all(b"top_first_page" in call["data"] for call in fake.letters())


# --- The page --------------------------------------------------------------------------------


def test_board_page_shows_both_buttons_and_each_persons_chosen_way(w, client):
    client.force_login(w["board"])
    page = client.get(w["page"]).content.decode()
    assert "Send by email" in page and "Send by paper mail" in page
    assert "Notice letter" in page  # the download stays
    assert "Nora Nologin&#x27;s chosen way is mail" in page
    emma = _person(w["emma"]).display_name
    assert f"{emma}&#x27;s chosen way is email" in page
    for label in ("First-Class", "Certified + First-Class", "Certified with return receipt"):
        assert label in page


def test_the_owner_sees_the_download_but_no_send_buttons(w, client):
    client.force_login(w["emma"])
    page = client.get(w["page"]).content.decode()
    assert "Send by email" not in page and "Send by paper mail" not in page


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
    # Without the print-and-mail service a reviewer cannot mail (no Paper
    # mail, no owner addresses): the page says the board or manager mails it.
    offer = document_send.offer(
        reviewer, document_send.load("arc_decision", str(decision.pk), reviewer)
    )
    assert not offer["can_mail"] and offer["mail_by_others"]
    with pytest.raises(document_send.SendError):
        document_send.send("arc_decision", str(decision.pk), channel="mail", actor=reviewer)
    assert not _any_mailing()
    board_offer = document_send.offer(
        w["board"], document_send.load("arc_decision", str(decision.pk), w["board"])
    )
    assert board_offer["can_mail"] and not board_offer["mail_by_others"]


def _arc_decided(w, outcome="approved", **kw):
    from arc import services as arc

    community.set_rule(key="arc.approvals_required", value="1", citation="Decl. 9", actor=SYSTEM)
    reviewer = make_member(roles=[Role.ARC_REVIEWER])
    req = arc.create_request(lot=w["lot"], title="Fence", description="4 ft", actor=w["emma"])
    arc.ARC.apply(req, "submit", actor=w["emma"])
    req = arc.ARC.apply(req, "accept", actor=w["manager"])
    decision = arc.decide(req, outcome=outcome, reasons="Fits", actor=reviewer, **kw)
    return req, decision, reviewer


def test_an_arc_reviewer_mails_the_decision_letter_through_the_service(w, service, client):
    """Owner 2026-12-12: ARC reviewers send the decision letter by every
    method. Through the service only, once, back to the request's page."""
    req, decision, reviewer = _arc_decided(w)
    assert not policy.can(reviewer, "mail.print")
    client.force_login(reviewer)
    url = reverse("document_send", args=["arc_decision", decision.pk])
    response = client.post(url, {"channel": "mail", "mail_class": "first_class"})
    assert response.status_code == 302
    assert response["Location"] == reverse("arc_detail", args=[req.pk])
    mailing = _mailing()
    assert mailing.shared_values["document"]["kind"] == "arc_decision"
    with system_access("t"):
        assert ProviderMailing.objects.filter(mailing=mailing).exists()
        event = AuditEvent.objects.filter(action="document.sent").latest("pk")
    assert event.actor_id == reviewer.pk and event.metadata["channel"] == "mail"
    # The grant ended with the step.
    assert not policy.can(reviewer, "mail.print")
    # Test mode closes it as not sent, so it may go again; a real mailing may not.
    from comms import papermail

    assert papermail.closing_event(mailing).kind == "discarded"
    # Paper mail stays closed to the reviewer (no addresses).
    assert client.get(reverse("paper_mail_detail", args=[mailing.pk])).status_code in (403, 404)


def test_a_reviewer_mails_a_letter_once(w, service, monkeypatch):
    _req, decision, reviewer = _arc_decided(w)
    monkeypatch.setattr(document_send, "_already_mailed", lambda doc: True)
    with pytest.raises(document_send.SendError, match="already sent by mail"):
        document_send.send("arc_decision", str(decision.pk), channel="mail", actor=reviewer)
    # The board may send it again.
    result = document_send.send("arc_decision", str(decision.pk), channel="mail", actor=w["board"])
    assert result["mailing_id"]


def test_the_reviewer_mail_right_covers_arc_letters_only(w, service):
    _req, _decision, reviewer = _arc_decided(w)
    with pytest.raises((PermissionDenied, Http404)):
        document_send.send("violation_notice", str(w["v"].pk), channel="mail", actor=reviewer)
    with pytest.raises(PermissionDenied):
        papermail.create_mailing(
            actor=reviewer, defaults=papermail.source_defaults(), subject="x", body="y"
        )


def test_a_grant_is_narrow_and_does_not_outlive_its_block(w):
    reviewer = make_member(roles=[Role.ARC_REVIEWER])
    with policy.granted_for(reviewer, {"mail.print"}, because="t"):
        assert policy.can(reviewer, "mail.print")
        assert not policy.can(reviewer, "invoice.enter")
        assert not policy.can(w["emma"], "mail.print")  # another login
    assert not policy.can(reviewer, "mail.print")
    with pytest.raises(ValueError), policy.granted_for(reviewer, {"ledger.manage"}, because="t"):
        pass
    with pytest.raises(ValueError), policy.granted_for(reviewer, {"mail.print"}, because=""):
        pass


def test_the_arc_card_offers_mail_on_the_latest_decision(w, client):
    from arc import services as arc
    from arc.models import ArcState

    req, _decision, reviewer = _arc_decided(w)
    page_url = reverse("arc_detail", args=[req.pk])

    def section(page):
        start = page.index('id="approval-notice"')
        return page[start : page.index("</section>", start)]

    def latest_decision(page):
        # Owner 2026-12-14: the send options sit on the latest decision.
        rows = page.split('data-testid="decision-letter-row"')
        return rows[-1].split("</li>")[0]

    client.force_login(w["board"])
    page = client.get(page_url).content.decode()
    assert page.count('data-testid="send-mail"') == 1
    assert 'data-testid="send-mail"' in latest_decision(page)
    assert 'data-testid="approval-letter"' in section(page)
    # The download is the print-and-mail service's layout (plain), one page,
    # naming no reviewer (owner 2026-12-12).
    letter = client.get(reverse("arc_letter", args=[req.pk, _decision.pk]))
    text = pdf_text(letter.content)
    assert page_total(letter.content) == 1 and "Decided by" not in text
    from core import pdf as core_pdf

    with core_pdf.plain_layout():
        same = arc.decision_letter(req, _decision, private_address=True)
    assert text == pdf_text(same)
    assert "send-mail-by-others" not in page
    # Without the service, a reviewer is told who mails it.
    client.force_login(reviewer)
    page = client.get(page_url).content.decode()
    assert 'data-testid="send-mail"' not in page
    assert 'data-testid="send-mail-by-others"' in latest_decision(page)
    assert "The board or manager sends it by mail" in page
    # A denial has no approval section: its buttons stay on the Decisions card.
    req2 = arc.create_request(lot=w["lot"], title="Shed", description="8 ft", actor=w["emma"])
    arc.ARC.apply(req2, "submit", actor=w["emma"])
    req2 = arc.ARC.apply(req2, "accept", actor=w["manager"])
    arc.decide(
        req2, outcome=ArcState.DENIED, reasons="Too tall", citation="Decl. 9", actor=reviewer
    )
    client.force_login(w["board"])
    page = client.get(reverse("arc_detail", args=[req2.pk])).content.decode()
    assert 'id="approval-notice"' not in page and 'data-testid="send-mail"' in page


def test_each_kind_uses_its_pages_permission():
    expected = {
        "violation_notice": "violation.manage",
        "collection_notice": "collections.manage",
        "arc_decision": "arc.intake",
        "arc_signoff_form": "arc.intake",
        "resale_certificate": "resale.manage",
        "payment_plan": "payment_plan.prepare",
        "invitation": "invite.send",
        "email_request": "invite.send",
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
    # No code until it is printed: only a placeholder hash nobody holds ties the
    # letter's owners together (D-OWNER-SETUP), and it is not in the mail queue.
    placeholder = inv.token_hash
    assert inv.sent_at is None and inv not in rollout.letters_to_mail()
    mailing = _mailing()
    assert papermail.document_spec(mailing)["kind"] == "invitation"
    assert not papermail.certified(mailing)
    # A preview makes no code.
    preview, _n = papermail.letters_pdf(mailing, duplex=False, first_only=True)
    with system_access("t"):
        inv.refresh_from_db()
    assert inv.token_hash == placeholder and inv.sent_at is None
    assert "XXXX-XXXX" in pdf_text(preview)
    # Printing it does, and printing again replaces it.
    papermail.letters_pdf(mailing, duplex=False)
    with system_access("t"):
        inv.refresh_from_db()
    first = inv.token_hash
    assert first and first != placeholder and inv.sent_at is not None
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


@pytest.fixture
def live(settings, service):
    settings.POSTGRID_API_KEY = "live_sk_" + "TESTONLY0123456789"
    service.live = True
    return service


def _invitations(person):
    from accounts.models import Invitation

    with system_access("t"):
        return list(Invitation.objects.filter(person=person).order_by("pk"))


def test_sending_the_invitation_letters_twice_mails_one(w, letters_on, live, client):
    """A second letter would cost a second time and stop the code in the first."""
    client.force_login(w["board"])
    url = reverse("rollout_letters_mail")
    client.post(url, {"person": [w["nora"].pk]})
    assert len(live.letters()) == 1
    page = client.post(url, {"person": [w["nora"].pk]}, follow=True).content.decode()
    assert "already have an invitation letter" in page
    (inv,) = _invitations(w["nora"])
    assert len(live.letters()) == 1 and inv.status == "pending" and inv.mailed_at
    # With an owner who has none, only theirs goes.
    newcomer = PersonFactory(display_name="Noel Newcomer", email="")
    community.record_ownership(
        person=newcomer, lot=w["other_lot"], start_date=days_ago(30), actor=SYSTEM
    )
    people = [w["nora"].pk, newcomer.pk]
    page = client.post(url, {"person": people}, follow=True).content.decode()
    assert "1 already have a letter in Paper mail or on its way" in page
    assert len(live.letters()) == 2 and len(_invitations(w["nora"])) == 1


def test_a_waiting_invitation_letter_is_not_made_twice_until_it_is_closed(w, letters_on):
    from accounts import rollout

    out = rollout.mail_letters([w["nora"].pk], actor=w["board"])
    assert out["waiting"] == 1
    with pytest.raises(rollout.RolloutError, match="already have an invitation letter"):
        rollout.mail_letters([w["nora"].pk], actor=w["board"])
    papermail.record_mailed(_mailing(), actor=w["board"], discard=True)
    assert rollout.mail_letters([w["nora"].pk], actor=w["board"])["waiting"] == 1


def test_a_home_letter_counts_for_every_owner_it_covers(w, letters_on):
    from accounts import rollout
    from accounts.models import Invitation

    niko = PersonFactory(display_name="Niko Nologin", email="")
    community.record_ownership(person=niko, lot=w["lot"], start_date=days_ago(300), actor=SYSTEM)
    rollout.mail_letters([w["nora"].pk, niko.pk], actor=w["board"])
    for person in (w["nora"], niko):
        with pytest.raises(rollout.RolloutError, match="already have an invitation letter"):
            rollout.mail_letters([person.pk], actor=w["board"])
    # The mailing names one of them: replaced, that invitation still counts for the other.
    named = int(_mailing().shared_values["document"]["key"])
    with system_access("t"):
        inv = Invitation.objects.get(pk=named)
        other = niko if inv.person_id == w["nora"].pk else w["nora"]
        Invitation.objects.filter(pk=named).update(revoked_at=timezone.now())
    with pytest.raises(rollout.RolloutError, match="already have an invitation letter"):
        rollout.mail_letters([other.pk], actor=w["board"])
    with system_access("t"):
        Invitation.objects.filter(pk=named).update(revoked_at=None)
    papermail.letters_pdf(_mailing(), duplex=False)
    papermail.record_mailed(_mailing(), actor=w["board"], mailed_on=timezone.localdate())
    for person in (w["nora"], niko):  # marked on Paper mail: the Invitations page knows
        (inv,) = _invitations(person)
        assert inv.mailed_at and inv.mailed_by == w["board"]
    assert not rollout.letters_to_mail()
    event = AuditEvent.objects.get(action="invite.letters_mailed")
    assert event.actor == w["board"] and event.metadata["count"] == 2


def test_only_one_batch_of_invitation_letters_goes_at_a_time(w, letters_on):
    import threading

    from django.db import connection

    from accounts import rollout
    from core import locks

    held, done = threading.Event(), threading.Event()

    def other():
        with connection.cursor() as cursor:
            cursor.execute(
                "SELECT pg_advisory_lock(%s, 0)", [locks.table_key("rollout_mail_letters")]
            )
        held.set()
        done.wait(20)
        connection.close()

    batch = threading.Thread(target=other)
    batch.start()
    try:
        assert held.wait(20)
        with pytest.raises(rollout.RolloutError, match="being sent right now"):
            rollout.mail_letters([w["nora"].pk], actor=w["board"])
        assert not _any_mailing()
    finally:
        done.set()
        batch.join()
    assert rollout.mail_letters([w["nora"].pk], actor=w["board"])["waiting"] == 1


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


def test_a_letter_for_an_owners_second_home_is_addressed_to_that_home(w, letters_on):
    """Catch-up #298: the letter's postal home is the home it was printed for,
    not the owner's first home."""
    from accounts import rollout
    from accounts import services as account_services
    from accounts.models import Invitation, InvitationChannel

    nora = w["nora"]
    second = LotFactory(street_address="11 Second Lane\nAnytown, PA 19380")
    community.record_ownership(person=nora, lot=second, start_date=days_ago(30), actor=SYSTEM)
    first = rollout.homes_of(nora)[0]
    letter_home = second if first.pk != second.pk else w["lot"]
    inv = account_services.create_invitation(
        person=nora, actor=w["board"], send_email=False, channel=InvitationChannel.PAPER
    )
    with system_access("t"):
        Invitation.objects.filter(pk=inv.pk).update(letter_lot=letter_home)
    doc = sendable.invitation(str(inv.pk), None)
    assert doc.lot.pk == letter_home.pk != first.pk


# --- The letter asking an owner without email for one (owner 2026-12-12) -------------------------


def test_the_email_request_letter_goes_by_mail_to_owners_without_email(w, client):
    from accounts import services as accounts

    nora = w["nora"]
    assert accounts.email_request_row(nora.pk) is not None
    assert accounts.email_request_row(_person(w["emma"]).pk) is None  # has an email
    doc = document_send.load("email_request", str(nora.pk), None)
    assert doc.people == [nora.pk] and not doc.email_ok
    assert doc.classes == (document_send.FIRST_CLASS,)
    # Only the batch action prepares it: never fetched for a page's user.
    assert sendable.email_request(str(nora.pk), w["board"]) is None
    client.force_login(w["board"])
    page = client.get(reverse("rollout")).content.decode()
    assert 'data-testid="rollout-mail-email-requests"' in page
    response = client.post(reverse("rollout_email_requests_mail"))
    assert response.status_code == 302
    mailing = _mailing()
    assert mailing.shared_values["document"] == {"kind": "email_request", "key": str(nora.pk)}
    assert [g["people"] for g in mailing.groups] == [[nora.pk]]
    assert "12 Distant Road" in mailing.groups[0]["address"]
    with system_access("t"):
        data = document_send.render_letter(
            mailing.shared_values["document"],
            {"owner_names": "Nora Nologin", "address": mailing.groups[0]["address"]},
            final=True,
        )
    assert "We don't have an email address for you" in pdf_text(data).replace("&#x27;", "'")
    assert AuditEvent.objects.filter(action="document.sent").exists()


def test_the_email_request_letters_go_through_the_service(w, service):
    from accounts import services as accounts

    out = accounts.mail_email_requests(actor=w["board"])
    assert out["test"] + out["sent"] == 1 and not out["waiting"]


def test_mailing_email_requests_needs_the_board_and_paper_mail(w, client):
    from accounts import services as accounts

    client.force_login(w["manager"])  # mail.print but not invite.send
    assert client.post(reverse("rollout_email_requests_mail")).status_code in (403, 404)
    client.force_login(w["emma"])
    assert client.post(reverse("rollout_email_requests_mail")).status_code in (403, 404)
    with pytest.raises(PermissionDenied):
        accounts.mail_email_requests(actor=w["manager"])
    assert not _any_mailing()


def test_a_reviewer_sees_send_by_mail_when_the_service_is_ready(w, service, client):
    req, _decision, reviewer = _arc_decided(w)
    client.force_login(reviewer)
    page = client.get(reverse("arc_detail", args=[req.pk])).content.decode()
    # Owner 2026-12-14: on the latest decision.
    section = page.split('data-testid="decision-letter-row"')[-1].split("</li>")[0]
    assert 'data-testid="send-mail"' in section
    assert "send-mail-by-others" not in page
    assert "12 Distant Road" not in page  # no owner mailing address shown


# --- 0.101.0 release review fixes ---------------------------------------------------------------


def test_the_email_request_letters_are_not_mailed_twice_in_a_month(w, client):
    """Review BUG-003: a second press never pays for a second letter (a letter
    closed as not sent, as the service's test mode closes it, does not count)."""
    from accounts import services as accounts

    first = accounts.mail_email_requests(actor=w["board"])
    assert first["waiting"] == 1
    again = accounts.mail_email_requests(actor=w["board"])
    assert again["recent"] == 1 and not (again["test"] + again["sent"] + again["waiting"])
    client.force_login(w["board"])
    response = client.post(reverse("rollout_email_requests_mail"), follow=True)
    assert "already mailed in the last 30 days" in response.content.decode()


def test_a_reviewer_never_reads_the_services_reason_which_can_quote_an_address(
    w, service, monkeypatch
):
    """Review EXP-001: a refused plan's reason quotes the mailing address."""
    from comms import services as comms

    _req, decision, reviewer = _arc_decided(w)
    hidden_address = "77 Forwarding Lane"
    monkeypatch.setattr(
        comms,
        "send_if_service_ready",
        lambda *a, **k: (
            "service_failed",
            {"name": "PostGrid", "problem": f"The mailing address (“{hidden_address}”) is not US"},
        ),
    )
    result = document_send.send("arc_decision", str(decision.pk), channel="mail", actor=reviewer)
    text = document_send.result_message(result)
    assert hidden_address not in text and "the board or manager sends it" in text


def test_a_reviewer_needs_a_service_that_takes_the_letter_as_an_enclosure(w, service, monkeypatch):
    """Review BUG-002: a text-only service (DocuPost) cannot carry the letter."""
    from comms import print_mail

    _req, decision, reviewer = _arc_decided(w)
    monkeypatch.setattr(
        print_mail,
        "service_ready",
        lambda enclosure=False, **k: (False, "text only") if enclosure else (True, ""),
    )
    doc = document_send.load("arc_decision", str(decision.pk), reviewer)
    assert not document_send._direct_ok(reviewer, doc)
    with pytest.raises(document_send.SendError, match="cannot take it now"):
        document_send.send("arc_decision", str(decision.pk), channel="mail", actor=reviewer)
    assert not _any_mailing()


def test_a_reviewers_check_and_send_run_under_one_lock(w, service, monkeypatch):
    """Review EXP-002: the never-twice check and the send are one locked step."""
    from contextlib import contextmanager

    _req, decision, reviewer = _arc_decided(w)
    held = []
    real_lock = document_send._document_lock

    @contextmanager
    def spy(doc):
        with real_lock(doc):
            held.append(True)
            yield
            held.append(False)

    seen = []
    real_check = document_send._already_mailed
    monkeypatch.setattr(document_send, "_document_lock", spy)
    monkeypatch.setattr(
        document_send, "_already_mailed", lambda doc: seen.append(held[-1]) or real_check(doc)
    )
    document_send.send("arc_decision", str(decision.pk), channel="mail", actor=reviewer)
    assert seen == [True] and held == [True, False]


def test_nobody_marks_a_letter_about_their_own_matter_mailed(w):
    """CodeRabbit mail-notices-2 F007: marking it starts what follows the letter, so it
    follows the same own-matter rule as sending it. Also for "not sent"."""
    from comms import papermail

    document_send.send("violation_notice", str(w["v"].pk), channel="mail", actor=w["board"])
    mailing = _mailing()
    member = make_member(board=True, lots=[w["lot"]], email="member@example.test")
    today = timezone.localdate()
    for how in ({"mailed_on": today}, {"discard": True}):
        with pytest.raises(papermail.PaperMailError, match="another board member"):
            papermail.record_mailed(mailing, actor=member, **how)
    assert AuditEvent.objects.filter(outcome="denied", actor=member).count() == 2
    papermail.record_mailed(mailing, actor=w["board"], mailed_on=today)


def test_the_question_says_how_the_letter_really_goes(w, monkeypatch):
    """D-ASK: waiting to print, test mode (no price) and each mail class's own price."""
    from comms import print_mail
    from comms import services as comms

    monkeypatch.setattr(print_mail, "service_ready", lambda **k: (False, "no key"))
    waits = comms.print_mail_outlook(1, 1)
    assert "waiting in Paper mail" in waits["how"] and not waits["prices"]
    monkeypatch.setattr(print_mail, "service_ready", lambda **k: (True, ""))
    monkeypatch.setattr(print_mail, "test_mode", lambda: True)
    tried = comms.print_mail_outlook(1, 1)
    assert "nothing is mailed" in tried["how"] and not tried["prices"]
    monkeypatch.setattr(print_mail, "test_mode", lambda: False)
    price = comms.print_mail_outlook(2, 1)["prices"]
    assert price["first_class"] < price["certified"] < price["certified_receipt"]
