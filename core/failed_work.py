"""When something the portal does by itself fails (owner 2026-12-25, D-FAILED-WORK: "Any
failed process should report to the board that it failed, and have the ability to cleanly
recover").

``sweep`` runs on the worker every five minutes. What each job, page run, server task and
health check means, and how it recovers, is in ``core.failed_work_kinds``; this module only
follows it:

1. A job a dead worker left "running" is ended as failed, so nothing waits behind it.
2. Every new failure is kept in one ``FailedWork`` row per scheduled job (or single job, page
   run, server task, check). The arguments of a job are never kept.
3. Where running it again is safe, the portal does so after ``WAITS``, within the day for
   anything that writes to people, and never by itself for a day after a restore (``held``).
4. A daily, weekly or monthly run that never started (the server was off) is started late.
5. What the portal could not recover becomes "Needs someone": an item in My items, one email
   to the board for all that is new (``tell``, an hour apart at most), and a button or the
   steps on the Failed work page. What recovered by itself is only listed on that page.

When the worker itself is dead, the server's health timer calls ``checks_only`` from the web
container, so the board still hears. If email is what failed, My items and the page have it.
"""

from __future__ import annotations

import calendar
import datetime
import json
import logging
from dataclasses import dataclass

from django.conf import settings
from django.db import DatabaseError, connection, transaction
from django.urls import NoReverseMatch, reverse
from django.utils import timezone

from core import job_log
from core.failed_work_kinds import (
    AGAIN,
    CHECKS,
    JOBS,
    NEXT,
    PAGE,
    REPORTS,
    RUNS,
    SAME_CHECK,
    SERVER_EFFECTS,
    Work,
)
from core.job_health import CUT_OFF_EVENT, WORKER_GONE
from core.models import FailedWork, Heartbeat

logger = logging.getLogger(__name__)

Source, State = FailedWork.Source, FailedWork.State
WAITS = tuple(datetime.timedelta(minutes=m) for m in (10, 30, 90))
BLOCKED_WAIT = datetime.timedelta(minutes=10)  # another run of it waits already
BLOCKED_FOR = datetime.timedelta(hours=3)  # then a person looks, whatever is in the way
CUT_OFF_AFTER = datetime.timedelta(minutes=10)  # and started at least this long ago
LATE_AFTER = datetime.timedelta(minutes=15)  # the scheduler itself catches up 10 minutes
LOOK_BACK = datetime.timedelta(days=7)
TELL_EVERY = datetime.timedelta(hours=1)
AFTER_RESTORE = datetime.timedelta(hours=24)
RUN_SHOWN = datetime.timedelta(days=3)
KEEP = datetime.timedelta(days=90)
SHOWN = datetime.timedelta(days=14)
SLOW = datetime.timedelta(hours=20)  # a schedule at least this far apart is "daily or slower"
SINCE_BEAT = "failed_work_since"
LOCK = "failed_work_sweep"
MAX_LINES = 10
MAX_ITEMS = 5
HOW = {
    "again": "The portal tried again and it worked",
    "pressed": "Run again by a person",
    "scheduled": "The next run did it",
    "late": "It ran late, by itself",
    "passed": "It works again",
    "closed": "Dealt with another way",
}


class CannotRun(ValueError):
    """Why the button can't run it, in words for the person."""


# --- What a row is about --------------------------------------------------------------------


def _own_server_kinds() -> set[str]:
    """Server tasks whose result ``core.task_mail`` sends to the board already."""
    from core.guarded_tasks import GUARDED
    from core.models import HostTask

    kinds = {kind for kind, spec in GUARDED.items() if spec.approval}
    return kinds | {
        HostTask.Kind.RESTORE_BACKUP,
        HostTask.Kind.MAKE_PRODUCTION,
        HostTask.Kind.DR_TEST,
    }


UPDATE = "install_update"


def server_work(kind: str) -> Work:
    if kind == UPDATE:
        return Work(
            PAGE,
            "The portal goes on with the version it had.",
            do="Ask a sysadmin to look at Updates and install it again.",
            page="server_tasks",
        )
    # A server task that is no concern of the board's is listed, not sent: the person who
    # asked for it and the sysadmins got its result by email (core.task_mail).
    own = kind not in SERVER_EFFECTS or kind in _own_server_kinds()
    return Work(
        AGAIN if kind == "backup" else PAGE,
        SERVER_EFFECTS.get(kind, "The sysadmins have its result by email."),
        do="" if kind == "backup" else "Ask a sysadmin to start it again on Server tasks.",
        page="server_tasks",
        own=own,
        urgent=kind == "backup",
    )


UNKNOWN = Work(PAGE, "The portal does not know what this means.", do="Tell a sysadmin.", own=False)


