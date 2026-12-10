"""Junk in Filed (0.71.0, owner report 2026-12-04): bulk and marketing mail
filed automatically at import, and "Other email" filed by hand, can be
deleted and its sender blocked from Filed; a record never can
(docs/claude/inbox.md, "Deletable")."""

from __future__ import annotations

import pytest
from django.urls import reverse
from django.utils import timezone

from audit.models import AuditEvent
from comms import inbox_ui
from comms.inbox import current_state
from comms.models import (
    InboundEmail,
    InboxAction,
    InboxActionKind,
    InboxBlockedSender,
    InboxHold,
    InboxNoise,
    InboxState,
)
from comms.tests import test_inbox_ui as _ui
from community.models import ContactMethod
from core.scoping import system_access

pytestmark = pytest.mark.django_db

# The Inbox pages' world and helpers (fixtures shared by assignment).
inbox_on = _ui.inbox_on
world = _ui.world
mail = _ui.mail
_person = _ui._person
DOMAIN = _ui.DOMAIN

_n = iter(range(1, 10_000))


def bulk(*, sender="deals@shop.example", subject="Big winter sale", noise=InboxNoise.AUTO_REPLY):
    """Mail as the importer keeps noise: filed at import, not held."""
    n = next(_n)
    return InboundEmail.objects.create(
        dedupe=f"bulk{n}",
        message_id=f"<bulk{n}@x>",
        sender_address=sender,
        sender_name="Shop",
        sender_hash=f"bh{n}",
        to_address=f"board@{DOMAIN}",
        topic_kind="general",
        subject=subject,
        text="Everything must go",
        received_at=timezone.now(),
        state=InboxState.FILED,
        hold=InboxHold.NONE,
        noise=noise,
    )


def deleted(email) -> bool:
    return current_state(email) == InboxState.JUNK_DELETED


def detail(client, email) -> str:
    return client.get(reverse("inbox_email", args=[email.pk])).content.decode()


# --- Delete is allowed for junk ------------------------------------------------------------


def test_bulk_mail_filed_at_import_shows_as_bulk_and_can_be_deleted(client, world):
    email = bulk()
    client.force_login(world["board"])
    page = client.get(reverse("inbox") + "?view=filed").content.decode()
    assert "Big winter sale" in page and inbox_ui.BULK_LABEL in page
    body = detail(client, email)
    assert 'data-testid="inbox-delete"' in body and "Block sender" in body
    assert 'data-testid="inbox-block-and-delete"' in body
    # Confirmed before deleting, on the button's form.
    assert 'data-confirm="Delete this email?' in body
    # Not labelled as if a person wrote to General.
    assert ">General<" not in body
    response = client.post(reverse("inbox_delete", args=[email.pk]))
    assert response.status_code == 302 and response["Location"].endswith("?view=filed")
    assert deleted(email)
    assert client.get(reverse("inbox_email", args=[email.pk])).status_code == 404
    assert "Big winter sale" not in client.get(reverse("inbox") + "?view=filed").content.decode()
    event = AuditEvent.objects.get(action="inbox.junk_deleted")
    assert "shop" not in str(event.metadata) and "winter" not in str(event.metadata).lower()


def test_bounces_filed_at_import_are_deletable_by_the_manager(world):
    email = bulk(sender="mailer-daemon@mx.example", noise=InboxNoise.BOUNCE)
    assert inbox_ui.is_deletable(email)
    inbox_ui.delete_junk(email, world["manager"])
    assert deleted(email)


def test_other_email_then_filed_can_still_be_deleted(client, world):
    email = mail(subject="Cheap pills")
    inbox_ui.file_email(email, world["board"])
    assert current_state(email) == InboxState.FILED
    assert inbox_ui.is_deletable(email)
    client.force_login(world["manager"])
    assert 'data-testid="inbox-delete"' in detail(client, email)
    client.post(reverse("inbox_delete", args=[email.pk]))
    assert deleted(email)


# --- A record is never deletable -----------------------------------------------------------


