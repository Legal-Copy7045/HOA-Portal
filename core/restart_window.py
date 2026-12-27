"""The restart window: when the portal and the server may restart by themselves
(D-JOB-TIMES, owner 2026-12-26: "allows the sysadmin to set the restart window and the
application restart if there's a need for it").

* **No scheduled job falls in it**: saving a window with a job in it, or moving a job (or
  the backup) into it, is refused with the job's name. So nothing planned meets a restart.
* **What waits for it**: "in the next restart window" on the restart pages and on Install,
  and the weekly update of the server's own software (the server's agent reads this row).
* **When a restart is needed** (off until a sysadmin turns it on): the server waits for one
  after its security updates, or a background job has hung. Then the portal asks for it in
  the window by itself: once a night, never while a server task runs, a live meeting is on
  or someone used the portal in the last ten minutes.
* **Any restart, at any time**, first lets the jobs that are running finish
  (``drain_seconds``, infra/poc/lib.sh ``drain_worker``).
"""

from __future__ import annotations

import datetime
import logging
from dataclasses import dataclass

from django.db import IntegrityError, connection, transaction
from django.utils import timezone

from core import job_health, policy
from core.models import Heartbeat, HostTask, RestartWindow

logger = logging.getLogger(__name__)

PERMISSION = "system.run_task"
SHORTEST, LONGEST = 30, 240  # minutes
LAST_START = datetime.timedelta(minutes=10)  # none begins later than this before the end
DAY_NAMES = ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday")
# How long a restart waits for running jobs: at most, and when only hung ones run.
DRAIN_MOST = 1200
DRAIN_HUNG = 300
DRAIN_BEAT = "worker_drain"

Kind, State = HostTask.Kind, HostTask.State


class WindowRefused(ValueError):
    """Why the window can't be saved, in words for the person."""


