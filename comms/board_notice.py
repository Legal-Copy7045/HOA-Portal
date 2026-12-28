"""Board notices kept until they have gone (catch-up #290).

``core.delayed.tell_board`` emails every board member about something that has just
happened (an approval waiting, a login suspended, a setting changed). It used to send in an
after-commit callback and only log a failure, so a mail service that was down, or a worker
that died after the commit, lost the email. Now the notice is a ``comms.BoardNotice`` row
made in the caller's transaction (it disappears with a rolled-back one), tried once the
transaction commits (``record``) and, until it goes, again by ``comms.tasks.after_commit_sends``
every 15 minutes (``sweep``), with a growing wait between tries (10, 20, 40 minutes...,
``MAX_TRIES`` tries, about a day in all; ``KEEP_TRYING`` at most).

A try claims the row (a short row-locked transaction sets ``claimed_until``, so two workers
never send the same notice), then sends outside any transaction, so the mail service's own
delivery records are kept whatever happens next (review SIR-003). The first try holds the
digest copies for members who chose a digest and keeps the remaining addresses in
``pending_to``; each address is sent on its own, and a retry sends only to the addresses that
failed, so one address the mail service refuses never stops the others or repeats their
email (review SIR-001). When the last try fails, the failure is logged and audited
(``comms.board_notice_failed``, ids only). Once it has gone or been given up on, its words and
addresses are cleared, and the row is deleted 30 days later (review SIR-005).

Catch-up #325 (CodeRabbit on 0.145): a retry sends only to addresses that still belong to a
board member (a seat that ended inside the retry window gets nothing more); the try renews
its claim before each address and writes its result only while the claim is still its own,
so a stalled mail service never lets a second worker send the same notice; a send the
backend accepted for no one counts as failed, unless the pre-launch hold or the elevation
guard held that address on purpose (then it is done, as for every other send); the digest
holds and the address list are kept together, all or nothing.
"""

from __future__ import annotations

import datetime
import logging

from django.db import transaction
from django.utils import timezone

from comms.models import BoardNotice

logger = logging.getLogger(__name__)

MAX_TRIES = 8
FIRST_WAIT = datetime.timedelta(minutes=10)  # then doubled after each failed try
CLAIM = datetime.timedelta(minutes=10)  # a try that died is taken up again after this
KEEP_TRYING = datetime.timedelta(days=2)
KEEP_ROWS = datetime.timedelta(days=30)


def record(
    subject: str,
    body: str,
    *,
    link: str = "",
    area: str = "Approvals",
    due=None,
    reminder: str = "",
) -> BoardNotice:
    """Keep the notice in the caller's transaction, and try it once that commits.
    ``due``: a day close by goes at once, also to a member who chose a digest.
    ``reminder``: a reminder's reference (``core.reminders.ref``): each try, and the digest,
    first asks whether it is still needed."""
    notice = BoardNotice.objects.create(
        subject=subject[:200],
        body=body,
        link=link[:500],
        area=(area or "")[:60],
        due_on=due,
        reminder=reminder,
        next_try_at=timezone.now() + FIRST_WAIT,
    )
    notice_id = notice.pk
    transaction.on_commit(lambda: run(notice_id, first=True))
    return notice


def _open():
    return BoardNotice.objects.filter(sent_at__isnull=True, given_up_at__isnull=True)


def _claim(notice_id: int, now, *, first: bool) -> BoardNotice | None:
    """Take the notice for one try, or None (done, someone else's try, or not due).
    The notice's ``claimed_until`` is this try's own mark (renewed by ``_renew``)."""
    from django.db.models import Q

    with transaction.atomic():
        rows = BoardNotice.objects.select_for_update(skip_locked=True).filter(
            pk=notice_id, sent_at__isnull=True, given_up_at__isnull=True
        )
        rows = rows.filter(Q(claimed_until__isnull=True) | Q(claimed_until__lt=now))
        if not first:
            rows = rows.filter(next_try_at__lte=now)
        notice = rows.first()
        if notice is None:
            return None
        notice.tries += 1
        notice.claimed_until = now + CLAIM
        BoardNotice.objects.filter(pk=notice.pk).update(
            tries=notice.tries, claimed_until=notice.claimed_until
        )
    return notice


def _ours(notice: BoardNotice):
    """The notice's row while this try still holds its claim."""
    return BoardNotice.objects.filter(pk=notice.pk, claimed_until=notice.claimed_until)


def _renew(notice: BoardNotice, pending: list[str]) -> bool:
    """Record who is still to be sent to and push this try's claim on before the next
    address; False when another try has taken the notice since (a send stalled past the
    claim)."""
    renewed = max(timezone.now() + CLAIM, notice.claimed_until + datetime.timedelta(microseconds=1))
    if not _ours(notice).update(claimed_until=renewed, pending_to=pending):
        return False
    notice.claimed_until = renewed
    return True


