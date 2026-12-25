"""The Inbox pages, their four actions, Other email, the settings, the
purge, the person's Communication tab and telling owners (0.70.0 part 3;
docs/claude/inbox.md, docs/claude/inbox-spec.md).

Part 1's action bodies (file, block, delete junk, purge, add to a thread) are
mocked here where only the page's own checks are under test: their own rules
are part 1's tests."""

from __future__ import annotations

import time
from unittest import mock

import pytest
from django.urls import reverse
from django.utils import timezone

from audit.models import AuditEvent
from comms import inbox_ui
from comms.models import (
    InboundEmail,
    InboundEmailPerson,
    InboxAction,
    InboxActionKind,
    InboxAuth,
    InboxHold,
    InboxState,
    InboxTopicAddress,
    InboxTopicKind,
)
from community.models import ContactMethod, Person, Role
from community.tests.factories import LotFactory, make_member
from core import fresh_mfa
from core.scoping import system_access

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def _rules_before_0870(monkeypatch):
    """These tests walk the two-person path (the rows pinned below); the
    owner's starting values (D181 addendum) are tested in
    core/tests/test_approval_rules_start.py."""
    from core.tests.approval_before import before_0870

    before_0870(monkeypatch, "inbox.address")


DOMAIN = "oakcreek.example"


@pytest.fixture(autouse=True)
def inbox_on(monkeypatch):
    from core.models import FeatureSetting

    FeatureSetting.objects.create(key="inbox", enabled=True)
    monkeypatch.setattr(inbox_ui, "_reply_address", lambda: f"board@{DOMAIN}")


@pytest.fixture
def world():
    lot_a, lot_b = (
        LotFactory(street_address="1 Alpha Way"),
        LotFactory(street_address="2 Bravo Way"),
    )
    owner_a = make_member(lots=[lot_a], email="pat@owners.example")
    owner_b = make_member(lots=[lot_b], email="sam@owners.example")
    board = make_member(board=True)
    board2 = make_member(board=True)
    manager = make_member(roles=[Role.MANAGER])
    auditor = make_member(roles=[Role.AUDITOR])
    arc = make_member(roles=[Role.ARC_REVIEWER])
    arc_topic = InboxTopicAddress.objects.create(
        local_part="arc", kind=InboxTopicKind.ARC, arc_reviewers_see=True
    )
    finance = InboxTopicAddress.objects.create(local_part="finance", kind=InboxTopicKind.FINANCE)
    return {
        "lot_a": lot_a,
        "lot_b": lot_b,
        "owner_a": owner_a,
        "owner_b": owner_b,
        "person_a": _person(owner_a),
        "board": board,
        "board2": board2,
        "manager": manager,
        "auditor": auditor,
        "arc": arc,
        "arc_topic": arc_topic,
        "finance": finance,
    }


def _person(user):
    with system_access("t"):
        return Person.objects.get(user=user)


_n = iter(range(1, 10_000))


def mail(
    *,
    sender="stranger@else.example",
    topic=None,
    hold=InboxHold.OTHER,
    text="Hello",
    subject="A question",
    auth=InboxAuth.CHECKED,
    people=(),
    auth_detail="",
):
    n = next(_n)
    email = InboundEmail.objects.create(
        dedupe=f"d{n}",
        message_id=f"<m{n}@x>",
        sender_address=sender,
        sender_name="Someone",
        sender_hash=f"h{n}",
        to_address=f"{topic.local_part if topic else 'board'}@{DOMAIN}",
        topic=topic,
        topic_kind=topic.kind if topic else "",
        subject=subject,
        text=text,
        received_at=timezone.now(),
        auth=auth,
        auth_detail=auth_detail,
        state=InboxState.INBOX,
        hold=hold,
    )
    for p in people:
        InboundEmailPerson.objects.create(email=email, person=p)
    return email


def fresh(client):
    session = client.session
    session[fresh_mfa.SESSION_KEY] = [
        {"method": "mfa", "type": "totp", "at": time.time(), "reauthenticated": True}
    ]
    session.save()


# --- Who sees what -------------------------------------------------------------------------


def test_owners_get_404_or_403_on_every_inbox_page(client, world):
    email = mail(sender="pat@owners.example", people=[world["person_a"]])
    client.force_login(world["owner_a"])
    for url in (
        reverse("inbox"),
        reverse("inbox_email", args=[email.pk]),
        reverse("inbox_new_item", args=[email.pk]),
        reverse("person_communication", args=[world["person_a"].pk]),
    ):
        assert client.get(url).status_code in (403, 404), url
    for name in ("inbox_file", "inbox_link", "inbox_block", "inbox_delete", "inbox_add"):
        assert client.post(reverse(name, args=[email.pk])).status_code in (403, 404), name
    assert not InboxAction.objects.unscoped("t").exists()
    # Not in the owner's menu.
    assert reverse("inbox") not in client.get(reverse("my_items")).content.decode()


