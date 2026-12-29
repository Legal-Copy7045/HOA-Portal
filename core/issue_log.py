"""Error reports (0.82.0, owner 2026-12-07): the last week of problems, for support.

"A debug feature where I can export the errors or issues and provide them to
you for more expedient resolution; it only needs to hold info from 7 days."

Four sources, read together on Server > Error reports (sysadmins):

* server errors: the existing signatures (D45, ``core.errors``), now with a
  short traceback (``ErrorSignature.frames``);
* logged problems: ``IssueLogHandler`` (a logging handler on the root logger,
  WARNING and up) counts every warning or error the portal's own code logs,
  failed email and mail sends, and failed background jobs (Procrastinate's
  "job_error") in ``core.IssueRecord``, per hour and signature;
* failed server tasks: ``core.HostTask`` rows that failed;
* failed background jobs: Procrastinate's own job table (as job health reads
  it), so a failure is listed even when its log line was not caught.

Privacy (CLAUDE.md, logging rule): only event names (the event name a log
call's unformatted message starts with; any other message is withheld and
grouped by its call site, ``event_name``), logger and task names,
exception classes, "file:line in function" frames, a few named codes
(``SAFE_EXTRAS``) and counts are kept. Never a log message's free text from
a library, a request, query string, cookie, header, local variable,
exception message, email address, IP address or phone number. Every string
passes ``core.log_clean.clean_line`` when it is stored and again when it is
shown or exported. Kept ``RETENTION_DAYS`` (the daily
``core.tasks.purge_issue_records``).
"""

from __future__ import annotations

import asyncio
import datetime
import hashlib
import json
import logging
import re
import threading
import time

from django.conf import settings
from django.utils import timezone

from core.log_clean import clean_line

RETENTION_DAYS = 7
# A burst of the same warning costs one row update each; past this many in a
# minute (per process) the rest of that minute is not counted.
MAX_PER_MINUTE = 300
# The portal's own code: only these loggers' events are kept (a library's
# warning text can carry a host name, a user name or an address).
OUR_APPS = frozenset(
    {
        "core",
        "accounts",
        "audit",
        "community",
        "comms",
        "operations",
        "documents",
        "governance",
        "arc",
        "compliance",
        "analytics",
        "ledger",
        "payments",
        "reports",
    }
)
# Events about sending email, texts, push and paper mail.
MAIL_EVENTS = (
    "email.",
    "bounces.",
    "delivery.",
    "inbox.",
    "push.",
    "sms.",
    "comms.document_email",
    "comms.service_send",
    "click2mail",
    "postgrid",
    "docupost",
    "print_mail",
    "host_tasks.notify",
)
MAIL_LOGGERS = ("core.email", "comms.")
# Extra fields kept from a log call (named codes, never free text): the value
# must be a number, a yes/no or a short code made of letters, digits and . _ : -
SAFE_EXTRAS = (
    "exc_type",
    "exc_code",
    "code",
    "error",
    "kind",
    "status",
    "action",
    "reason",
    "provider",
    "service",
    "area",
    "step",
    "stage",
    "state",
    "failed",
    "count",
)
_CODE = re.compile(r"^[A-Za-z0-9_.:-]{1,60}$")
# Skipped entirely: request logging (server errors are signatures already;
# 4xx answers are not problems) and this module's own logger.
_SKIP_LOGGERS = ("django.request", "django.server", "core.issue_log")

logger = logging.getLogger(__name__)
_local = threading.local()
_budget = {"minute": 0, "used": 0}
_budget_lock = threading.Lock()


# --- Capture -------------------------------------------------------------------------------


def _short_task(name) -> str:
    return str(name or "").rsplit(".", 1)[-1][:80]