def test_mail_on_a_thread_is_never_deletable(world):
    email = bulk()
    InboxAction.objects.create(
        email=email,
        kind=InboxActionKind.ADD_TO_ITEM,
        actor=world["board"],
        state=InboxState.ON_THREAD,
        subject_kind="request",
        subject_id=1,
    )
    assert not inbox_ui.is_deletable(email)
    with pytest.raises(inbox_ui.InboxUIError):
        inbox_ui.delete_junk(email, world["board"])


@pytest.mark.parametrize(
    "kind",
    [
        InboxActionKind.NEW_ITEM,
        InboxActionKind.LINK_PERSON,
        InboxActionKind.CONFIRM_ADD,
        InboxActionKind.ADD_TO_ITEM,
    ],
)
def test_filed_mail_that_is_part_of_an_item_is_never_deletable(client, world, kind):
    email = mail(subject="Fence question")
    InboxAction.objects.create(
        email=email, kind=kind, actor=world["board"], subject_kind="request", subject_id=1
    )
    inbox_ui.file_email(email, world["board"])
    assert current_state(email) == InboxState.FILED
    assert not inbox_ui.is_deletable(email)
    client.force_login(world["board"])
    body = detail(client, email)
    assert 'data-testid="inbox-delete"' not in body
    assert 'data-testid="inbox-block-and-delete"' not in body
    client.post(reverse("inbox_delete", args=[email.pk]))
    client.post(reverse("inbox_block", args=[email.pk]), {"scope": "address", "and_delete": "1"})
    assert not deleted(email)
    assert not InboxBlockedSender.objects.exists()


def test_mail_from_a_known_person_is_never_deletable(client, world):
    email = bulk(sender="pat@owners.example", subject="Out of office")
    assert not inbox_ui.is_deletable(email)
    client.force_login(world["board"])
    assert 'data-testid="inbox-delete"' not in detail(client, email)
    client.post(reverse("inbox_delete", args=[email.pk]))
    assert not deleted(email)
    # Known after import: a contact method added later makes it a record.
    later = mail(sender="pat.home@else.example")
    inbox_ui.file_email(later, world["board"])
    assert inbox_ui.is_deletable(later)
    with system_access("t"):
        ContactMethod.objects.create(
            person=_person(world["owner_a"]), kind="email", value="pat.home@else.example"
        )
    assert not inbox_ui.is_deletable(later)


def test_filed_topic_or_held_mail_is_never_deletable(world):
    topic_mail = mail(topic=world["finance"], hold=InboxHold.TOPIC)
    held = mail(hold=InboxHold.UNKNOWN_SENDER)
    for email in (topic_mail, held):
        inbox_ui.file_email(email, world["board"])
        assert not inbox_ui.is_deletable(email)


# --- Who: owners, auditors and ARC reviewers never ------------------------------------------


def test_owners_auditors_and_arc_reviewers_never_delete_or_block(client, world):
    email = bulk()
    for who, codes in (
        ("owner_a", (403, 404)),
        ("auditor", (403,)),
        ("arc", (403, 404)),
    ):
        client.force_login(world[who])
        assert client.post(reverse("inbox_delete", args=[email.pk])).status_code in codes, who
        response = client.post(
            reverse("inbox_block", args=[email.pk]), {"scope": "address", "and_delete": "1"}
        )
        assert response.status_code in codes, who
        filed = client.get(reverse("inbox") + "?view=junk").status_code
        # Owners never reach the Inbox; the auditor reads Filed; ARC reviewers
        # have no Filed tab (404).
        assert filed == {"owner_a": 403, "auditor": 200, "arc": 404}[who], who
    assert not deleted(email) and not InboxBlockedSender.objects.exists()
    # The auditor reads Filed but sees no Delete or Block.
    client.force_login(world["auditor"])
    body = detail(client, email)
    assert 'data-testid="inbox-delete"' not in body and "Block sender" not in body
    # ARC reviewers: general mail is out of scope (404).
    client.force_login(world["arc"])
    assert client.get(reverse("inbox_email", args=[email.pk])).status_code == 404


