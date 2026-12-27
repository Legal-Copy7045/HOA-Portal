"""After a restore from a backup: hold the jobs that charge or chase people
until the portal knows what was paid since the backup (review 2026-12-25).

A restore puts the database back to the backup's moment. The payment service
still holds every payment made since, and the restored portal has forgotten
them: without this, the hourly automatic payments would charge a month again
and the reminders and late fees would chase owners who had paid.

* ``restore-portal.sh`` runs ``manage.py mark_restored --backup <stamp>``
  once the backup is loaded. The mark is an audit event (the audit log is the
  one record a restore itself adds to), so no setting can be left behind.
* While the mark is open, ``pending()`` is true: automatic payments charge
  nothing new (``payments.autopay_pause``), the people-facing scheduled jobs
  are skipped (``core.environment.paused``), late fees and interest are not
  posted, and unfinished sends from the backup are not queued again.
* Every 15 minutes ``payments.restore_catchup`` asks the payment service for
  the payments made since the backup. When the portal has them all, it
  resumes the jobs by itself and tells the board in one line. When some are
  missing it tells the board which, and the jobs wait until a sysadmin
  presses "Resume automatic jobs" on Restore from a backup.

No personal data: the events carry the backup's time stamp and counts only.
"""

from __future__ import annotations

import datetime
import logging
from dataclasses import dataclass

from core import request_cache

logger = logging.getLogger(__name__)

MARKED = "system.restore_marked"
RESUMED = "system.restore_jobs_resumed"
MISSING_TOLD = "system.restore_payments_missing"
WAITING_TOLD = "system.restore_check_waiting"

# The jobs held, as the banner and the board's email name them.
HELD_WORDS = (
    "automatic payments, payment reminders, late fees and interest, statements and "
    "most other scheduled emails to owners"
)


@dataclass(frozen=True)
class Mark:
    backup: str  # the backup's stamp, e.g. 2026-12-24T0715Z
    restored_at: datetime.datetime
    event_id: int

    @property
    def backup_at(self) -> datetime.datetime | None:
        from core.backup_points import stamp_time

        return stamp_time(self.backup)


def _latest() -> Mark | None:
    from audit.models import AuditEvent

    event = AuditEvent.objects.filter(action__in=(MARKED, RESUMED)).order_by("-id").first()
    if event is None or event.action != MARKED:
        return None
    return Mark(
        backup=str((event.metadata or {}).get("backup") or ""),
        restored_at=event.occurred_at,
        event_id=event.pk,
    )


def pending_now() -> Mark | None:
    """The open mark, read from the database (for a run already under way)."""
    return _latest()


def pending() -> Mark | None:
    """The open mark of a restore whose catch-up has not finished, or None."""
    return request_cache.remember("core.restored", pending_now)


def holding() -> bool:
    """True while the jobs that charge or chase people must not run."""
    try:
        return pending() is not None
    except Exception:  # unreadable (a migration pending): hold
        logger.exception("restored.unreadable")
        return True


def holding_now() -> bool:
    try:
        return pending_now() is not None
    except Exception:
        return True


def mark(backup: str) -> None:
    """Called by the restore once the backup is loaded (``mark_restored``)."""
    from audit.services import record_event
    from core.backup_points import STAMP_RE

    backup = backup if STAMP_RE.fullmatch(backup or "") else ""
    record_event(MARKED, actor=None, metadata={"backup": backup})


def missing_told(mark_: Mark) -> bool:
    """Whether the board was already told which payments are missing."""
    from audit.models import AuditEvent

    return AuditEvent.objects.filter(action=MISSING_TOLD, id__gt=mark_.event_id).exists()


def waiting_told(mark_: Mark) -> bool:
    """Whether the board was already told that the check gets no answer."""
    from audit.models import AuditEvent

    return AuditEvent.objects.filter(action=WAITING_TOLD, id__gt=mark_.event_id).exists()


def note_waiting(mark_: Mark) -> None:
    from audit.services import record_event

    record_event(WAITING_TOLD, actor=None, metadata={"backup": mark_.backup})


def note_missing(mark_: Mark, count: int) -> None:
    from audit.services import record_event

    record_event(MISSING_TOLD, actor=None, metadata={"backup": mark_.backup, "missing": count})


def resume(*, actor=None, request=None, missing: int | None = 0) -> bool:
    """Lift the hold. ``actor`` None: the portal itself, once it has every
    payment made since the backup; a sysadmin otherwise (the caller checks
    the permission). ``missing`` None: it could not be asked. False when nothing was held."""
    from audit.services import record_event

    current = pending_now()
    if current is None:
        return False
    record_event(
        RESUMED,
        actor=actor,
        request=request,
        metadata={"backup": current.backup, "missing": missing, "by_person": actor is not None},
    )
    return True


def posted_while_held(mark_: Mark) -> list[tuple[int, int]]:
    """The months whose charge was posted since the restore: their statements
    were queued once, while the hold was on, so they are queued again. (Not a
    first owner's own month, posted by itself: that never queues any.)"""
    from audit.models import AuditEvent

    months = set()
    events = AuditEvent.objects.filter(action="ledger.assessments_posted", id__gt=mark_.event_id)
    for data in events.values_list("metadata", flat=True):
        if data.get("lots") == data.get("prorated") == 1:
            continue
        year, month = data["period"].split("-")
        months.add((int(year), int(month)))
    return sorted(months)


def may_have_gone(year: int, month: int) -> bool:
    """Whether the month's statements may have gone out before the last restore: its charge
    was posted again since, and could have been posted before the portal was restored
    (#808): a month that had begun, or the next one too where the board posts by hand.
    The portal can't know: the backup is from before them."""
    from django.utils import timezone

    from audit.models import AuditEvent
    from community.rules import rule

    event = AuditEvent.objects.filter(action=MARKED).order_by("-id").first()
    if event is None:
        return False
    last = timezone.localdate(event.occurred_at)
    if not rule("dues.auto_post"):
        last += datetime.timedelta(days=31)
    if datetime.date(year, month, 1) > last:
        return False
    return (year, month) in posted_while_held(Mark("", event.occurred_at, event.pk))


def when_text(mark_: Mark) -> str:
    """The backup's day and time in community time, for a person."""
    from django.utils import timezone

    at = mark_.backup_at
    if at is None:
        return "an earlier time"
    local = timezone.localtime(at)
    return f"{local:%B} {local.day}, {local.year} at {local:%I:%M %p}".replace(" 0", " ")
