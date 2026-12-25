"""Sends that follow a commit, kept until they are done (D-SENDREC).

Aikido PR 224: the voting notice email to owners without a login and the
statement mailed after a failed statement email ran in an after-commit
callback only. A worker that died between the commit and the send left a
home with neither. Now the send is an append-only ``AfterCommitSend`` made
in the same transaction as what it follows; it is tried right after the
commit (``record``) and, until one attempt succeeds, again every 15 minutes
by ``comms.tasks.after_commit_sends`` (``sweep``), at most ``MAX_TRIES``
(``LONG_TRIES`` for some kinds) times within ``KEEP_TRYING``. Each attempt is an
``AfterCommitSendAttempt``.
One attempt at a time per send (an advisory lock), so a send is never done
twice by two workers; a worker that dies after sending but before recording
can repeat it once (a second email beats none). When the last try fails the
failure is logged and audited (``comms.after_commit_send_failed``, ids and
the kind only).

The handlers (``HANDLERS``) take the record and do the work; an exception
means "try again later".
"""

from __future__ import annotations

import datetime
import logging
from importlib import import_module

from django.db import transaction
from django.utils import timezone

from audit.services import record_event
from comms.models import AfterCommitSend, AfterCommitSendAttempt
from core.locks import lock

logger = logging.getLogger(__name__)

MAX_TRIES = 3
RETRY_AFTER = datetime.timedelta(minutes=10)  # the sweep leaves a fresh send to its first try
KEEP_TRYING = datetime.timedelta(days=2)
# About six hours of sweeps: a mail outage of an hour must not end a recovery that can't be
# finished until its alert has gone, and six leave most of its wait to stop one
# (stand-in SIR-6156).
LONG_TRIES = {
    AfterCommitSend.RECOVERY_STARTED: 24,
    # What someone waits for: approved minutes, a request sent back, a permit asked for.
    AfterCommitSend.MINUTES: 24,
    AfterCommitSend.ARC_CHANGES: 24,
    AfterCommitSend.ARC_PERMIT: 24,
}

HANDLERS = {
    AfterCommitSend.VOTE_NOTICE: "governance.paper_voting.deliver_notice",
    AfterCommitSend.VOTE_LETTERS: "governance.paper_voting.deliver_letters",
    AfterCommitSend.STATEMENT_MAIL: "ledger.statement_email.deliver_mail_fallback",
    AfterCommitSend.VOTE_EXTENSION: "governance.window.deliver_extension",
    AfterCommitSend.RECOVERY_STARTED: "accounts.recovery.deliver_started",
    AfterCommitSend.VOTE_LINKS: "governance.ballot_links.deliver",
    AfterCommitSend.ARC_CHANGES: "arc.notify.deliver_changes_requested",
    AfterCommitSend.ARC_PERMIT: "arc.notify.deliver_permit_requested",
    AfterCommitSend.MINUTES: "governance.live_minutes.deliver_minutes",
}


def record(
    kind: str, *, target, lot_ids=(), period: str = "", earlier_at=None, try_now: bool = True
) -> AfterCommitSend:
    """Keep the send in the caller's transaction, and try it once that commits.

    ``try_now=False`` leaves the first try to the sweep: for a send made by a handler
    running outside a transaction, whose immediate try would only fail (a send held for
    another send) or repeat a refusal of a moment ago (release 0.145 review SIR-502)."""
    if kind not in HANDLERS:
        raise ValueError(f"unknown after-commit send {kind!r}")
    send = AfterCommitSend.objects.create(
        kind=kind,
        target_type=target._meta.label_lower,
        target_id=target.pk,
        lot_ids=sorted({int(x) for x in lot_ids}),
        period=period,
        earlier_at=earlier_at,
    )
    send_id = send.pk
    if try_now:
        transaction.on_commit(lambda: run(send_id))
    return send


class NotYet(Exception):
    """Raised by a handler whose send must wait for another one still being tried (a
    voting extension for a home whose opening notice or letters are not settled yet). The
    attempt is not counted: the sweep tries again, until that other send is done or given
    up, within ``KEEP_TRYING`` (catch-up #325)."""


def _handler(kind: str):
    module, name = HANDLERS[kind].rsplit(".", 1)
    return getattr(import_module(module), name)


# Sends whose handler emails people run outside the attempt's transaction (catch-up #296): a
# handler that raised after some emails went would otherwise roll back the mail service's own
# delivery records for them (OutgoingEmail, EmailSendFailure), so bounces could not be matched.
# One attempt at a time still: a session-level advisory lock on the send. The others (letters,
# Paper mail batches) keep their transaction, so a failed try leaves no half-made batch.
OUTSIDE_TRANSACTION = frozenset(
    {
        AfterCommitSend.VOTE_NOTICE,
        AfterCommitSend.VOTE_EXTENSION,
        AfterCommitSend.RECOVERY_STARTED,
        AfterCommitSend.VOTE_LINKS,
        AfterCommitSend.ARC_CHANGES,
        AfterCommitSend.ARC_PERMIT,
        AfterCommitSend.MINUTES,
    }
)


def run(send_id: int) -> bool:
    """One attempt; True when this attempt did it. Never raises."""
    try:
        kind = AfterCommitSend.objects.values_list("kind", flat=True).get(pk=send_id)
    except Exception:
        logger.exception("comms.after_commit_send_attempt_failed")
        return False
    if kind in OUTSIDE_TRANSACTION:
        return _run_outside(send_id)
    return _run_inside(send_id)