def work_of(row: FailedWork) -> Work:
    if row.source == Source.JOB:
        return JOBS.get(row.name, UNKNOWN)
    if row.source == Source.RUN:
        return RUNS.get(row.name, UNKNOWN)
    if row.source == Source.CHECK:
        if row.name in REPORTS:
            return REPORTS[row.name][1]
        return CHECKS[row.name][2] if row.name in CHECKS else UNKNOWN
    return server_work(row.name)


def title(row: FailedWork) -> str:
    if row.source == Source.CHECK and row.name in REPORTS:
        return REPORTS[row.name][0].format(n=row.count, s="" if row.count == 1 else "s")
    if row.source == Source.CHECK:
        found = CHECKS.get(row.name)
        return found[0] if found else "A check fails"
    if row.source == Source.JOB:
        from core import job_health

        subject = job_health.what(row.name) + _month(row)
    elif row.source == Source.RUN:
        from core import background

        background._load()
        kind = background.KINDS.get(row.name)
        subject = kind.label if kind else "Work started from a page"
    elif row.name == UPDATE:
        subject = "Installing the portal update"
    else:
        from core.host_tasks import BY_KIND

        spec = BY_KIND.get(row.name)
        subject = spec.label if spec else "A server task"
    if row.how == "late":
        return f"{subject}: ran late"
    return f"{subject}: did not finish"


def _month(row: FailedWork) -> str:
    """Which month a job that ``asks`` is about: more than one may wait."""
    if not work_of(row).asks:
        return ""
    found = _rows("SELECT args FROM procrastinate_jobs WHERE id = %s", [row.ref])
    args = found[0][0] if found else {}
    if isinstance(args, str):
        args = json.loads(args)
    if not args.get("year") or not args.get("month"):
        return ""
    return f", {calendar.month_name[args['month']]} {args['year']}"


# --- Reading the job queue ------------------------------------------------------------------


def _registry() -> dict:
    from procrastinate.contrib.django import app

    return app.periodic_registry.periodic_tasks


def _short(task: str) -> str:
    from core.job_health import short_name

    return short_name(task)


def _crons() -> dict[str, list]:
    out: dict[str, list] = {}
    for (task, _pid), pt in _registry().items():
        out.setdefault(_short(task), []).append(pt)
    return out


def _times(pt, now) -> tuple[datetime.datetime, datetime.datetime]:
    """The last scheduled time up to ``now`` and the one after it."""
    import croniter

    local = now.astimezone(pt.tzinfo or datetime.UTC)
    it = croniter.croniter(pt.cron, local)
    before = datetime.datetime.fromtimestamp(round(it.get_prev(float)), datetime.UTC)
    it = croniter.croniter(pt.cron, local)
    after = datetime.datetime.fromtimestamp(round(it.get_next(float)), datetime.UTC)
    return before, after


def _slow(name: str, now, crons=None) -> bool:
    pts = (_crons() if crons is None else crons).get(name) or []
    if not pts:
        return False
    before, after = _times(pts[0], now)
    return after - before >= SLOW


def _rows(sql: str, params=()) -> list[tuple]:
    with connection.cursor() as cur:
        cur.execute(sql, params)
        return cur.fetchall()


def _job_status(job_id) -> str | None:
    found = _rows("SELECT status::text FROM procrastinate_jobs WHERE id = %s", [job_id])
    return found[0][0] if found else None


def restored_at(now) -> datetime.datetime | None:
    """When the portal's data was last put back from a backup, within ``AFTER_RESTORE``."""
    from core.models import ChainEpoch, HostTask

    since = now - AFTER_RESTORE
    kinds = (HostTask.Kind.RESTORE_BACKUP, HostTask.Kind.RESTORE_KIT)
    tasks = HostTask.objects.filter(kind__in=kinds)
    if tasks.filter(state__in=HostTask.ACTIVE).exists():
        return now
    ended = tasks.filter(finished_at__gte=since).exclude(state=HostTask.State.REFUSED)
    epochs = ChainEpoch.objects.filter(reason="restore", started_at__gte=since)
    times = [
        ended.order_by("-finished_at").values_list("finished_at", flat=True).first(),
        epochs.order_by("-started_at").values_list("started_at", flat=True).first(),
    ]
    return max((t for t in times if t), default=None)


def held(now) -> bool:
    """After a restore the portal's marks of what it sent or charged are those of the
    backup, so for a day nothing is run again without a person; nor while the automatic jobs
    wait for the payments made since (``core.restored``): one would end as done, unrun."""
    from core import restored

    return restored.holding_now() or restored_at(now) is not None


# --- Keeping a failure ----------------------------------------------------------------------