def _extras(record: logging.LogRecord) -> str:
    parts = []
    for key in SAFE_EXTRAS:
        value = getattr(record, key, None)
        if isinstance(value, (bool, int)):
            parts.append(f"{key}={int(value)}")
        elif isinstance(value, str) and _CODE.match(value):
            parts.append(f"{key}={value}")
    return clean_line(" ".join(parts))[:300]


def _is_mail(logger_name: str, event: str) -> bool:
    return logger_name.startswith(MAIL_LOGGERS) or event.startswith(MAIL_EVENTS)


# The portal's logging convention (core.logging): a log call's message is an
# event name such as "email.send_failed", with details in ``extra``.
_EVENT_NAME = re.compile(r"^([a-z0-9_]+(?:\.[a-z0-9_]+)+)(?=\s|$)")
WITHHELD = "(message withheld)"


def event_name(record: logging.LogRecord) -> str:
    """The event name a log call starts with, read from its unformatted
    message (``record.msg``): the arguments are never applied, and any text
    after the name is dropped. A message that does not start with an event
    name (free text, an f-string, "%s") is withheld: it could carry a name,
    a phone number or an address (0.82.0 review R-1)."""
    msg = record.msg if isinstance(record.msg, str) else ""
    found = _EVENT_NAME.match(msg)
    if not found:
        return WITHHELD
    return clean_line(found.group(1))[:200] or WITHHELD


def describe(record: logging.LogRecord) -> dict | None:
    """The fields kept for one log record, or None when it is not kept."""
    from core import errors

    name = record.name or ""
    if record.levelno < logging.WARNING or name.startswith(_SKIP_LOGGERS):
        return None
    top = name.split(".", 1)[0]
    if top == "procrastinate":
        # The job's call string carries its arguments: only the task name
        # and Procrastinate's action code are kept, never the message.
        job = getattr(record, "job", None)
        task = _short_task(job.get("task_name") if isinstance(job, dict) else "")
        action = getattr(record, "action", "")
        action = action if isinstance(action, str) and _CODE.match(action) else "worker"
        kind = "job"
        source = clean_line(task or name)[:120]
        event = clean_line(f"{action}: {task}" if task else action)[:200]
        details = ""
    elif top in OUR_APPS:
        event = event_name(record)
        kind = (
            "mail"
            if _is_mail(name, event)
            else ("error" if record.levelno >= logging.ERROR else "warning")
        )
        source = clean_line(name)[:120]
        details = _extras(record)
    else:
        return None
    exc_type = where = frames = ""
    if record.exc_info and record.exc_info[0]:
        exc_type = record.exc_info[0].__name__[:120]
        tb = record.exc_info[2]
        if tb is not None:
            where = clean_line(errors.where_from_traceback(tb))[:300]
            frames = errors.frames_from_traceback(tb)
    if not where and event == WITHHELD and record.pathname:
        # A message that is not an event name is never kept: the call site
        # (file, line, function) keeps such problems apart instead.
        where = clean_line(errors.call_site(record.pathname, record.lineno, record.funcName))[:300]
    return {
        "kind": kind,
        "level": logging.getLevelName(record.levelno)[:10],
        "source": source,
        "event": event,
        "exc_type": exc_type,
        "where": where,
        "frames": frames,
        "details": details,
        "release": str(getattr(settings, "APP_RELEASE", "") or "")[:40],
    }


def fingerprint(fields: dict) -> str:
    key = "|".join(
        str(fields[k]) for k in ("kind", "level", "source", "event", "exc_type", "where", "release")
    )
    return hashlib.sha256(key.encode()).hexdigest()[:40]


def store(fields: dict, *, now=None) -> None:
    """Count one problem under its signature for the current hour."""
    from django.db import IntegrityError, transaction
    from django.db.models import F

    from core.models import IssueRecord

    now = now or timezone.now()
    hour = now.replace(minute=0, second=0, microsecond=0)
    fp = fingerprint(fields)
    rows = IssueRecord.objects.filter(hour=hour, fingerprint=fp)
    if rows.update(count=F("count") + 1, last_seen=now):
        return
    try:
        with transaction.atomic():
            IssueRecord.objects.create(
                hour=hour, fingerprint=fp, count=1, first_seen=now, last_seen=now, **fields
            )
    except IntegrityError:  # another process created it first
        rows.update(count=F("count") + 1, last_seen=now)


