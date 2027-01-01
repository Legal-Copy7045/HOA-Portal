"""When each scheduled job runs, on one page, changed there (D-JOB-TIMES, owner 2026-12-26:
"see on one page all the scheduled jobs and be able to adjust them").

* **What can move**: a job that runs once on its day (daily, weekly, monthly). A sysadmin
  picks another time of day; the day itself stays (the 1st for the monthly assessment). Jobs
  every few minutes or hours are listed only: one that waits a moment loses nothing.
* **Limits** (``JOBS``): the earliest and latest time, and the jobs that must come first
  (the bank feed before late fees). They keep an email out of the night and a charge ahead
  of the payments that follow it. Nothing here changes what a job does or who approves it.
* **From the next day**: a new time counts from tomorrow, so no day has two runs or none.
* **How it reaches the worker**: ``core.schedule.apply`` when the worker starts (``manage.py
  run_worker``) and with every heartbeat.
* Timeline, lengths, overlaps and Autoschedule: ``core.job_plan``.
* The restart window (``core.restart_window``) stays clear of every time here, both ways.
"""

from __future__ import annotations

import datetime
import re
from dataclasses import dataclass

from django.db import transaction
from django.utils import timezone

from core import job_health, policy, schedule
from core.models import JobTime

PERMISSION = "system.run_task"
ONCE = re.compile(r"^(\d{1,2}) (\d{1,2}) (\S+) \* (\S+)$")  # one time on its day

GROUPS = (
    ("money", "Money"),
    ("people", "Emails, reminders and notices"),
    ("decisions", "Home requests, meetings and votes"),
    ("upkeep", "Checks and upkeep"),
)


CHANGED = (
    "The times, the backup or the restart window changed since this page was opened, so "
    "nothing was saved. Look at the new proposal below."
)


class TimeRefused(ValueError):
    """Why a time can't be saved, in words for the person."""


def _t(text: str) -> datetime.time:
    hour, minute = text.split(":")
    return datetime.time(int(hour), int(minute))


# Never within a quarter of an hour of midnight: a new time starts with the day.
FIRST, LAST = _t("0:15"), _t("23:45")


@dataclass(frozen=True)
class Job:
    group: str
    earliest: datetime.time = FIRST
    latest: datetime.time = LAST
    after: tuple[str, ...] = ()  # jobs that must run earlier the same day
    gap: int = 1  # by at least this many minutes
    why: str = ""  # why the limits, when they are not the day's own


def _early(group: str, *after: str, why: str = "") -> Job:
    return Job(
        group,
        latest=_t("8:00"),
        after=after,
        why=why or "It has to be done before the day's work starts.",
    )


def _daytime(group: str = "people", *after: str, earliest: str = "7:00") -> Job:
    return Job(
        group,
        earliest=_t(earliest),
        latest=_t("19:30"),
        after=after,
        why="It writes to people, so it stays in the daytime.",
    )


