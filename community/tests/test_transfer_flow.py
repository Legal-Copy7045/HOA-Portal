"""Transfer to new owner (owner request 2026-12-01): one guided flow that
records the sale (transfer rules unchanged), invites the buyers and tells the
sellers. Fictional data only."""

from __future__ import annotations

import datetime
from unittest import mock

import pytest
from django.core import mail
from django.urls import reverse
from django.utils import timezone

from accounts import services as accounts
from accounts.models import Invitation, InvitationChannel
from audit.models import AuditEvent
from comms.models import Mailing
from community import services as community
from community import transfer_flow
from community.models import Account, ContactProfile, GoverningRule, Ownership, Person, Role
from community.tests.factories import LotFactory, make_member
from core import features
from core.scoping import system_access
from ledger.models import CapitalContribution

pytestmark = pytest.mark.django_db
TODAY = timezone.localdate()
TOMORROW = {"transfer_date": (TODAY + datetime.timedelta(days=1)).isoformat()}


def _rule(key, value):
    with system_access("test"):
        GoverningRule.objects.update_or_create(
            key=key, defaults={"value": str(value), "citation": "Declaration §8.12 (test)"}
        )


def _consent(person, yes=True):
    with system_access("test"):
        profile = ContactProfile.objects.filter(person=person).first() or ContactProfile(
            person=person
        )
        profile.electronic_notice_consent = yes
        profile.consent_changed_at = timezone.now()
        profile.save()


@pytest.fixture
def w():
    _rule("resale.capital_contribution_cents", "50000")
    lot = LotFactory(street_address="12 Juniper Court")
    other = LotFactory(street_address="14 Juniper Court")
    seller = make_member(lots=[lot])
    with system_access("test"):
        seller_person = Person.objects.get(user=seller)
        seller_person.display_name = "Sam Seller"
        seller_person.save()
    return {
        "lot": lot,
        "other": other,
        "seller": seller,
        "seller_person": seller_person,
        "board": make_member(board=True),
        "board2": make_member(board=True),
        "other_owner": make_member(lots=[other]),
    }


def _send_now(invitation_id, reminder=False):
    accounts.send_invitation_email(invitation_id, reminder=reminder)


def _walk(
    client,
    w,
    *,
    owners,
    sale=None,
    invite=True,
    tell=True,
    agent_copy=False,
    capture=None,
    forwarding=None,
    confirm_twice=False,
):
    """Steps 1 to 3 through the pages, then Confirm."""
    lot = w["lot"]
    client.force_login(w["board"])
    data = {
        "transfer_date": TODAY.isoformat(),
        "kind": "sale",
        "contribution_method": "charge",
        **(sale or {}),
    }
    r = client.post(reverse("lot_transfer_sale", args=[lot.pk]), data)
    assert r.status_code == 302 and r["Location"] == reverse("lot_transfer_owners", args=[lot.pk])
    for owner in owners:
        if isinstance(owner, Person):
            r = client.post(
                reverse("lot_transfer_owners", args=[lot.pk]),
                {"action": "add_existing", "person": owner.pk},
            )
        else:
            r = client.post(
                reverse("lot_transfer_owners", args=[lot.pk]), {"action": "add_new", **owner}
            )
        assert r.status_code == 302, r.content.decode()[:2000]
    r = client.post(reverse("lot_transfer_owners", args=[lot.pk]), {"action": "continue"})
    assert r["Location"] == reverse("lot_transfer_review", args=[lot.pk])
    review = client.get(reverse("lot_transfer_review", args=[lot.pk]))
    assert review.status_code == 200
    post = {"action": "confirm", "confirm_token": review.context["confirm_token"]}
    for pid, address in (forwarding or {}).items():
        post[f"forward_{pid}"] = address
    if invite:
        post["invite"] = "1"
    if tell:
        post["tell"] = "1"
    if agent_copy:
        post["agent_copy"] = "1"
    with (
        mock.patch("accounts.tasks.send_invitation.defer", side_effect=_send_now),
        mock.patch("community.tasks.notify_board.defer"),
        mock.patch("community.tasks.send_queued_transfer_invitations.configure") as queue,
        capture(execute=True),
    ):
        r = client.post(reverse("lot_transfer_review", args=[lot.pk]), post)
        if confirm_twice:
            again = client.post(reverse("lot_transfer_review", args=[lot.pk]), post)
            assert again.status_code == 302
            assert again["Location"] == reverse("lot_transfer_done", args=[lot.pk])
    assert r.status_code == 302, r.content.decode()[:2000]
    assert r["Location"] == reverse("lot_transfer_done", args=[lot.pk])
    return review.content.decode(), queue


FORWARD = "5 New Place\nExampletown, PA 19001"
BUYER_EMAIL = {"display_name": "Avery Buyer", "email": "avery.buyer@example.org"}
BUYER_PAPER = {
    "display_name": "Blake Buyer",
    "email": "",
    "street": "40 Elsewhere Road",
    "city": "Exampletown",
    "state": "PA",
    "zip_code": "19000",
    "phone": "(215) 555-0142",
}