def _latest(source: str, key: str) -> FailedWork | None:
    return FailedWork.objects.filter(source=source, key=key).order_by("-last_at", "-pk").first()


def _note(
    source: str,
    key: str,
    name: str,
    ref: int | None,
    times: list[datetime.datetime],
    work: Work,
    now,
    *,
    at_once: bool = False,
    slow: bool = True,
    only_for=None,
) -> FailedWork | None:
    """Count the failures at ``times`` that are not counted yet and decide what happens
    next. ``at_once``: it was cut off rather than refused, so there is nothing to wait for.
    After a restore a person decides: the portal can't tell what was done before it."""
    row = _latest(source, key)
    if row is not None:
        times = [t for t in times if t > row.last_at]
    if not times:
        return row
    if row is None or row.state not in FailedWork.LIVE:
        row = FailedWork(
            source=source, key=key[:160], name=name[:128], first_at=min(times), count=0
        )
        row.only_for = only_for
    elif source == Source.JOB and row.ref != ref:
        # A new scheduled run gets its own tries (a try of the portal's or a person's has
        # the row's own ``ref``). The newest server task may be such a try, so not there.
        row.tries, row.pressed_at = 0, None
    row.ref, row.last_at, row.count = ref, max(times), row.count + len(times)
    row.next_try_at = None
    tries_left = not row.pressed_at and row.tries < len(WAITS)
    if work.mode == AGAIN and tries_left and not work.asks and not held(now):
        row.next_try_at = now if at_once else row.last_at + WAITS[row.tries]
    elif work.mode == NEXT:
        lasting = (
            row.count >= 2
            if slow
            else row.count >= 3 and now - row.first_at >= datetime.timedelta(hours=1)
        )
        if lasting:
            row.state = State.OPEN
    else:
        row.state = State.OPEN
    row.save()
    return row


def _end(row: FailedWork, how: str, now, *, state: str = State.DONE, by=None) -> None:
    row.state, row.how, row.ended_at, row.next_try_at, row.ended_by = state, how, now, None, by
    row.save(update_fields=["state", "how", "ended_at", "next_try_at", "ended_by"])


# --- 1 and 2: jobs --------------------------------------------------------------------------


def _event(job_id: int, kind: str) -> None:
    _rows(
        "INSERT INTO procrastinate_events (job_id, type) VALUES (%s, %s) RETURNING id",
        [job_id, kind],
    )


def _settled(job_id: int) -> None:
    """So that a failed job isn't counted (again) by ``collect_jobs``."""
    _event(job_id, "deferred_for_retry")


def release_cut_off(now, since) -> set[int]:
    """End the jobs whose worker is gone (a restart, a crash): they would stay "running" for
    ever, and hold up every later one with the same lock. One from before ``since`` is only
    ended: running it again now could write to people about something long past."""
    gone = _rows(
        "SELECT j.id, j.task_name, max(e.at), j.attempts FROM procrastinate_jobs j "
        "LEFT JOIN procrastinate_workers w ON w.id = j.worker_id "
        "LEFT JOIN procrastinate_events e ON e.job_id = j.id AND e.type = 'started' "
        "WHERE j.status = 'doing' AND (w.id IS NULL OR w.last_heartbeat < %s) GROUP BY j.id "
        "HAVING coalesce(max(e.at), '-infinity') < %s",
        [now - WORKER_GONE, now - CUT_OFF_AFTER],
    )
    ended = set()
    for job_id, task, started, tries in gone:
        try:
            with transaction.atomic():
                _rows("SELECT procrastinate_finish_job_v1(%s, 'failed', false)", [job_id])
                old = started is None or started < since
                if old:
                    _settled(job_id)
                # No fault of the job, so the health check is quiet: it is taken up below, or
                # its next run does it. An old one that nothing takes up is still said there.
                if not old or JOBS.get(_short(task), UNKNOWN).mode == NEXT:
                    _event(job_id, CUT_OFF_EVENT)
            ended.add(job_id)
            job_log.cut_off(job_id, task, started, tries)  # never undoes the line above
        except DatabaseError as exc:  # finished meanwhile
            logger.info("failed_work.release", extra={"error": type(exc).__name__})
    return ended


def _successes(tasks: list[str]) -> dict[str, tuple[int, datetime.datetime]]:
    """The newest success of each task: its job and when."""
    if not tasks:
        return {}
    found = _rows(
        "SELECT DISTINCT ON (j.task_name) j.task_name, j.id, e.at FROM procrastinate_jobs j "
        "JOIN procrastinate_events e ON e.job_id = j.id AND e.type = 'succeeded' "
        "WHERE j.task_name = ANY(%s) AND j.status = 'succeeded' "
        "ORDER BY j.task_name, e.at DESC",
        [tasks],
    )
    return {_short(task): (job_id, at) for task, job_id, at in found}


