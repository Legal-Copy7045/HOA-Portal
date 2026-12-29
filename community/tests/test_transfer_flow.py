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
    choices=None,
    confirm_twice=False,
    expect_done=True,
    fresh=True,
):
    """Steps 1 to 3 through the pages, then Confirm with the review's
    default ticks (as a browser sends them), ``forwarding`` typed in and
    ``choices`` ({person id: {"email", "post", "skip"}}) changing them."""
    lot = w["lot"]
    # Keeping a forwarding address asks a fresh check at Confirm (EXP-001).
    if fresh:
        _fresh_client(client, w["board"])
    else:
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
    for seller in review.context["plan"]["sellers"]:
        pid = seller["person"].pk
        ticks = {k: seller[k] for k in ("email", "post", "skip")}
        ticks.update((choices or {}).get(pid) or {})
        for key, on in ticks.items():
            if on:
                post[f"{key}_{pid}"] = "1"
        # A board member types a forwarding address when Post is ticked.
        post[f"forward_{pid}"] = seller["forwarding"] or (FORWARD if ticks["post"] else "")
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
    if expect_done:
        assert r["Location"] == reverse("lot_transfer_done", args=[lot.pk])
    else:
        return review.content.decode(), r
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
    assert "They chose email for official notices." in review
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

    # Avery gets the invitation email: the welcome letter for their new home
    # (D157 amended, owner 2026-12-08), never the seller's name.
    invite = [m for m in mail.outbox if m.to == ["avery.buyer@example.org"]]
    assert len(invite) == 1
    body = invite[0].body
    assert "Avery" in body and "Juniper" in body and "Sam Seller" not in body
    assert "Activate your Account" in invite[0].portal_buttons.values()
    assert _inv(avery).status == "pending"
    # Blake has no email: no invitation yet; a letter to print, or My items.
    assert _inv(blake) is None

    # The seller chose email notices: told by email, with the date and autopay.
    notice = [m for m in mail.outbox if m.to == [w["seller"].email]]
    assert len(notice) == 1
    assert "access to this home, through the owner portal at " in notice[0].body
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
    # Email is ticked too (a courtesy copy: they have an email); the letter is the notice.
    assert [m for m in mail.outbox if m.to == [w["seller"].email]]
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
    assert event.metadata == {"person_id": person.pk, "lot_id": w["lot"].pk, "how": "after_sale"}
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


@pytest.mark.parametrize("invite", [True, False])
@pytest.mark.parametrize("stays", [True, False])
def test_the_last_page_says_what_happened_to_the_welcome_letter(
    client, w, django_capture_on_commit_callbacks, stays, invite
):
    """An owner who stays: recording it sends no letter, so Invite does. Everyone
    else gets it with the sale, invited or not."""
    _rule("welcome.after_sale", "true")
    buyer = make_member()
    with system_access("test"):
        person = Person.objects.get(user=buyer)
    owners = [person, w["seller_person"]] if stays else [person]
    mail.outbox = []
    _walk(client, w, owners=owners, invite=invite, capture=django_capture_on_commit_callbacks)
    unsent = stays and not invite
    assert len([m for m in mail.outbox if m.to == [buyer.email]]) == (0 if unsent else 1)
    done = client.get(reverse("lot_transfer_done", args=[w["lot"].pk])).content.decode()
    assert ("Not invited now" in done) is unsent


def test_when_a_co_owner_leaves_the_last_page_opens_and_they_are_told(
    client, w, django_capture_on_commit_callbacks
):
    """The one who stays is recorded again: nobody is welcomed, the rest still happens."""
    _rule("welcome.after_sale", "true")
    with system_access("test"):
        old = Ownership.objects.get(lot=w["lot"], person=w["seller_person"])
        stays = Person.objects.get(user=make_member())
        Ownership.objects.create(
            lot=w["lot"],
            person=stays,
            account=old.account,
            start_date=old.start_date,
            ownership_type=old.ownership_type,
        )
    _consent(w["seller_person"])
    mail.outbox = []
    _walk(client, w, owners=[stays], capture=django_capture_on_commit_callbacks)
    assert not [m for m in mail.outbox if m.to == [stays.user.email] and m.attachments]
    assert [m for m in mail.outbox if m.to == [w["seller"].email]]
    page = client.get(reverse("lot_transfer_done", args=[w["lot"].pk]))
    assert page.status_code == 200 and w["seller_person"].display_name in page.content.decode()


def test_an_owner_who_stays_gets_no_welcome_letter(client, w, django_capture_on_commit_callbacks):
    """Also when someone else owned the home before them."""
    _rule("welcome.after_sale", "true")
    with system_access("test"):
        old = Ownership.objects.get(lot=w["lot"], person=w["seller_person"])
        Ownership.objects.create(
            lot=w["lot"],
            person=make_member().person,
            account=old.account,
            start_date=old.start_date - datetime.timedelta(days=300),
            end_date=old.start_date,
            ownership_type=old.ownership_type,
        )
        spouse = Person.objects.get(user=make_member())
    mail.outbox = []
    _walk(
        client,
        w,
        owners=[spouse, w["seller_person"]],
        invite=False,
        capture=django_capture_on_commit_callbacks,
    )
    assert not [m for m in mail.outbox if m.attachments]