# Records that must be written on a connection of their own (the worker's
# event loop, or inside a transaction) go to one writer thread per process
# through a bounded queue: the caller never waits for the database, and
# when the queue is full the record is dropped (0.82.0 review R-8; it was a
# new thread per record and up to two seconds' wait).
QUEUE_SIZE = 1000
_writer = {"pid": None, "queue": None, "thread": None}
_writer_lock = threading.Lock()


def _write_from_queue(q) -> None:
    from django.db import connections

    _local.busy = True  # this thread's own logging is never captured
    while True:
        fields, now = q.get()
        try:
            store(fields, now=now)
        except Exception:  # noqa: S110  # nosec B110 - monitoring must never break the caller
            pass
        finally:
            q.task_done()
            if q.empty():
                connections.close_all()  # this thread's own connection only


def _queue():
    """This process's queue, with its writer thread running (started on
    first use, and again in a forked child)."""
    import os
    import queue

    pid = os.getpid()
    with _writer_lock:
        thread = _writer["thread"]
        if _writer["pid"] != pid or thread is None or not thread.is_alive():
            q = queue.Queue(maxsize=QUEUE_SIZE)
            thread = threading.Thread(
                target=_write_from_queue, args=(q,), name="issue-log-writer", daemon=True
            )
            thread.start()
            _writer.update(pid=pid, queue=q, thread=thread)
        return _writer["queue"]


def _enqueue(fields: dict, now) -> bool:
    """Hand a record to the writer thread without waiting; False when the
    queue is full (the record is dropped)."""
    import queue

    try:
        _queue().put_nowait((fields, now))
    except queue.Full:
        return False
    return True