@pytest.mark.parametrize(
    ("detail", "reason"),
    [
        ("no result", "Your mail provider&#x27;s check was not found"),
        ("result not from the mail server", "The check was not from your mail provider"),
        ("spf=fail dkim=none dmarc=fail", "The sender&#x27;s domain failed its check"),
    ],
)
def test_the_email_page_says_why_it_was_not_checked(client, world, detail, reason):
    held = mail(hold=InboxHold.NOT_CHECKED, auth="not_checked", auth_detail=detail)
    client.force_login(world["board"])
    page = client.get(reverse("inbox_email", args=[held.pk])).content.decode()
    assert 'data-testid="not-checked-reason"' in page and reason in page
    checked = mail(auth_detail="spf=pass dkim=pass dmarc=pass")
    page = client.get(reverse("inbox_email", args=[checked.pk])).content.decode()
    assert 'data-testid="not-checked-reason"' not in page


def test_the_board_sees_every_tab_and_the_email(client, world):
    arc_mail = mail(topic=world["arc_topic"], hold=InboxHold.TOPIC, subject="Fence")
    other = mail(subject="Cheap pills")
    held = mail(hold=InboxHold.NOT_CHECKED, subject="Re: your request", auth="not_checked")
    client.force_login(world["board"])
    page = client.get(reverse("inbox")).content.decode()
    for label in ("arc@", "finance@", "Held replies", "Not yet sorted", "Filed"):
        assert label in page
    assert "Fence" in page  # Needs reply holds every waiting email (D200)
    assert "Cheap pills" in client.get(reverse("inbox") + "?view=unsorted").content.decode()
    held_page = client.get(reverse("inbox") + "?view=held").content.decode()
    assert "Re: your request" in held_page and "Not checked" in held_page
    detail = client.get(reverse("inbox_email", args=[other.pk])).content.decode()
    assert "Cheap pills" in detail and 'data-testid="inbox-actions"' in detail
    assert 'data-testid="inbox-delete"' in detail and "Block sender" in detail
    # A topic email from the ARC tab has no Delete and no Block.
    detail = client.get(reverse("inbox_email", args=[arc_mail.pk])).content.decode()
    assert 'data-testid="inbox-delete"' not in detail and "Block sender" not in detail
    assert held.pk


def test_the_inbox_is_in_the_board_menu_with_its_heading(client, world):
    client.force_login(world["board"])
    page = client.get(reverse("inbox")).content.decode()
    assert "<h1>Inbox</h1>" in page
    assert f'href="{reverse("inbox")}"' in page


def test_the_auditor_reads_but_never_acts(client, world):
    email = mail()
    client.force_login(world["auditor"])
    assert client.get(reverse("inbox") + "?view=unsorted").status_code == 200
    detail = client.get(reverse("inbox_email", args=[email.pk]))
    assert detail.status_code == 200
    assert b'data-testid="inbox-actions"' not in detail.content
    for name in ("inbox_file", "inbox_link", "inbox_block", "inbox_delete", "inbox_add"):
        assert client.post(reverse(name, args=[email.pk])).status_code == 403, name
    assert client.get(reverse("inbox_new_item", args=[email.pk])).status_code == 403
    assert client.post(reverse("inbox_purge"), {"months": 12}).status_code == 403
    assert client.post(reverse("inbox_settings_save"), {"keep_months": 12}).status_code == 403
    assert not InboxAction.objects.unscoped("t").exists()


def test_arc_reviewers_see_the_arc_tab_only(client, world):
    arc_mail = mail(topic=world["arc_topic"], hold=InboxHold.TOPIC, subject="Deck plans")
    fin = mail(topic=world["finance"], hold=InboxHold.TOPIC, subject="My balance")
    other = mail(subject="Spam")
    client.force_login(world["arc"])
    page = client.get(reverse("inbox")).content.decode()
    assert "Deck plans" in page
    assert "finance@" not in page and "Not yet sorted" not in page and "Held replies" not in page
    for view in ("t-finance", "unsorted", "held", "filed", "junk", "all"):
        assert client.get(reverse("inbox") + f"?view={view}").status_code == 404, view
    assert client.get(reverse("inbox_email", args=[fin.pk])).status_code == 404
    assert client.get(reverse("inbox_email", args=[other.pk])).status_code == 404
    assert client.get(reverse("inbox_email", args=[arc_mail.pk])).status_code == 200
    # No block list, no Other email actions, no Communication tab.
    assert client.post(reverse("inbox_block", args=[arc_mail.pk])).status_code == 403
    assert (
        client.get(reverse("person_communication", args=[world["person_a"].pk])).status_code == 403
    )