@dataclass(frozen=True)
class Window:
    start: datetime.time
    end: datetime.time

    @property
    def minutes(self) -> int:
        return (_minute(self.end) - _minute(self.start)) % 1440

    def covers(self, at: datetime.time) -> bool:
        return (_minute(at) - _minute(self.start)) % 1440 < self.minutes

    @property
    def middle(self) -> datetime.time:
        """When the server's own weekly update starts: after the restarts, which begin with
        the window, so neither cuts the other off."""
        at = (_minute(self.start) + self.minutes // 2) % 1440
        return datetime.time(at // 60, at % 60)

    @property
    def words(self) -> str:
        from core.job_times import clock

        return f"{clock(self.start)} to {clock(self.end)}"


def _minute(at: datetime.time) -> int:
    return at.hour * 60 + at.minute


def row() -> RestartWindow:
    """The saved window, or the usual one (nothing is written by reading it)."""
    return RestartWindow.objects.filter(pk=1).first() or RestartWindow(pk=1)


def current() -> Window:
    saved = row()
    return Window(saved.start_at, saved.end_at)


def _locked_row() -> RestartWindow:
    from community import site_time

    RestartWindow.objects.get_or_create(pk=1, defaults={"zone": site_time.name()})
    return RestartWindow.objects.select_for_update().get(pk=1)


def locked() -> Window:
    """The window, held until the transaction ends: job times, the backup's time and the
    window itself are changed one after the other, so they never end up over each other."""
    saved = _locked_row()
    return Window(saved.start_at, saved.end_at)


def next_start(now=None) -> datetime.datetime:
    """When the next window opens (community time)."""
    now = timezone.localtime(now or timezone.now())
    start = current().start
    for days in (0, 1):
        at = timezone.make_aware(
            datetime.datetime.combine(now.date() + datetime.timedelta(days=days), start)
        )
        if at > now:
            break
    return at


def start_label() -> str:
    from core.job_times import clock

    return clock(current().start)


# --- Saving it ------------------------------------------------------------------------------


def _in_the_way(window: Window) -> list[str]:
    """The jobs that run inside ``window``, with their times."""
    from core import dr_test, job_times
    from core.models import BackupSchedule

    # Today's times and the ones that count from tomorrow.
    found = {}
    for times in (job_times.in_force(), job_times.coming()):
        for minute, what in job_times.daily_minutes(times):
            at = datetime.time(minute // 60, minute % 60)
            if window.covers(at):
                found[(minute, what)] = f"{what} ({job_times.clock(at)})"
    backup = BackupSchedule.objects.filter(pk=1).first() or BackupSchedule()
    if backup.mode == BackupSchedule.Mode.DAILY and window.covers(backup.run_at):
        found[(_minute(backup.run_at), "backup")] = f"The backup ({job_times.clock(backup.run_at)})"
    # Also while the test is off: turning it on later asks nothing about the window.
    at = datetime.time(dr_test.START_HOUR)
    if window.covers(at):
        found[(_minute(at), "recovery")] = f"The quarterly recovery test ({job_times.clock(at)})"
    return [found[key] for key in sorted(found)]


def _overdue(now) -> bool:
    from core.models import UpdateStatus

    return (
        any(task.run_after <= now for task in scheduled())
        or UpdateStatus.objects.filter(pk=1, state="scheduled", scheduled_for__lte=now).exists()
    )


def _move_waiting(now=None) -> None:
    """Restarts, and an update, that wait for a window start in the next one: after the window
    was changed, and when one went by while the server was off (never in the daytime)."""
    from core.models import UpdateStatus

    at = next_start(now)
    HostTask.objects.filter(
        kind__in=(Kind.REBOOT_SERVER, Kind.RESTART_APP), state=State.SCHEDULED
    ).update(run_after=at)
    UpdateStatus.objects.filter(pk=1, state="scheduled").update(scheduled_for=at)


def save(
    actor,
    *,
    start: datetime.time,
    end: datetime.time,
    software_day: int,
    when_needed: bool,
    request=None,
) -> RestartWindow:
    from audit.services import record_event
    from community import site_time
    from core import demo_mode

    demo_mode.refuse_switched(request, error=WindowRefused)
    policy.require(actor, PERMISSION)
    if software_day not in range(7):
        raise WindowRefused("Choose the night for the server's own software.")
    window = Window(start.replace(second=0, microsecond=0), end.replace(second=0, microsecond=0))
    if not SHORTEST <= window.minutes <= LONGEST:
        raise WindowRefused("The window has to be between 30 minutes and 4 hours long.")
    with transaction.atomic():
        saved = _locked_row()
        if jobs := _in_the_way(window):
            shown = "; ".join(jobs[:6]) + (f"; and {len(jobs) - 6} more" if jobs[6:] else "")
            raise WindowRefused(
                f"{len(jobs)} scheduled job{'s run' if jobs[1:] else ' runs'} in that window: "
                f"{shown}. Choose another window, or move {'them' if jobs[1:] else 'it'} first."
            )
        saved.start_at, saved.end_at = window.start, window.end
        saved.software_day, saved.when_needed = software_day, bool(when_needed)
        saved.zone = site_time.name()
        saved.updated_by, saved.updated_at = actor, timezone.now()
        saved.save()
        _move_waiting()
        record_event(
            "system.restart_window_saved",
            actor=actor,
            request=request,
            metadata={
                "start": f"{window.start:%H:%M}",
                "end": f"{window.end:%H:%M}",
                "software_day": DAY_NAMES[software_day],
                "when_needed": bool(when_needed),
            },
        )
    return saved


def keep_zone() -> None:
    """The row the server's agent reads names the community's zone (worker heartbeat)."""
    from community import site_time

    name = site_time.name()
    if not RestartWindow.objects.filter(pk=1, zone=name).exists():
        RestartWindow.objects.update_or_create(pk=1, defaults={"zone": name})


# --- Running jobs ---------------------------------------------------------------------------


def _running(now=None) -> list[tuple[str, int]]:
    """(job, minutes it has run) of each job running now."""
    now = now or timezone.now()
    with connection.cursor() as cur:
        cur.execute(
            "SELECT j.task_name, max(e.at) FROM procrastinate_jobs j "
            "JOIN procrastinate_events e ON e.job_id = j.id AND e.type = 'started' "
            "WHERE j.status = 'doing' GROUP BY j.id, j.task_name ORDER BY max(e.at)"
        )
        return [
            (job_health.short_name(task), max(0, int((now - at).total_seconds() // 60)))
            for task, at in cur.fetchall()
        ]


def running_words(now=None) -> list[str]:
    """What runs now, hung jobs left out: a restart waits for these."""
    return [
        job_health.what(name)
        for name, minutes in _running(now)
        if minutes <= job_health.STUCK_MINUTES
    ]


def drain_seconds(now=None) -> int:
    """How long the server waits for the background worker to finish before a restart. An
    idle one stops at once, so it gets the whole time too: a job may begin just now. When
    only hung jobs run, five minutes: enough for one that begins beside them just now."""
    return DRAIN_HUNG if _running(now) and not running_words(now) else DRAIN_MOST


def note_drain() -> None:
    """The worker is about to be stopped after its jobs: until it is back, its silence is no
    fault (core.health)."""
    Heartbeat.objects.update_or_create(name=DRAIN_BEAT, defaults={"at": timezone.now()})


# --- When a restart is needed ---------------------------------------------------------------


@dataclass(frozen=True)
class Need:
    kind: str
    why: str


def needed(now=None) -> Need | None:
    """What waits for a restart: the whole server after its updates, or the portal because
    a background job has hung."""
    from core import browser_ops

    if browser_ops.reboot_status()["needed"]:
        return Need(
            Kind.REBOOT_SERVER, "The server's security updates finish with a restart of the server."
        )
    hung = [n for n, minutes in _running(now) if minutes > job_health.STUCK_MINUTES]
    if hung:
        return Need(
            Kind.RESTART_APP,
            f"“{job_health.what(hung[0])}” has run for more than {job_health.STUCK_MINUTES} "
            "minutes and seems to have stopped. A restart of the portal clears it.",
        )
    return None


def scheduled() -> list[HostTask]:
    """Restarts asked for that wait for their window."""
    return list(
        HostTask.objects.filter(
            kind__in=(Kind.REBOOT_SERVER, Kind.RESTART_APP), state=State.SCHEDULED
        ).select_related("requested_by")
    )


def _someone_active(now) -> bool:
    from core import busy
    from core.models import PortalPresence
    from governance.live_meeting import running_now

    return (
        running_now(now) or PortalPresence.objects.filter(seen_at__gte=now - busy.WINDOW).exists()
    )


def run_if_needed(now=None) -> str:
    """Worker, every five minutes: ask for the restart that is needed, in the window. Returns
    the kind asked for, or "". A restart whose window went by moves to the next one."""
    from core import host_tasks
    from core.models import UpdateStatus

    now = now or timezone.now()
    saved = row()
    local = timezone.localtime(now)
    window = Window(saved.start_at, saved.end_at)
    if not window.covers(local.time()) and _overdue(now):
        _move_waiting(now)
    if not saved.when_needed or not window.covers(local.time()):
        return ""
    left = window.minutes - (_minute(local.time()) - _minute(window.start)) % 1440
    if left < LAST_START.total_seconds() // 60:
        return ""
    if saved.last_auto_at and now - saved.last_auto_at < datetime.timedelta(hours=20):
        return ""
    if not host_tasks.agent_ok(now) or scheduled():
        return ""
    if HostTask.objects.filter(state__in=(*HostTask.ACTIVE, State.SEALING)).exists():
        return ""
    if UpdateStatus.objects.filter(pk=1, state__in=("requested", "running", "scheduled")).exists():
        return ""
    need = needed(now)
    if need is None or _someone_active(now):
        return ""
    try:
        return _ask(need)
    except IntegrityError:  # another server task was asked for in the same moment
        return ""


def _ask(need: Need) -> str:
    from audit.services import record_event

    with transaction.atomic():
        saved = _locked_row()
        # Turned off, or the window moved or over, since it was read without the lock.
        now = timezone.now()
        local = timezone.localtime(now).time()
        if not saved.when_needed or not Window(saved.start_at, saved.end_at).covers(local):
            return ""
        if saved.last_auto_at and now - saved.last_auto_at < datetime.timedelta(hours=20):
            return ""
        HostTask.objects.create(kind=need.kind, approved_at=now)
        saved.last_auto_at = now
        saved.save(update_fields=["last_auto_at"])
        record_event("system.restart_automatic", actor=None, metadata={"kind": need.kind})
    return need.kind