def _person(name):
    with system_access("test"):
        return Person.objects.select_related("user").get(display_name=name)


def _inv(person):
    with system_access("test"):
        return Invitation.objects.filter(person=person).order_by("-id").first()


# --- The full flow -----------------------------------------------------------------


@pytest.mark.parametrize("paper", [True, False])
def test_happy_path_two_buyers_one_with_email_one_without(
    client, w, paper, django_capture_on_commit_callbacks
):
    if paper:
        features.set_feature("paper_invitations", True, actor=w["board"])
    _consent(w["seller_person"])
    mail.outbox = []
    review, _queue = _walk(
        client, w, owners=[BUYER_EMAIL, BUYER_PAPER], capture=django_capture_on_commit_callbacks
    )
    # The review says what will happen, in plain words.
    assert "Invite the new owners now" in review and "Tell the previous owners" in review
    assert "Invitation email to avery.buyer@example.org" in review
    if paper:
        assert "a printed invitation letter" in review
    else:
        assert "printed invitations are off" in review
    assert "By email: they chose email for official notices" in review
    assert "$500.00" in review

    # The transfer: the sellers' access ends, the buyers own it on one new account.
    avery, blake = _person("Avery Buyer"), _person("Blake Buyer")
    with system_access("test"):
        active = set(
            Ownership.objects.filter(lot=w["lot"]).active().values_list("person_id", flat=True)
        )
        assert active == {avery.pk, blake.pk}
        account = Account.objects.active().get(lot=w["lot"])
        contribution = CapitalContribution.objects.get(account=account)
        profile = ContactProfile.objects.get(person=blake)
    assert contribution.amount_cents == 50000
    assert profile.mail_street == "40 Elsewhere Road" and profile.phone == "+12155550142"

    # Avery gets the invitation email: impersonal (no name, no home).
    invite = [m for m in mail.outbox if m.to == ["avery.buyer@example.org"]]
    assert len(invite) == 1
    body = invite[0].body
    assert "Avery" not in body and "Juniper" not in body and "Sam Seller" not in body
    assert "the Welcome page has the association's welcome letter" in body
    assert _inv(avery).status == "pending"
    # Blake has no email: no invitation yet; a letter to print, or My items.
    assert _inv(blake) is None

    # The seller chose email notices: told by email, with the date and autopay.
    notice = [m for m in mail.outbox if m.to == [w["seller"].email]]
    assert len(notice) == 1
    assert "access to this home in the owner portal ends on" in notice[0].body
    assert "Automatic payments for this home have been stopped" in notice[0].body
    assert "My history" in notice[0].body
    assert "Thank you for being part of" in notice[0].body
    assert "Your account is settled: nothing is owed" in notice[0].body
    assert notice[0].attachments[0][0] == "settlement-statement.pdf"
    with system_access("test"):
        assert not Mailing.objects.exists()

    # The finish page.
    done = client.get(reverse("lot_transfer_done", args=[w["lot"].pk])).content.decode()
    assert reverse("lot_detail", args=[w["lot"].pk]) in done
    assert reverse("lot_ledger", args=[w["lot"].pk]) in done
    assert reverse("rollout") + "?status=waiting" in done
    assert ('data-testid="done-print"' in done) is paper

    # My items for the board: Blake can't be invited (or waits for a letter).
    from core.my_items import items_for

    titles = [i.title for i in items_for(w["board2"])]
    assert any("Blake Buyer" in t and "has no invitation" in t for t in titles)

    if paper:
        # The board prints the letter from the finish page (existing roll-out).
        r = client.post(reverse("rollout_letters"), {"person": [blake.pk]})
        assert r.status_code == 200 and r["Content-Type"] == "application/pdf"
        assert _inv(blake).channel == InvitationChannel.PAPER
        assert not any("Blake Buyer" in i.title for i in items_for(w["board2"]))


def test_seller_without_email_consent_gets_a_letter_in_paper_mail(
    client, w, django_capture_on_commit_callbacks
):
    _consent(w["seller_person"], yes=False)
    mail.outbox = []
    _walk(
        client,
        w,
        owners=[BUYER_EMAIL],
        capture=django_capture_on_commit_callbacks,
        forwarding={w["seller_person"].pk: FORWARD},
    )
    assert not [m for m in mail.outbox if m.to == [w["seller"].email]]
    with system_access("test"):
        mailing = Mailing.objects.get()
    assert mailing.groups == [
        {"lot": w["lot"].pk, "people": [w["seller_person"].pk], "address": FORWARD}
    ]
    assert "ends on" in mailing.body and mailing.only_lot_id == w["lot"].pk
    done = client.get(reverse("lot_transfer_done", args=[w["lot"].pk])).content.decode()
    assert reverse("paper_mail_detail", args=[mailing.pk]) in done


