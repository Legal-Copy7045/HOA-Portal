"""The background tasks in the activity log (0.109.0, D-ACTIVITY, owner
2026-12-14: "a full audit log of everything the portal has done, including
the background tasks").

The worker's own job table (``procrastinate_jobs`` and its events) says what
ran and how it ended, but it removes finished jobs after two weeks
(``core.tasks.remove_old_jobs``). Every ten minutes ``collect`` copies each
newly finished job into the append-only ``BackgroundRun``:

* every job started from a page or by another job (sending a notice,
  statements, an email to the board, a scan), succeeded or not;
* every failed, cancelled or aborted job, scheduled ones included.

The scheduled jobs that ran fine (the heartbeat every five minutes, the
delivery reports, the daily checks) are counted per task and day instead
(``BackgroundDay``, written once the day is over by ``summarise``), so the
log says they ran without hundreds of identical rows.

Only the task's name, its status, attempts and times are read: never its
arguments, which can hold ids or tokens. What a task did (charges posted,
emails recorded, a mailing sent) is in the audit events its services
record, with the channel "Background worker".
"""

from __future__ import annotations

import datetime

from django.db import IntegrityError, connection, transaction
from django.utils import timezone

FINAL = ("succeeded", "failed", "cancelled", "aborted")
LOOK_BACK_DAYS = 13  # inside the worker's two-week keep, with a day's margin

# The worker's end states (procrastinate's own spelling, a database value).
FINISHED = ["succeeded", "failed", "cancelled", "aborted"]  # us-english: keep (worker states)


def _finished_since(since: datetime.datetime) -> list[tuple]:
    """(job id, task name, status, attempts, queued, started, finished,
    scheduled) of every job that finished since ``since``; scheduled = the
    scheduler deferred it (a run started from a page is not, 0.109.0 review
    BUG-007). Arguments are never read."""
    with connection.cursor() as cur:
        cur.execute(
            "SELECT j.id, j.task_name, j.status, j.attempts, "
            "min(e.at) FILTER (WHERE e.type = 'deferred'), "
            "max(e.at) FILTER (WHERE e.type = 'started'), "
            "max(e.at) FILTER (WHERE e.type::text = ANY(%s)), "
            "EXISTS (SELECT 1 FROM procrastinate_periodic_defers d WHERE d.job_id = j.id) "
            "FROM procrastinate_jobs j JOIN procrastinate_events e ON e.job_id = j.id "
            "WHERE j.status::text = ANY(%s) "
            "GROUP BY j.id, j.task_name, j.status, j.attempts "
            "HAVING max(e.at) FILTER (WHERE e.type::text = ANY(%s)) >= %s "
            "ORDER BY j.id",
            [FINISHED, FINISHED, FINISHED, since],
        )
        return list(cur.fetchall())


def collect(now: datetime.datetime | None = None) -> int:
    """Copy the finished jobs the log keeps one by one; returns how many
    were added. Safe to run again: a job is copied once (``job_id``)."""
    from audit.models import BackgroundRun
    from core.job_health import short_name

    now = now or timezone.now()
    since = now - datetime.timedelta(days=LOOK_BACK_DAYS)
    known = set(
        BackgroundRun.objects.filter(finished_at__gte=since).values_list("job_id", flat=True)
    )
    added = 0
    for job_id, name, status, attempts, queued, started, finished, is_periodic in _finished_since(
        since
    ):
        if job_id in known or finished is None:
            continue
        if is_periodic and status == "succeeded":
            continue  # counted per day by summarise
        try:
            with transaction.atomic():
                BackgroundRun.objects.create(
                    job_id=job_id,
                    task=short_name(name),
                    status=status[:12],
                    periodic=is_periodic,
                    attempts=attempts or 0,
                    queued_at=queued,
                    started_at=started,
                    finished_at=finished,
                )
        except IntegrityError:
            continue
        added += 1
    return added


def summarise(day: datetime.date | None = None) -> int:
    """Write each scheduled task's runs and failures for ``day``, once; with
    no day, every day of the look-back up to yesterday (community time) not
    written yet, so a night the worker was down is caught up (0.109.0 review
    BUG-007). Returns rows written."""
    if day is not None:
        return _summarise_day(day)
    yesterday = timezone.localdate() - datetime.timedelta(days=1)
    return sum(
        _summarise_day(yesterday - datetime.timedelta(days=n)) for n in range(LOOK_BACK_DAYS)
    )


def _summarise_day(day: datetime.date) -> int:
    from audit.models import BackgroundDay
    from core.job_health import short_name

    if BackgroundDay.objects.filter(day=day).exists():
        return 0
    start = timezone.make_aware(datetime.datetime.combine(day, datetime.time.min))
    end = start + datetime.timedelta(days=1)
    counts: dict[str, list] = {}
    with connection.cursor() as cur:
        cur.execute(
            "SELECT j.task_name, j.status, e.at FROM procrastinate_jobs j "
            "JOIN procrastinate_events e ON e.job_id = j.id "
            "WHERE e.type::text = ANY(%s) AND e.at >= %s AND e.at < %s "
            "AND EXISTS (SELECT 1 FROM procrastinate_periodic_defers d WHERE d.job_id = j.id)",
            [FINISHED, start, end],
        )
        rows = cur.fetchall()
    for name, status, at in rows:
        entry = counts.setdefault(short_name(name), [0, 0, at, at])
        entry[0] += 1
        entry[1] += 0 if status == "succeeded" else 1
        entry[2] = min(entry[2], at)
        entry[3] = max(entry[3], at)
    written = 0
    for task, (runs, failed, first, last) in sorted(counts.items()):
        try:
            with transaction.atomic():
                BackgroundDay.objects.create(
                    day=day, task=task, runs=runs, failed=failed, first_at=first, last_at=last
                )
        except IntegrityError:
            continue
        written += 1
    return written


def runs_between(start: datetime.datetime, end: datetime.datetime) -> list:
    from audit.models import BackgroundRun

    return list(
        BackgroundRun.objects.filter(finished_at__gte=start, finished_at__lt=end).order_by(
            "-finished_at", "-id"
        )
    )


def days_between(first: datetime.date, last: datetime.date) -> dict:
    """day -> its scheduled tasks' rows."""
    from audit.models import BackgroundDay

    out: dict = {}
    for row in BackgroundDay.objects.filter(day__gte=first, day__lte=last).order_by("task"):
        out.setdefault(row.day, []).append(row)
    return out