# Every job that runs once on its day (core/tests/test_scheduled_jobs.py: none missing).
JOBS: dict[str, Job] = {
    # --- Money ---
    "monthly_assessments": _early(
        "money", why="The charge has to be on every account before the day's payments."
    ),
    "monthly_assessments_check": Job(
        "money",
        # ledger.services.auto_post_deadline: before it the check calls nothing missed.
        earliest=_t("6:00"),
        latest=_t("12:00"),
        after=("monthly_assessments",),
        gap=30,
        why="A charge that did not post is posted by this check the same morning.",
    ),
    "special_assessments": _early(
        "money", why="The charge has to be on every account before the day's payments."
    ),
    "overdue_interest": Job("money"),
    "bank_feed_sync": Job("money"),
    "late_fees": Job(
        "money",
        # A plan that ended or was missed counts for the same day's fees and notices.
        after=("bank_feed_sync", "payment_plans"),
        why="The day's bank payments have to be in first.",
    ),
    "collection_notices": _daytime("money", "bank_feed_sync", "payment_plans", "late_fees"),
    "courtesy_reminders": _daytime("money"),
    "payment_plans": Job("money"),
    "books_auto_close": Job("money"),
    "learned_rules": _daytime("money"),
    "daily_sync": _early("money"),
    "own_era_check": Job("money"),
    "anomaly_checks": Job("money"),
    "draft_next_budget": Job("money"),
    "reserve_year_end": Job("money"),
    # --- Emails, reminders and notices ---
    "weekly_digest": _daytime(),
    "board_digest_daily": _daytime(),
    "board_digest_weekly": _daytime(),
    "inbox_digest_daily": _daytime(),
    "dues_reminder_texts": _daytime(earliest="9:00"),
    "owner_notices": _daytime(),
    "owner_comm_reminders": _daytime(),
    "owner_setup_reminders": _daytime(),
    "invitation_last_days": _daytime(),
    "connector_reminders": _daytime(),
    "rollout_board_nudge": _daytime(),
    "renewal_reminders": _daytime(),
    "esign_daily": _daytime(),
    "compliance_reminders": _daytime(),
    "volunteer_reminders": _daytime(),
    "inspection_reminders": _daytime(),
    "vendor_reminders": _daytime(),
    "emergency_sheet_reminder": _daytime(),
    "reconcile_sends": Job("people"),
    # --- Home requests, meetings and votes ---
    "arc_deemed_approvals": _early("decisions"),
    "signoff_deadlines": _daytime("decisions"),
    "arc_approval_reminders": _daytime("decisions"),
    "resolution_summary": _daytime("decisions"),
    "withhold_vote_records": _early("decisions"),
    # A request referred to the board that morning belongs in its agenda and packet.
    "prepare_meetings": _early("decisions", "arc_deemed_approvals"),
    # --- Checks and upkeep ---
    "record_chain_nightly": _early(
        "upkeep", why="System status says the records are checked every night."
    ),
    "summarise_background_day": Job("upkeep"),
    "growth_snapshot": Job("upkeep"),
    "inbox_daily": Job("upkeep"),
    "read_service_bills": Job("upkeep"),
    "control_checkin": Job("upkeep"),
    "records_retention_scan": Job("upkeep"),
    "contact_retention": Job("upkeep"),
    "register_import_files": Job("upkeep"),
    "vendor_disposals": Job("upkeep"),
    "added_documents_purge": Job("upkeep"),
    "assistant_purge": Job("upkeep"),
    "assistant_learn_synonyms": Job("upkeep"),
    "purge_expired_ips": Job("upkeep"),
    "purge_server_errors": Job("upkeep"),
    "purge_expired_cache": Job("upkeep"),
    "purge_issue_records": Job("upkeep"),
    "remove_old_jobs": Job("upkeep"),
    "prune_site_use": Job("upkeep"),
}


# --- Reading the schedule -------------------------------------------------------------------


def _usual() -> dict[str, tuple[str, str, str]]:
    """Each movable job: its task, periodic id and the cron it is written with."""
    out = {}
    for (task, pid), cron in schedule.LOCAL.items():
        if ONCE.match(cron):
            out[job_health.short_name(task)] = (task, pid, cron)
    return out


def usual_time(name: str) -> datetime.time:
    minute, hour, _day, _weekday = ONCE.match(_usual()[name][2]).groups()
    return datetime.time(int(hour), int(minute))


def in_force(rows=None, on: datetime.date | None = None) -> dict[str, datetime.time]:
    """The time of every movable job on the day ``on`` (default today)."""
    on = on or timezone.localdate()
    out = {name: usual_time(name) for name in _usual()}
    for row in JobTime.objects.all() if rows is None else rows:
        if row.name in out:
            out[row.name] = _on(row, on)
    return out


def _on(row: JobTime, on: datetime.date) -> datetime.time:
    if on >= row.starts_on:
        return row.run_at
    for until, at in row.earlier:
        if on < datetime.date.fromisoformat(until):
            return datetime.time.fromisoformat(at)
    return row.before_at