def test_unticked_boxes_send_nothing(client, w, django_capture_on_commit_callbacks):
    _consent(w["seller_person"])
    mail.outbox = []
    _walk(
        client,
        w,
        owners=[BUYER_EMAIL],
        invite=False,
        tell=False,
        capture=django_capture_on_commit_callbacks,
    )
    assert mail.outbox == []
    assert _inv(_person("Avery Buyer")) is None
    with system_access("test"):
        assert not Mailing.objects.exists()


def test_a_buyer_with_a_login_gets_the_welcome_letter_email(
    client, w, django_capture_on_commit_callbacks
):
    buyer = make_member()
    with system_access("test"):
        person = Person.objects.get(user=buyer)
    mail.outbox = []
    _walk(client, w, owners=[person], capture=django_capture_on_commit_callbacks)
    sent = [m for m in mail.outbox if m.to == [buyer.email]]
    assert len(sent) == 1 and sent[0].attachments[0][0] == "welcome-letter.pdf"
    event = AuditEvent.objects.get(action="welcome.letter_sent")
    assert event.metadata == {"person_id": person.pk, "lot_id": w["lot"].pk, "how": "transfer"}
    with system_access("test"):
        assert not Invitation.objects.filter(person=person).exists()


def test_with_welcome_after_sale_on_the_letter_is_sent_once(
    client, w, django_capture_on_commit_callbacks
):
    _rule("welcome.after_sale", "true")
    buyer = make_member()
    with system_access("test"):
        person = Person.objects.get(user=buyer)
    mail.outbox = []
    _walk(client, w, owners=[person], capture=django_capture_on_commit_callbacks)
    assert len([m for m in mail.outbox if m.to == [buyer.email]]) == 1


def test_the_daily_cap_queues_the_rest_and_says_so(client, w, django_capture_on_commit_callbacks):
    _rule("invitations.daily_cap", "1")
    second = {"display_name": "Casey Buyer", "email": "casey.buyer@example.org"}
    mail.outbox = []
    review_before, queue = _walk(
        client, w, owners=[BUYER_EMAIL, second], capture=django_capture_on_commit_callbacks
    )
    assert "tomorrow: today&#x27;s limit of invitation emails is reached" in review_before
    casey = _person("Casey Buyer")
    assert _inv(_person("Avery Buyer")) is not None and _inv(casey) is None
    queue.assert_called_once()
    deferred = queue.return_value.defer.call_args.kwargs
    assert deferred["person_ids"] == [casey.pk] and deferred["actor_id"] == w["board"].pk
    done = client.get(reverse("lot_transfer_done", args=[w["lot"].pk])).content.decode()
    assert "tomorrow" in done
    # The next day the worker sends it as the board member who confirmed.
    with (
        mock.patch("accounts.rollout.remaining_today", return_value=5),
        mock.patch("accounts.tasks.send_invitation.defer"),
    ):
        assert transfer_flow.send_queued(w["lot"].pk, [casey.pk], w["board"].pk) == 1
    inv = _inv(casey)
    assert inv is not None and inv.created_by_id == w["board"].pk


def test_queued_invitations_stop_when_the_member_left_the_board(w):
    member = make_member()
    assert transfer_flow.send_queued(w["lot"].pk, [1], member.pk) == 0
    assert AuditEvent.objects.filter(action="transfer_flow.queue_dropped").exists()


# --- Who may use it ---------------------------------------------------------------


def test_own_home_is_refused(client, w):
    own = LotFactory()
    member = make_member(board=True, lots=[own])
    client.force_login(member)
    for name in ("lot_transfer_sale", "lot_transfer_owners", "lot_transfer_review"):
        r = client.get(reverse(name, args=[own.pk]))
        assert r.status_code == 302 and r["Location"] == reverse("lot_detail", args=[own.pk])
    assert AuditEvent.objects.filter(action="policy.own_matter_refused").exists()
    page = client.get(reverse("lot_detail", args=[own.pk])).content.decode()
    assert reverse("lot_transfer_sale", args=[own.pk]) not in page
    with pytest.raises(community.CommunityError):
        transfer_flow.complete(
            own,
            {"sale": {"transfer_date": TODAY.isoformat()}, "existing": [1], "new": []},
            invite=True,
            tell=True,
            actor=member,
        )


@pytest.mark.parametrize("who", ["owner", "manager", "other_owner"])
def test_non_board_is_refused(client, w, who):
    user = {
        "owner": w["seller"],
        "manager": make_member(roles=[Role.MANAGER]),
        "other_owner": w["other_owner"],
    }[who]
    client.force_login(user)
    for name in (
        "lot_transfer_sale",
        "lot_transfer_owners",
        "lot_transfer_review",
        "lot_transfer_done",
    ):
        assert client.get(reverse(name, args=[w["lot"].pk])).status_code == 403, name
        assert client.post(reverse(name, args=[w["lot"].pk]), {}).status_code == 403, name
    with system_access("test"):
        assert not Ownership.objects.filter(lot=w["lot"], end_date__isnull=False).exists()