@pytest.mark.parametrize("fault", ["raises", "nothing"])
def test_a_welcome_letter_that_didnt_go_is_said_on_the_last_page(
    client, w, monkeypatch, django_capture_on_commit_callbacks, fault
):
    _rule("welcome.after_sale", "true")
    with system_access("test"):
        person = Person.objects.get(user=make_member())

    def send(*args, **kwargs):
        if fault == "raises":
            raise OSError("pretend mail trouble")
        return False

    monkeypatch.setattr("community.welcome_letter.send_after_sale", send)
    # As outside a test, where the sale has been committed by then.
    monkeypatch.setattr("community.services.transaction.on_commit", lambda run, **kw: run())
    _walk(client, w, owners=[person], invite=False, capture=django_capture_on_commit_callbacks)
    done = client.get(reverse("lot_transfer_done", args=[w["lot"].pk])).content.decode()
    assert "The welcome letter email could not be sent" in done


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
        # The phone number in any form, not "555" alone: the audit's random hex form reference
        # contains "555" about once in 140 runs (0.124.0 CI).
        "5550142",
        "555-0142",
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
    assert "Settlement statement" in text and "Capital contribution on this sale: $500.00" in text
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
    # Owner 2026-12-04 ("Enclosures by letter"): the copy carries no file, so
    # it never says the statement is enclosed; it says it went with the notice.
    body = copies[0].body
    assert "settlement statement" in body and not copies[0].attachments
    assert "is enclosed." not in body and "not attached to this copy" in body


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


def _confirm_post_without_address(client, w):
    """Post with no forwarding address: the review refuses it (owner
    2026-12-02), but a notice recorded that way (before 0.60, or by the
    service directly) still waits on My items for an address (BUG-001)."""
    lot = w["lot"]
    client.force_login(w["board"])
    client.post(
        reverse("lot_transfer_sale", args=[lot.pk]),
        {"transfer_date": TODAY.isoformat(), "kind": "sale", "contribution_method": "charge"},
    )
    client.post(reverse("lot_transfer_owners", args=[lot.pk]), {"action": "add_new", **BUYER_EMAIL})
    client.get(reverse("lot_transfer_review", args=[lot.pk]))
    data = client.session[transfer_flow.SESSION_PREFIX + str(lot.pk)]
    result = transfer_flow.complete(
        lot,
        dict(data),
        invite=False,
        tell=True,
        actor=w["board"],
        token=data["token"],
        choices={w["seller_person"].pk: {"post": True, "address": ""}},
    )
    session = client.session
    session[transfer_flow.DONE_PREFIX + str(lot.pk)] = result
    session.save()


def test_a_paper_notice_never_goes_to_the_sold_home(client, w, django_capture_on_commit_callbacks):
    """BUG-001: without a forwarding address no letter is prepared (never to
    the home they sold); the finish page says so and My items reminds the
    board until a forwarding address is added."""
    from comms import papermail

    _consent(w["seller_person"], yes=False)
    with django_capture_on_commit_callbacks(execute=True):
        _confirm_post_without_address(client, w)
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
    with django_capture_on_commit_callbacks(execute=True):
        _confirm_post_without_address(client, w)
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
            f"post_{w['seller_person'].pk}": "1",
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
    notices = [m for m in mail.outbox if "transfer of your home is recorded" in m.subject]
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


def test_the_people_picker_shows_names_and_homes_never_ids(client, w):
    """Owner 2026-12-02: "Someone already in the portal" listed "Person #N"."""
    client.force_login(w["board"])
    client.post(
        reverse("lot_transfer_sale", args=[w["lot"].pk]),
        {"transfer_date": TODAY.isoformat(), "kind": "sale", "contribution_method": "charge"},
    )
    html = client.get(reverse("lot_transfer_owners", args=[w["lot"].pk])).content.decode()
    assert "Person #" not in html
    assert "Sam Seller (12 Juniper Court)" in html
    with system_access("test"):
        other = Person.objects.get(user=w["other_owner"])
    assert f"{other.display_name} (14 Juniper Court)" in html


def test_every_person_picker_has_readable_labels(w):
    from community.forms import OwnershipForm, TransferForm, TransferPickForm
    from operations.views import TaskForm

    board = w["board"]
    for form, name in (
        (OwnershipForm(user=board), "person"),
        (TransferForm(user=board), "new_owners"),
        (TransferPickForm(user=board), "person"),
        (TaskForm(user=board), "assignee"),
    ):
        labels = [label for _value, label in form.fields[name].choices]
        assert labels and not any("Person #" in str(label) for label in labels), name


# --- Telling the previous owners: email and post, the mailing service (owner 2026-12-02) ---


def _pages(data: bytes) -> list[str]:
    import io

    from pypdf import PdfReader

    return [" ".join((p.extract_text() or "").split()) for p in PdfReader(io.BytesIO(data)).pages]


def _letterhead():
    from community.models import CommunityProfile

    profile = CommunityProfile.get()
    profile.legal_name = "Example Farms HOA"
    profile.letterhead = "Example Farms HOA\n9 Office Park\nAnytown, PA 19380\ninfo@example.com"
    profile.save()


def _told():
    return AuditEvent.objects.get(action="transfer_flow.sellers_told").metadata


def _notices(w):
    """The transfer notices emailed to the seller (not the 0.59.0 notice
    that their contact details changed, which the kept address sends)."""
    return [
        m
        for m in mail.outbox
        if m.to == [w["seller"].email] and "transfer of your home is recorded" in m.subject
    ]


def _done(client, w):
    return client.get(reverse("lot_transfer_done", args=[w["lot"].pk])).content.decode()


def test_the_review_offers_email_and_post_per_previous_owner(client, w):
    """Email only with an email (ticked then); Post ticked when they did not
    choose email notices; a "Don't tell" box for each."""
    pid = w["seller_person"].pk
    _consent(w["seller_person"], yes=False)
    client.force_login(w["board"])
    lot = w["lot"]
    client.post(
        reverse("lot_transfer_sale", args=[lot.pk]),
        {"transfer_date": TODAY.isoformat(), "kind": "sale", "contribution_method": "charge"},
    )
    client.post(reverse("lot_transfer_owners", args=[lot.pk]), {"action": "add_new", **BUYER_EMAIL})
    review = client.get(reverse("lot_transfer_review", args=[lot.pk]))
    (seller,) = review.context["plan"]["sellers"]
    assert seller["email"] and seller["post"] and not seller["skip"]
    page = review.content.decode()
    assert f'name="email_{pid}" value="1" checked' in page
    assert f'name="post_{pid}" value="1" checked' in page
    assert "Don't tell Sam Seller" in page
    _consent(w["seller_person"])
    (seller,) = client.get(reverse("lot_transfer_review", args=[lot.pk])).context["plan"]["sellers"]
    assert seller["email"] and not seller["post"]
    with system_access("test"):
        user = w["seller"]
        user.email = ""
        user.save()
    (seller,) = client.get(reverse("lot_transfer_review", args=[lot.pk])).context["plan"]["sellers"]
    assert not seller["email"] and seller["post"] and not seller["email_address"]