def time_of(name: str, on: datetime.date | None = None) -> datetime.time:
    """One job's time on the day ``on``: for code that asks whether it ran yet."""
    return in_force(JobTime.objects.filter(name=name), on)[name]


def coming() -> dict[str, datetime.time]:
    """The times once every saved change counts."""
    return in_force(on=datetime.date.max)


def changed() -> int:
    """How many jobs have another time than the one they are written with."""
    return sum(at != usual_time(name) for name, at in coming().items())


def crons() -> dict[tuple[str, str], tuple[str, datetime.date | None]]:
    """For ``core.schedule.apply``: today's cron of every movable job, and the day a changed
    time started (None: the time it is written with)."""
    today = timezone.localdate()
    rows = {row.name: row for row in JobTime.objects.all()}
    times = in_force(rows.values(), today)
    out = {}
    for name, (task, pid, cron) in _usual().items():
        _minute, _hour, day, weekday = ONCE.match(cron).groups()
        at, row = times[name], rows.get(name)
        started = row.starts_on if row and today >= row.starts_on else None
        out[(task, pid)] = (f"{at.minute} {at.hour} {day} * {weekday}", started)
    return out


# --- Words ----------------------------------------------------------------------------------


def clock(at: datetime.time) -> str:
    return f"{at.hour % 12 or 12}:{at:%M} {'AM' if at.hour < 12 else 'PM'}"


def _days(cron: str) -> str:
    _minute, _hour, day, _month, weekday = cron.split()
    if day == "1":
        return "The 1st of each month"
    names = {"1": "Mondays", "1-5": "Monday to Friday", "*": "Every day"}
    return names.get(weekday, "On its days")


def _fires(cron: str) -> list[int]:
    """The minutes of the day a cron fires at, on a day it runs."""
    minute, hour = cron.split()[:2]
    minutes, hours = _field(minute, 60), _field(hour, 24)
    return sorted(h * 60 + m for h in hours for m in minutes)


def _field(text: str, top: int) -> list[int]:
    out: set[int] = set()
    for part in text.split(","):
        part, _, step = part.partition("/")
        first, _, last = part.partition("-")
        low = 0 if first == "*" else int(first)
        high = top - 1 if first == "*" else int(last or first)
        out.update(range(low, high + 1, int(step or 1)))
    return sorted(out)