def test_an_unknown_home_is_404_for_the_board(client, w):
    client.force_login(w["board"])
    assert client.get(reverse("lot_transfer_sale", args=[999999])).status_code == 404


def test_the_home_page_has_the_button_for_the_board_only(client, w):
    client.force_login(w["board"])
    page = client.get(reverse("lot_detail", args=[w["lot"].pk])).content.decode()
    assert reverse("lot_transfer_sale", args=[w["lot"].pk]) in page
    assert "Transfer this home" not in page


# --- Steps -------------------------------------------------------------------------


def test_another_transfer_must_be_exempt(client, w):
    client.force_login(w["board"])
    r = client.post(
        reverse("lot_transfer_sale", args=[w["lot"].pk]),
        {"transfer_date": TODAY.isoformat(), "kind": "other", "contribution_method": "charge"},
    )
    assert r.status_code == 200
    assert "choose Exempt this transfer" in r.content.decode()


def test_a_new_person_with_a_known_email_is_refused(client, w):
    client.force_login(w["board"])
    client.post(
        reverse("lot_transfer_sale", args=[w["lot"].pk]),
        {"transfer_date": TODAY.isoformat(), "kind": "sale", "contribution_method": "charge"},
    )
    r = client.post(
        reverse("lot_transfer_owners", args=[w["lot"].pk]),
        {"action": "add_new", "display_name": "Dup", "email": w["seller"].email},
    )
    assert r.status_code == 200 and "already has this email" in r.content.decode()
    r = client.post(
        reverse("lot_transfer_owners", args=[w["lot"].pk]),
        {"action": "add_new", "display_name": "Half Address", "street": "1 Road"},
    )
    assert "Enter the city or town." in r.content.decode()


def test_nothing_is_recorded_before_confirm_and_cancel_clears(client, w):
    client.force_login(w["board"])
    client.post(
        reverse("lot_transfer_sale", args=[w["lot"].pk]),
        {"transfer_date": TODAY.isoformat(), "kind": "sale", "contribution_method": "charge"},
    )
    client.post(
        reverse("lot_transfer_owners", args=[w["lot"].pk]), {"action": "add_new", **BUYER_EMAIL}
    )
    with system_access("test"):
        assert not Person.objects.filter(display_name="Avery Buyer").exists()
    r = client.post(reverse("lot_transfer_owners", args=[w["lot"].pk]), {"action": "cancel"})
    assert r["Location"] == reverse("lot_detail", args=[w["lot"].pk])
    r = client.get(reverse("lot_transfer_review", args=[w["lot"].pk]))
    assert r["Location"] == reverse("lot_transfer_sale", args=[w["lot"].pk])


def test_a_failed_transfer_creates_nobody(client, w, django_capture_on_commit_callbacks):
    """A rule the transfer refuses rolls back the new people too."""
    data = {
        "sale": {
            "transfer_date": TODAY.isoformat(),
            "kind": "sale",
            "ownership_type": "",
            "contribution": {"method": "closing", "check_reference": "", "exemption": ""},
        },
        "existing": [],
        "new": [transfer_flow_new("Rolled Back")],
    }
    with pytest.raises(community.CommunityError):
        transfer_flow.complete(w["lot"], data, invite=True, tell=True, actor=w["board"])
    with system_access("test"):
        assert not Person.objects.filter(display_name="Rolled Back").exists()
        assert not Ownership.objects.filter(lot=w["lot"], end_date__isnull=False).exists()


def transfer_flow_new(name, email=""):
    return {
        "name": name,
        "email": email,
        "street": "",
        "unit": "",
        "city": "",
        "state": "PA",
        "zip": "",
        "phone": "",
    }


# --- Audit -------------------------------------------------------------------------


def test_audit_has_one_event_per_step_and_no_personal_data(
    client, w, django_capture_on_commit_callbacks
):
    _consent(w["seller_person"])
    _walk(client, w, owners=[BUYER_EMAIL, BUYER_PAPER], capture=django_capture_on_commit_callbacks)
    actions = list(
        AuditEvent.objects.filter(action__startswith="transfer_flow.")
        .order_by("id")
        .values_list("action", flat=True)
    )
    for step in ("sale_details", "owners_chosen", "confirmed", "invitations", "sellers_told"):
        assert actions.count(f"transfer_flow.{step}") == 1, step
    text = " ".join(
        str(m)
        for m in AuditEvent.objects.filter(action__startswith="transfer_flow.").values_list(
            "metadata", flat=True
        )
    )
    for secret in (
        "Avery",
        "Blake",
        "avery.buyer@example.org",
        "Elsewhere",
        "Juniper",
        "555",
        "Sam Seller",
    ):
        assert secret not in text, secret
    invitations = AuditEvent.objects.get(action="transfer_flow.invitations").metadata
    assert invitations["email"] == str(_person("Avery Buyer").pk)