def test_both_email_and_post(client, w, django_capture_on_commit_callbacks):
    """No email consent: both ticked by default: the email (statement
    attached) and a posted letter with the statement as its following pages."""
    _consent(w["seller_person"], yes=False)
    mail.outbox = []
    _walk(
        client,
        w,
        owners=[BUYER_EMAIL],
        capture=django_capture_on_commit_callbacks,
        forwarding={w["seller_person"].pk: FORWARD},
    )
    (notice,) = _notices(w)
    assert notice.attachments[0][0] == "settlement-statement.pdf"
    with system_access("test"):
        mailing = Mailing.objects.get()
    assert mailing.shared_values["enclosure"]["kind"] == "transfer_settlement"
    told = _told()
    assert told["email"] == told["paper"] == str(w["seller_person"].pk)
    done = _done(client, w)
    assert "By email; By mail: the letter is ready to print in Paper mail" in done


def test_email_only(client, w, django_capture_on_commit_callbacks):
    _consent(w["seller_person"])
    mail.outbox = []
    _walk(client, w, owners=[BUYER_EMAIL], capture=django_capture_on_commit_callbacks)
    assert [m for m in mail.outbox if m.to == [w["seller"].email]]
    with system_access("test"):
        assert not Mailing.objects.exists()
    assert "paper" not in _told()


def test_post_only(client, w, django_capture_on_commit_callbacks):
    _consent(w["seller_person"])
    pid = w["seller_person"].pk
    mail.outbox = []
    _walk(
        client,
        w,
        owners=[BUYER_EMAIL],
        capture=django_capture_on_commit_callbacks,
        forwarding={pid: FORWARD},
        choices={pid: {"email": False, "post": True}},
    )
    assert not _notices(w)
    with system_access("test"):
        mailing = Mailing.objects.get()
    assert mailing.groups[0]["address"] == FORWARD
    assert _told()["paper"] == str(pid) and "email" not in _told()


def test_neither_needs_dont_tell(client, w, django_capture_on_commit_callbacks):
    _consent(w["seller_person"])
    pid = w["seller_person"].pk
    mail.outbox = []
    _review, r = _walk(
        client,
        w,
        owners=[BUYER_EMAIL],
        capture=django_capture_on_commit_callbacks,
        choices={pid: {"email": False, "post": False}},
        expect_done=False,
    )
    assert r["Location"] == reverse("lot_transfer_review", args=[w["lot"].pk])
    with system_access("test"):
        assert not Ownership.objects.filter(lot=w["lot"], end_date__isnull=False).exists()
    page = client.get(r["Location"]).content.decode()
    assert "check Email or Mail, or check" in page
    # The choices come back as ticked.
    assert f'name="email_{pid}" value="1" checked' not in page
    mail.outbox = []
    _walk(
        client,
        w,
        owners=[],
        capture=django_capture_on_commit_callbacks,
        choices={pid: {"email": False, "post": False, "skip": True}},
    )
    assert not _notices(w)
    with system_access("test"):
        assert not Mailing.objects.exists()
    assert _told()["not_told"] == str(pid)
    assert "Not told (you chose not to tell them)" in _done(client, w)


@pytest.mark.parametrize(
    ("address", "words"),
    [
        pytest.param(
            "",
            "Mail needs their forwarding mailing address",
            id="-Post needs their forwarding mailing address",  # us-english: keep (stable ID)
        ),
        ("5 New Place", "at least the street and the town lines"),
        ("12 Juniper Ct.\nExampletown, PA 19000", "that is the home being sold"),
    ],
)
def test_post_needs_a_valid_forwarding_address(
    client, w, address, words, django_capture_on_commit_callbacks
):
    _consent(w["seller_person"], yes=False)
    pid = w["seller_person"].pk
    _review, r = _walk(
        client,
        w,
        owners=[BUYER_EMAIL],
        capture=django_capture_on_commit_callbacks,
        forwarding={pid: address},
        expect_done=False,
    )
    assert r["Location"] == reverse("lot_transfer_review", args=[w["lot"].pk])
    assert words in client.get(r["Location"]).content.decode()
    with system_access("test"):
        assert not Mailing.objects.exists()
        assert not Ownership.objects.filter(lot=w["lot"], end_date__isnull=False).exists()


def test_unticking_tell_tells_nobody_whatever_the_choices(
    client, w, django_capture_on_commit_callbacks
):
    _consent(w["seller_person"], yes=False)
    mail.outbox = []
    _walk(client, w, owners=[BUYER_EMAIL], tell=False, capture=django_capture_on_commit_callbacks)
    assert not _notices(w)
    with system_access("test"):
        assert not Mailing.objects.exists()