def _task_names() -> dict[str, str]:
    return {_short(task): task for task, _pid in _registry()}


def collect_jobs(now, since, cut_off=frozenset()) -> None:
    crons = _crons()
    failed = _rows(
        "SELECT j.id, j.task_name, array_agg(e.at) FROM procrastinate_jobs j "
        "JOIN procrastinate_events e ON e.job_id = j.id AND e.type = 'failed' "
        "WHERE j.status = 'failed' AND e.at >= %s AND NOT EXISTS (SELECT 1 FROM "
        "procrastinate_events n WHERE n.job_id = j.id AND n.type = 'deferred_for_retry' "
        "AND n.id > e.id) GROUP BY j.id ORDER BY max(e.at)",
        [since],
    )
    good = _successes(sorted({task for _id, task, _at in failed if _short(task) in crons}))
    # A single job run again is a job of its own; its row goes by the first one's id, also
    # once somebody dealt with it.
    refs = [job_id for job_id, _task, _at in failed]
    singles = FailedWork.objects.filter(source=Source.JOB, ref__in=refs).order_by("last_at", "pk")
    keys = dict(singles.values_list("ref", "key"))
    for job_id, task, times in failed:
        name = _short(task)
        work = JOBS.get(name, UNKNOWN)
        if work.covered:
            continue
        scheduled = name in crons
        if scheduled and name in good:
            times = [t for t in times if t > good[name][1]]
        _note(
            Source.JOB,
            name if scheduled else keys.get(job_id, f"{name}:{job_id}"),
            name,
            job_id,
            sorted(times),
            work,
            now,
            at_once=job_id in cut_off,
            slow=_slow(name, now, crons),
        )


def report(name: str, key: str, count: int, now=None) -> FailedWork:
    """A job finished, but ``count`` more of its parts need a person (``REPORTS``)."""
    now = now or timezone.now()
    open_row = _live(Source.CHECK, f"{name}:{key}")
    count += open_row.count if open_row else 0
    row = _note(Source.CHECK, f"{name}:{key}", name, None, [now], REPORTS[name][1], now)
    row.count, row.told_at = count, None  # the added ones are told too
    row.save(update_fields=["count", "told_at"])
    return row


def open_after_restore(now) -> None:
    """What was being tried again when the portal was restored waits for a person."""
    if held(now):
        rows = FailedWork.objects.filter(state=State.TRYING)
        for row in rows:
            if work_of(row).mode == AGAIN and row.ref and can_run(row):
                row.state, row.next_try_at = State.OPEN, None
                row.save(update_fields=["state", "next_try_at"])


def recover_jobs(now) -> None:
    rows = list(FailedWork.objects.filter(source=Source.JOB, state__in=FailedWork.LIVE))
    names = _task_names()
    good = _successes([names[r.name] for r in rows if r.key == r.name and r.name in names])
    for row in rows:
        own_try = "pressed" if row.pressed_at else "again"
        if row.key == row.name:
            job_id, at = good.get(row.name, (None, None))
            if at and at > row.last_at:
                _end(row, own_try if job_id == row.ref and row.tries else "scheduled", now)
            continue
        status = _job_status(row.ref)
        if status == "succeeded":
            _end(row, own_try, now)
        elif status in ("cancelled", "aborted"):
            _end(row, "closed", now, state=State.CLOSED)
        elif status is None and row.state == State.TRYING:
            row.state, row.next_try_at = State.OPEN, None
            row.save(update_fields=["state", "next_try_at"])


# --- 4: scheduled runs that never started ---------------------------------------------------


def start_late(now) -> int:
    """Start the daily, weekly and monthly runs whose time passed while no worker ran. The
    scheduler forgets them after ten minutes."""
    from comms.texts import daytime

    if held(now):
        return 0
    last = {
        (task, pid): stamp
        for task, pid, stamp in _rows(
            "SELECT task_name, periodic_id, max(defer_timestamp) "
            "FROM procrastinate_periodic_defers GROUP BY task_name, periodic_id"
        )
    }
    started = 0
    for key, pt in _registry().items():
        stamp = last.get(key)
        if stamp is None:  # it never ran here: a new job, or a new server
            continue
        due, after = _times(pt, now)
        ran = datetime.datetime.fromtimestamp(stamp, datetime.UTC)
        if after - due < SLOW or ran >= due or now - due < LATE_AFTER:
            continue
        # The job's time of day may just have been changed: then it ran shortly before.
        # Close to its next time, that one does it.
        before, _due = _times(pt, due - datetime.timedelta(seconds=1))
        if due - ran < (due - before) * 0.75 or after - now < (after - due) / 4:
            continue
        name = _short(key[0])
        if JOBS.get(name, UNKNOWN).people and not daytime(now):
            continue
        if _start_scheduled(pt, key, int(due.timestamp())):
            started += 1
            live = FailedWork.objects.filter(
                source=Source.JOB, key=name, state__in=FailedWork.LIVE
            ).exists()
            if not live:
                FailedWork.objects.create(
                    source=Source.JOB,
                    key=name,
                    name=name,
                    state=State.DONE,
                    how="late",
                    first_at=due,
                    last_at=due,
                    ended_at=now,
                )
    return started