# --- The sellers' settlement (owner decision 2026-12-01) ---------------------------


def _post(w, cents, description):
    """A fictional charge (positive) or credit (negative) on the seller's account."""
    from core.policy import SYSTEM
    from ledger import services as ledger
    from ledger.models import EntryKind

    if cents > 0:
        ledger.post_charge(
            lot=w["lot"],
            kind=EntryKind.OTHER_CHARGE,
            amount_cents=cents,
            description=description,
            actor=SYSTEM,
        )
    else:
        ledger.post_credit(lot=w["lot"], amount_cents=-cents, description=description, actor=SYSTEM)


@pytest.mark.parametrize(
    ("cents", "words"),
    [
        (-2500, "a credit of $25.00 as of"),
        (4000, "$40.00 still owed as of"),
        (0, "Your account is settled"),
    ],
)
def test_the_notice_states_the_balance(client, w, cents, words, django_capture_on_commit_callbacks):
    if cents:
        _post(w, cents, "Fictional test entry")
    _consent(w["seller_person"])
    mail.outbox = []
    # Entries on the transfer date are the buyers' (account periods), so the
    # sale is recorded for tomorrow.
    _walk(
        client, w, owners=[BUYER_EMAIL], sale=TOMORROW, capture=django_capture_on_commit_callbacks
    )
    notice = next(m for m in mail.outbox if m.to == [w["seller"].email])
    assert words in notice.body
    if cents < 0:
        assert "The board will refund it to you." in notice.body
    if cents > 0:
        assert "Please pay it by check payable to" in notice.body
    event = AuditEvent.objects.get(action="transfer_flow.sellers_told").metadata
    assert event["balance_kind"] == {-2500: "credit", 4000: "owed", 0: "settled"}[cents]


def test_the_settlement_statement_is_attached_with_the_contribution_noted(
    client, w, django_capture_on_commit_callbacks
):
    from core.tests.pdftext import pdf_text

    _consent(w["seller_person"])
    mail.outbox = []
    _walk(
        client,
        w,
        owners=[BUYER_EMAIL],
        sale={"contribution_method": "closing", "check_reference": "7781"},
        capture=django_capture_on_commit_callbacks,
    )
    notice = next(m for m in mail.outbox if m.to == [w["seller"].email])
    name, data, kind = notice.attachments[0]
    assert name == "settlement-statement.pdf" and kind == "application/pdf"
    text = pdf_text(data)
    assert "Account statement" in text and "Capital contribution on this sale: $500.00" in text
    assert "7781" in text
    # The board downloads the same statement from the finish page (paper path).
    r = client.get(reverse("lot_transfer_statement", args=[w["lot"].pk]))
    assert r.status_code == 200 and r["Content-Type"] == "application/pdf"
    assert AuditEvent.objects.filter(action="transfer_flow.statement_downloaded").exists()


def test_the_board_gets_a_copy_as_board_mail(client, w, django_capture_on_commit_callbacks):
    _consent(w["seller_person"])
    mail.outbox = []
    _walk(client, w, owners=[BUYER_EMAIL], capture=django_capture_on_commit_callbacks)
    copies = [m for m in mail.outbox if "Copy: notice to the previous owners" in m.subject]
    assert {m.to[0] for m in copies} >= {w["board"].email, w["board2"].email}
    assert all(m.subject.startswith("[Board] ") for m in copies)
    assert "1 by email" in copies[0].body
    assert AuditEvent.objects.get(action="transfer_flow.sellers_told").metadata["board_copy"]


@pytest.mark.parametrize("ticked", [True, False])
def test_the_closing_agent_gets_a_copy_only_when_ticked(
    client, w, ticked, django_capture_on_commit_callbacks
):
    _consent(w["seller_person"])
    mail.outbox = []
    review, _q = _walk(
        client,
        w,
        owners=[BUYER_EMAIL],
        sale={"agent_name": "Quinn Closer", "agent_email": "closer@example.net"},
        agent_copy=ticked,
        capture=django_capture_on_commit_callbacks,
    )
    # Off by default: the box is there, not ticked.
    assert 'name="agent_copy" value="1" data-testid="transfer-agent-copy">' in review
    to_agent = [m for m in mail.outbox if m.to == ["closer@example.net"]]
    assert len(to_agent) == (1 if ticked else 0)
    if ticked:
        assert "Dear Quinn Closer" in to_agent[0].body
        assert to_agent[0].attachments[0][0] == "settlement-statement.pdf"
    told = AuditEvent.objects.get(action="transfer_flow.sellers_told").metadata
    assert told["agent_copy"] is ticked
    text = " ".join(str(m) for m in AuditEvent.objects.values_list("metadata", flat=True))
    assert "closer@example.net" not in text and "Quinn" not in text
    # EXP-001: where the copy went, as the domain and a keyed hash only; the
    # full address is on the review and the finish page.
    from audit.services import hash_identifier

    assert "closer@example.net" in review
    done = client.get(reverse("lot_transfer_done", args=[w["lot"].pk])).content.decode()
    if ticked:
        assert told["agent_domain"] == "example.net"
        assert told["agent_ref"] == hash_identifier("email:closer@example.net")
        assert "closing agent at closer@example.net" in done
    else:
        assert not told.get("agent_domain") and not told.get("agent_ref")
        assert "closer@example.net" not in done