def test_without_a_service_the_letter_and_statement_print_in_one_piece(
    client, w, django_capture_on_commit_callbacks
):
    """The print-yourself path: one mailing whose PDF is the letter, then
    the settlement statement; the address sits in the window on the first
    page only; both in house style (letterhead, footer)."""
    from comms import papermail
    from core.tests.pdftext import pdf_text

    _letterhead()
    _post(w, 4000, "Fictional test entry")
    _consent(w["seller_person"], yes=False)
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
    data, count = papermail.letters_pdf(mailing, duplex=False)
    pages = _pages(data)
    assert count == len(pages) >= 2
    assert "Dear Sam Seller" in pages[0] and "5 New Place" in pages[0]
    assert "is enclosed" in " ".join(pages)
    statement = [i for i, p in enumerate(pages) if "Settlement statement" in p]
    assert statement and statement[0] >= 1
    assert "$40.00" in " ".join(pages[statement[0] :])
    for page in pages[1:]:
        assert "5 New Place" not in page and "Exampletown, PA 19001" not in page
    for page in pages:
        assert "Example Farms HOA" in page  # the letterhead or footer on every page
    duplex, total = papermail.letters_pdf(mailing, duplex=True)
    assert total % 2 == 0 and len(_pages(duplex)) == total
    # The service's own PDF (one letter) is the same pieces.
    one, n = papermail.one_letter_pdf(mailing, papermail.letters(mailing)[0])
    assert n == count and "Settlement statement" in pdf_text(one)
    assert "Print and mail service" not in _done(client, w)
    done = _done(client, w)
    assert 'data-testid="done-post"' in done and "with the settlement statement as its" in done
    page = client.get(reverse("paper_mail_detail", args=[mailing.pk])).content.decode()
    assert 'data-testid="paper-enclosure"' in page
    assert _told().get("service_provider") == ""


@pytest.fixture
def service(settings, monkeypatch, w):
    from comms import postgrid
    from comms.tests.test_print_mail import TEST_KEY, FakePostGrid
    from core.policy import SYSTEM
    from operations import services as ops

    settings.POSTGRID_API_KEY = TEST_KEY
    fake = FakePostGrid()
    monkeypatch.setattr(postgrid, "transport", fake)
    features.set_feature("print_mail_service", True, actor=SYSTEM)
    _letterhead()
    return {
        "fake": fake,
        "category": ops.save_category(code="5350", name="Postage", actor=w["board"]),
    }


def _sent_pdf(call) -> bytes:
    body = call["data"]
    start = body.index(b"%PDF")
    end = body.index(b"%%EOF", start) + len(b"%%EOF\n")
    return body[start:end]


def test_with_a_live_service_the_letter_is_sent_and_recorded(
    client, w, service, settings, django_capture_on_commit_callbacks
):
    from comms.models import MailingEvent, ProviderMailing, ProviderPiece
    from comms.tests.test_print_mail import LIVE_KEY

    settings.POSTGRID_API_KEY = LIVE_KEY
    service["fake"].live = True
    _consent(w["seller_person"], yes=False)
    _walk(
        client,
        w,
        owners=[BUYER_EMAIL],
        capture=django_capture_on_commit_callbacks,
        forwarding={w["seller_person"].pk: FORWARD},
    )
    with system_access("test"):
        mailing = Mailing.objects.get()
        sent = ProviderMailing.objects.get(mailing=mailing)
        (piece,) = ProviderPiece.objects.filter(provider_mailing=sent)
        assert MailingEvent.objects.get(mailing=mailing).kind == "mailed"
    assert sent.live and sent.invoice is not None and sent.invoice.category == service["category"]
    assert sent.invoice.state == "approved"  # a board member sent it (D-SEND-AUTHORIZES)
    assert piece.mailing_class == "first_class" and piece.copy == ProviderPiece.REGULAR
    (letter,) = service["fake"].letters()
    pages = _pages(_sent_pdf(letter))
    assert piece.pages == len(pages) >= 2
    assert "Dear Sam Seller" in pages[0] and "Settlement statement" in " ".join(pages[1:])
    told = _told()
    assert told["service"] == str(w["seller_person"].pk) and told["service_provider"] == "postgrid"
    done = _done(client, w)
    assert "sent through PostGrid as a First-Class letter" in done
    assert "The letter went to PostGrid" in done
    assert "Send the letter to 12 Juniper Court" not in " ".join(_items(w["board2"]))


def test_with_a_test_key_the_service_mails_nothing_and_says_so(
    client, w, service, django_capture_on_commit_callbacks
):
    from comms.models import MailingEvent, ProviderMailing

    _consent(w["seller_person"], yes=False)
    _walk(
        client,
        w,
        owners=[BUYER_EMAIL],
        capture=django_capture_on_commit_callbacks,
        forwarding={w["seller_person"].pk: FORWARD},
    )
    with system_access("test"):
        mailing = Mailing.objects.get()
        assert not ProviderMailing.objects.get(mailing=mailing).live
        assert MailingEvent.objects.get(mailing=mailing).kind == "discarded"
    assert _told()["service_test"] == str(w["seller_person"].pk)
    assert "PostGrid is in test mode" in _done(client, w)


def test_the_test_system_never_mails_live(client, w, service, settings):
    from comms import print_mail
    from comms.tests.test_print_mail import LIVE_KEY

    settings.ENVIRONMENT = "test"
    settings.POSTGRID_API_KEY = LIVE_KEY
    ready, why = print_mail.service_ready(enclosure=True)
    assert not ready and why
    assert transfer_flow.post_service()["ready"] is False


def test_a_service_failure_keeps_the_transfer_and_leaves_a_retry_item(
    client, w, service, django_capture_on_commit_callbacks
):
    from comms import print_mail
    from comms.models import MailingEvent, ProviderMailing

    service["fake"].fail_letter_after = 0
    _consent(w["seller_person"], yes=False)
    _walk(
        client,
        w,
        owners=[BUYER_EMAIL],
        capture=django_capture_on_commit_callbacks,
        forwarding={w["seller_person"].pk: FORWARD},
    )
    with system_access("test"):
        assert Ownership.objects.filter(lot=w["lot"], person=w["seller_person"]).get().end_date
        mailing = Mailing.objects.get()
        assert not MailingEvent.objects.filter(mailing=mailing).exists()
        assert not ProviderMailing.objects.filter(mailing=mailing).exists()
    told = _told()
    assert told["service_failed"] == str(w["seller_person"].pk)
    assert told["mailing_id"] == mailing.pk
    done = _done(client, w)
    assert "PostGrid could not send the letter" in done and "The transfer is recorded" in done
    item = "Send the letter to 12 Juniper Court's previous owners"
    assert item in _items(w["board2"])
    # Never on one's own home (D65), never for an owner.
    assert item not in _items(w["other_owner"])
    # Sent again from Paper mail: the item goes.
    service["fake"].fail_letter_after = None
    print_mail.send(mailing, actor=w["board2"], category=service["category"])
    assert item not in _items(w["board2"])