# --- Block from Filed; block and delete ------------------------------------------------------


def test_block_sender_from_filed_keeps_the_email(client, world):
    email = bulk()
    client.force_login(world["manager"])
    response = client.post(reverse("inbox_block", args=[email.pk]), {"scope": "domain"})
    assert response["Location"].endswith("?view=filed")
    block = InboxBlockedSender.objects.get()
    assert block.value == "@shop.example" and block.is_domain
    assert current_state(email) == InboxState.FILED  # blocking never deletes
    event = AuditEvent.objects.get(action="inbox.blocked")
    assert "shop" not in str(event.metadata)


def test_block_is_offered_on_a_filed_record_but_never_deletes_it(client, world):
    from operations.models import Vendor

    record = mail(subject="Invoice", sender="billing@else.example")
    InboxAction.objects.create(
        email=record, kind=InboxActionKind.NEW_ITEM, actor=world["board"], subject_kind="request"
    )
    inbox_ui.file_email(record, world["board"])
    client.force_login(world["board"])
    body = detail(client, record)
    assert "Block sender" in body and 'data-testid="inbox-block-and-delete"' not in body
    client.post(reverse("inbox_block", args=[record.pk]), {"scope": "address"})
    assert InboxBlockedSender.objects.filter(value="billing@else.example").exists()
    assert current_state(record) == InboxState.FILED
    # Known people and vendors are still refused (part 1's rule).
    Vendor.objects.create(name="Mowers Inc", email="jobs@mowers.example")
    vendor_mail = bulk(sender="jobs@mowers.example")
    client.post(
        reverse("inbox_block", args=[vendor_mail.pk]), {"scope": "address", "and_delete": "1"}
    )
    assert not InboxBlockedSender.objects.filter(value="jobs@mowers.example").exists()
    assert not deleted(vendor_mail)  # all or nothing


def test_block_and_delete_in_one_step(client, world):
    email = bulk(subject="Flash deal")
    client.force_login(world["board"])
    response = client.post(
        reverse("inbox_block", args=[email.pk]), {"scope": "address", "and_delete": "1"}
    )
    assert response["Location"].endswith("?view=filed")
    assert InboxBlockedSender.objects.filter(value="deals@shop.example").exists()
    assert deleted(email)
    for action in ("inbox.blocked", "inbox.junk_deleted"):
        meta = str(AuditEvent.objects.get(action=action).metadata)
        assert "shop" not in meta and "deals" not in meta and "Flash" not in meta
    meta = AuditEvent.objects.get(action="inbox.junk_deleted").metadata
    assert set(meta) <= {"email_id", "sender_hash"}


def test_block_and_delete_on_other_email_waiting(client, world):
    email = mail(sender="win@prize.example")
    client.force_login(world["board"])
    response = client.post(
        reverse("inbox_block", args=[email.pk]), {"scope": "address", "and_delete": "1"}
    )
    assert response["Location"].endswith("?view=unsorted")
    assert deleted(email) and InboxBlockedSender.objects.exists()


# --- Filed can be narrowed to bulk -----------------------------------------------------------


def test_filed_can_be_filtered_to_bulk(client, world):
    bulk(subject="Weekly coupons")
    by_hand = mail(subject="Thanks for the meeting")
    inbox_ui.file_email(by_hand, world["board"])
    client.force_login(world["board"])
    everything = client.get(reverse("inbox") + "?view=filed").content.decode()
    assert "Weekly coupons" in everything and "Thanks for the meeting" in everything
    assert 'data-testid="inbox-view-junk"' in everything  # D200: Junk under More
    only = client.get(reverse("inbox") + "?view=junk").content.decode()
    assert "Weekly coupons" in only and "Thanks for the meeting" not in only
    assert only.count('data-testid="inbox-bulk"') == 1
    # "bulk" means nothing to Show: everything waiting in Not yet sorted shows.
    other = client.get(reverse("inbox") + "?view=unsorted&show=bulk")
    assert other.status_code == 200
