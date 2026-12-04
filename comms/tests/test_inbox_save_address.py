"""Saving an emailed address for a person (D-INBOX-ADDRESS, owner 2026-12-04): one
board member or the manager with a fresh passkey or authenticator check,
never for their own household; the person is emailed at the addresses
already on file, the board is told, and for 30 days emails from that
address on a thread show who added it."""

from __future__ import annotations

import datetime

import pytest
from django.core import mail as django_mail
from django.core.exceptions import PermissionDenied
from django.test import RequestFactory
from django.urls import reverse
from django.utils import timezone

from audit.models import AuditEvent
from comms import inbox_ui, threads
from comms.models import InboundEmail, InboxAction, InboxActionKind, ThreadMessage
from comms.tests import test_inbox_ui as _ui
from community.models import ContactMethod
from community.tests.factories import make_member
from core.scoping import system_access

pytestmark = pytest.mark.django_db

inbox_on = _ui.inbox_on
world = _ui.world
mail = _ui.mail
fresh = _ui.fresh
_person = _ui._person

NEW = "pat.work@else.example"


def saved(value=NEW) -> bool:
    with system_access("t"):
        return ContactMethod.objects.filter(value=value).exists()


def post_save(client, email, person):
    return client.post(
        reverse("inbox_link", args=[email.pk]), {"person": person.pk, "save_address": "1"}
    )


def test_one_board_member_saves_it_and_the_person_and_board_are_told(
    client, world, django_capture_on_commit_callbacks
):
    email = mail(sender=NEW)
    client.force_login(world["board"])
    fresh(client)
    django_mail.outbox = []
    with django_capture_on_commit_callbacks(execute=True):
        post_save(client, email, world["person_a"])
    assert saved()
    to_person = [m for m in django_mail.outbox if "added to your account" in m.subject]
    # Emailed at the existing address only, never the new one; masked.
    recipients = {m.to[0] for m in to_person}
    assert "pat@owners.example" in recipients and NEW not in recipients
    from comms.inbox import known_addresses

    assert recipients == known_addresses(world["person_a"]) - {NEW}
    assert NEW not in to_person[0].body and "p***@e***.example" in to_person[0].body
    assert "If it isn't yours, tell the board" in to_person[0].body
    # The board is told (every board member).
    board_mail = [m for m in django_mail.outbox if "emailed address was saved" in m.subject]
    told = {m.to[0] for m in board_mail}
    assert world["board"].email in told and world["board2"].email in told
    assert all(NEW not in m.body for m in board_mail)
    event = AuditEvent.objects.get(action="inbox.address_saved")
    assert set(event.metadata) == {"email_id", "person_id", "address_hash", "action_id"}
    assert "else.example" not in str(event.metadata)


def test_without_a_fresh_check_the_service_refuses(world):
    email = mail(sender=NEW)
    request = RequestFactory().post("/")
    request.user = world["board"]
    request.session = {}
    with pytest.raises(PermissionDenied):
        inbox_ui.save_address(email, world["person_a"], world["board"], request=request)
    assert not saved()


def test_never_for_ones_own_household(client, world):
    neighbour_board = make_member(board=True, lots=[world["lot_a"]])
    email = mail(sender=NEW)
    client.force_login(neighbour_board)
    fresh(client)
    post_save(client, email, world["person_a"])
    assert not saved()
    with pytest.raises(inbox_ui.InboxUIError):
        inbox_ui.save_address(email, world["person_a"], neighbour_board)
    assert not saved()
    # Their own record too.
    own = mail(sender="me.too@else.example")
    with pytest.raises(inbox_ui.InboxUIError):
        inbox_ui.save_address(own, _person(neighbour_board), neighbour_board)


@pytest.mark.parametrize("who", ["owner_a", "owner_b", "auditor", "arc"])
def test_owners_auditors_and_reviewers_never_save(client, world, who):
    email = mail(sender=NEW)
    client.force_login(world[who])
    fresh(client)
    assert post_save(client, email, world["person_a"]).status_code in (403, 404)
    with pytest.raises(PermissionDenied):
        inbox_ui.save_address(email, world["person_a"], world[who])
    assert not saved()
    assert not InboxAction.objects.unscoped("t").filter(kind=InboxActionKind.SAVE_ADDRESS)


def test_an_address_already_theirs_is_refused(world):
    email = mail(sender="pat@owners.example")
    with pytest.raises(inbox_ui.InboxUIError):
        inbox_ui.save_address(email, world["person_a"], world["manager"])


def test_the_link_panel_says_linking_needs_nobody_else(client, world):
    email = mail(sender=NEW)
    client.force_login(world["manager"])
    page = client.get(reverse("inbox_email", args=[email.pk])).content.decode()
    assert "future emails from it go on their requests as them" in page
    assert "Linking needs nobody else" in page
    assert "second board member" not in page


def _landed(email, at, author):
    return ThreadMessage.objects.create(
        subject_kind="request",
        subject_id=1,
        author=author,
        body="Thanks",
        inbound_email=email,
        created_at=at,
    )


def test_emails_from_the_address_show_who_added_it_for_30_days(world):
    first = mail(sender=NEW)
    inbox_ui.save_address(first, world["person_a"], world["manager"])
    # The importer gives every email from one address the same keyed hash.
    same = InboundEmail.objects.create(
        dedupe="same-hash",
        message_id="<same@x>",
        sender_address=NEW,
        sender_hash=first.sender_hash,
        received_at=timezone.now(),
        state="on_thread",
    )
    owner = world["owner_a"]
    acc = threads.Access(read=True, read_internal=True)
    now = timezone.now()
    note = threads.byline(_landed(same, now, owner), world["board"], acc)["address_added"]
    assert note.startswith("Address added by ") and " on " in note
    after = _landed(same, now + datetime.timedelta(days=31), owner)
    assert threads.byline(after, world["board"], acc)["address_added"] == ""
    # The owner side never sees it.
    owner_side = threads.Access(read=True)
    assert threads.byline(_landed(same, now, owner), owner, owner_side)["address_added"] == ""