def test_a_text_only_service_prepares_the_letter_to_print(
    client, w, service, monkeypatch, django_capture_on_commit_callbacks
):
    """DocuPost prints letters from their text only, so a letter carrying
    the statement is prepared in Paper mail instead, and the finish page says why."""
    from comms import print_mail

    monkeypatch.setattr(print_mail, "provider", lambda: print_mail.DOCUPOST)
    monkeypatch.setattr(print_mail, "configured", lambda which=None: (True, ""))
    monkeypatch.setattr(print_mail, "test_mode", lambda which=None: True)
    ready, why = print_mail.service_ready(enclosure=True)
    assert not ready and "cannot print what goes with each letter" in why
    assert print_mail.service_ready(enclosure=False)[0]
    _consent(w["seller_person"], yes=False)
    _walk(
        client,
        w,
        owners=[BUYER_EMAIL],
        capture=django_capture_on_commit_callbacks,
        forwarding={w["seller_person"].pk: FORWARD},
    )
    assert _told()["paper"] == str(w["seller_person"].pk)
    done = _done(client, w)
    assert "service wasn" in done and "cannot print what goes with each letter" in done
    with system_access("test"):
        mailing = Mailing.objects.get()
    with pytest.raises(print_mail.PrintMailError):
        print_mail.send(mailing, actor=w["board"], category=service["category"], quoted_cents=1)


def test_the_choices_audit_has_ids_only(client, w, service, django_capture_on_commit_callbacks):
    _consent(w["seller_person"], yes=False)
    _walk(
        client,
        w,
        owners=[BUYER_EMAIL],
        capture=django_capture_on_commit_callbacks,
        forwarding={w["seller_person"].pk: FORWARD},
    )
    text = " ".join(
        str(m)
        for m in AuditEvent.objects.filter(
            action__in=("transfer_flow.sellers_told", "mailing.created", "mailing.service_sent")
        ).values_list("metadata", flat=True)
    )
    for secret in ("Sam Seller", "New Place", "Exampletown", "Juniper", w["seller"].email):
        assert secret not in text, secret


# --- The forwarding address is kept on the former owner's record (owner 2026-12-02) ---


def _fresh_client(client, user):
    import time

    client.force_login(user)
    session = client.session
    session["account_authentication_methods"] = [
        {"method": "mfa", "type": "totp", "at": time.time()}
    ]
    session.save()


def _profile(person):
    with system_access("test"):
        return ContactProfile.objects.get(person=person)


def test_the_forwarding_address_is_kept_on_their_record(
    client, w, django_capture_on_commit_callbacks
):
    _consent(w["seller_person"], yes=False)
    _walk(
        client,
        w,
        owners=[BUYER_EMAIL],
        capture=django_capture_on_commit_callbacks,
        forwarding={w["seller_person"].pk: FORWARD},
    )
    profile = _profile(w["seller_person"])
    assert profile.mail_to_home is False
    assert (profile.mail_street, profile.mail_city, profile.mail_state, profile.mail_zip) == (
        "5 New Place",
        "Exampletown",
        "PA",
        "19001",
    )
    assert community.postal_address(w["seller_person"], w["lot"]) == (FORWARD, "structured")
    event = AuditEvent.objects.get(action="contact.mailing_address_recorded")
    assert event.metadata == {
        "person_id": w["seller_person"].pk,
        "via": "transfer",
        "mailing": "other",
        "replaced": False,
    }
    done = _done(client, w)
    assert 'data-testid="done-addresses"' in done and "Mailing address on file for" in done


def test_an_earlier_address_stays_in_the_history_and_the_finish_page_says_so(
    client, w, django_capture_on_commit_callbacks
):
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
    _walk(
        client,
        w,
        owners=[BUYER_EMAIL],
        capture=django_capture_on_commit_callbacks,
        forwarding={w["seller_person"].pk: FORWARD},
    )
    profile = _profile(w["seller_person"])
    assert profile.mail_street == "5 New Place"
    with system_access("test"):
        streets = [h.mail_street for h in profile.history.all()]
    assert "9 Harbor View" in streets
    assert AuditEvent.objects.get(action="contact.mailing_address_recorded").metadata["replaced"]
    done = _done(client, w)
    assert "replaces 9 Harbor View" in done