def test_feature_off_every_page_is_404(client, world):
    from core.models import FeatureSetting

    FeatureSetting.objects.filter(key="inbox").update(enabled=False)
    email = mail()
    client.force_login(world["board"])
    # D179: the Inbox list is also the board's owner questions, so it stays;
    # no email is shown and every email page is 404.
    page = client.get(reverse("inbox"))
    assert page.status_code == 200 and 'data-testid="inbox-tabs"' not in page.content.decode()
    assert client.get(reverse("inbox_email", args=[email.pk])).status_code == 404
    client.force_login(world["arc"])
    assert client.get(reverse("inbox")).status_code == 404  # email only
    assert reverse("inbox") not in client.get(reverse("my_items")).content.decode()


# --- Add to an item ------------------------------------------------------------------------


def test_add_to_an_item_puts_it_on_the_thread(client, world):
    from comms.models import ThreadMessage
    from operations import services as ops

    req = ops.submit_request(
        lot=world["lot_a"],
        request_type="general",
        subject="Gate",
        description="The gate sticks",
        actor=world["owner_a"],
    )
    email = mail(
        sender="pat@owners.example",
        hold=InboxHold.NO_MATCH,
        text="It still sticks.",
        people=[world["person_a"]],
    )
    client.force_login(world["manager"])
    client.post(reverse("inbox_add", args=[email.pk]), {"kind": "request", "subject_id": req.pk})
    with system_access("t"):
        message = ThreadMessage.objects.get(inbound_email=email)
    assert (message.subject_kind, message.subject_id) == ("request", req.pk)
    assert message.author_id == world["owner_a"].pk and message.added_by_id == world["manager"].pk


def test_add_to_an_item_checks_the_item_scope_and_calls_part_1(client, world):
    from operations import services as ops

    req = ops.submit_request(
        lot=world["lot_a"],
        request_type="general",
        subject="Gate",
        description="The gate sticks",
        actor=world["owner_a"],
    )
    email = mail(sender="pat@owners.example", hold=InboxHold.NO_MATCH, people=[world["person_a"]])
    client.force_login(world["manager"])
    with mock.patch("comms.inbox.add_to_thread") as add:
        client.post(
            reverse("inbox_add", args=[email.pk]), {"kind": "request", "subject_id": req.pk}
        )
    add.assert_called_once()
    assert add.call_args.kwargs["kind"] == "request"
    assert add.call_args.kwargs["subject_id"] == req.pk
    assert add.call_args.kwargs["confirmed"] is False
    # An item that does not exist (or is out of scope) is never reached.
    with mock.patch("comms.inbox.add_to_thread") as add:
        response = client.post(
            reverse("inbox_add", args=[email.pk]), {"kind": "request", "subject_id": 99999}
        )
    assert response.status_code == 404 and not add.called


def test_staff_never_add_email_to_their_own_matter(client, world):
    from operations import services as ops

    board_home = LotFactory(street_address="9 Board Way")
    member = make_member(board=True, lots=[board_home])
    req = ops.submit_request(
        lot=board_home, request_type="general", subject="Mine", description="x", actor=member
    )
    email = mail(hold=InboxHold.NO_MATCH)
    client.force_login(member)
    with mock.patch("comms.inbox.add_to_thread") as add:
        client.post(
            reverse("inbox_add", args=[email.pk]), {"kind": "request", "subject_id": req.pk}
        )
    assert not add.called
    assert AuditEvent.objects.filter(action="policy.own_matter_refused").exists()


# --- Make it a new item ----------------------------------------------------------------------


def test_new_item_form_is_prefilled_and_saves_nothing_until_save(client, world):
    from operations.models import OwnerRequest

    email = mail(
        sender="pat@owners.example",
        topic=world["finance"],
        hold=InboxHold.TOPIC,
        subject="Late fee question",
        text="Why was I charged a late fee?",
        people=[world["person_a"]],
    )
    client.force_login(world["manager"])
    before = OwnerRequest.objects.unscoped("t").count()
    page = client.get(reverse("inbox_new_item", args=[email.pk])).content.decode()
    assert "Late fee question" in page and "Why was I charged a late fee?" in page
    assert 'value="billing" selected' in page  # finance@ -> a billing question
    assert OwnerRequest.objects.unscoped("t").count() == before
    assert not InboxAction.objects.unscoped("t").filter(kind=InboxActionKind.NEW_ITEM).exists()
    response = client.post(
        reverse("inbox_new_item", args=[email.pk]),
        {
            "kind": "request",
            "person": world["person_a"].pk,
            "lot": world["lot_a"].pk,
            "request_type": "billing",
            "subject": "Late fee question",
            "description": "Why was I charged a late fee?",
        },
    )
    assert response.status_code == 302
    req = OwnerRequest.objects.unscoped("t").latest("pk")
    assert req.requested_by_id == world["owner_a"].pk and req.lot_id == world["lot_a"].pk
    action = InboxAction.objects.unscoped("t").get(kind=InboxActionKind.NEW_ITEM)
    assert (action.subject_kind, action.subject_id, action.actor_id) == (
        "request",
        req.pk,
        world["manager"].pk,
    )
    event = AuditEvent.objects.filter(action="inbox.new_item").latest("pk")
    assert event.metadata["item_id"] == req.pk and "late" not in str(event.metadata).lower()


