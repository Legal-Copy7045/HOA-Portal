"""Sends that follow a commit, kept until they are done (D-SENDREC).

Aikido PR 224: the voting notice email to owners without a login and the
statement mailed after a failed statement email ran in an after-commit
callback only. A worker that died between the commit and the send left a
home with neither. Now the send is an append-only ``AfterCommitSend`` made
in the same transaction as what it follows; it is tried right after the
commit (``record``) and, until one attempt succeeds, again every 15 minutes
by ``comms.tasks.after_commit_sends`` (``sweep``), at most ``MAX_TRIES``
times within ``KEEP_TRYING``. Each attempt is an ``AfterCommitSendAttempt``.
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

HANDLERS = {
    AfterCommitSend.VOTE_NOTICE: "governance.paper_voting.deliver_notice",
    AfterCommitSend.VOTE_LETTERS: "governance.paper_voting.deliver_letters",
    AfterCommitSend.STATEMENT_MAIL: "ledger.statement_email.deliver_mail_fallback",
    AfterCommitSend.VOTE_EXTENSION: "governance.window.deliver_extension",
}


def record(
    kind: str, *, target, lot_ids=(), period: str = "", earlier_at=None
) -> AfterCommitSend:
    """Keep the send in the caller's transaction, and try it once that commits."""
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
    transaction.on_commit(lambda: run(send_id))
    return send


def _handler(kind: str):
    module, name = HANDLERS[kind].rsplit(".", 1)
    return getattr(import_module(module), name)


def run(send_id: int) -> bool:
    """One attempt; True when this attempt did it. Never raises."""
    try:
        with transaction.atomic():
            lock("comms_after_commit_send", send_id)
            send = AfterCommitSend.objects.get(pk=send_id)
            tries = list(send.attempts.values_list("done", flat=True))
            if any(tries) or len(tries) >= MAX_TRIES:
                return False
            _handler(send.kind)(send)
            AfterCommitSendAttempt.objects.create(send=send, done=True)
        return True
    except Exception:
        logger.exception("comms.after_commit_send_attempt_failed")
    try:
        with transaction.atomic():
            lock("comms_after_commit_send", send_id)
            send = AfterCommitSend.objects.get(pk=send_id)
            tries = list(send.attempts.values_list("done", flat=True))
            if any(tries) or len(tries) >= MAX_TRIES:
                return False
            AfterCommitSendAttempt.objects.create(send=send, done=False)
            if len(tries) + 1 >= MAX_TRIES:
                logger.error("comms.after_commit_send_failed", extra={"kind": send.kind})
                record_event(
                    "comms.after_commit_send_failed",
                    actor=None,
                    target=send,
                    outcome="failure",
                    metadata={"kind": send.kind, "send_id": send.pk, "tries": MAX_TRIES},
                )
    except Exception:
        logger.exception("comms.after_commit_send_not_recorded")
    return False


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
        .filter(done=0, tries__lt=MAX_TRIES)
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
        .filter(done=0, tries__lt=MAX_TRIES)
        .order_by("created_at", "pk")
    )


def sweep(now=None) -> int:
    """Try every pending send again; how many were done."""
    return sum(1 for send_id in pending(now).values_list("pk", flat=True) if run(send_id))