def test_a_former_owner_is_never_posted_to_the_sold_home(
    client, w, django_capture_on_commit_callbacks
):
    """Without an address of their own a former owner has none for post;
    with the kept forwarding address, later post about their old account
    (the refund check's payee address) goes there. The buyers' letters
    still go to the home."""
    from ledger import disbursements, letters

    _post(w, -2500, "Fictional overpayment")
    _consent(w["seller_person"])
    _walk(client, w, owners=[BUYER_EMAIL], capture=django_capture_on_commit_callbacks)
    # Email only and nothing typed: nothing kept, and no postal address at all.
    assert community.postal_address(w["seller_person"], w["lot"]) == ("", "none")
    with system_access("test"):
        closed = Account.objects.get(lot=w["lot"], closed_on__isnull=False)
    assert disbursements.payee_for(closed)[1] == ""
    # The board adds where they get mail now on the person page (a fresh
    # passkey or app check first, as for other staff contact changes).
    _fresh_client(client, w["board"])
    mail.outbox = []
    with django_capture_on_commit_callbacks(execute=True):
        r = client.post(
            reverse("person_mailing_address", args=[w["seller_person"].pk]),
            {
                "mail-where": "other",
                "mail-street": "5 New Place",
                "mail-city": "Exampletown",
                "mail-state": "PA",
                "mail-zip_code": "19001",
            },
        )
    assert r.status_code == 302
    assert disbursements.payee_for(closed)[1] == FORWARD
    # They are told someone changed it: who, never the address.
    told = [m for m in mail.outbox if "contact details were changed" in m.subject]
    assert w["seller"].email in {to for m in told for to in m.to}
    for message in told:
        assert "mailing address was changed" in message.body
        assert "New Place" not in message.body and "Exampletown" not in message.body
    page = client.get(reverse("person_detail", args=[w["seller_person"].pk])).content.decode()
    assert "5 New Place" in page and 'data-testid="person-mailing"' in page
    # The buyers' letters (collection notices, statements) go to the home.
    names, _salutation, address, _account = letters._recipients(w["lot"])
    assert "Avery Buyer" in names and "Sam" not in names
    assert address == w["lot"].street_address
    meta = AuditEvent.objects.get(action="contact.mailing_address_recorded").metadata
    assert meta["via"] == "person_page" and "New Place" not in str(meta)


def test_only_the_board_changes_a_persons_mailing_address(
    client, w, django_capture_on_commit_callbacks
):
    _consent(w["seller_person"], yes=False)
    _walk(
        client,
        w,
        owners=[BUYER_EMAIL],
        capture=django_capture_on_commit_callbacks,
        forwarding={w["seller_person"].pk: FORWARD},
    )
    url = reverse("person_mailing_address", args=[w["seller_person"].pk])
    body = {
        "mail-where": "other",
        "mail-street": "1 Elsewhere",
        "mail-city": "X",
        "mail-zip_code": "19000",
    }
    # The buyer (an owner) can neither see the seller's address nor change it.
    buyer = make_member(lots=[w["other"]])
    for who in (buyer, w["other_owner"], w["seller"]):
        client.force_login(who)
        assert client.post(url, {**body, "mail-state": "PA"}).status_code in (403, 404)
        assert client.get(reverse("person_detail", args=[w["seller_person"].pk])).status_code in (
            403,
            404,
        )
    assert _profile(w["seller_person"]).mail_street == "5 New Place"
    # Never one's own record from the person page (My profile is for that).
    with system_access("test"):
        me = Person.objects.get(user=w["board"])
    client.force_login(w["board"])
    client.post(reverse("person_mailing_address", args=[me.pk]), {**body, "mail-state": "PA"})
    with system_access("test"):
        assert not ContactProfile.objects.filter(person=me, mail_street="1 Elsewhere").exists()


def test_a_forwarding_address_that_is_not_a_us_address_is_refused(
    client, w, django_capture_on_commit_callbacks
):
    _consent(w["seller_person"], yes=False)
    _review, r = _walk(
        client,
        w,
        owners=[BUYER_EMAIL],
        capture=django_capture_on_commit_callbacks,
        forwarding={w["seller_person"].pk: "5 New Place\nSomewhere far away"},
        expect_done=False,
    )
    assert "does not read as a US address" in client.get(r["Location"]).content.decode()


# --- Someone else changed their mailing address: they are told (owner 2026-12-02) ---


def test_a_board_change_of_a_mailing_address_needs_a_fresh_check(client, w):
    url = reverse("person_mailing_address", args=[w["seller_person"].pk])
    body = {
        "mail-where": "other",
        "mail-street": "5 New Place",
        "mail-city": "Exampletown",
        "mail-state": "PA",
        "mail-zip_code": "19001",
    }
    client.force_login(w["board"])  # signed in, but no fresh check in this session
    mail.outbox = []
    r = client.post(url, body)
    assert r.status_code == 302 and "person_mailing_address" not in r["Location"]
    with system_access("test"):
        assert not ContactProfile.objects.filter(
            person=w["seller_person"], mail_street="5 New Place"
        ).exists()
    assert AuditEvent.objects.filter(action="contact.staff_change_refused").exists()
    assert not mail.outbox