def test_a_new_item_only_for_a_home_the_person_may_raise_for(client, world):
    email = mail(sender="pat@owners.example", people=[world["person_a"]])
    client.force_login(world["board"])
    client.post(
        reverse("inbox_new_item", args=[email.pk]),
        {
            "kind": "request",
            "person": world["person_a"].pk,
            "lot": world["lot_b"].pk,  # not their home
            "request_type": "general",
            "subject": "x",
            "description": "y",
        },
    )
    assert not InboxAction.objects.unscoped("t").filter(kind=InboxActionKind.NEW_ITEM).exists()


def test_an_arc_request_from_email_waits_for_received_complete(client, world):
    from arc import services as arc
    from arc.models import ArcRequest, ArcState
    from core.workflow import WorkflowError

    email = mail(
        sender="pat@owners.example",
        topic=world["arc_topic"],
        hold=InboxHold.TOPIC,
        subject="New fence",
        text="Plans attached.",
        people=[world["person_a"]],
    )
    client.force_login(world["manager"])
    page = client.get(reverse("inbox_new_item", args=[email.pk])).content.decode()
    assert 'name="title" value="New fence"' in page  # arc@ opens the ARC form
    client.post(
        reverse("inbox_new_item", args=[email.pk]),
        {
            "kind": "arc",
            "person": world["person_a"].pk,
            "lot": world["lot_a"].pk,
            "title": "New fence",
            "description": "Plans attached.",
        },
    )
    req = ArcRequest.objects.unscoped("t").get(title="New fence")
    assert req.state == ArcState.SUBMITTED
    assert req.complete_at is None and req.review_due_on is None  # no clock yet
    assert inbox_ui.made_from_email("arc", req.pk)
    # The manager made it but cannot start its clock.
    with pytest.raises((WorkflowError, PermissionError, ValueError)):
        arc.ARC.apply(req, "accept", actor=world["manager"])
    req.refresh_from_db()
    assert req.complete_at is None
    # A board member marks it received complete: the clock starts then.
    arc.ARC.apply(req, "accept", actor=world["board"])
    req.refresh_from_db()
    assert req.state == ArcState.IN_REVIEW and req.complete_at is not None


def test_the_manager_still_accepts_an_owner_made_arc_request(world):
    """The guard is only for requests made from an email (owner, Dec 3)."""
    from arc.models import ArcRequest, ArcState

    req = ArcRequest.objects.create(
        lot=world["lot_a"],
        applicant=world["person_a"],
        title="Shed",
        description="A shed",
        state=ArcState.SUBMITTED,
    )
    from arc import services as arc

    assert arc._may_accept(req, world["manager"]) is None


def test_no_new_item_for_ones_own_household(client, world):
    from operations.models import OwnerRequest

    home = LotFactory(street_address="7 Own Way")
    member = make_member(board=True, lots=[home])
    me = _person(member)
    email = mail(people=[me])
    client.force_login(member)
    before = OwnerRequest.objects.unscoped("t").count()
    client.post(
        reverse("inbox_new_item", args=[email.pk]),
        {
            "kind": "request",
            "person": me.pk,
            "lot": home.pk,
            "request_type": "general",
            "subject": "x",
            "description": "y",
        },
    )
    assert OwnerRequest.objects.unscoped("t").count() == before


def test_records_request_from_email(client, world):
    from governance.models import RecordsRequest

    email = mail(sender="pat@owners.example", people=[world["person_a"]], text="Minutes 2025")
    client.force_login(world["board"])
    client.post(
        reverse("inbox_new_item", args=[email.pk]),
        {"kind": "records", "person": world["person_a"].pk, "description": "Minutes 2025"},
    )
    row = RecordsRequest.objects.unscoped("t").get()
    assert row.requester_id == world["person_a"].pk


# --- Link to a person and save the address -----------------------------------------------


