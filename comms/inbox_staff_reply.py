"""A staff member's emailed reply on a thread (0.86.0, D185, owner 2026-12-08).

"A reply is a reply and should be seen by all": a board member's, manager's or
reviewer's reply to a thread email posts as their public reply, but only when
the receiving mail server confirmed the sender and the sender address is one
the portal knows for that very staff member (``comms.inbox_match``). Anything
else is held (``InboxHold.STAFF_CONFIRM``) for that staff member, and only
them, to confirm here in the portal: "Post as my reply", or "Not from me" (it
stays in the Inbox for others to sort, never in their name). It is kept from
everyone else only while they can still post it and for at most three days
(``RELEASE_AFTER``); then it is released to the board's Held replies, marked
as having waited for them (0.86.0 release review, B3). There is no
"internal note" choice: internal notes are written only in the portal's note
box (security review M1). Nothing here posts by itself.

Every check is made again at the moment of confirming: the staff member's
login, their scope, their staff access on the thread today (a former staff
member, or one on their own matter, cannot), and the email still waiting.
Audit: ids only (``inbox.staff_reply_confirmed`` / ``inbox.staff_reply_not_mine``).
"""

from __future__ import annotations

import datetime

from django.db import transaction
from django.db.models import Exists, OuterRef, Q
from django.http import Http404
from django.utils import timezone

from audit.services import record_event
from comms import inbox
from comms.models import (
    InboundEmail,
    InboxAction,
    InboxActionKind,
    InboxHold,
    InboxState,
)
from core import policy
from core.scoping import system_access

REASON_WORDS = {
    "not_checked": "The mail server could not confirm that it really came from you.",
    "unknown_sender": (
        "It came from an address the portal does not know for you (a different "
        "address, a look-alike, or a copy someone forwarded)."
    ),
    "rate_limit": "More than 20 emailed replies came from your address within an hour.",
    "shared_address": (
        "It came from an address that is shared with someone else, or that someone "
        "else added for you, so the portal cannot be sure it was you."
    ),
    "appeal_notice": (
        "It answers the notice of an appeal, which only the board got: check that the owner "
        "may read it before it goes on the request."
    ),
    "several_senders": "It names more than one sender, so the portal cannot be sure it was you.",
}


class StaffReplyError(ValueError):
    pass


# 0.86.0 release review (B3): a held reply is kept from everyone else only while
# its staff member could still post it, and for at most three days; then it is
# released to the board's Held replies, marked as having waited for them, to be
# sorted there (never posted as their reply).
RELEASE_AFTER = datetime.timedelta(days=3)


def person_of(email: InboundEmail):
    """The staff member the thread email (its reply code or message ID) was
    sent to: the only person who may confirm the reply."""
    with system_access("staff reply person"):
        if email.reply_code_id:
            return email.reply_code.person
        if email.outgoing_id:
            return email.outgoing.person
    return None


def _not_mine():
    return InboxAction.objects.filter(email=OuterRef("pk"), kind=InboxActionKind.STAFF_NOT_MINE)


def _waiting(now=None):
    """Held staff replies not yet answered ("Not from me" or posted) and
    younger than ``RELEASE_AFTER``."""
    since = (now or timezone.now()) - RELEASE_AFTER
    answered = InboxAction.objects.filter(
        email=OuterRef("pk"),
        kind__in=[InboxActionKind.STAFF_REPLY, InboxActionKind.STAFF_NOT_MINE],
    )
    return (
        InboundEmail.objects.unscoped("staff replies waiting")
        .filter(hold=InboxHold.STAFF_CONFIRM, imported_at__gt=since)
        .exclude(Exists(answered))
    )


def still_waiting_ids(now=None) -> set[int]:
    """The held replies still kept for their staff member alone: unanswered,
    under ``RELEASE_AFTER`` old, and the person it was sent to can still post
    on that thread as staff today (``inbox_match._staff_writer``: an active
    login, the item in their scope, not their own matter). The rest are
    released to the board's Held replies. Few rows (rate limited), each
    checked through the thread's own rules."""
    from comms import inbox_match

    with system_access("staff replies still waiting"):
        rows = list(_waiting(now).select_related("reply_code__person", "outgoing__person"))
        out = set()
        for email in rows:
            person = person_of(email)
            if inbox_match._staff_writer(email.subject_kind, email.subject_id, person):
                out.add(email.pk)
    return out


def held_for(user):
    """Emails held for ``user`` to confirm: waiting, held as a staff reply,
    sent to their own reply code or thread email, not marked "Not from me",
    and not yet released (``still_waiting_ids``)."""
    person_id = policy.roles_for(user).person_id
    if not person_id or not inbox.feature_on():
        return InboundEmail.objects.none()
    with system_access("staff replies held"):
        # The same person ``person_of`` names: the reply code's person first,
        # the outgoing email's only without a code (review L1).
        rows = (
            InboundEmail.objects.unscoped("staff replies held: theirs only")
            .filter(hold=InboxHold.STAFF_CONFIRM, pk__in=still_waiting_ids())
            .filter(
                Q(reply_code__person_id=person_id)
                | Q(reply_code__isnull=True, outgoing__person_id=person_id)
            )
            .exclude(Exists(_not_mine()))
        )
        return inbox.in_state(rows, InboxState.INBOX)


def held_email(pk: int, user) -> InboundEmail:
    """One held reply for ``user``; anything else is 404."""
    with system_access("staff reply held"):
        email = held_for(user).filter(pk=pk).first()
    if email is None:
        raise Http404
    return email