def _addresses(notice: BoardNotice) -> list[str]:
    """The addresses this try sends to: on the first try every board member's, less those
    who chose a digest (their copy is held now, once); afterwards those still to send to."""
    from comms.notify import hold_for_board_digest
    from community.services import board_emails

    if notice.pending_to is not None:
        # Only those still on the board: a seat that ended since the first try gets
        # nothing more (catch-up #325).
        current = {e.strip().lower() for e in board_emails() if e}
        return [a for a in notice.pending_to if isinstance(a, str) and a.strip().lower() in current]
    # The list is of one moment, and that moment is kept: who joins the board after it is
    # neither sent the notice nor told of a later try (#553).
    notice.addressed_at = timezone.now()
    emails = {e for e in board_emails(since=notice.addressed_at) if e}
    # The digest holds and the address list go together, or neither does (#325).
    with transaction.atomic():
        emails -= hold_for_board_digest(
            emails,
            subject=notice.subject,
            body=notice.body,
            area=notice.area,
            due=notice.due_on,
            reminder=notice.reminder,
        )
        to = sorted(emails)
        if not _ours(notice).update(pending_to=to, addressed_at=notice.addressed_at):
            raise LostClaim
    return to


class LostClaim(Exception):
    """Another try took the notice while this one was still sending."""


def _send_each(notice: BoardNotice, addresses: list[str]) -> list[str]:
    """Send to each address on its own; the addresses that failed."""
    from django.core.mail import send_mail

    from comms import mailhold
    from comms.notify import board_subject
    from community.services import board_emails
    from core.email import BOARD, mail_audience, mail_kind

    failed = []
    # Those it was for when its list was made, digest readers too (#543): someone who
    # joined the board since is not one of them (#523).
    audience = sorted({*board_emails(since=notice.addressed_at or notice.created_at), *addresses})
    with mail_kind(BOARD), mail_audience(audience):
        for n, address in enumerate(addresses):
            # Who is still to be sent to is kept with the claim, so a try that stops part
            # way never emails the ones already sent (stand-in SIR-504).
            if not _renew(notice, failed + addresses[n:]):
                raise LostClaim
            try:
                sent = send_mail(
                    board_subject(notice.subject), notice.body, None, [address], fail_silently=False
                )
            except Exception as exc:
                logger.warning(
                    "comms.board_notice_address_failed", extra={"exc_type": type(exc).__name__}
                )
                failed.append(address)
                continue
            if sent:
                continue
            if mailhold.held_on_purpose(address):
                logger.info("comms.board_notice_address_held")
            else:  # accepted for no one, with no reason given: tried again (#325)
                logger.warning("comms.board_notice_address_not_accepted")
                failed.append(address)
    return failed


CLEARED = {
    "subject": "",
    "body": "",
    "link": "",
    "reminder": "",
    "pending_to": None,
    "claimed_until": None,
}


def run(notice_id: int, now=None, *, first: bool = False) -> bool:
    """One try; True when the notice has now gone to every address. Never raises."""
    now = now or timezone.now()
    wanted = True
    try:
        notice = _claim(notice_id, now, first=first)
    except Exception:
        logger.exception("comms.board_notice_not_claimed")
        return False
    if notice is None:
        return False
    try:
        from core import reminders

        # A reminder of something done since is finished without another email.
        wanted = reminders.still(notice.reminder)
        if not wanted:
            logger.info("comms.board_notice_not_needed")
        failed = _send_each(notice, _addresses(notice)) if wanted else []
    except LostClaim:
        logger.warning("comms.board_notice_claim_lost")
        return False
    except Exception as exc:  # board_emails or the digest hold failed: all still to do
        logger.warning("comms.board_notice_try_failed", extra={"exc_type": type(exc).__name__})
        failed = None
    try:
        with transaction.atomic():
            # Written only while the claim is still this try's own (#325).
            if failed == []:
                closed = _ours(notice).update(sent_at=timezone.now(), **CLEARED)
                return bool(closed and wanted)  # one nobody needed any more didn't go
            if notice.tries >= MAX_TRIES:
                if _ours(notice).update(given_up_at=now, **CLEARED):
                    _given_up(notice, notice.tries)
                return False
            changes = {
                "claimed_until": None,
                "next_try_at": now + FIRST_WAIT * 2 ** (notice.tries - 1),
            }
            if failed is not None:
                changes["pending_to"] = failed
            _ours(notice).update(**changes)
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
    """Notices not sent or given up on whose next try is due, newer than ``KEEP_TRYING``."""
    now = now or timezone.now()
    return (
        _open()
        .filter(next_try_at__lte=now, created_at__gte=now - KEEP_TRYING)
        .order_by("next_try_at", "pk")
    )


def expire(now=None) -> int:
    """Give up on notices older than ``KEEP_TRYING`` that never went (a worker down for
    days), and delete finished rows older than ``KEEP_ROWS``."""
    now = now or timezone.now()
    gone = 0
    for notice_id in _open().filter(created_at__lt=now - KEEP_TRYING).values_list("pk", flat=True):
        with transaction.atomic():
            notice = (
                BoardNotice.objects.select_for_update(skip_locked=True)
                .filter(pk=notice_id, sent_at__isnull=True, given_up_at__isnull=True)
                .first()
            )
            if notice is None:
                continue
            BoardNotice.objects.filter(pk=notice.pk).update(given_up_at=now, **CLEARED)
            _given_up(notice, notice.tries)
            gone += 1
    BoardNotice.objects.filter(created_at__lt=now - KEEP_ROWS).exclude(
        sent_at__isnull=True, given_up_at__isnull=True
    ).delete()
    return gone


def sweep(now=None) -> int:
    """Try every due notice again; how many went."""
    sent = sum(1 for notice_id in pending(now).values_list("pk", flat=True) if run(notice_id, now))
    expire(now)
    return sent