def test_paper_sellers_get_the_balance_and_the_statement_to_enclose(
    client, w, django_capture_on_commit_callbacks
):
    _post(w, -1500, "Fictional overpayment")
    _consent(w["seller_person"], yes=False)
    mail.outbox = []
    _walk(
        client,
        w,
        owners=[BUYER_EMAIL],
        sale=TOMORROW,
        capture=django_capture_on_commit_callbacks,
        forwarding={w["seller_person"].pk: FORWARD},
    )
    with system_access("test"):
        mailing = Mailing.objects.get()
    assert "a credit of $15.00" in mailing.body and "is enclosed" in mailing.body
    assert "Thank you for being part of" in mailing.body
    done = client.get(reverse("lot_transfer_done", args=[w["lot"].pk])).content.decode()
    assert reverse("lot_transfer_statement", args=[w["lot"].pk]) in done


def test_the_board_member_cannot_pick_themselves(client, w):
    client.force_login(w["board"])
    client.post(
        reverse("lot_transfer_sale", args=[w["lot"].pk]),
        {"transfer_date": TODAY.isoformat(), "kind": "sale", "contribution_method": "charge"},
    )
    with system_access("test"):
        me = Person.objects.get(user=w["board"])
    page = client.get(reverse("lot_transfer_owners", args=[w["lot"].pk])).content.decode()
    assert f'<option value="{me.pk}">' not in page
    r = client.post(
        reverse("lot_transfer_owners", args=[w["lot"].pk]),
        {"action": "add_existing", "person": me.pk},
    )
    assert r.status_code == 200 and "Select a valid choice" in r.content.decode()


def test_the_notice_asks_to_contact_the_board_when_checks_are_not_accepted(
    client, w, django_capture_on_commit_callbacks
):
    """D161 with D167: former owners cannot pay in the portal, so without
    checks the notice asks them to arrange payment with the board."""
    from community import services as community
    from core.policy import SYSTEM

    community.set_rule(
        key="payments.accept_checks", value="no", citation="Board resolution", actor=SYSTEM
    )
    _post(w, 4000, "Fictional test entry")
    _consent(w["seller_person"])
    mail.outbox = []
    _walk(
        client, w, owners=[BUYER_EMAIL], sale=TOMORROW, capture=django_capture_on_commit_callbacks
    )
    notice = next(m for m in mail.outbox if m.to == [w["seller"].email])
    assert "$40.00 still owed as of" in notice.body
    assert "by check" not in notice.body
    assert "Please contact the board to arrange payment." in notice.body


# --- 0.58.0 security review fixes ------------------------------------------------------


def _items(user):
    from core.my_items import items_for

    return [i.title for i in items_for(user)]


FORWARD_ITEM = "Add a forwarding address for 12 Juniper Court's previous owner to send their notice"


def test_a_paper_notice_never_goes_to_the_sold_home(client, w, django_capture_on_commit_callbacks):
    """BUG-001: without a forwarding address no letter is prepared (never to
    the home they sold); the finish page says so and My items reminds the
    board until a forwarding address is added."""
    from comms import papermail

    _consent(w["seller_person"], yes=False)
    review, _q = _walk(client, w, owners=[BUYER_EMAIL], capture=django_capture_on_commit_callbacks)
    assert f'name="forward_{w["seller_person"].pk}"' in review
    with system_access("test"):
        assert not Mailing.objects.exists()
    told = AuditEvent.objects.get(action="transfer_flow.sellers_told").metadata
    assert told["no_address"] == str(w["seller_person"].pk)
    done = client.get(reverse("lot_transfer_done", args=[w["lot"].pk])).content.decode()
    assert 'data-testid="done-no-address"' in done and "never mailed to the home" in done
    assert FORWARD_ITEM in _items(w["board2"])
    # The board adds the address later: the sold home is refused, then a letter.
    url = reverse("lot_transfer_forward", args=[w["lot"].pk, w["seller_person"].pk])
    client.force_login(w["board2"])
    r = client.post(url, {"action": "send", "address": "12 Juniper Ct.\nExampletown, PA 19000"})
    assert r.status_code == 200 and "enter where they get mail now" in r.content.decode()
    with system_access("test"):
        assert not Mailing.objects.exists()
    r = client.post(url, {"action": "send", "address": FORWARD})
    assert r.status_code == 302
    with system_access("test"):
        mailing = Mailing.objects.get()
    printed = papermail.letters(mailing)
    assert [x["address"] for x in printed] == [FORWARD]
    assert "Juniper" not in printed[0]["address"]
    assert FORWARD_ITEM not in _items(w["board2"])
    assert client.get(url).status_code == 404


