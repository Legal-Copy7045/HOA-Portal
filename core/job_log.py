"""What each background job did and why the worker stopped (D-JOB-LOG, 2026-12-30: "a lot of my
questions are going to be 'why'").

``middleware`` runs around every job of the worker (``manage.py run_worker`` installs it) and
keeps one ``JobRun``: when it started, how long it took, how it ended and what it said. That is
its result and the names of the events the portal's own code logged meanwhile, with the same
safe codes as the Error reports (``core.issue_log``); a failure gives the class of the error,
never its message (D45). Events and errors are for those who see the Error reports; the
result is for all who see the page. A result in words loses passwords, keys, names, home
addresses and contact details before it is stored.

``began``, ``seen`` and ``ended`` keep one ``WorkerLife`` row. A worker that ran out of memory
can't say so itself: the next one reads how the last one ended and puts it on the timeline.
"""

from __future__ import annotations

import collections
import contextvars
import datetime
import logging
import re
import time
from pathlib import Path

from django.conf import settings
from django.db import DatabaseError, connection, transaction
from django.utils import timezone

from core import issue_log

logger = logging.getLogger(__name__)

KEPT = datetime.timedelta(days=30)
KEPT_OFTEN = datetime.timedelta(days=2)  # jobs that run many times a day and went well
MAX_SAID = 2_000
MAX_EVENTS = 40
MAX_PARTS = 40
# Their result, and how long they took, would tell whether an address typed on the sign-in help
# has a login, which that page never says: a run of these that went well is not kept.
UNTOLD = {"send_recovery_link", "record_setup_link_request"}
# Queued by a job that runs all day, seconds later (while someone is texting, D-SMS-HELPER).
FOLLOW_UPS = {"answer_texts_again"}
WAIT = 20  # seconds a worker that failed waits for a database that is away
QUIET = datetime.timedelta(hours=1)  # a worker that keeps stopping is said once an hour
SHORT_LIFE = datetime.timedelta(minutes=5)
WORKER_KEY = "worker_start"

_NAME = re.compile(r"^[a-z][a-z0-9_]*$")
_events: contextvars.ContextVar[collections.deque | None] = contextvars.ContextVar(
    "job_events", default=None
)

# --- What a job said ----------------------------------------------------------------------------


class _Listener(logging.Handler):
    """The events the portal's own code logs while a job runs (each job has its own thread)."""

    # The part of the worker that failed: it then stops as if it had been asked to.
    fault = ""

    def emit(self, record: logging.LogRecord) -> None:
        if getattr(record, "action", "") == "side_task_failed" and record.exc_info:
            _Listener.fault = getattr(record.exc_info[0], "__name__", "")
        said = _events.get()
        if said is None or record.name.partition(".")[0] not in issue_log.OUR_APPS:
            return
        try:
            name = issue_log.event_name(record)
            if name == issue_log.WITHHELD:
                return
            line = " ".join(part for part in (name, issue_log._extras(record)) if part)
            if not said or said[-1] != line:
                said.append(line)
        except Exception:  # a log line never breaks the job that wrote it
            self.handleError(record)


def _value(value) -> str:
    if isinstance(value, bool):
        return "yes" if value else "no"
    if isinstance(value, (int, float, str)):
        return str(value)
    if isinstance(value, (list, tuple, set, frozenset)):
        return f"{len(value)} item{'' if len(value) == 1 else 's'}"
    return ""


def _result(value) -> str:
    """The job's result in words; a record or another object says nothing."""
    if isinstance(value, dict):
        parts = [
            (str(k), " ".join(_value(v).split()), v) for k, v in list(value.items())[:MAX_PARTS]
        ]
        # One to a line, here and in the database: a hidden value takes the rest of its line along.
        words = "\n".join(f"{k}: {v}" for k, v, _ in parts if v)
        plain = all(_NAME.match(k) and not isinstance(v, str) for k, _, v in parts)
    else:
        words, plain = _value(value), not isinstance(value, str)
    if not plain:
        from accounts.connector_logs import clean_log

        # All of it at once: a key can be what tells that its value is a secret.
        words = str(clean_log(words, MAX_SAID))
    return words


def _write(work) -> None:
    """Twice: a database that was started again leaves this thread a dead connection."""
    try:
        with transaction.atomic():
            work()
    except DatabaseError:
        if connection.in_atomic_block or connection.is_usable():
            raise  # a live connection stays: the hourly look at failed work holds a lock on it
        connection.close()
        with transaction.atomic():
            work()