def _start_scheduled(pt, key: tuple[str, str], stamp: int) -> bool:
    """One run for the scheduled time ``stamp``, marked as the scheduler does, so that it
    can never start twice."""
    from procrastinate.exceptions import AlreadyEnqueued

    try:
        with transaction.atomic():
            mark = _rows(
                "INSERT INTO procrastinate_periodic_defers "
                "(task_name, periodic_id, defer_timestamp) "
                "VALUES (%s, %s, %s) ON CONFLICT DO NOTHING RETURNING id",
                [*key, stamp],
            )
            if not mark:
                return False
            job_id = pt.task.configure(**pt.configure_kwargs).defer(timestamp=stamp)
            with connection.cursor() as cur:
                cur.execute(
                    "UPDATE procrastinate_periodic_defers SET job_id = %s WHERE id = %s",
                    [job_id, mark[0][0]],
                )
    except AlreadyEnqueued:  # an earlier run waits: no mark either, the next look tries again
        return False
    return True


# --- Page work, server tasks and health checks ----------------------------------------------


def collect_runs(now, since) -> None:
    from core import background
    from core.models import BackgroundRun

    unexpected = (background.GENERAL_FAILURE, background.RESTART_FAILURE)
    failed = BackgroundRun.objects.filter(
        state=BackgroundRun.State.FAILED, finished_at__gte=since
    ).select_related("requested_by")
    for run in failed.order_by("finished_at"):
        work = RUNS.get(run.kind, UNKNOWN)
        if run.error not in unexpected:
            # It ended with a reason in words, on the page of the person who pressed. The
            # board needs to know only where owners wait for it, and that person is given time.
            # A second try of the portal's own that ends so has nobody looking at it.
            tried = _live(Source.RUN, str(run.pk))
            if not tried and (not work.urgent or now - run.finished_at < WAITS[1]):
                continue
            work = Work(PAGE, work.effect, page=work.page, urgent=work.urgent)
        _note(
            Source.RUN,
            str(run.pk),
            run.kind,
            run.pk,
            [run.finished_at],
            work,
            now,
            only_for=None if work.urgent else run.requested_by,
        )


def recover_runs(now) -> None:
    from core.models import BackgroundRun

    rows = FailedWork.objects.filter(source=Source.RUN, state__in=FailedWork.LIVE)
    states = dict(
        BackgroundRun.objects.filter(pk__in=[r.ref for r in rows]).values_list("pk", "state")
    )
    for row in rows:
        state = states.get(row.ref)
        if state == BackgroundRun.State.DONE:
            _end(row, "again" if row.tries and not row.pressed_at else "pressed", now)
        elif state is None or (row.only_for_id and now - row.last_at > RUN_SHOWN):
            _end(row, "closed", now, state=State.CLOSED)


def collect_server(now, since) -> None:
    from core.models import HostTask, UpdateStatus
    from core.task_mail import NOT_RECORDED

    ended = (HostTask.State.SUCCEEDED, HostTask.State.FAILED)
    newest = (
        HostTask.objects.filter(state__in=ended, finished_at__gte=since)
        .order_by("kind", "-finished_at")
        .distinct("kind")
    )
    for task in newest:
        row = _live(Source.SERVER, task.kind)
        if task.state == HostTask.State.FAILED:
            work = server_work(task.kind)
            if task.requested_by_user_id or task.requested_by_id:
                work = Work(PAGE, work.effect, do=work.do, own=work.own)  # a person is on it
            _note(Source.SERVER, task.kind, task.kind, task.pk, [task.finished_at], work, now)
        elif row is not None and task.finished_at > row.last_at:
            _end(row, "again" if row.tries else "pressed", now)
    update = UpdateStatus.objects.first()
    if update is None or not update.state_changed_at:
        return
    row = _live(Source.SERVER, UPDATE)
    if update.state == "failed" and update.state_changed_at >= since:
        if NOT_RECORDED not in (update.message or ""):  # may well be installed
            at = [update.state_changed_at]
            _note(Source.SERVER, UPDATE, UPDATE, None, at, server_work(UPDATE), now)
    elif update.state == "succeeded" and row is not None and update.state_changed_at > row.last_at:
        _end(row, "pressed", now)