def test_the_forwarding_reminder_can_be_dismissed(client, w, django_capture_on_commit_callbacks):
    _consent(w["seller_person"], yes=False)
    _walk(client, w, owners=[BUYER_EMAIL], capture=django_capture_on_commit_callbacks)
    assert FORWARD_ITEM in _items(w["board"])
    url = reverse("lot_transfer_forward", args=[w["lot"].pk, w["seller_person"].pk])
    assert client.post(url, {"action": "dismiss"}).status_code == 302
    assert FORWARD_ITEM not in _items(w["board"])
    with system_access("test"):
        assert not Mailing.objects.exists()


def test_the_review_prefills_their_own_mailing_address_and_refuses_the_sold_home(client, w):
    with system_access("test"):
        ContactProfile.objects.update_or_create(
            person=w["seller_person"],
            defaults={
                "mail_to_home": False,
                "mail_street": "9 Harbor View",
                "mail_city": "Seaside",
                "mail_state": "NJ",
                "mail_zip": "08200",
            },
        )
    _consent(w["seller_person"], yes=False)
    lot = w["lot"]
    client.force_login(w["board"])
    client.post(
        reverse("lot_transfer_sale", args=[lot.pk]),
        {"transfer_date": TODAY.isoformat(), "kind": "sale", "contribution_method": "charge"},
    )
    client.post(reverse("lot_transfer_owners", args=[lot.pk]), {"action": "add_new", **BUYER_EMAIL})
    client.post(reverse("lot_transfer_owners", args=[lot.pk]), {"action": "continue"})
    review = client.get(reverse("lot_transfer_review", args=[lot.pk]))
    assert "9 Harbor View\nSeaside, NJ 08200" in review.content.decode()
    r = client.post(
        reverse("lot_transfer_review", args=[lot.pk]),
        {
            "action": "confirm",
            "tell": "1",
            "confirm_token": review.context["confirm_token"],
            f"forward_{w['seller_person'].pk}": "12 JUNIPER COURT\nExampletown, PA",
        },
    )
    assert r["Location"] == reverse("lot_transfer_review", args=[lot.pk])
    with system_access("test"):
        assert not Ownership.objects.filter(lot=lot, end_date__isnull=False).exists()


def test_a_coowner_leaving_a_continuing_household_gets_no_money_claims(
    client, w, django_capture_on_commit_callbacks
):
    """BUG-003: only some owners leave: the notice says their name comes off
    the home and the account continues with the others; no refund, autopay,
    balance or settlement statement."""
    staying = make_member(lots=[w["lot"]])
    with system_access("test"):
        staying_person = Person.objects.get(user=staying)
    _post(w, -2500, "Fictional overpayment")
    _consent(w["seller_person"])
    mail.outbox = []
    _walk(
        client,
        w,
        owners=[staying_person],
        sale=TOMORROW,
        capture=django_capture_on_commit_callbacks,
    )
    notice = next(m for m in mail.outbox if m.to == [w["seller"].email])
    body = notice.body
    assert "your name is removed from 12 Juniper Court" in body
    assert "continues with the remaining owners" in body
    for claim in ("refund", "credit", "still owed", "settled", "have been stopped", "statement is"):
        assert claim not in body, claim
    assert notice.attachments == []
    done = client.get(reverse("lot_transfer_done", args=[w["lot"].pk])).content.decode()
    assert 'data-testid="done-statement"' not in done and 'data-testid="done-credit"' not in done
    told = AuditEvent.objects.get(action="transfer_flow.sellers_told").metadata
    assert told["balance_kind"] == "none" and told["continuing"] is True


def test_a_future_transfer_states_the_balance_as_of_today(
    client, w, django_capture_on_commit_callbacks
):
    """BUG-004: the balance is as of today, and later charges before the
    transfer date are said to still be theirs (notice, agent copy and
    settlement statement)."""
    from core.tests.pdftext import pdf_text

    later = TODAY + datetime.timedelta(days=20)
    today_words = f"as of {TODAY:%B} {TODAY.day}, {TODAY.year}"
    later_words = f"{later:%B} {later.day}, {later.year}"
    _consent(w["seller_person"])
    mail.outbox = []
    _walk(
        client,
        w,
        owners=[BUYER_EMAIL],
        sale={
            "transfer_date": later.isoformat(),
            "agent_name": "Quinn Closer",
            "agent_email": "closer@example.net",
        },
        agent_copy=True,
        capture=django_capture_on_commit_callbacks,
    )
    for to in (w["seller"].email, "closer@example.net"):
        message = next(m for m in mail.outbox if m.to == [to])
        assert f"settled: nothing is owed {today_words}" in message.body, to
        assert "Charges that post before the transfer date" in message.body, to
        assert later_words in message.body
        text = " ".join(pdf_text(message.attachments[0][1]).split())
        assert "Charges that post before the transfer date" in text, to
    r = client.get(reverse("lot_transfer_statement", args=[w["lot"].pk]))
    assert "Charges that post before the transfer date" in " ".join(pdf_text(r.content).split())