def test_link_a_person_and_save_the_address_alone_with_a_fresh_check(client, world):
    """D-INBOX-ADDRESS (owner 2026-12-04): one board member or the manager saves it."""
    email = mail(sender="pat.work@else.example")
    person = world["person_a"]
    client.force_login(world["manager"])
    # Without a fresh check: sent to the check first, nothing done.
    response = client.post(
        reverse("inbox_link", args=[email.pk]), {"person": person.pk, "save_address": "1"}
    )
    assert (
        response.status_code == 302
        and reverse("inbox_email", args=[email.pk]) not in (response["Location"])
    )
    assert not InboundEmailPerson.objects.unscoped("t").filter(email=email).exists()
    with system_access("t"):
        assert not ContactMethod.objects.filter(person=person, value="pat.work@else.example")
    fresh(client)
    client.post(reverse("inbox_link", args=[email.pk]), {"person": person.pk, "save_address": "1"})
    assert InboundEmailPerson.objects.unscoped("t").filter(email=email, person=person).exists()
    with system_access("t"):
        assert ContactMethod.objects.filter(person=person, value="pat.work@else.example").exists()
    assert InboxAction.objects.unscoped("t").filter(kind=InboxActionKind.SAVE_ADDRESS).exists()
    assert not InboxAction.objects.unscoped("t").filter(kind=InboxActionKind.SAVE_ADDRESS_PROPOSE)
    event = AuditEvent.objects.get(action="inbox.address_saved")
    assert "else.example" not in str(event.metadata) and event.metadata["address_hash"]


def test_proposals_made_before_still_resolve(client, world):
    """Proposals waiting from before D-INBOX-ADDRESS can still be approved or refused by
    a board member who is not the proposer."""
    email = mail(sender="pat.home@else.example")
    proposal = inbox_ui.propose_save_address(email, world["person_a"], world["board"])
    client.force_login(world["board"])
    fresh(client)
    page = client.get(reverse("inbox")).content.decode()
    assert "Addresses proposed earlier" in page
    client.post(reverse("inbox_address_decide", args=[proposal.pk, "approve"]))
    with system_access("t"):
        assert not ContactMethod.objects.filter(value="pat.home@else.example").exists()
    client.force_login(world["board2"])
    fresh(client)
    client.post(reverse("inbox_address_decide", args=[proposal.pk, "approve"]))
    with system_access("t"):
        assert ContactMethod.objects.filter(value="pat.home@else.example").exists()
    # Nothing waiting: the section is gone.
    assert "Addresses proposed earlier" not in client.get(reverse("inbox")).content.decode()
    other = mail(sender="pat.other@else.example")
    refused = inbox_ui.propose_save_address(other, world["person_a"], world["board"])
    client.post(reverse("inbox_address_decide", args=[refused.pk, "refuse"]))
    assert (
        InboxAction.objects.unscoped("t").filter(kind=InboxActionKind.SAVE_ADDRESS_REFUSE).exists()
    )
    with system_access("t"):
        assert not ContactMethod.objects.filter(value="pat.other@else.example").exists()


def test_the_generic_agree_checks_the_address_approval_permission(world, monkeypatch):
    """CodeRabbit sweep (core): agreeing to a proposed address through the
    generic delayed-action step needs the same permission as its own page."""
    from django.core.exceptions import PermissionDenied

    from core import delayed, policy

    email = mail(sender="pat.home@else.example")
    proposal = inbox_ui.propose_save_address(email, world["person_a"], world["board"])
    action = inbox_ui._delayed_for(proposal)
    monkeypatch.setitem(policy.PERMISSIONS, "inbox.save_address_approve", frozenset())
    with pytest.raises(PermissionDenied):
        delayed.agree(action, actor=world["board2"])
    with system_access("t"):
        assert not ContactMethod.objects.filter(value="pat.home@else.example").exists()


def test_a_reviewer_never_sees_proposals_about_mail_they_cannot_open(world):
    """Aikido #26: an open legacy proposal shows only to someone who may open
    its email."""
    email = mail(sender="pat.home@else.example")
    inbox_ui.propose_save_address(email, world["person_a"], world["board"])
    assert [r["email_id"] for r in inbox_ui.pending_addresses(world["board"])] == [email.pk]
    assert inbox_ui.pending_addresses(world["arc"]) == []


# --- File, block, delete -------------------------------------------------------------------


def test_file_it_stays_searchable(client, world):
    from comms.inbox import current_state

    email = mail(subject="Newsletter")
    client.force_login(world["manager"])
    from comms.models import InboxTag

    # 0.73.0: filing asks for at least one tag.
    client.post(
        reverse("inbox_file", args=[email.pk]),
        {"tags": [InboxTag.objects.get(name_key="other").pk]},
    )
    assert current_state(email) == InboxState.FILED
    assert "Newsletter" not in client.get(reverse("inbox") + "?view=unsorted").content.decode()
    page = client.get(reverse("inbox") + "?view=filed&q=newsletter").content.decode()
    assert "Newsletter" in page