def _live(source: str, key: str) -> FailedWork | None:
    return FailedWork.objects.filter(source=source, key=key, state__in=FailedWork.LIVE).first()


def collect_checks(now) -> None:
    from core import health
    from core.models import AlertState

    failing = dict(
        AlertState.objects.filter(failing=True, since__isnull=False).values_list("name", "since")
    )
    trouble = health.backup_trouble() if "backups" in failing else ""
    for key, (_title, hours, work) in CHECKS.items():
        since = failing.get(SAME_CHECK.get(key, key))
        if "backups" in (key, SAME_CHECK.get(key)):
            if trouble != key:
                since = None  # that check fails for another reason, or passes by now
                last = _latest(Source.CHECK, key)
                order = ("", health.NO_DRILL, health.NO_OFFSITE, health.NO_BACKUP)
                over = order.index(trouble) < order.index(key)  # a more urgent one may hide it
                if over and last and last.state == State.CLOSED and last.how != "passed":
                    # A person closed it, and it is over now: the next one is new.
                    _end(last, "passed", now, state=State.CLOSED, by=last.ended_by)
            elif (last := _latest(Source.CHECK, key)) and last.how == "passed":
                # That trouble was over meanwhile, while the check went on failing for another
                # reason. One a person closed stays closed until the check passes.
                since = max(since, last.ended_at + datetime.timedelta(seconds=1))
        if since is None:
            row = _live(Source.CHECK, key)
            if row is not None:
                _end(row, "passed", now)
        elif now - since >= datetime.timedelta(hours=hours):
            _note(Source.CHECK, key, key, None, [since], work, now)


# --- 3: running it again --------------------------------------------------------------------


def _run_again(row: FailedWork, actor=None) -> bool:
    """Start it once more. False: another run of it waits already."""
    if row.source == Source.JOB:
        # A new job with the old one's arguments, which are copied unread. Not the same job
        # again: its count of tries tells some jobs what they did already, and the activity
        # log keeps one result for each job.
        try:
            with transaction.atomic():
                made = _rows(
                    "INSERT INTO procrastinate_jobs (queue_name, task_name, priority, lock, "
                    "lock_mode, queueing_lock, args) SELECT queue_name, task_name, priority, "
                    "lock, lock_mode, queueing_lock, args FROM procrastinate_jobs "
                    "WHERE id = %s AND status = 'failed' RETURNING id",
                    [row.ref],
                )
                if made:  # its own failure is no other trouble
                    _settled(row.ref)
        except DatabaseError:  # another run with its queueing lock waits
            return False
        if made:
            row.ref = made[0][0]
        return bool(made)
    if row.source == Source.RUN:
        from core import background

        return background.again(row.ref, actor=actor)
    from core import backup_schedule

    return row.name == "backup" and backup_schedule.request_again()


def try_due(now) -> int:
    from comms.texts import daytime

    if held(now):
        return 0
    done = 0
    due = FailedWork.objects.filter(state__in=FailedWork.LIVE, next_try_at__lte=now)
    for pk in due.values_list("pk", flat=True):
        with transaction.atomic():
            row = FailedWork.objects.select_for_update().get(pk=pk)
            if row.state not in FailedWork.LIVE or not row.next_try_at:
                continue
            if work_of(row).people and not daytime(now):
                continue
            if _run_again(row):
                row.tries, row.next_try_at = row.tries + 1, None
                done += 1
            elif now - row.last_at > BLOCKED_FOR:
                row.state, row.next_try_at = State.OPEN, None
            else:
                row.next_try_at = now + BLOCKED_WAIT
            row.save(update_fields=["state", "ref", "tries", "next_try_at"])
    return done


def can_run(row: FailedWork) -> bool:
    if row.state not in FailedWork.LIVE or work_of(row).mode != AGAIN:
        return False
    if row.source == Source.JOB:
        return _job_status(row.ref) == "failed"
    if row.source == Source.RUN:
        from core.models import BackgroundRun

        return BackgroundRun.objects.filter(pk=row.ref, state=BackgroundRun.State.FAILED).exists()
    return row.source == Source.SERVER and row.name == "backup"