def test_a_double_confirm_records_the_sale_once(client, w, django_capture_on_commit_callbacks):
    """BUG-005: Confirm is single-use: the second post shows the first's
    finish page and records nothing."""
    _consent(w["seller_person"])
    _walk(
        client,
        w,
        owners=[BUYER_EMAIL],
        capture=django_capture_on_commit_callbacks,
        confirm_twice=True,
    )
    assert AuditEvent.objects.filter(action="transfer_flow.confirmed").count() == 1
    with system_access("test"):
        assert Person.objects.filter(display_name="Avery Buyer").count() == 1
        assert CapitalContribution.objects.count() == 1
    done = client.get(reverse("lot_transfer_done", args=[w["lot"].pk]))
    assert done.status_code == 200


def test_two_racing_confirms_with_one_token_record_once(client, w):
    """BUG-005: two requests that loaded the same draft: the lot row is
    locked and the token consumed with the transfer, so the second refuses."""
    lot = w["lot"]
    client.force_login(w["board"])
    client.post(
        reverse("lot_transfer_sale", args=[lot.pk]),
        {"transfer_date": TODAY.isoformat(), "kind": "sale", "contribution_method": "charge"},
    )
    client.post(reverse("lot_transfer_owners", args=[lot.pk]), {"action": "add_new", **BUYER_EMAIL})
    client.get(reverse("lot_transfer_review", args=[lot.pk]))
    data = client.session[transfer_flow.SESSION_PREFIX + str(lot.pk)]
    kwargs = {"invite": False, "tell": False, "actor": w["board"], "token": data["token"]}
    transfer_flow.complete(lot, dict(data), **kwargs)
    with pytest.raises(transfer_flow.AlreadyConfirmed):
        transfer_flow.complete(lot, dict(data), **kwargs)
    with pytest.raises(transfer_flow.TransferFlowError):
        stale = {**kwargs, "token": transfer_flow.new_token()}
        transfer_flow.complete(lot, dict(data), **stale)
    with system_access("test"):
        assert Person.objects.filter(display_name="Avery Buyer").count() == 1


def test_the_sellers_notice_is_an_official_notice_and_its_bounce_shows_as_one(
    client, w, settings, django_capture_on_commit_callbacks
):
    """0.59.0: the previous owners' notice is sent as an official notice
    (``mail_kind(NOTICE)``, one message per address), so a bounce of it is a
    bounced notice for that person, on their page for the board (D74)."""
    from comms import bounces
    from comms.tests.test_bounces import dsn

    settings.EMAIL_BACKEND = "core.email.RedirectingBackend"
    settings.EMAIL_TRANSPORT_BACKEND = "django.core.mail.backends.locmem.EmailBackend"
    settings.EMAIL_REDIRECT_ALL_TO = ""
    features.set_feature(bounces.FEATURE, True, actor=w["board"])
    _consent(w["seller_person"])
    community.add_contact_method(
        w["seller_person"],
        kind="email",
        value="sam.extra@example.org",
        notices=True,
        actor=community.SYSTEM,
    )
    mail.outbox = []
    _walk(client, w, owners=[BUYER_EMAIL], capture=django_capture_on_commit_callbacks)
    notices = [m for m in mail.outbox if "your home's transfer is recorded" in m.subject]
    assert sorted(m.to[0] for m in notices) == sorted([w["seller"].email, "sam.extra@example.org"])
    for message in notices:
        assert len(message.to) == 1  # one recipient each: a bounce names its person
        assert bounces.read_ref(message.extra_headers["X-Portal-Ref"]).kind == "notice"
    # Other mail from the flow is not tagged as a notice (the board's copy is board mail).
    copy = next(m for m in mail.outbox if "Copy: notice to the previous owners" in m.subject)
    assert bounces.read_ref(copy.extra_headers["X-Portal-Ref"]).kind == "board"

    sent = next(m for m in notices if m.to == [w["seller"].email])
    parsed = bounces.parse(dsn(sent.extra_headers["X-Portal-Ref"], w["seller"].email))
    assert bounces.record(parsed) == (1, 1)
    (row,) = bounces.bouncing(w["seller_person"])
    assert row["address"] == w["seller"].email and row["mail_kind"] == "Official notice"
    client.force_login(w["board"])
    page = client.get(reverse("person_detail", args=[w["seller_person"].pk])).content.decode()
    assert "Email bouncing" in page and "official notice" in page
    # The sold home is not theirs any more: no paper copy to it is asked for.
    assert all(c.lot.pk != w["lot"].pk for c in bounces.paper_copies_needed())