def thread_item(email: InboundEmail, user):
    """(kind, item) the reply is for, through ``user``'s own scoping; None
    when they are no longer staff on it (former staff, own matter, moved
    out of scope)."""
    from comms import inbox_match, threads

    kind, subject_id = email.subject_kind, email.subject_id
    if kind not in inbox_match.STAFF_REPLY_KINDS or not subject_id:
        return None
    try:
        obj = threads.subject_for(kind, subject_id, user)
    except Http404:
        return None
    if not threads.access(kind, obj, user).post_internal:
        return None
    return kind, obj


def reason(email: InboundEmail) -> str:
    from comms.inbox_receive import staff_hold_reason

    return staff_hold_reason(email, person_of(email))


def _lock(email_pk: int) -> None:
    """One decision per held reply: a double click, or confirm and "Not from
    me" at once, cannot both happen (review L2). An advisory lock: the email
    row is append-only and never row-locked."""
    from django.db import connection

    with connection.cursor() as cur:
        cur.execute("SELECT pg_advisory_xact_lock(%s, %s)", [_LOCK, email_pk])


_LOCK = 86_181  # pg_advisory_xact_lock namespace (D185)


def confirm(email: InboundEmail, actor, *, request=None):
    """The staff member confirms their own held reply: posted as their public
    reply, written with their powers like a reply typed on the page."""
    from comms import threads
    from comms.inbox_receive import _body

    email = held_email(email.pk, actor)
    if thread_item(email, actor) is None:
        raise StaffReplyError(
            "You can no longer post on this item as staff, so this reply cannot be "
            "posted. It is now in the board's Held replies in the Inbox, marked as "
            "having waited for you, where another board member can sort it (never as "
            "your reply)."
        )
    with transaction.atomic():
        _lock(email.pk)
        email = held_email(email.pk, actor)  # still waiting, inside the lock
        found = thread_item(email, actor)
        if found is None:
            raise StaffReplyError("You can no longer post on this item as staff.")
        kind, obj = found
        message = threads.post_from_email(
            kind,
            obj,
            author=actor,
            body=_body(email.text),
            inbound_email=email,
            added_by=actor,
            internal=False,
            request=request,
        )
        with system_access("staff reply confirmed"):
            InboxAction.objects.create(
                email=email,
                kind=InboxActionKind.STAFF_REPLY,
                actor=actor,
                state=InboxState.ON_THREAD,
                subject_kind=kind,
                subject_id=obj.pk,
                person=person_of(email),
                thread_message=message,
            )
        record_event(
            "inbox.staff_reply_confirmed",
            actor=actor,
            request=request,
            target=obj,
            metadata={
                "email_id": email.pk,
                "kind": kind,
                "object_id": obj.pk,
                "message_id": message.pk,
                "internal": False,
            },
        )
    return message


def not_mine(email: InboundEmail, actor, *, request=None) -> InboxAction:
    """ "Not from me": it stays in the Inbox (held) for others to sort or
    block; it leaves the staff member's My items. Never posted."""
    email = held_email(email.pk, actor)
    with transaction.atomic(), system_access("staff reply not mine"):
        _lock(email.pk)
        email = held_email(email.pk, actor)  # still waiting, inside the lock
        action = InboxAction.objects.create(
            email=email,
            kind=InboxActionKind.STAFF_NOT_MINE,
            actor=actor,
            subject_kind=email.subject_kind,
            subject_id=email.subject_id,
            person=person_of(email),
        )
        record_event(
            "inbox.staff_reply_not_mine",
            actor=actor,
            request=request,
            metadata={
                "email_id": email.pk,
                "kind": email.subject_kind,
                "object_id": email.subject_id,
            },
        )
    return action


def waits_for_its_staff_member(email: InboundEmail) -> bool:
    """A held staff reply still kept for its staff member (``still_waiting_ids``):
    nobody else adds it to a thread (``add_to_thread`` refuses). Once released
    (three days, or they can no longer post there) it is sorted like any held
    reply, never in their name."""
    if email.hold != InboxHold.STAFF_CONFIRM:
        return False
    return email.pk in still_waiting_ids()


def waited_for(email: InboundEmail) -> str:
    """The staff member a released held reply waited for ("" when it is not
    one): shown on the board's Held replies so nobody mistakes it for an
    ordinary email or posts it as theirs."""
    if email.hold != InboxHold.STAFF_CONFIRM or waits_for_its_staff_member(email):
        return ""
    with system_access("staff reply waited for"):
        if InboxAction.objects.filter(
            email=email, kind__in=[InboxActionKind.STAFF_REPLY, InboxActionKind.STAFF_NOT_MINE]
        ).exists():
            return ""
    person = person_of(email)
    return person.display_name if person is not None else "a staff member"


def my_items(user) -> list:
    """My items: the staff member's own held replies (one query)."""
    from django.urls import reverse

    from core.my_items import Item

    if not policy.can(user, "inbox.view"):
        return []
    with system_access("staff replies my items"):
        rows = list(held_for(user).values_list("pk", "subject", "imported_at")[:20])
    return [
        Item(
            area="Inbox",
            title="Your emailed reply waits for you to confirm",
            detail=(subject or "(no subject)")[:80],
            url=reverse("inbox_staff_reply", args=[pk]),
            tone="warning",
            due=timezone.localdate(imported_at),
        )
        for pk, subject, imported_at in rows
    ]