def test_known_owners_contacts_and_vendors_cannot_be_blocked(client, world):
    from comms.models import InboxBlockedSender
    from operations.models import Vendor

    owner_mail = mail(sender="pat@owners.example")
    domain_mail = mail(sender="anyone@owners.example")
    Vendor.objects.create(name="Mowers Inc", email="jobs@mowers.example")
    vendor_mail = mail(sender="jobs@mowers.example")
    client.force_login(world["board"])
    client.post(reverse("inbox_block", args=[owner_mail.pk]), {"scope": "address"})
    client.post(reverse("inbox_block", args=[domain_mail.pk]), {"scope": "domain"})
    client.post(reverse("inbox_block", args=[vendor_mail.pk]), {"scope": "address"})
    assert not InboxBlockedSender.objects.exists()
    junk = mail(sender="deals@spam.example")
    client.force_login(world["manager"])
    client.post(reverse("inbox_block", args=[junk.pk]), {"scope": "domain"})
    block = InboxBlockedSender.objects.get()
    assert block.value == "@spam.example" and block.is_domain
    event = AuditEvent.objects.get(action="inbox.blocked")
    assert "spam" not in str(event.metadata)


def test_only_other_email_can_be_blocked_or_deleted(client, world):
    topic_mail = mail(topic=world["arc_topic"], hold=InboxHold.TOPIC)
    client.force_login(world["board"])
    with (
        mock.patch("comms.inbox.block_sender") as block,
        mock.patch("comms.inbox.delete_junk") as delete,
    ):
        client.post(reverse("inbox_block", args=[topic_mail.pk]), {"scope": "address"})
        client.post(reverse("inbox_delete", args=[topic_mail.pk]))
    assert not block.called and not delete.called
    junk = mail(subject="Junk offer")
    client.post(reverse("inbox_delete", args=[junk.pk]))
    assert (
        InboxAction.objects.unscoped("t")
        .filter(email=junk, kind=InboxActionKind.DELETE_JUNK)
        .exists()
    )
    # Hidden everywhere from now on.
    assert client.get(reverse("inbox_email", args=[junk.pk])).status_code == 404
    assert "Junk offer" not in client.get(reverse("inbox") + "?view=unsorted").content.decode()


def test_mail_that_became_part_of_an_item_is_never_deleted(world):
    junk = mail()
    InboxAction.objects.create(
        email=junk,
        kind=InboxActionKind.NEW_ITEM,
        actor=world["board"],
        state=InboxState.ON_THREAD,
        subject_kind="request",
        subject_id=1,
    )
    assert not inbox_ui.is_deletable(junk)
    with pytest.raises(inbox_ui.InboxUIError):
        inbox_ui.delete_junk(junk, world["board"])


def test_the_manager_blocks_but_arc_reviewers_and_auditors_never(world):
    from django.core.exceptions import PermissionDenied

    junk = mail()
    for who in ("arc", "auditor"):
        with pytest.raises(PermissionDenied):
            inbox_ui.block_sender(junk, world[who], domain=False)
        with pytest.raises(PermissionDenied):
            inbox_ui.delete_junk(junk, world[who])


# --- Settings ------------------------------------------------------------------------------


def test_settings_section_and_saving(client, world):
    from community.models import CommunityProfile

    client.force_login(world["board"])
    page = client.get(reverse("community_settings")).content.decode()
    assert 'id="sec-inbox"' in page and f"arc@{DOMAIN}" in page
    client.post(reverse("inbox_settings_save"), {"company": "Brightside", "keep_months": "36"})
    profile = CommunityProfile.get()
    assert profile.management_company_name == "Brightside"
    assert profile.inbox_keep_originals_months == 36
    client.post(reverse("inbox_settings_save"), {"keep_months": "200"})
    assert CommunityProfile.get().inbox_keep_originals_months == 36
    assert AuditEvent.objects.filter(action="inbox.settings_changed").count() == 2
    client.post(reverse("inbox_topic_add"), {"local_part": "records", "kind": "records"})
    assert InboxTopicAddress.objects.filter(local_part="records", active=True).exists()
    client.post(reverse("inbox_topic_add"), {"local_part": "board", "kind": "general"})
    assert not InboxTopicAddress.objects.filter(local_part="board").exists()  # reply address
    topic = InboxTopicAddress.objects.get(local_part="finance")
    client.post(reverse("inbox_topic_toggle", args=[topic.pk]), {"active": "0"})
    topic.refresh_from_db()
    assert topic.active is False
    with pytest.raises(PermissionError):
        topic.delete()
    assert AuditEvent.objects.filter(action="inbox.topic_saved").count() == 2