def often(cron: str, local: bool) -> str:
    """How often a job that can't move runs, in words."""
    fires = _fires(cron)
    if local:
        first, last = (datetime.time(m // 60, m % 60) for m in (fires[0], fires[-1]))
        return f"{len(fires)} times a day, from {clock(first)} to {clock(last)}"
    gap = 1440 // len(fires)
    if gap >= 60:
        return "Every hour" if gap < 120 else f"Every {gap // 60} hours"
    return "Every minute" if gap == 1 else f"Every {gap} minutes"


# --- The times the restart window keeps clear of --------------------------------------------


def daily_minutes(times: dict[str, datetime.time]) -> list[tuple[int, str]]:
    """(minute of the day, what runs) for every job at a clock time: the movable ones at
    ``times``, those with several times a day at each."""
    out = [(at.hour * 60 + at.minute, job_health.what(name)) for name, at in times.items()]
    movable = set(_usual())
    for (task, _pid), cron in schedule.LOCAL.items():
        name = job_health.short_name(task)
        if name not in movable:
            out += [(minute, job_health.what(name)) for minute in _fires(cron)]
    return sorted(out)


# --- Changing a time ------------------------------------------------------------------------


def _between(first: datetime.time, then: datetime.time) -> int:
    return (then.hour - first.hour) * 60 + then.minute - first.minute


def _by(job: Job) -> str:
    return f" by {job.gap} minutes or more" if job.gap > 1 else ""


def _order_problem(name: str, at: datetime.time, times: dict[str, datetime.time]) -> str:
    for first in JOBS[name].after:
        if _between(times[first], at) < JOBS[name].gap:
            return (
                f"“{job_health.what(first)}” has to run first{_by(JOBS[name])}, and it runs at "
                f"{clock(times[first])}. Pick a later time, or move that one first."
            )
    for later, job in JOBS.items():
        if name in job.after and _between(at, times[later]) < job.gap:
            return (
                f"“{job_health.what(later)}” has to run after this{_by(job)}, and it runs at "
                f"{clock(times[later])}. Pick an earlier time, or move that one first."
            )
    return ""


def problem(name: str, run_at: datetime.time, times: dict[str, datetime.time], window) -> str:
    """Why ``name`` can't run at ``run_at`` while the others run at ``times``, or ""."""
    job = JOBS[name]
    if not job.earliest <= run_at <= job.latest:
        return f"Pick a time from {clock(job.earliest)} to {clock(job.latest)}. {job.why}".strip()
    if run_at.hour == 1:
        return (
            "Pick a time before 1:00 AM or from 2:00 AM on. When the clocks go back in the "
            "fall, that hour comes twice, and the job would run twice."
        )
    if order := _order_problem(name, run_at, times):
        return order
    if window.covers(run_at):
        return (
            f"The restart window is {window.words}, and no job runs in it. Pick a time "
            "outside it, or move the window first."
        )
    return ""


def save(actor, name: str, run_at: datetime.time, *, request=None) -> JobTime:
    """Move one job to ``run_at`` (community time) from tomorrow on."""
    from core import demo_mode, restart_window

    demo_mode.refuse_switched(request, error=TimeRefused)
    policy.require(actor, PERMISSION)
    if name not in JOBS or name not in _usual():
        raise TimeRefused("That job has no time to change.")
    run_at = run_at.replace(second=0, microsecond=0, tzinfo=None)
    with transaction.atomic():
        window = restart_window.locked()  # one change of times or window at a time
        times = coming()
        if why := problem(name, run_at, times, window):
            raise TimeRefused(why)
        return _write(actor, name, run_at, times[name], timezone.localdate(), request=request)


def save_all(
    actor,
    new: dict[str, datetime.time],
    before: dict[str, datetime.time],
    *,
    request=None,
) -> int:
    """Move several jobs at once, all or none (Autoschedule). ``before``: the times the
    person saw; when another change came between, nothing is saved."""
    from core import demo_mode, restart_window

    demo_mode.refuse_switched(request, error=TimeRefused)
    policy.require(actor, PERMISSION)
    with transaction.atomic():
        window = restart_window.locked()
        times = coming()
        if times != before or not set(new) <= set(times):
            raise TimeRefused(CHANGED)
        after = {**times, **new}
        moved = [name for name in new if new[name] != times[name]]
        for name in moved:
            if why := problem(name, new[name], after, window):
                raise TimeRefused(f"{job_health.what(name)}: {why}")
        today = timezone.localdate()  # one day for all, also when midnight passes meanwhile
        for name in moved:
            _write(actor, name, new[name], times[name], today, request=request, auto=True)
    return len(moved)


def _write(actor, name, run_at, was, today, *, request, auto=False) -> JobTime:
    """Save one checked time; the caller holds ``restart_window.locked``."""
    from audit.services import record_event

    before = in_force(on=today)[name]
    old = JobTime.objects.filter(name=name).first()
    earlier = list(old.earlier) if old else []
    if old and old.starts_on <= today:  # a change that never counted leaves no trace
        earlier.append([old.starts_on.isoformat(), f"{old.before_at:%H:%M}"])
    row, _made = JobTime.objects.update_or_create(
        name=name,
        defaults={
            "run_at": run_at,
            "before_at": before,
            "starts_on": today + datetime.timedelta(days=1),
            "earlier": earlier,
            "updated_by": actor,
            "updated_at": timezone.now(),
        },
    )
    metadata = {
        "job": name,
        "from": f"{was:%H:%M}",
        "to": f"{run_at:%H:%M}",
        "usual": run_at == usual_time(name),
    }
    record_event(
        "system.job_time_saved",
        actor=actor,
        request=request,
        metadata={**metadata, "auto": True} if auto else metadata,
    )
    return row


# --- What the page shows --------------------------------------------------------------------


@dataclass(frozen=True)
class Row:
    name: str
    title: str
    at: datetime.time  # once every saved change counts
    days: str  # "Every day"
    when: str  # "Every day at 5:23 AM"
    last: datetime.datetime | None
    next: datetime.datetime | None
    coming: str  # "6:30 AM from tomorrow", or ""
    today: str  # the time that counts until then
    usual: str  # the usual time, when another one is set
    failed: bool


def _last_runs() -> dict[str, datetime.datetime]:
    """The scheduler's own list while it keeps the job (two weeks; a time schedule.apply only
    marked has no job), then the days written down for good (audit.WorkerDay)."""
    from django.db import connection
    from django.db.models import Max

    from audit.models import WorkerDay

    days = WorkerDay.objects.filter(first_at__isnull=False).values_list("task")
    out = {job_health.short_name(task): at for task, at in days.annotate(Max("first_at"))}
    with connection.cursor() as cur:
        cur.execute(
            "SELECT task_name, max(defer_timestamp) FROM procrastinate_periodic_defers "
            "WHERE job_id IS NOT NULL GROUP BY task_name"
        )
        for task, stamp in cur.fetchall():
            name, at = (
                job_health.short_name(task),
                datetime.datetime.fromtimestamp(stamp, datetime.UTC),
            )
            out[name] = max(at, out.get(name, at))
    return out


def _next_run(cron: str, now: datetime.datetime) -> datetime.datetime:
    import croniter

    from community import site_time

    at = croniter.croniter(cron, now.astimezone(site_time.zone())).get_next(float)
    return datetime.datetime.fromtimestamp(round(at), datetime.UTC)


def _cron_at(cron: str, at: datetime.time) -> str:
    return " ".join([str(at.minute), str(at.hour), *cron.split()[2:]])


def rows(now=None) -> dict[str, Row]:
    """Every job whose time can change, as the page shows it."""
    from core.models import FailedWork

    now = now or timezone.now()
    saved = {row.name: row for row in JobTime.objects.all()}
    today, last = in_force(saved.values()), _last_runs()
    failed = set(
        FailedWork.objects.filter(
            source=FailedWork.Source.JOB, state__in=FailedWork.LIVE
        ).values_list("name", flat=True)
    )
    out = {}
    for name, (_task, _pid, cron) in _usual().items():
        row, usual = saved.get(name), usual_time(name)
        waits = bool(row and row.starts_on > timezone.localdate(now) and row.run_at != today[name])
        nxt = _next_run(_cron_at(cron, today[name]), now)
        if waits and timezone.localdate(nxt) >= row.starts_on:
            start = timezone.make_aware(datetime.datetime.combine(row.starts_on, datetime.time()))
            nxt = _next_run(_cron_at(cron, row.run_at), start)
        final = row.run_at if row else usual
        out[name] = Row(
            name=name,
            title=job_health.what(name),
            at=final,
            days=_days(cron),
            when=f"{_days(cron)} at {clock(today[name])}",
            last=last.get(name),
            next=nxt,
            coming=f"{clock(row.run_at)} from tomorrow" if waits else "",
            today=clock(today[name]),
            usual=clock(usual) if final != usual else "",
            failed=name in failed,
        )
    return out


def fixed() -> list[tuple[str, str]]:
    """(job, how often) of the ones that run many times a day."""
    from procrastinate.contrib.django import app

    movable, out = set(_usual()), {}
    for key, pt in app.periodic_registry.periodic_tasks.items():
        name = job_health.short_name(key[0])
        if name not in movable:
            out[job_health.what(name)] = often(pt.cron, key in schedule.LOCAL)
    return sorted(out.items())