def test_the_transfer_tells_them_their_address_was_kept_without_asking_again(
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
    told = [m for m in mail.outbox if "contact details were changed" in m.subject]
    assert told and all("New Place" not in m.body for m in told)
    assert not AuditEvent.objects.filter(action="contact.staff_change_refused").exists()
    meta = AuditEvent.objects.get(action="contact.staff_change_notice").metadata
    assert meta["kind"] == "address" and meta["person_id"] == w["seller_person"].pk


@pytest.mark.parametrize("old_is_sold_home", [False, True])
def test_without_an_email_one_letter_goes_to_the_old_address_never_the_sold_home(
    client, w, old_is_sold_home
):
    from comms import papermail

    with system_access("test"):
        former = Person.objects.create(display_name="Robin Former", email="")
        Ownership.objects.create(
            person=former,
            lot=w["other"],
            start_date=TODAY - datetime.timedelta(days=400),
            end_date=TODAY - datetime.timedelta(days=10),
            ownership_type="sole",
        )
        ContactProfile.objects.create(
            person=former,
            mail_to_home=False,
            mail_street="14 Juniper Court" if old_is_sold_home else "9 Harbor View",
            mail_city="Exampletown" if old_is_sold_home else "Seaside",
            mail_state="PA" if old_is_sold_home else "NJ",
            mail_zip="19000" if old_is_sold_home else "08200",
        )
    _fresh_client(client, w["board"])
    r = client.post(
        reverse("person_mailing_address", args=[former.pk]),
        {
            "mail-where": "other",
            "mail-street": "5 New Place",
            "mail-city": "Exampletown",
            "mail-state": "PA",
            "mail-zip_code": "19001",
        },
    )
    assert r.status_code == 302
    with system_access("test"):
        (mailing,) = Mailing.objects.all()
    (letter,) = papermail.letters(mailing)
    if old_is_sold_home:
        assert letter["address"] == FORWARD
    else:
        assert letter["address"].startswith("9 Harbor View")
    assert "Juniper" not in letter["address"]
    assert "New Place" not in mailing.body and "Harbor" not in mailing.body
    meta = AuditEvent.objects.get(action="contact.address_change_letter").metadata
    assert meta == {
        "person_id": former.pk,
        "mailing_id": mailing.pk,
        "to": "new" if old_is_sold_home else "old",
    }


def test_keeping_a_forwarding_address_needs_a_fresh_check_and_resumes(
    client, w, django_capture_on_commit_callbacks
):
    """0.60.0 review EXP-001: the seller's forwarding address becomes their
    mailing address (a staff change of someone's contact details), so Confirm
    without a fresh check records nothing and sends the board member to the
    check, keeping the Confirm."""
    _consent(w["seller_person"], yes=False)
    _review, r = _walk(
        client,
        w,
        owners=[BUYER_EMAIL],
        capture=django_capture_on_commit_callbacks,
        forwarding={w["seller_person"].pk: FORWARD},
        fresh=False,
        expect_done=False,
    )
    assert r["Location"] != reverse("lot_transfer_done", args=[w["lot"].pk])
    assert "reauthenticate" in r["Location"] or "confirm" in r["Location"]
    profile = _profile(w["seller_person"])
    assert profile.mail_street != "5 New Place"
    assert not AuditEvent.objects.filter(action="contact.mailing_address_recorded").exists()
    with system_access("test"):
        assert w["lot"].ownerships.filter(person=w["seller_person"], end_date__isnull=True).exists()


def test_the_contribution_shown_is_the_one_charged_for_the_transfer_date(
    client, w, django_capture_on_commit_callbacks
):
    """A contribution in months follows the monthly amount in effect on the
    transfer date: the form, the review and the charge say the same."""
    import datetime

    from ledger.models import CapitalContribution
    from ledger.models_dues import AssessmentRate, RateSource

    _rule("resale.capital_contribution_cents", "")
    _rule("resale.capital_contribution_months", "2")
    _rule("dues.monthly_cents", "15000")
    ahead = (TODAY.replace(day=1) + datetime.timedelta(days=40)).replace(day=5)
    with system_access("test"):
        AssessmentRate.objects.create(
            amount_cents=18000,
            effective_month=ahead.replace(day=1),
            source=RateSource.RULE,
            citation="Resolution 2026-9 (test)",
            created_by=w["board"],
        )
    client.force_login(w["board"])
    url = reverse("lot_transfer_sale", args=[w["lot"].pk])
    page = client.get(url).content.decode()
    assert "$300.00, paid by the buyer" in page  # today
    assert "access ends at the start of this day" in page
    # Sent back with something to correct, the form names the chosen day's amount.
    again = client.post(
        url,
        {"transfer_date": ahead.isoformat(), "kind": "other", "contribution_method": "charge"},
    )
    assert again.status_code == 200 and "$360.00, paid by the buyer" in again.content.decode()
    review, _queue = _walk(
        client,
        w,
        owners=[BUYER_EMAIL],
        sale={"transfer_date": ahead.isoformat()},
        capture=django_capture_on_commit_callbacks,
    )
    assert "Capital contribution: $360.00" in review
    with system_access("test"):
        c = CapitalContribution.objects.get(lot=w["lot"])
    assert c.amount_cents == 36000 and "$180.00" in c.basis


def test_a_contribution_that_changed_after_the_review_is_not_charged_unseen(client, w):
    """Stand-in SIR-923: the charge is append-only, so Confirm asks again."""
    from ledger.models import CapitalContribution

    client.force_login(w["board"])
    lot = w["lot"]
    client.post(
        reverse("lot_transfer_sale", args=[lot.pk]),
        {"transfer_date": TODAY.isoformat(), "kind": "sale", "contribution_method": "charge"},
    )
    owners = reverse("lot_transfer_owners", args=[lot.pk])
    client.post(owners, {"action": "add_new", **BUYER_EMAIL})
    client.post(owners, {"action": "continue"})
    url = reverse("lot_transfer_review", args=[lot.pk])
    review = client.get(url)
    assert "$500.00" in review.content.decode()
    _rule("resale.capital_contribution_cents", "60000")
    post = {"action": "confirm", "confirm_token": review.context["confirm_token"]}
    r = client.post(url, post, follow=True)
    assert "capital contribution changed since you opened the review" in r.content.decode()
    with system_access("test"):
        assert not CapitalContribution.objects.filter(lot=lot).exists()


def test_the_confirm_is_kept_when_the_home_itself_asks_for_a_check(client, w, monkeypatch):
    """#537: a sole board member's own home is refused before the page is reached."""
    from django.http import HttpResponse

    from community import transfer_views

    kept = []

    def refused(request, _pk):
        kept.append(request.fresh_safe_fields)
        return None, HttpResponse("refused")

    monkeypatch.setattr(transfer_views, "_lot", refused)
    client.force_login(w["board"])
    assert client.post(reverse("lot_transfer_review", args=[w["lot"].pk])).content == b"refused"
    assert kept == [{"confirm_token"}]


def test_the_finish_page_says_when_the_agents_copy_failed(
    client, w, django_capture_on_commit_callbacks
):
    _consent(w["seller_person"])
    with mock.patch("community.transfer_flow._agent_copy", side_effect=OSError):
        _walk(
            client,
            w,
            owners=[BUYER_EMAIL],
            sale={"agent_name": "Casey Closing", "agent_email": "closing@example.org"},
            agent_copy=True,
            capture=django_capture_on_commit_callbacks,
        )
    done = client.get(reverse("lot_transfer_done", args=[w["lot"].pk])).content.decode()
    assert 'data-testid="done-agent-failed"' in done
    assert "copy went to the closing agent" not in done and "to the closing agent at" not in done


def test_queued_invitations_go_out_with_a_later_sale_on_record(w):
    with system_access("test"):
        buyer = Person.objects.create(display_name="Avery Buyer", email="avery@example.org")
    community.transfer_lot(w["lot"], new_owners=[buyer], transfer_date=TODAY, actor=w["board"])
    with system_access("test"):
        Ownership.objects.filter(lot=w["lot"], person=buyer).update(
            end_date=TODAY + datetime.timedelta(days=30)
        )
    with mock.patch("accounts.tasks.send_invitation.defer"):
        assert transfer_flow.send_queued(w["lot"].pk, [buyer.pk], w["board"].pk) == 1


def test_the_review_names_what_the_seller_still_holds(w):
    from core.policy import SYSTEM

    assert community.positions_held(w["seller_person"]) == []
    community.record_board_seat(person=w["seller_person"], term_start=TODAY, actor=SYSTEM)
    assert community.positions_held(w["seller_person"]) == ["a board seat"]


def test_queued_invitations_wait_for_no_date(w):
    """The finish page said they were queued, also for a sale from a date still to come."""
    with system_access("test"):
        buyer = Person.objects.create(display_name="Avery Buyer", email="avery@example.org")
        Ownership.objects.create(
            lot=w["lot"],
            person=buyer,
            ownership_type="sole",
            start_date=TODAY + datetime.timedelta(days=9),
        )
    with mock.patch("accounts.tasks.send_invitation.defer"):
        assert transfer_flow.send_queued(w["lot"].pk, [buyer.pk], w["board"].pk) == 1


# --- Another transfer: who keeps the home (0.229.0, #830 S3) -----------------------------------


def _other_transfer(client, w, **owner):
    """Step 1 as a transfer to a trust, then one new "person" added; the owners page."""
    with system_access("test"):
        GoverningRule.objects.filter(key="resale.capital_contribution_cents").delete()
    _fresh_client(client, w["board"])
    lot = w["lot"]
    sale = {"transfer_date": TODAY.isoformat(), "kind": "other"}
    r = client.post(reverse("lot_transfer_sale", args=[lot.pk]), sale)
    assert r.status_code == 302, r.content.decode()[:2000]
    url = reverse("lot_transfer_owners", args=[lot.pk])
    if owner:
        assert client.post(url, {"action": "add_new", **owner}).status_code == 302
    return url, reverse("lot_transfer_review", args=[lot.pk])


def test_a_home_moved_to_a_trust_asks_who_stays(client, w):
    url, review = _other_transfer(client, w, display_name="Juniper Family Trust", state="PA")
    assert "transfer-may-stay" in client.get(url).content.decode()
    # Neither Continue nor the review's own address goes past the question.
    r = client.post(url, {"action": "continue"}, follow=True)
    assert "Say who stays" in r.content.decode() and r.request["PATH_INFO"] == url
    assert client.get(review)["Location"] == url
    client.post(url, {"action": f"stay:{w['seller_person'].pk}"})
    assert "transfer-may-stay" not in client.get(url).content.decode()
    assert client.post(url, {"action": "continue"})["Location"] == review
    plan = client.get(review).context["plan"]
    assert w["seller_person"].pk not in [s["person"].pk for s in plan["sellers"]]


def test_the_board_can_say_that_nobody_stays(client, w):
    url, review = _other_transfer(client, w, display_name="Ezra Estate", state="PA")
    r = client.post(url, {"action": "continue", "nobody_stays": "1"})
    assert r["Location"] == review
    sellers = client.get(review).context["plan"]["sellers"]
    assert [s["person"].pk for s in sellers] == [w["seller_person"].pk]


def test_only_an_owner_of_this_home_can_be_marked_as_staying(client, w):
    with system_access("test"):
        stranger = Person.objects.get(user=w["other_owner"])
    url, _review = _other_transfer(client, w)
    for pid in (stranger.pk, "x", ""):
        assert client.post(url, {"action": f"stay:{pid}"}).status_code == 302
    assert "transfer-may-stay" in client.get(url).content.decode()
    client.force_login(w["seller"])
    assert client.post(url, {"action": f"stay:{w['seller_person'].pk}"}).status_code in (403, 404)


def test_a_sale_never_asks_who_stays(client, w):
    client.force_login(w["board"])
    sale = {"transfer_date": TODAY.isoformat(), "kind": "sale", "contribution_method": "charge"}
    client.post(reverse("lot_transfer_sale", args=[w["lot"].pk]), sale)
    page = client.get(reverse("lot_transfer_owners", args=[w["lot"].pk])).content.decode()
    assert "transfer-may-stay" not in page


def test_every_owner_of_today_is_asked_about(client, w):
    """Two owners: one marked as staying never takes the other off the deed unasked."""
    second = make_member(lots=[w["lot"]])
    with system_access("test"):
        second = Person.objects.get(user=second)
    url, review = _other_transfer(client, w)
    client.post(url, {"action": f"stay:{w['seller_person'].pk}"})
    page = client.get(url).content.decode()
    assert "transfer-may-stay" in page and "Nobody else who owns the home today stays" in page
    assert client.post(url, {"action": "continue"})["Location"] == url
    assert client.get(review)["Location"] == url
    r = client.post(url, {"action": "continue", "nobody_stays": "1"})
    assert r["Location"] == review
    sellers = client.get(review).context["plan"]["sellers"]
    assert [s["person"].pk for s in sellers] == [second.pk]
    client.post(url, {"action": f"stay:{second.pk}"})  # a change asks again, here of nobody
    assert client.post(url, {"action": "continue"})["Location"] == review
    assert client.get(review).context["plan"]["sellers"] == []