def test_the_manager_and_the_auditor_read_the_settings_but_never_change_them(client, world):
    for who in ("manager", "auditor"):
        client.force_login(world[who])
        page = client.get(reverse("community_settings")).content.decode()
        assert 'id="sec-inbox"' in page and 'action="/board/inbox/settings/"' not in page
        assert client.post(reverse("inbox_topic_add"), {"local_part": "x"}).status_code == 403
        topic = world["finance"]
        assert client.post(reverse("inbox_topic_toggle", args=[topic.pk])).status_code == 403


def test_unblock_from_settings(client, world):
    from comms.models import InboxBlockedSender

    block = InboxBlockedSender.objects.create(
        value="@spam.example", value_hash="x", is_domain=True, blocked_by=world["board"]
    )
    client.force_login(world["board"])
    assert "@spam.example" in client.get(reverse("community_settings")).content.decode()
    client.force_login(world["manager"])
    assert client.post(reverse("inbox_unblock", args=[block.pk])).status_code == 403
    client.force_login(world["board"])
    client.post(reverse("inbox_unblock", args=[block.pk]))
    block.refresh_from_db()
    assert block.unblocked_at is not None and block.unblocked_by_id == world["board"].pk
    assert "@spam.example" not in client.get(reverse("community_settings")).content.decode()


# --- Purge originals -----------------------------------------------------------------------


def _purges():
    return InboxAction.objects.unscoped("t").filter(kind=InboxActionKind.PURGE_ORIGINALS)


def test_purge_needs_a_fresh_second_factor(client, world):
    client.force_login(world["board"])
    response = client.post(reverse("inbox_purge"), {"months": "12"})
    assert response.status_code == 302
    assert not _purges().exists()
    fresh(client)
    client.post(reverse("inbox_purge"), {"months": "12"})
    purge = _purges().get()
    assert purge.months == 12 and purge.actor_id == world["board"].pk
    assert AuditEvent.objects.filter(action="inbox.purged").exists()
    client.force_login(world["manager"])
    assert client.post(reverse("inbox_purge"), {"months": "12"}).status_code == 403


def test_purge_at_high_waits_for_a_second_board_member(client, world, high_security_level):
    client.force_login(world["board"])
    fresh(client)
    client.post(reverse("inbox_purge"), {"months": "24"})
    assert not _purges().exists()
    proposal = InboxAction.objects.unscoped("t").get(kind=InboxActionKind.PURGE_PROPOSE)
    page = client.get(reverse("community_settings")).content.decode()
    assert 'data-testid="purge-pending"' in page
    # The proposer cannot approve their own purge.
    client.post(reverse("inbox_purge_decide", args=[proposal.pk]))
    assert not _purges().exists()
    client.force_login(world["manager"])
    assert client.post(reverse("inbox_purge_decide", args=[proposal.pk])).status_code == 403
    client.force_login(world["board2"])
    fresh(client)
    client.post(reverse("inbox_purge_decide", args=[proposal.pk]))
    purge = _purges().get()
    assert purge.answers_id == proposal.pk and purge.months == 24


# --- Communication tab -----------------------------------------------------------------------


def test_communication_tab_shows_this_persons_email_only(client, world):
    mine = mail(sender="pat@owners.example", subject="About my fence")
    linked = mail(sender="unknown@else.example", subject="Linked one", people=[world["person_a"]])
    mail(sender="sam@owners.example", subject="Someone else")
    url = reverse("person_communication", args=[world["person_a"].pk])
    for who in ("board", "manager", "auditor"):
        client.force_login(world[who])
        page = client.get(url).content.decode()
        assert "About my fence" in page and "Linked one" in page, who
        assert "Someone else" not in page, who
    assert mine.pk and linked.pk
    client.force_login(world["board"])
    detail = client.get(reverse("person_detail", args=[world["person_a"].pk])).content.decode()
    assert 'data-testid="person-communication"' in detail


# --- Telling owners --------------------------------------------------------------------------


def test_owners_are_told_the_topic_addresses(client, world):
    from community import welcome_letter

    client.force_login(world["owner_a"])
    page = client.get(reverse("requests") + "?mine=1").content.decode()
    assert f"arc@{DOMAIN}" in page and 'data-testid="email-topics"' in page
    help_page = client.get(reverse("help_topic", args=["requests"])).content.decode()
    assert "Emailing the association" in help_page and f"finance@{DOMAIN}" in help_page
    _subject, paras = welcome_letter.rendered(world["person_a"], world["lot_a"])
    assert any(f"arc@{DOMAIN}" in p for p in paras)