def _store(task: str, **fields) -> None:
    from core.models import JobRun

    try:
        # The name as it is: the cleaner would hide half of "sweep_secret_choices".
        _write(lambda: JobRun.objects.create(task=task[:80], **fields))
    except Exception as exc:  # the log never fails the job it describes
        logger.warning("job_log.not_kept", extra={"error": type(exc).__name__})


def middleware(call_next, context, worker):
    """Procrastinate task middleware: keep how this run went."""
    from core.job_health import short_name
    from core.models import JobRun

    job = context.job
    lines: collections.deque[str] = collections.deque(maxlen=MAX_EVENTS)  # the last ones
    token = _events.set(lines)
    started, clock = timezone.now(), time.monotonic()
    outcome, said = JobRun.Outcome.DONE, ""
    try:
        result = call_next()
        try:
            said = _result(result)
        except Exception as exc:
            said = "left out, it could not be cleaned"
            logger.warning("job_log.result_left_out", extra={"error": type(exc).__name__})
        return result
    except BaseException as exc:
        outcome = JobRun.Outcome.FAILED
        lines.append(f"Ended with {type(exc).__name__}")
        raise
    finally:
        _events.reset(token)
        seconds = time.monotonic() - clock
        events = "\n".join(lines)
        if len(events) > MAX_SAID:  # the end is what tells most
            events = events[-MAX_SAID:].partition("\n")[2]
        name = short_name(job.task_name)
        if name not in UNTOLD or outcome != JobRun.Outcome.DONE:
            _store(
                name,
                job_id=job.id,
                started_at=started,
                seconds=round(seconds, 2),
                outcome=outcome,
                tries=(job.attempts or 0) + 1,
                said=said[:MAX_SAID],
                events=events,
            )


def cut_off(job_id: int, task: str, started, tries_before: int) -> None:
    """A run whose worker was gone (``failed_work.release_cut_off``): nobody saw how long."""
    from core.job_health import short_name
    from core.models import JobRun

    tries = (tries_before or 0) + 1
    if started is None or JobRun.objects.filter(job_id=job_id, tries=tries).exists():
        return  # killed just after the run was kept, before the queue heard of its end
    _store(
        short_name(task),
        job_id=job_id,
        started_at=started,
        outcome=JobRun.Outcome.CUT_OFF,
        tries=tries,
    )


def install(app) -> None:
    """Around every job of this worker. Last, so that Procrastinate's own connection cleaning
    stays outside it. The options are changed in place: ``app`` only stands for the real one,
    and an attribute set on it would reach no worker."""
    others = [m for m in app.worker_defaults.get("task_middleware") or [] if m is not middleware]
    app.worker_defaults["task_middleware"] = [*others, middleware]
    root = logging.getLogger()
    if not any(isinstance(h, _Listener) for h in root.handlers):
        root.addHandler(_Listener(level=logging.INFO))


def often() -> set[str]:
    """The jobs that run many times a day by themselves."""
    from procrastinate.contrib.django import app

    from core import job_health, job_times

    every = {job_health.short_name(key[0]) for key in app.periodic_registry.periodic_tasks}
    return (every - set(job_times._usual())) | FOLLOW_UPS


def purge(now=None) -> int:
    from core.models import JobRun

    now = now or timezone.now()
    old, _ = JobRun.objects.filter(started_at__lt=now - KEPT).delete()
    fine = JobRun.objects.filter(task__in=often(), outcome=JobRun.Outcome.DONE)
    usual, _ = fine.filter(started_at__lt=now - KEPT_OFTEN).delete()
    return old + usual


def runs(names: list[str] | None = None):
    """The runs kept, newest first: of these jobs, or all but the ones that run all day long
    and went well."""
    from core.models import JobRun

    rows = JobRun.objects.order_by("-started_at", "-pk")
    if names is not None:
        return rows.filter(task__in=names)
    return rows.exclude(task__in=often(), outcome=JobRun.Outcome.DONE)


# --- Why the worker stopped ---------------------------------------------------------------------


def _server_started() -> datetime.datetime | None:
    """When the server itself was last started (Linux tells a container too)."""
    try:
        lines = Path("/proc/stat").read_text(encoding="ascii").splitlines()
        seconds = next(int(line.split()[1]) for line in lines if line.startswith("btime "))
    except (OSError, ValueError, IndexError, StopIteration):
        return None
    return datetime.datetime.fromtimestamp(seconds, tz=datetime.UTC)


def _restored_since(at) -> bool:
    """Was the data put back from a backup after ``at``? What it says of the last worker is then
    as old as the backup."""
    from audit.models import AuditEvent
    from core.restored import MARKED

    return AuditEvent.objects.filter(action=MARKED, occurred_at__gt=at).exists()


