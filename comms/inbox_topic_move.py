"""Other email moved to a topic address (0.86.0, D186, owner 2026-12-08).

Mail to a topic address (``finance@``, ``arc@``...) from a sender the portal
does not know stays in "Other email" (it is no longer shown in the topic's
tab as well). A reviewer who sees every tab (board, manager) moves it to the
topic address it was sent to with one click: only an active topic address
that is really in the email's To or Cc header, read from the stored original
(no original kept: nothing to prove it, so no move), only while it waits in
the Inbox, once. It changes where it waits, nothing else: no person is
matched, no item made, no state changed. Audited with ids only
(``inbox.moved_to_topic``). An ARC reviewer's scope is unchanged: mail from
an unknown sender never reaches them, moved or not.
"""

from __future__ import annotations

from email import message_from_bytes
from email import policy as mail_policy
from email.utils import getaddresses

from django.db import connection, transaction
from django.db.models import Exists, OuterRef

from audit.services import record_event
from comms import inbox
from comms.models import (
    InboundEmail,
    InboxAction,
    InboxActionKind,
    InboxHold,
    InboxState,
    InboxTopicAddress,
)
from core import policy
from core.scoping import system_access

# The header is read from the start of the stored original only.
HEADER_BYTES = 64 * 1024
MAX_RECIPIENTS = 200
_LOCK = 86_182  # pg_advisory_xact_lock namespace (D186)


class TopicMoveError(ValueError):
    pass


def moved_actions():
    """Exists() of a move for the outer email (``OuterRef("pk")``)."""
    return InboxAction.objects.unscoped("topic move lookup").filter(
        email=OuterRef("pk"), kind=InboxActionKind.MOVE_TOPIC
    )


def moved_to(email: InboundEmail):
    with system_access("topic move of email"):
        action = (
            InboxAction.objects.filter(email=email, kind=InboxActionKind.MOVE_TOPIC)
            .select_related("topic")
            .first()
        )
    return action.topic if action else None


def to_and_cc(email: InboundEmail) -> list[str]:
    """The addresses in the stored original's To and Cc headers (lower case),
    or [] when the original is no longer kept or cannot be read."""
    from comms.inbox_receive import original_kept

    if not original_kept(email):
        return []
    try:
        with email.original.open("rb") as fh:
            head = fh.read(HEADER_BYTES)
    except Exception:  # a missing file: nothing to prove it
        return []
    for sep in (b"\r\n\r\n", b"\n\n"):
        if sep in head:
            head = head.split(sep, 1)[0] + sep
            break
    try:
        msg = message_from_bytes(head, policy=mail_policy.default)
        values = [str(v) for v in (msg.get_all("To") or []) + (msg.get_all("Cc") or [])]
        pairs = getaddresses(values)
    except Exception:  # a malformed header proves nothing
        return []
    out = []
    for _name, addr in pairs[:MAX_RECIPIENTS]:
        found = inbox.normalize_address(addr)
        if found and found not in out:
            out.append(found)
    return out


def choices(email: InboundEmail) -> list[InboxTopicAddress]:
    """Active topic addresses this waiting Other email may move to."""
    if email.hold != InboxHold.OTHER or inbox.current_state(email) != InboxState.INBOX:
        return []
    if moved_to(email) is not None:
        return []
    _local, _, domain = inbox.configured_reply_address().partition("@")
    if not domain:
        return []
    found = set(to_and_cc(email))
    topics = InboxTopicAddress.objects.filter(active=True)
    return [t for t in topics if f"{t.local_part}@{domain}".lower() in found]


def move(email: InboundEmail, actor, topic_id, *, request=None) -> InboxAction:
    """Move one waiting Other email to a topic address in its To or Cc."""
    from comms import inbox_ui

    policy.require(actor, "inbox.act")
    if not inbox_ui.sees_all(actor):
        raise TopicMoveError("Only the board and the manager sort Other email.")
    email = inbox_ui.email_for(actor, email.pk)  # 404 out of scope
    try:
        topic_id = int(topic_id)
    except (TypeError, ValueError):
        topic_id = 0
    topic = next((t for t in choices(email) if t.pk == topic_id), None)
    if topic is None:
        raise TopicMoveError(
            "It can move only to an active topic address it was sent to (in its To or Cc)."
        )
    with transaction.atomic(), system_access("topic move"):
        # Once: a second click, or two people at once, cannot move it again
        # (an advisory lock: the email row is append-only, never row-locked).
        with connection.cursor() as cur:
            cur.execute("SELECT pg_advisory_xact_lock(%s, %s)", [_LOCK, email.pk])
        if InboxAction.objects.filter(email=email, kind=InboxActionKind.MOVE_TOPIC).exists():
            raise TopicMoveError("It was already moved.")
        action = InboxAction.objects.create(
            email=email, kind=InboxActionKind.MOVE_TOPIC, actor=actor, topic=topic
        )
        record_event(
            "inbox.moved_to_topic",
            actor=actor,
            request=request,
            metadata={"email_id": email.pk, "topic_id": topic.pk},
        )
    return action


def not_moved(rows):
    return rows.exclude(Exists(moved_actions()))


def moved_into(rows, topic):
    return rows.filter(
        Exists(
            InboxAction.objects.unscoped("topic move lookup").filter(
                email=OuterRef("pk"), kind=InboxActionKind.MOVE_TOPIC, topic=topic
            )
        )
    )
