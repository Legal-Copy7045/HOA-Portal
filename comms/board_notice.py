"""Board notices kept until they have gone (catch-up #290).

``core.delayed.tell_board`` emails every board member about something that has just
happened (an approval waiting, a login suspended, a setting changed). It used to send in an
after-commit callback and only log a failure, so a mail service that was down, or a worker
that died after the commit, lost the email. Now the notice is a ``comms.BoardNotice`` row
made in the caller's transaction (it disappears with a rolled-back one), tried once the
transaction commits (``record``) and, until it goes, again every 15 minutes by
``comms.tasks.after_commit_sends`` (``sweep``), at most ``MAX_TRIES`` times within
``KEEP_TRYING``. One try at a time per notice (a row lock, skipped when another worker holds
it). The digest hold and the sends share the try's transaction, so a failed try leaves no
digest item behind and a retry never holds it twice; an address that already got the email
before a later address failed can get it again on the retry (a second email beats none).
When the last try fails, the failure is logged and audited (``comms.board_notice_failed``,
ids only). Once it has gone or been given up on, its words are cleared.
"""

from __future__ import annotations

import datetime
import logging

from django.db import transaction
from django.utils import timezone

from comms.models import BoardNotice

logger = logging.getLogger(__name__)

MAX_TRIES = 5
RETRY_AFTER = datetime.timedelta(minutes=10)  # the sweep leaves a fresh notice to its first try
KEEP_TRYING = datetime.timedelta(days=2)


def record(subject: str, body: str, *, link: str = "", area: str = "Approvals") -> BoardNotice:
    """Keep the notice in the caller's transaction, and try it once that commits."""
    notice = BoardNotice.objects.create(
        subject=subject[:200], body=body, link=link[:500], area=(area or "")[:60]
    )
    notice_id = notice.pk
    transaction.on_commit(lambda: run(notice_id))
    return notice


def _send(notice: BoardNotice) -> None:
    from comms.notify import mail_board
    from community.services import board_emails

    mail_board(
        board_emails(),
        subject=notice.subject,
        body=notice.body,
        area=notice.area,
        fail_silently=False,
    )


def run(notice_id: int, now=None) -> bool:
    """One try; True when this try sent it. Never raises."""
    now = now or timezone.now()
    try:
        with transaction.atomic():
            notice = (
                BoardNotice.objects.select_for_update(skip_locked=True)
                .filter(pk=notice_id, sent_at__isnull=True, given_up_at__isnull=True)
                .first()
            )
            if notice is None:
                return False
            _send(notice)
            BoardNotice.objects.filter(pk=notice.pk).update(
                sent_at=now, tries=notice.tries + 1, body="", link=""
            )
        return True
    except Exception as exc:
        logger.warning("comms.board_notice_try_failed", extra={"exc_type": type(exc).__name__})
    try:
        with transaction.atomic():
            notice = (
                BoardNotice.objects.select_for_update(skip_locked=True)
                .filter(pk=notice_id, sent_at__isnull=True, given_up_at__isnull=True)
                .first()
            )
            if notice is None:
                return False
            tries = notice.tries + 1
            if tries < MAX_TRIES:
                BoardNotice.objects.filter(pk=notice.pk).update(tries=tries)
                return False
            BoardNotice.objects.filter(pk=notice.pk).update(
                tries=tries, given_up_at=now, body="", link=""
            )
            _given_up(notice, tries)
    except Exception:
        logger.exception("comms.board_notice_not_recorded")
    return False


def _given_up(notice: BoardNotice, tries: int) -> None:
    from audit.services import record_event

    logger.error("comms.board_notice_failed", extra={"notice_id": notice.pk})
    record_event(
        "comms.board_notice_failed",
        actor=None,
        target=notice,
        outcome="failure",
        metadata={"notice_id": notice.pk, "tries": tries},
    )


def pending(now=None):
    """Notices not sent or given up on, older than ``RETRY_AFTER`` and newer than
    ``KEEP_TRYING``."""
    now = now or timezone.now()
    return BoardNotice.objects.filter(
        sent_at__isnull=True,
        given_up_at__isnull=True,
        created_at__lte=now - RETRY_AFTER,
        created_at__gte=now - KEEP_TRYING,
    ).order_by("created_at", "pk")


def expire(now=None) -> int:
    """Give up on notices older than ``KEEP_TRYING`` that never went (a worker down for
    days): their words are cleared and the failure audited."""
    now = now or timezone.now()
    gone = 0
    for notice_id in BoardNotice.objects.filter(
        sent_at__isnull=True, given_up_at__isnull=True, created_at__lt=now - KEEP_TRYING
    ).values_list("pk", flat=True):
        with transaction.atomic():
            notice = (
                BoardNotice.objects.select_for_update(skip_locked=True)
                .filter(pk=notice_id, sent_at__isnull=True, given_up_at__isnull=True)
                .first()
            )
            if notice is None:
                continue
            BoardNotice.objects.filter(pk=notice.pk).update(given_up_at=now, body="", link="")
            _given_up(notice, notice.tries)
            gone += 1
    return gone


def sweep(now=None) -> int:
    """Try every pending notice again; how many went."""
    sent = sum(1 for notice_id in pending(now).values_list("pk", flat=True) if run(notice_id))
    expire(now)
    return sent