def _why(life) -> tuple[str, bool]:
    """How the worker of ``life`` ended, and whether that is a problem."""
    from core import job_health
    from core.models import WorkerLife

    reason = WorkerLife.Reason
    if life.reason == reason.HUNG:
        return f"it stopped itself to free a job that hung: {job_health.what(life.detail)}", True
    if life.reason == reason.ERROR:
        return f"it ended with an error ({life.detail})", True
    if life.release != settings.APP_RELEASE:
        return f"the portal went from release {life.release} to {settings.APP_RELEASE}", False
    booted = _server_started()
    if booted is not None and booted > life.last_seen_at:
        if life.reason == reason.ASKED:
            return "the server was restarted", False
        return "the server itself went down without stopping it first, such as a power cut", True
    if life.reason == reason.ASKED:
        return "it was asked to stop, as a restart of the portal does", False
    return (
        "it ended without a word. Most often it used more memory than it may, was stopped by "
        "force while a job was still running, or lost the database for longer than it could wait",
        True,
    )


def _away(life, now) -> str:
    minutes = round((now - (life.ended_at or life.last_seen_at)).total_seconds() / 60)
    if minutes < 1:
        return "less than a minute"
    if minutes < 120:
        return f"{minutes} minute{'' if minutes == 1 else 's'}"
    return f"{round(minutes / 60)} hours"


def _tell(life, now) -> bool:
    """Say how the last worker ended; False when the timeline could not take it."""
    from core import ops_timeline
    from core.models import OpsEvent, OpsEventKind

    if _restored_since(life.last_seen_at):
        said = "The background worker started again: the portal was restored from a backup."
        return ops_timeline.record(OpsEventKind.JOBS, said, key=WORKER_KEY) is not None
    why, problem = _why(life)
    short = (life.ended_at or life.last_seen_at) - life.started_at < SHORT_LIFE
    told = OpsEvent.objects.filter(key=WORKER_KEY, state="problem", at__gte=now - QUIET)
    if problem and short and told.exists():
        return True
    row = ops_timeline.record(
        OpsEventKind.JOBS,
        f"The background worker started again: {why}. Away: {_away(life, now)}.",
        key=WORKER_KEY,
        state="problem" if problem else "info",
    )
    return row is not None


_kept = False  # is the row about this process? Not while the database was away at its start
_since = None  # when this process started, while its row could not be written yet


def began(now=None) -> None:
    """A worker starts: say how the last one ended, then keep this one. Never stops it."""
    global _kept, _since
    from core.models import WorkerLife

    now = _since = now or _since or timezone.now()
    _kept = False
    try:
        life = WorkerLife.objects.filter(pk=1).first()
        if life is not None and not _tell(life, now):
            return  # the row of the last worker stays; ``seen`` tries again
        WorkerLife.objects.update_or_create(
            pk=1,
            defaults={
                "started_at": now,
                "last_seen_at": now,
                "ended_at": None,
                "reason": "",
                "detail": "",
                "release": settings.APP_RELEASE,
            },
        )
        _kept, _since = True, None
    except Exception as exc:
        logger.warning("job_log.start_not_kept", extra={"error": type(exc).__name__})


def seen() -> None:
    """Every half minute, on the watch's own connection."""
    from core.models import WorkerLife

    if not _kept:
        began()
        return
    WorkerLife.objects.filter(pk=1).update(last_seen_at=timezone.now())


def ended(reason: str, detail: str = "") -> None:
    """The worker ends; the first reason given is the one that counts."""
    from core.models import WorkerLife

    if not _kept:
        return
    now = timezone.now()
    words = {"reason": reason, "detail": detail[:120], "ended_at": now, "last_seen_at": now}
    # A database that is away is itself what ends most workers: give it a moment to come back.
    until = time.monotonic() + WAIT if reason == "error" else None
    while True:
        try:
            _write(lambda: WorkerLife.objects.filter(pk=1, reason="").update(**words))
            return
        except Exception as exc:
            wait = until is not None and isinstance(exc, DatabaseError)
            if not wait or time.monotonic() >= until:
                logger.warning("job_log.end_not_kept", extra={"error": type(exc).__name__})
                return
        time.sleep(2)


def stopped() -> None:
    """The worker ended by itself: it was asked to, unless a part of it had failed."""
    fault, _Listener.fault = _Listener.fault, ""
    if fault:
        ended("error", fault)
    else:
        ended("asked")