def _run_inside(send_id: int) -> bool:
    """One attempt with the handler inside the attempt's transaction."""
    try:
        with transaction.atomic():
            lock("comms_after_commit_send", send_id)
            send = AfterCommitSend.objects.get(pk=send_id)
            tries = list(send.attempts.values_list("done", flat=True))
            if any(tries) or len(tries) >= max_tries(send.kind):
                return False
            _handler(send.kind)(send)
            AfterCommitSendAttempt.objects.create(send=send, done=True)
        return True
    except NotYet:
        return False
    except Exception:
        logger.exception("comms.after_commit_send_attempt_failed")
    try:
        with transaction.atomic():
            lock("comms_after_commit_send", send_id)
            send = AfterCommitSend.objects.get(pk=send_id)
            tries = list(send.attempts.values_list("done", flat=True))
            if any(tries) or len(tries) >= max_tries(send.kind):
                return False
            AfterCommitSendAttempt.objects.create(send=send, done=False)
            if len(tries) + 1 >= max_tries(send.kind):
                logger.error("comms.after_commit_send_failed", extra={"kind": send.kind})
                record_event(
                    "comms.after_commit_send_failed",
                    actor=None,
                    target=send,
                    outcome="failure",
                    metadata={"kind": send.kind, "send_id": send.pk, "tries": max_tries(send.kind)},
                )
    except Exception:
        logger.exception("comms.after_commit_send_not_recorded")
    return False


def max_tries(kind) -> int:
    return LONG_TRIES.get(kind, MAX_TRIES)


def _tries_left():
    from django.db.models import Q

    q = Q(tries__lt=MAX_TRIES)
    for kind, most in LONG_TRIES.items():
        q |= Q(kind=kind, tries__lt=most)
    return q


def _tries(send) -> list[bool]:
    return list(send.attempts.values_list("done", flat=True))


def _record_attempt(send_id: int, done: bool) -> None:
    """Record one attempt of a send run outside a transaction (and audit the last failure)."""
    with transaction.atomic():
        lock("comms_after_commit_send", send_id)
        send = AfterCommitSend.objects.get(pk=send_id)
        tries = _tries(send)
        AfterCommitSendAttempt.objects.create(send=send, done=done)
        if not done and len(tries) + 1 >= max_tries(send.kind):
            logger.error("comms.after_commit_send_failed", extra={"kind": send.kind})
            record_event(
                "comms.after_commit_send_failed",
                actor=None,
                target=send,
                outcome="failure",
                metadata={"kind": send.kind, "send_id": send.pk, "tries": max_tries(send.kind)},
            )


def _run_outside(send_id: int) -> bool:
    """One attempt of an emailing send, with no transaction around the handler (#296)."""
    from django.db import connection

    from core.locks import row_key, table_key

    if connection.in_atomic_block:  # called inside someone's transaction: keep the old way
        return _run_inside(send_id)
    key = [table_key("comms_after_commit_send"), row_key(send_id)]
    try:
        with connection.cursor() as cursor:
            cursor.execute("SELECT pg_try_advisory_lock(%s, %s)", key)
            if not cursor.fetchone()[0]:
                return False  # another worker is trying it now
    except Exception:
        logger.exception("comms.after_commit_send_attempt_failed")
        return False
    try:
        send = AfterCommitSend.objects.get(pk=send_id)
        tries = _tries(send)
        if any(tries) or len(tries) >= max_tries(send.kind):
            return False
        try:
            _handler(send.kind)(send)
            done = True
        except NotYet:
            return False  # waiting, not failing: no attempt is counted
        except Exception:
            logger.exception("comms.after_commit_send_attempt_failed")
            done = False
        try:
            _record_attempt(send_id, done)
        except Exception:
            logger.exception("comms.after_commit_send_not_recorded")
            return False
        return done
    except Exception:
        logger.exception("comms.after_commit_send_attempt_failed")
        return False
    finally:
        try:
            with connection.cursor() as cursor:
                cursor.execute("SELECT pg_advisory_unlock(%s, %s)", key)
        except Exception:
            logger.exception("comms.after_commit_send_unlock_failed")


def pending(now=None):
    """Sends not done, with tries left, older than ``RETRY_AFTER`` and newer
    than ``KEEP_TRYING``."""
    from django.db.models import Count, Q

    now = now or timezone.now()
    return (
        AfterCommitSend.objects.filter(
            created_at__lte=now - RETRY_AFTER, created_at__gte=now - KEEP_TRYING
        )
        .annotate(
            done=Count("attempts", filter=Q(attempts__done=True)),
            tries=Count("attempts"),
        )
        .filter(_tries_left(), done=0)
        .order_by("created_at", "pk")
    )


def still_trying(now=None):
    """Sends not done yet that may still be: tries left, within
    ``KEEP_TRYING``. A send done, or given up on, is not here."""
    from django.db.models import Count, Q

    now = now or timezone.now()
    return (
        AfterCommitSend.objects.filter(created_at__gte=now - KEEP_TRYING)
        .annotate(
            done=Count("attempts", filter=Q(attempts__done=True)),
            tries=Count("attempts"),
        )
        .filter(_tries_left(), done=0)
        .order_by("created_at", "pk")
    )


def sweep(now=None) -> int:
    """Try every pending send again; how many were done."""
    return sum(1 for send_id in pending(now).values_list("pk", flat=True) if run(send_id))