def press(actor, pk: int, *, request=None) -> FailedWork:
    """ "Run it again": the same run once more, nothing newly allowed."""
    from audit.services import record_event
    from core import policy, restored

    policy.require(actor, "failed_work.handle")
    with transaction.atomic():
        row = FailedWork.objects.select_for_update().filter(pk=pk, only_for=None).first()
        if row is None or not can_run(row):
            raise CannotRun("Nothing to run again here: it already runs, or it is done.")
        if row.source == Source.JOB and restored.holding_now():  # it would skip its work
            raise CannotRun(
                "The portal was restored from a backup, and its automatic jobs wait until it "
                "knows the payments made since. Run this again once they have resumed."
            )
        if not _run_again(row, actor):
            raise CannotRun("Another run of it is waiting already. Look again in a few minutes.")
        row.state, row.pressed_at, row.next_try_at = State.TRYING, timezone.now(), None
        row.tries += 1
        row.save(update_fields=["state", "ref", "pressed_at", "next_try_at", "tries"])
        record_event(
            "system.failed_work_again",
            request=request,
            actor=actor,
            metadata={"source": row.source, "work": row.name},
        )
    return row


def of_job(name: str, job_id: int) -> FailedWork | None:
    """What a person decided about this job (for a job that ``asks`` first)."""
    rows = FailedWork.objects.filter(source=Source.JOB, name=name, ref=job_id)
    return rows.order_by("-pk").first()


def close(actor, pk: int, *, request=None) -> FailedWork:
    """ "Dealt with another way": off the list; the next failure starts a new one."""
    from audit.services import record_event
    from core import policy

    policy.require(actor, "failed_work.handle")
    with transaction.atomic():
        row = FailedWork.objects.select_for_update().filter(pk=pk, only_for=None).first()
        if row is None or row.state not in FailedWork.LIVE:
            raise CannotRun("That is off the list already.")
        _end(row, "closed", timezone.now(), state=State.CLOSED, by=actor)
        record_event(
            "system.failed_work_closed",
            request=request,
            actor=actor,
            metadata={"source": row.source, "work": row.name},
        )
    return row


# --- 5: telling the board -------------------------------------------------------------------


def _step(row: FailedWork, work: Work, runs: bool = True) -> str:
    if work.do and (not work.asks or (runs and not row.pressed_at)):
        return work.do
    if work.mode == AGAIN and not runs:
        if row.source == Source.JOB and _job_status(row.ref) is None:
            return (
                "It is too long ago to run it again from here. Do it from the page it belongs "
                "to, then choose Dealt with."
            )
        return "Nothing now: it is running again. Look here in a few minutes."
    if work.mode == AGAIN and restored_at(timezone.now()):
        return (
            "The portal was just restored from a backup and may have forgotten what it did after "
            "that backup. Check first whether this was done already, then press Run it again on "
            "the Failed work page."
        )
    if work.mode == AGAIN:
        return "Press Run it again on the Failed work page. Nothing is sent or charged twice."
    return "Nothing is lost: it goes on with what is left as soon as a run works."


def _needs_someone():
    rows = FailedWork.objects.filter(state=State.OPEN, only_for=None).order_by("first_at", "pk")
    return [(row, work) for row in rows if not (work := work_of(row)).own]


def tell(now) -> int:
    """One email for everything that newly needs someone. How many it names."""
    from comms import board_notice

    new = [(row, work) for row, work in _needs_someone() if row.told_at is None]
    recently = FailedWork.objects.filter(told_at__gt=now - TELL_EVERY).exists()
    if not new or recently:
        return 0
    new.sort(key=lambda pair: not pair[1].urgent)
    lines = []
    for row, work in new[:MAX_LINES]:
        lines.append(f"{title(row)}\n{work.effect}\nWhat to do: {_step(row, work, can_run(row))}")
    if len(new) > MAX_LINES:
        lines.append(f"And {len(new) - MAX_LINES} more on the page.")
    link = reverse("failed_work")
    one = len(new) == 1
    subject = title(new[0][0]) if one else f"{len(new)} things the portal does did not finish"
    intro = (
        "Something the portal does by itself did not work, and it could not fix it alone."
        if one
        else "Some things the portal does by itself did not work, and it could not fix them alone."
    )
    urgent = any(work.urgent for _row, work in new)
    with transaction.atomic():
        FailedWork.objects.filter(pk__in=[row.pk for row, _work in new]).update(told_at=now)
        board_notice.record(
            subject,
            "\n\n".join([intro, *lines, f"{settings.PORTAL_BASE_URL}{link}"]),
            link=link,
            area="System administration",
            due=timezone.localdate(now) if urgent else None,
        )
    return len(new)


# --- The sweep ------------------------------------------------------------------------------


def _since(now) -> datetime.datetime:
    """Failures from before this watch began are never reported: they are long past."""
    beat, _ = Heartbeat.objects.get_or_create(name=SINCE_BEAT, defaults={"at": now})
    return max(beat.at, now - LOOK_BACK)