def test_nothing_is_told_while_the_inbox_is_off(client, world):
    from community import welcome_letter
    from core.models import FeatureSetting

    FeatureSetting.objects.filter(key="inbox").update(enabled=False)
    client.force_login(world["owner_a"])
    assert f"arc@{DOMAIN}" not in client.get(reverse("requests") + "?mine=1").content.decode()
    _subject, paras = welcome_letter.rendered(world["person_a"], world["lot_a"])
    assert not any("@" + DOMAIN in p for p in paras)


# --- Setup wizard --------------------------------------------------------------------------


def test_the_setup_wizard_has_the_optional_inbox_step(client, world):
    from community import setup

    step = setup.BY_KEY["inbox"]
    assert step.optional and "inbox" in step.features
    assert "inbox" not in setup.WORK_STEPS
    client.force_login(world["board"])
    page = client.get(reverse("setup_step", args=["inbox"])).content.decode()
    assert "Association inbox" in page
    # Owner 2026-12-04: the step's title carries no "(optional, later)".
    assert "(optional, later)" not in page.lower()
    assert setup.BY_KEY["inbox"].title == "Association inbox"
    assert 'name="feature__inbox"' in page
    assert "Keys and connections" in page
    assert "sudo" not in page and ".sh" not in page


# --- 0.70.0 security review S2: a new item in someone's name --------------------------------


def _new_request(client, email, world, **extra):
    return client.post(
        reverse("inbox_new_item", args=[email.pk]),
        {
            "kind": "request",
            "person": world["person_a"].pk,
            "lot": world["lot_a"].pk,
            "request_type": "general",
            "subject": "Fence",
            "description": "The fence is down.",
            **extra,
        },
    )


def test_s2_no_item_in_a_hand_linked_persons_name(client, world):
    from operations.models import OwnerRequest

    email = mail(sender="pat.work@else.example")
    inbox_ui.link_person(email, world["person_a"], world["manager"])
    client.force_login(world["manager"])
    page = client.get(reverse("inbox_new_item", args=[email.pk])).content.decode()
    assert 'data-testid="staff-filed-confirm"' in page
    before = OwnerRequest.objects.unscoped("t").count()
    _new_request(client, email, world)  # not confirmed: refused, nothing saved
    assert OwnerRequest.objects.unscoped("t").count() == before
    assert not InboxAction.objects.unscoped("t").filter(kind=InboxActionKind.NEW_ITEM).exists()
    _new_request(client, email, world, confirmed="1")  # confirmed: filed by staff, marked
    req = OwnerRequest.objects.unscoped("t").latest("pk")
    assert req.description.startswith(inbox_ui.STAFF_FILED)
    event = AuditEvent.objects.filter(action="inbox.new_item").latest("pk")
    assert event.metadata["staff_filed"] is True


def test_s2_no_item_for_a_person_the_email_is_not_matched_to(world):
    email = mail(sender="pat@owners.example", people=[world["person_a"]])
    with system_access("t"):
        other = Person.objects.get(user=world["owner_b"])
    with pytest.raises(inbox_ui.InboxUIError):
        inbox_ui.make_new_item(
            email,
            "request",
            world["board"],
            data={"person": other.pk, "lot": world["lot_b"].pk, "subject": "x", "description": "y"},
        )


def test_s2_an_unchecked_email_from_an_unknown_address_shows_not_checked(client, world):
    email = mail(
        sender="someone@else.example", auth=InboxAuth.NOT_CHECKED, people=[world["person_a"]]
    )
    client.force_login(world["board"])
    page = client.get(reverse("inbox_new_item", args=[email.pk])).content.decode()
    assert 'data-testid="not-checked"' in page
    _new_request(client, email, world)
    assert not InboxAction.objects.unscoped("t").filter(kind=InboxActionKind.NEW_ITEM).exists()


def test_s2_a_confirmed_sender_files_in_their_own_name(client, world):
    from operations.models import OwnerRequest

    email = mail(
        sender="pat@owners.example", auth=InboxAuth.NOT_CHECKED, people=[world["person_a"]]
    )  # not checked, but the address is already theirs
    client.force_login(world["board"])
    _new_request(client, email, world)
    req = OwnerRequest.objects.unscoped("t").latest("pk")
    assert not req.description.startswith(inbox_ui.STAFF_FILED)
    event = AuditEvent.objects.filter(action="inbox.new_item").latest("pk")
    assert event.metadata["staff_filed"] is False


def test_s2_another_owner_cannot_open_the_new_item_form(client, world):
    email = mail(sender="pat@owners.example", people=[world["person_a"]])
    client.force_login(world["owner_b"])
    assert client.get(reverse("inbox_new_item", args=[email.pk])).status_code in (403, 404)
    assert _new_request(client, email, world, confirmed="1").status_code in (403, 404)