def _within_budget() -> bool:
    minute = int(time.monotonic() // 60)
    with _budget_lock:
        if _budget["minute"] != minute:
            _budget["minute"], _budget["used"] = minute, 0
        _budget["used"] += 1
        return _budget["used"] <= MAX_PER_MINUTE


def _must_use_own_connection() -> bool:
    """Inside the event loop (the worker) the ORM may not run; inside a
    transaction a write would share its fate (and could hide a broken one):
    both hand the record to the writer thread (``_enqueue``), which has its
    own connection."""
    from django.db import connection

    try:
        asyncio.get_running_loop()
        return True
    except RuntimeError:
        return connection.in_atomic_block


class IssueLogHandler(logging.Handler):
    """Root-logger handler (``LOGGING`` in settings): every kept record is
    counted in ``core.IssueRecord``. Never raises, never recurses."""

    def emit(self, record: logging.LogRecord) -> None:
        if getattr(_local, "busy", False):
            return
        try:
            from django.apps import apps

            if not getattr(settings, "ISSUE_LOG_CAPTURE", False) or not apps.ready:
                return
            fields = describe(record)
            if fields is None or not _within_budget():
                return
            now = timezone.now()
            if _must_use_own_connection():
                _enqueue(fields, now)
                return
            _local.busy = True
            try:
                store(fields, now=now)
            finally:
                _local.busy = False
        except Exception:  # noqa: S110  # nosec B110 - monitoring must never break the caller
            pass


# --- Purge ---------------------------------------------------------------------------------


def purge(now=None) -> int:
    """Remove problems older than RETENTION_DAYS, and the short tracebacks of
    server error signatures of that age (the signatures themselves stay for
    System status, ``core.errors.RETENTION_DAYS``)."""
    from core.models import ErrorSignature, IssueRecord

    cutoff = (now or timezone.now()) - datetime.timedelta(days=RETENTION_DAYS)
    removed, _ = IssueRecord.objects.filter(hour__lt=cutoff).delete()
    ErrorSignature.objects.filter(hour__lt=cutoff).exclude(frames="").update(frames="")
    return removed


# --- The report ----------------------------------------------------------------------------


def _clean(value):
    if isinstance(value, str):
        return "\n".join(clean_line(line) for line in value.split("\n")) if value else ""
    return value


def _iso(value):
    """Datetimes as ISO 8601 in UTC, for the file."""
    if isinstance(value, datetime.datetime):
        return value.astimezone(datetime.UTC).isoformat(timespec="seconds")
    if isinstance(value, list):
        return [_iso(v) for v in value]
    if isinstance(value, dict):
        return {k: _iso(v) for k, v in value.items()}
    return value


def _cleaned(row: dict) -> dict:
    return {k: _clean(v) for k, v in row.items()}


def _since(now):
    return now - datetime.timedelta(days=RETENTION_DAYS)


def server_errors(since) -> list[dict]:
    from django.db.models import Max, Min, Sum

    from core.models import ErrorSignature

    rows = (
        ErrorSignature.objects.filter(hour__gte=since)
        .values("fingerprint", "exc_type", "route", "method", "where", "status", "release")
        .annotate(
            count=Sum("count"), first=Min("first_seen"), last=Max("last_seen"), frames=Max("frames")
        )
        .order_by("-count", "-last")
    )
    return [_cleaned(r) for r in rows]


def logged_problems(since) -> list[dict]:
    from django.db.models import Max, Min, Sum

    from core.models import IssueRecord

    rows = (
        IssueRecord.objects.filter(hour__gte=since)
        .values("fingerprint", "kind", "level", "source", "event", "exc_type", "where", "release")
        .annotate(
            count=Sum("count"),
            first=Min("first_seen"),
            last=Max("last_seen"),
            frames=Max("frames"),
            details=Max("details"),
        )
        .order_by("-count", "-last")
    )
    labels = dict(IssueRecord.Kind.choices)
    return [{**_cleaned(r), "kind_label": labels.get(r["kind"], r["kind"])} for r in rows]


def failed_server_tasks(since) -> list[dict]:
    """Failed server tasks by kind: how many, the last time and its summary
    (written by the agent as printable ASCII, cleaned again here)."""
    from core.models import HostTask

    out: dict[str, dict] = {}
    rows = (
        HostTask.objects.filter(state=HostTask.State.FAILED, finished_at__gte=since)
        .order_by("-finished_at")
        .values("kind", "finished_at", "summary")[:500]
    )
    labels = dict(HostTask.Kind.choices)
    for r in rows:
        entry = out.get(r["kind"])
        if entry is None:
            out[r["kind"]] = {
                "kind": r["kind"],
                "label": labels.get(r["kind"], r["kind"]),
                "count": 1,
                "first": r["finished_at"],
                "last": r["finished_at"],
                "summary": r["summary"] or "",
            }
        else:
            entry["count"] += 1
            entry["first"] = r["finished_at"]
    return [_cleaned(e) for e in sorted(out.values(), key=lambda e: -e["count"])]


def failed_jobs(since) -> list[dict]:
    """Background jobs that failed for good, by task (Procrastinate's table;
    finished jobs are kept two weeks). Task names only, never arguments."""
    from django.db import connection

    from core import job_health

    with connection.cursor() as cur:
        cur.execute(
            "SELECT j.task_name, count(DISTINCT j.id), min(e.at), max(e.at) "
            "FROM procrastinate_jobs j JOIN procrastinate_events e ON e.job_id = j.id "
            "WHERE j.status = 'failed' AND e.type = 'failed' AND e.at >= %s "
            "AND NOT EXISTS (SELECT 1 FROM procrastinate_events c "
            "WHERE c.job_id = j.id AND c.type = %s) "
            "GROUP BY j.task_name ORDER BY count(DISTINCT j.id) DESC, j.task_name LIMIT 50",
            [since, job_health.CUT_OFF_EVENT],
        )
        found = cur.fetchall()
    return [
        _cleaned(
            {
                "task": job_health.short_name(task),
                "what": job_health.what(task),
                "count": n,
                "first": first,
                "last": last,
            }
        )
        for task, n, first, last in found
    ]


def report(now=None) -> dict:
    """Everything recorded in the last RETENTION_DAYS days, grouped."""
    now = now or timezone.now()
    since = _since(now)
    out = {
        "server_errors": server_errors(since),
        "logged_problems": logged_problems(since),
        "failed_server_tasks": failed_server_tasks(since),
        "failed_jobs": failed_jobs(since),
    }
    out["counts"] = {key: sum(r["count"] for r in rows) for key, rows in out.items()}
    out["groups"] = sum(len(out[k]) for k in out["counts"])
    out["since"] = since
    out["now"] = now
    return out


def export_payload(data: dict) -> dict:
    """The support file: no personal data, so it can be attached to a message."""
    sections = ("server_errors", "logged_problems", "failed_server_tasks", "failed_jobs")
    return {
        "kind": "error_report",
        "format": 1,
        "release": clean_line(str(getattr(settings, "APP_RELEASE", "") or "")),
        "generated_at": _iso(data["now"]),
        "since": _iso(data["since"]),
        "window_days": RETENTION_DAYS,
        "privacy": (
            "Event names, codes, exception classes, file:line in function frames and counts "
            "only: no messages, requests, addresses, names or keys."
        ),
        "counts": data["counts"],
        **{key: _iso(data[key]) for key in sections},
    }


def as_json(data: dict) -> str:
    return json.dumps(export_payload(data), indent=2, default=str)


def as_text(data: dict) -> str:
    """The same report as plain text, for pasting into a message."""
    p = export_payload(data)
    lines = [
        "Error report",
        f"Release {p['release'] or 'unknown'}, generated {p['generated_at']} (UTC), "
        f"the last {p['window_days']} days.",
        p["privacy"],
        "",
    ]

    def frames(text):
        return [f"      {f}" for f in (text or "").split("\n") if f]

    lines.append(f"Server errors ({len(p['server_errors'])} types)")
    for r in p["server_errors"]:
        where = f" in {r['where']}" if r["where"] else ""
        lines.append(
            f"  {r['count']}x {r['exc_type']}{where} ({r['method']} {r['route'] or 'no route'}), "
            f"HTTP {r['status']}, release {r['release'] or 'unknown'}, "
            f"{r['first']} to {r['last']}"
        )
        lines += frames(r.get("frames"))
    lines.append("")
    lines.append(f"Logged problems ({len(p['logged_problems'])} types)")
    for r in p["logged_problems"]:
        exc = f" {r['exc_type']}" if r["exc_type"] else ""
        where = f" in {r['where']}" if r["where"] else ""
        details = f" [{r['details']}]" if r.get("details") else ""
        lines.append(
            f"  {r['count']}x {r['kind_label']} {r['level']}: {r['event']} ({r['source']})"
            f"{exc}{where}{details}, release {r['release'] or 'unknown'}, "
            f"{r['first']} to {r['last']}"
        )
        lines += frames(r.get("frames"))
    lines.append("")
    lines.append(f"Failed server tasks ({len(p['failed_server_tasks'])} types)")
    for r in p["failed_server_tasks"]:
        lines.append(
            f"  {r['count']}x {r['kind']} ({r['label']}), last {r['last']}: {r['summary']}"
        )
    lines.append("")
    lines.append(f"Failed background jobs ({len(p['failed_jobs'])} tasks)")
    for r in p["failed_jobs"]:
        lines.append(f"  {r['count']}x {r['task']} ({r['what']}), last {r['last']}")
    return "\n".join(lines) + "\n"