def run_all(steps) -> list:
    """The results of every step. One that breaks never stops the others; the job still ends
    as failed. Also for any other job made of parts."""
    problem, out = None, []
    for step in steps:
        try:
            out.append(step())
        except Exception as exc:
            logger.error("failed_work.step", extra={"error": type(exc).__name__})
            problem = problem or exc
    if problem is not None:
        raise problem
    return out


def sweep(now=None) -> bool:
    from core.locks import held_alone

    now = now or timezone.now()
    with held_alone(FailedWork, LOCK) as mine:
        if not mine:
            return False
        since = _since(now)
        cut_off: set[int] = set()
        run_all(
            (
                lambda: cut_off.update(release_cut_off(now, since)),
                lambda: recover_jobs(now),
                lambda: open_after_restore(now),
                lambda: collect_jobs(now, since, cut_off),
                lambda: recover_runs(now),
                lambda: collect_runs(now, since),
                lambda: collect_server(now, since),
                lambda: collect_checks(now),
                lambda: try_due(now),
                lambda: start_late(now),
                lambda: tell(now),
                lambda: FailedWork.objects.filter(ended_at__lt=now - KEEP).delete(),
            )
        )
    return True


def checks_only(now=None) -> bool:
    """From the web container (the server's health timer), for when no worker runs."""
    from core.locks import held_alone

    now = now or timezone.now()
    with held_alone(FailedWork, LOCK) as mine:
        if mine:
            run_all((lambda: collect_checks(now), lambda: tell(now)))
        return bool(mine)


# --- Showing --------------------------------------------------------------------------------


@dataclass
class Shown:
    row: FailedWork
    title: str
    effect: str
    step: str
    can_run: bool
    url: str
    how: str

    @property
    def failures(self) -> int:
        """How often it failed. A job that only ran late never did, a health check goes on
        failing, and what a job reported (``REPORTS``) counts homes or mailings."""
        counts = self.row.how != "late" and self.row.source != Source.CHECK
        return self.row.count if counts else 0


def _page_url(work: Work, names: set[str]) -> str:
    if not work.page or work.page not in names:
        return ""
    try:
        return reverse(work.page)
    except NoReverseMatch:
        return ""


def shown(user, now=None) -> dict[str, list[Shown]]:
    from core.page_search import page_names

    now = now or timezone.now()
    names = page_names(user)

    def show(rows) -> list[Shown]:
        out = []
        for row in rows:
            work, runs = work_of(row), can_run(row)
            out.append(
                Shown(
                    row,
                    title(row),
                    work.effect,
                    _step(row, work, runs),
                    runs,
                    _page_url(work, names),
                    HOW.get(row.how, ""),
                )
            )
        return out

    board = FailedWork.objects.filter(only_for=None).select_related("ended_by")
    return {
        "open": show(board.filter(state=State.OPEN).order_by("first_at", "pk")),
        "trying": show(board.filter(state=State.TRYING).order_by("first_at", "pk")),
        "ended": show(board.filter(ended_at__gte=now - SHOWN).order_by("-ended_at", "-pk")[:50]),
    }


def board_items(user) -> list:
    """My items: what needs someone, for the board and the sysadmins, and a person's own
    page work that ended without its result."""
    from core import policy
    from core.my_items import Item

    if not policy.roles_for(user).groups & {policy.BOARD, policy.SYSADMIN, policy.MANAGER}:
        return []
    area = "System administration"
    out = []
    rows = list(FailedWork.objects.filter(state=State.OPEN).order_by("first_at", "pk"))
    mine = [r for r in rows if r.only_for_id == user.pk]
    if mine:
        from core.models import BackgroundRun

        pages = dict(
            BackgroundRun.objects.filter(pk__in=[r.ref for r in mine]).values_list("pk", "params")
        )
        for row in mine:
            url = (pages.get(row.ref) or {}).get("page") or reverse("my_items")
            words = "Open the page and start it again."
            out.append(Item(area, title(row), words, url, "warning", None, nav="", icon="alert"))
    if not policy.can(user, "failed_work.handle"):
        return out
    board = [(r, w) for r in rows if r.only_for_id is None and not (w := work_of(r)).own]
    url = reverse("failed_work")
    if len(board) > MAX_ITEMS:
        words = "The portal could not fix them alone. Open the list to run them again."
        many = f"{len(board)} things the portal does did not finish"
        return [*out, Item(area, many, words, url, "warning", None, nav="", icon="alert")]
    for row, work in board:
        tone = "danger" if work.urgent else "warning"
        out.append(Item(area, title(row), work.effect, url, tone, None, nav="", icon="alert"))
    return out
