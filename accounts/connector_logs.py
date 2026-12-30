"""The Claude connector's reads of the portal's own logs (D-CONNECTOR, owner 2026-12-30: "Yes
add it" to Failed work, then "a lot of my questions are going to be 'why'").

Failed work with its error, every run of a job, the server tasks with what they printed, the
server's events, the health checks and the error reports: each the same as a portal page and
its permission, read only. Running something again stays on the pages.

What a script or a check wrote leaves only through :func:`clean_log`: without the database's
own rows, passwords, keys and tokens (``core.log_clean``, as the Error reports file), names,
home addresses and contact details (D-CONNECTOR-NAMES) and server addresses.
"""

from __future__ import annotations

import datetime
import re
import unicodedata

from django.db import connection
from django.db.models import Q
from django.urls import reverse
from django.utils import timezone

from accounts import connector_names as names
from accounts.connector_reads import _bool, _ct, _hide_contacts, _page, _whole

MAX_LOG = 8_000  # characters of one task's output, when that one task is asked for
MAX_DAYS = 30
DAY_ROWS = 200
MAX_HOURS = 168  # error reports are kept a week
RUN_ROWS = 20  # single runs with what each said

# --- Cleaning -----------------------------------------------------------------------------------

# Server addresses are masked generously (a masked word rather than a leaked address): any run
# of hex digits, colons, dots and zone ids with two or more colons (every IPv6 form, with or
# without a port), except a clock time or a line number, then every dotted IPv4 address.
_IP6_RUN = re.compile(r"[0-9A-Fa-f.:]*:[0-9A-Fa-f.]*:[0-9A-Fa-f.:]*(?:%[\w.]+)?")
_CLOCK = re.compile(r":?\d{1,2}:\d{2}(?::\d{2}(?:\.\d{1,9})?)?")
_LINE_NUMBER = re.compile(r":\d{1,6}:")
_IP4 = re.compile(r"(?<!\d)(?:\d{1,3}\.){3}\d{1,3}(?!\d)")
# The database quotes the row or the statement it stopped at: a person's record, often cut in the
# middle, with that record's own line breaks.
_ROW = re.compile(
    r"^(.*?(?<![A-Z])(?:DETAIL|CONTEXT|STATEMENT|QUERY|parameters):|\s*LINE \d+:)"
    r"(\s*COPY [\w.\"]+, line \d+)?(.*)$"
)
_VALUE = re.compile(r"(invalid input (?:syntax|value) for [^:]+:|value too long for [^:]+:).*")
_LEFT_OUT = " [the record itself is left out]"
# What starts something new after such a row.
_NEW = re.compile(
    r"\s*(?:[A-Z]{4,}:|LINE \d+:|psql:|pg_\w+:|==>|Traceback|"
    r"\[\d{4}-|\[[A-Z]{4,}\]|[\w.-]+ +\| |\d{4}-\d\d-\d\d[ T]\d)"
)
# "The password could not be changed": the cleaner hides all that follows the word, which would
# hide the reason too. Only these whole messages are kept.
_SAFE = re.compile(
    r"\b(password)((?:'s)? (?:could not be (?:changed|read|checked|saved|set|reset)"
    r"|was not (?:changed|accepted|saved|found)|is not set|is missing in [.]env"
    r"|authentication failed(?: for user \"?hoa(?:_app|_owner)?\"?)?)(?:; nothing changed)?\.?)$",
    re.I,
)
_KEPT = "zqkeptwordqz"
_COLOR = re.compile(r"\x1b?\[[0-9;]*m")
_BYTES = re.compile(r"\b\d{10,}(?= ?(?:bytes?|B)\b)")
_ASCII = str.maketrans(
    {"\u2018": "'", "\u2019": "'", "\u201c": '"', "\u201d": '"', "\u2026": "..."}
    | {"\u2013": "-", "\u2014": "-", "\u2212": "-", "\u00a0": " ", "\u00df": "ss"}
    | {"\u00f8": "o", "\u00d8": "O", "\u0142": "l", "\u0141": "L", "\u0111": "d", "\u0110": "D"}
)
# The server's own widths (infra/poc/host-tasks.sh): a line this long may have lost its end.
_CUT_WIDTHS = frozenset({200, 300, 480, 500})
_FAILED_WITH = re.compile(r"^Failed \(exit \d+\): ")


def _no_server_address(match: re.Match) -> str:
    token = match[0]
    plain = (
        not any(c.isalnum() for c in token)
        or _CLOCK.fullmatch(token.rstrip(".:"))
        or _LINE_NUMBER.fullmatch(token)
    )
    return token if plain else "[address]"


def _is_cut(line: str) -> bool:
    # One less: a space at the cut is gone.
    width = len(line) in _CUT_WIDTHS or len(line) + 1 in _CUT_WIDTHS
    return width or line.rstrip("\"' ").endswith("...")


def _whole_end(line: str) -> str:
    """A line that was cut, without an end that may be half a name, an address or a number."""
    if not _is_cut(line):
        return line
    ended = line.rstrip("\"' ")
    # Half a web address can hold a sign-in name and a password, without the "@" after them.
    text = re.sub(r"\S*(?:[\d@]|://)\S*$", "", ended.rstrip("."))
    text = re.sub(r"[\d\s()./+-]*$", "", text)
    return names.current().trim_cut_end(text) + "..."


def _without_rows(lines: list[str]):
    """The lines without what the database quoted, a row's own line breaks included."""
    rest = ""  # what is still open: "sql" up to the next message, or the row read so far
    for line in lines:
        found = _ROW.match(line)
        if rest and not found and not _NEW.match(line):
            if rest != "sql":
                rest = f"{rest}\n{line}"
                rest = rest if _open(rest) and not _is_cut(line) else ""
            continue
        if not found:
            rest = ""
            yield _VALUE.sub(rf"\1{_LEFT_OUT}", line)
            continue
        label, place, row = found.groups()
        sql = label.endswith(("STATEMENT:", "QUERY:"))
        # After a row that was cut, the next line is the script's own again.
        rest = "sql" if sql else row if _open(row) and not _is_cut(line) else ""
        yield f"{label}{place or ''}{_LEFT_OUT}"


def _open(row: str) -> bool:
    """Does the row go on on the next line?"""
    if row.lstrip().startswith("Failing row contains ("):
        return not row.rstrip().endswith(").")  # the database's own end of a row
    return row.count("(") > row.count(")") or row.count('"') % 2 == 1


def _clean_line(line: str) -> str:
    from core.log_clean import LINE_READ, clean_line

    # Accents and typed quotes as plain letters, or the next step drops them and "José" is
    # no longer a name on record.
    line = unicodedata.normalize("NFKD", line.translate(_ASCII))
    line = _IP4.sub("[address]", _IP6_RUN.sub(_no_server_address, line))
    line = _BYTES.sub(lambda m: f"{int(m[0]):,}", line)  # a size is no phone number
    # Not cut here: a cut before the names are masked would leave half of one.
    line = _SAFE.sub(lambda m: _KEPT + m[2], line)
    return clean_line(line, width=LINE_READ).replace(_KEPT, "password")


def clean_log(text: str, most: int | None = None) -> names.Shown:
    """``text`` as it may leave the portal: its last lines, where the error is."""
    most = most or _ct().MAX_TEXT
    # A line break written out ("\\n" in a printed message) is one too.
    lines = _without_rows(_COLOR.sub("", text or "").replace("\\n", "\n").splitlines())
    text = "\n".join(_clean_line(_whole_end(line)) for line in lines)
    text = names.mask(_hide_contacts(text)).strip()
    if len(text) > most:
        kept = text[-most:]
        # Whole lines only (or words, in one long line): half of "Lot 12" is another home.
        kept = kept.partition("\n")[2] if "\n" in kept else kept.partition(" ")[2]
        text = "…\n" + kept
    return names.Shown(text)


# --- Failed work --------------------------------------------------------------------------------

STATES = {
    "open": "Needs someone",
    "trying": "The portal is trying again",
    "ended": "Over (the last two weeks)",
}


def _task_text(task) -> str:
    """What the server wrote about one task: its output, then its result unless that only
    repeats a line of it."""
    from core import host_tasks
    from core.models import HostTask
    from core.server_task_views import HistoryRow

    shown = HistoryRow(task)
    tail = shown.tail
    if task.kind == HostTask.Kind.UPDATE_LOG:  # on a page of its own, for the same people
        tail = host_tasks.update_log_text(task) or ""
    result = shown.summary
    if tail and _FAILED_WITH.sub("", result) in tail:
        result = ""
    return "\n".join(part for part in (tail, result) if part)


def _server_error(row) -> str:
    """What the server wrote when this very failure happened."""
    from core import failed_work
    from core.models import HostTask, UpdateStatus

    if row.name == failed_work.UPDATE:
        update = UpdateStatus.objects.filter(state="failed", state_changed_at=row.last_at).first()
        return update.message if update else ""
    failed = HostTask.objects.filter(kind=row.name, state=HostTask.State.FAILED)
    task = failed.filter(finished_at=row.last_at).order_by("-pk").first()
    return _task_text(task) if task else ""


def job_error(name: str, at: datetime.datetime) -> str:
    """The class of error a job ended with at ``at`` and where in the code, from Error reports
    (kept a week). The message itself is never kept: it can hold personal data (D45). They are
    counted per hour, not per run, so what only may belong to this run says so."""
    from core.log_clean import clean_line
    from core.models import IssueRecord

    if _was_cut_off(name, at):
        return "It was cut off because the background worker stopped or restarted."
    near = datetime.timedelta(minutes=1)
    rows = (
        IssueRecord.objects.filter(kind="job", source=clean_line(name)[:120])  # as it is stored
        .filter(first_seen__lte=at + near, last_seen__gte=at - near)
        .exclude(exc_type="")
        .order_by("-last_seen", "-pk")
    )
    found: dict[str, bool] = {}
    for r in rows[:20]:
        words = f"{r.exc_type} at {r.where}" if r.where else r.exc_type
        exact = abs(r.last_seen - at) <= near or abs(r.first_seen - at) <= near
        found[words] = found.get(words, False) or exact
    sure = [words for words, exact in found.items() if exact]
    if len(sure) == 1:
        return sure[0]
    return "Logged for this job around then: " + "; or ".join(list(found)[:3]) if found else ""


def _was_cut_off(name: str, at: datetime.datetime) -> bool:
    """Was a run of this job ended at ``at`` because its worker was gone? Asked by time: Failed
    work already points at the run that took its place."""
    from core.job_health import CUT_OFF_EVENT

    near = datetime.timedelta(minutes=1)
    with connection.cursor() as cur:
        cur.execute(
            "SELECT 1 FROM procrastinate_events e JOIN procrastinate_jobs j ON j.id = e.job_id "
            "WHERE e.type::text = %s AND e.at BETWEEN %s AND %s "
            "AND right(j.task_name, length(%s) + 1) = '.' || %s LIMIT 1",
            [CUT_OFF_EVENT, at - near, at + near, name, name],
        )
        return cur.fetchone() is not None


def _failed_work_error(user, row, technical: bool) -> tuple[str, str]:
    """The error of one row, and why there is none."""
    from core import background, failed_work, policy
    from core.models import BackgroundRun, FailedWork

    source, text = FailedWork.Source, ""
    if row.how == "late":
        return "", "It did not fail: it started late, by itself."
    if row.source == source.SERVER:
        if not policy.can(user, "system.view_tasks"):
            return "", "Only those who may see server tasks get the server's text."
        text = _server_error(row)
    elif row.source == source.RUN:
        run = BackgroundRun.objects.filter(
            pk=row.ref, state=BackgroundRun.State.FAILED, finished_at=row.last_at
        ).first()
        if run is not None and not background.may_watch(user, run):
            return "", "Only those who may do that work see why it stopped."
        text = run.error if run else ""
    elif row.source == source.JOB:
        if not technical:
            return "", "Only a sysadmin sees a background job's error, under Error reports."
        text = job_error(row.name, row.last_at)
    elif row.name in failed_work.REPORTS:
        return "", "The job itself finished: the title says what is left for a person."
    else:
        more = " server_health says more." if technical else ""
        return "", f"A health check: the title says what is wrong.{more}"
    return (text, "") if text else ("", "The portal kept no error text for this one.")


def failed_work(user, arguments: dict) -> dict:
    """The Failed work page: what needs someone first, then what is being tried again, then
    the last two weeks."""
    from core import failed_work as work
    from core import policy
    from core.models import FailedWork

    ct = _ct()
    technical = policy.can(user, "system.view_status")
    lists = work.shown(user)
    found = [(state, item) for state in STATES for item in lists[state]]
    rows = []
    for state, item in found[: ct.MAX_ROWS]:
        row = item.row
        error, none = _failed_work_error(user, row, technical)
        # The portal's own fixed words; only the error can quote anything else.
        out = {"what": names.Shown(item.title), "state": STATES[state]}
        if item.failures:
            out["failed_times"] = item.failures
            out["first_failed"] = ct._when(row.first_at)
            out["last_failed"] = ct._when(row.last_at)
        else:
            out["since"] = ct._when(row.first_at)
        out["error"] = clean_log(error)
        if none:
            out["no_error_because"] = none
        if state == "ended":
            out["how_it_ended"] = item.how
            out["ended"] = ct._when(row.ended_at)
        else:
            out["means"] = names.Shown(item.effect)
            out["next_try_after"] = ct._when(row.next_try_at)
        if state == "open":
            out["what_to_do"] = names.Shown(item.step)
            out["link"] = ct._link(item.url)
        rows.append(out)
    over = FailedWork.objects.filter(only_for=None, ended_at__gte=timezone.now() - work.SHOWN)
    total = len(lists["open"]) + len(lists["trying"]) + over.count()
    return _page(rows, total, "failed_work", needs_someone=len(lists["open"]))


# --- Server tasks and jobs ----------------------------------------------------------------------


def _about(arguments: dict) -> list[str]:
    about = arguments.get("about", "")
    if not isinstance(about, str) or len(about) > 100:
        raise _ct().ToolError("about must be a few words, such as backup.")
    return about.casefold().split()


def _next(out: dict, start: int, shown: int, total: int) -> dict:
    out["shown"], out["start"] = shown, start
    out["next_start"] = start + shown if start + shown < total else None
    return out


def server_tasks(user, arguments: dict) -> dict:
    """Task history: every server task, newest first, with its result; one task by its
    number with everything it printed."""
    from core import browser_ops, host_tasks
    from core.models import HostTask, UpdateStatus
    from core.server_task_views import HistoryRow

    ct = _ct()
    # The page ends these when it is opened; a read only says so.
    now = timezone.now()
    lapsed = Q(
        state=HostTask.State.APPROVAL,
        requested_at__lt=now - datetime.timedelta(hours=browser_ops.APPROVAL_HOURS),
    ) | Q(
        state=HostTask.State.INPUT,
        approved_at__lt=now - datetime.timedelta(hours=browser_ops.INPUT_HOURS),
    )
    stuck = Q(
        state=HostTask.State.SEALING,
        requested_at__lt=now - datetime.timedelta(minutes=host_tasks.SEALING_MINUTES),
    )
    words, start = _about(arguments), _whole(arguments, "start", 0, 100_000) or 0
    failed_only = _bool(arguments, "failed_only", False)
    number = _whole(arguments, "number", 1, 2**31 - 1)
    tasks = HostTask.objects.order_by("-requested_at", "-pk")
    if number is not None:
        tasks = tasks.filter(pk=number)
        if not tasks.exists():
            raise ct.ToolError("There is no server task with that number.")
    if failed_only:
        ended = Q(state__in=(HostTask.State.FAILED, HostTask.State.REFUSED))
        tasks = tasks.filter(ended | lapsed | stuck)
    if words:
        labels = {k: f"{HistoryRow(HostTask(kind=k)).label} {n}" for k, n in HostTask.Kind.choices}
        kinds = [k for k, v in labels.items() if all(w in v.casefold() for w in words)]
        tasks = tasks.filter(kind__in=kinds)
    total = tasks.count()
    over = dict.fromkeys(
        HostTask.objects.filter(lapsed).values_list("pk", flat=True),
        "Refused: nobody answered in time",
    ) | dict.fromkeys(
        HostTask.objects.filter(stuck).values_list("pk", flat=True),
        "Failed: the background worker did not hand it to the server in time",
    )
    rows = []
    for task in tasks[start : start + ct.MAX_ROWS]:
        shown = HistoryRow(task)
        row = {
            "number": task.pk,
            "task": names.Shown(shown.label),
            "state": names.Shown(over.get(task.pk) or task.get_state_display()),
            "asked_for_by": "A person"
            if task.requested_by_id or task.requested_by_user_id
            else "The portal",
            "requested": ct._when(task.requested_at),
            "started": ct._when(task.started_at),
            "finished": ct._when(task.finished_at),
            "result": clean_log(shown.summary),
        }
        if number is not None:
            row["output"] = clean_log(_task_text(task), MAX_LOG)
        rows.append(row)
    out = _page(rows, total, "server_tasks")
    out["page"] = ct._link(reverse("sysadmin_area", args=["history"]))
    update = UpdateStatus.objects.first()
    # Installs are kept apart from the tasks. "idle" is one that was called off, or none yet.
    if update is not None and update.state_changed_at and update.state != "idle":
        out["last_portal_update"] = {
            "state": names.Shown(update.state),
            "at": ct._when(update.state_changed_at),
            "planned_for": ct._when(update.scheduled_for),
            "result": clean_log(update.message),
        }
    return _next(out, start, len(rows), total)


def job_runs(user, arguments: dict) -> dict:
    """The scheduled jobs with their last and next run, and what the activity log says ran:
    single runs (work started from a page, and every failure), then each day's count of the
    scheduled ones."""
    from audit.models import WorkerDay, WorkerJob
    from core import job_health, job_times, policy
    from core.failed_work_kinds import JOBS

    ct = _ct()
    words, start = _about(arguments), _whole(arguments, "start", 0, 100_000) or 0
    failed_only = _bool(arguments, "failed_only", False)
    days = _whole(arguments, "days", 1, MAX_DAYS) or 7
    technical = policy.can(user, "system.view_status")

    def fits(name: str) -> bool:
        text = f"{job_health.what(name)} {name}".casefold()
        return all(w in text or w.replace(" ", "_") in text for w in words)

    scheduled = [
        {
            "job": names.Shown(row.title),
            "runs": names.Shown(row.when),
            "last_run_was_due": ct._when(row.last),
            "next_run": ct._when(row.next),
            "failing_now": row.failed,
        }
        for row in job_times.rows().values()
        if fits(row.name) and (row.failed or not failed_only)
    ]
    called = {job_health.what(name): name for name in JOBS}
    often = [
        {"job": names.Shown(what), "runs": names.Shown(when)}
        for what, when in job_times.fixed()
        if not failed_only and (fits(called.get(what, "")) or not words)
    ]
    out = {
        "scheduled": scheduled,  # every one: the portal has a fixed list of them
        "many_times_a_day": often,
        "days": days,
    }
    if not policy.can(user, "audit.view_activity"):
        out["runs_left_out"] = "Only those who may open the activity log see single runs."
        return _next(_page([], 0, "scheduled_jobs", **out), start, 0, 0)
    today = timezone.localdate()
    first = today - datetime.timedelta(days=days - 1)
    since = timezone.make_aware(datetime.datetime.combine(first, datetime.time.min))
    runs = WorkerJob.objects.filter(finished_at__gte=since).order_by("-finished_at", "-pk")
    counts = WorkerDay.objects.filter(day__gte=first).order_by("-day", "task")
    if failed_only:
        runs = runs.exclude(status="succeeded")
        counts = counts.filter(
            task__in=list(counts.filter(failed__gt=0).values_list("task", flat=True))
        )
    if words:
        runs = runs.filter(task__in=[t for t in _tasks(WorkerJob) if fits(t)])
        counts = counts.filter(task__in=[t for t in _tasks(WorkerDay) if fits(t)])
    total, rows = runs.count(), []
    for run in runs[start : start + ct.MAX_ROWS]:
        row = {
            "job": names.Shown(job_health.what(run.task)),
            "outcome": names.Shown(run.status.replace("cancelled", "canceled")),
            "tries": run.attempts,
            "scheduled": run.periodic,
            "queued": ct._when(run.queued_at),
            "started": ct._when(run.started_at),
            "finished": ct._when(run.finished_at),
        }
        if run.status == "failed" and technical:
            row["error"] = clean_log(job_error(run.task, run.finished_at))
            if not row["error"]:
                row["no_error_because"] = "Errors are kept for a week, and not every one is caught."
        rows.append(row)
    out["scheduled_runs"] = _by_job(counts)
    if words:
        out["scheduled_runs_by_day_total"] = counts.count()
        out["scheduled_runs_by_day"] = [
            {
                "day": ct._when(c.day),
                "job": names.Shown(job_health.what(c.task)),
                "runs": c.runs,
                "failed": c.failed,
                "first": ct._when(c.first_at),
                "last": ct._when(c.last_at),
            }
            for c in counts[:DAY_ROWS]
        ]
    out.update(_each_run(words, fits, since, failed_only, technical, arguments))
    out["how_it_is_kept"] = (
        "Scheduled jobs that ran fine are counted per day once the day is over, so today's are "
        "not in yet; give about for each day of one job. Work started from a page and every "
        "failure is listed run by run. each_run has how long a run took and its result: kept for "
        "30 days, 2 for jobs that run many times a day and went well; those come only with about."
    )
    out["activity_log"] = ct._page_url("activity_log")
    return _next(_page(rows, total, "scheduled_jobs", **out), start, len(rows), total)


def _each_run(words, fits, since, failed_only: bool, technical: bool, arguments: dict) -> dict:
    """Each run as the portal kept it (D-JOB-LOG): how long it took, its
    result and, for those who see the Error reports, what it logged."""
    from core import job_log
    from core.models import JobRun

    ct, start = _ct(), _whole(arguments, "each_run_start", 0, 100_000) or 0
    named = [t for t in _tasks(JobRun) if fits(t)] if words else None
    runs = job_log.runs(named).filter(started_at__gte=since)
    if failed_only:
        runs = runs.exclude(outcome=JobRun.Outcome.DONE)
    rows = [
        {
            "job": names.Shown(run.what),
            "started": ct._when(run.started_at),
            "took_seconds": run.seconds,
            "outcome": names.Shown(run.get_outcome_display()),
            "try": run.tries,
            "result": names.Shown(", ".join(clean_log(run.said).splitlines())),
            **({"logged": clean_log(run.events)} if technical else {}),
        }
        for run in runs[start : start + RUN_ROWS]
    ]
    total = runs.count()
    after = start + RUN_ROWS if start + RUN_ROWS < total else None
    return {"each_run": rows, "each_run_total": total, "each_run_next_start": after}


def _by_job(counts) -> list[dict]:
    """The daily counts added up per job, with the days on which a run failed."""
    from core import job_health

    ct, out = _ct(), {}
    for c in counts:
        row = out.setdefault(
            c.task,
            {
                "job": names.Shown(job_health.what(c.task)),
                "days_it_ran": 0,
                "runs": 0,
                "failed": 0,
                "failed_on": [],
                "last": ct._when(c.last_at),  # the newest day comes first
            },
        )
        row["days_it_ran"] += 1
        row["runs"] += c.runs
        row["failed"] += c.failed
        if c.failed:
            row["failed_on"].append(ct._when(c.day))
    return list(out.values())


def _tasks(model) -> list[str]:
    return list(model.objects.order_by("task").values_list("task", flat=True).distinct())


# --- The server: for a board member who is also a sysadmin -------------------------------


def server_events(user, arguments: dict) -> dict:
    """The incident timeline: checks that failed and recovered, alerts, backups, updates and
    restarts, server errors and server tasks, newest first."""
    from core import ops_timeline as timeline

    ct = _ct()
    kind = arguments.get("about")
    if kind is not None and (not isinstance(kind, str) or kind not in timeline.FILTER_KEYS):
        raise ct.ToolError("about must be one of: " + ", ".join(sorted(timeline.FILTER_KEYS)))
    page = _whole(arguments, "page", 1, 1000) or 1
    found, more = timeline.entries(kind, page=page)
    rows = [
        {
            "at": ct._when(e.at),
            "about": names.Shown(e.label),
            "state": names.Shown(e.state),
            "what": clean_log(e.title),
            "detail": clean_log(e.detail),
        }
        for e in found
    ]
    out = _page(rows, len(rows), "ops_timeline", days_kept=timeline.WINDOW_DAYS)
    del out["total"]  # the page doesn't count them either
    out["next_page"] = page + 1 if more else None
    return out


def server_health(user, arguments: dict) -> dict:
    """The health checks as System status runs them, the failing ones first, and what runs."""
    from django.conf import settings

    from core.health import run_checks

    ct = _ct()
    results = sorted(run_checks(), key=lambda r: r.ok)
    rows = [
        {"check": names.Shown(r.label), "fine": r.ok, "detail": clean_log(r.detail)}
        for r in results
    ]
    return _page(
        rows,
        len(rows),
        "system_status",
        release=str(getattr(settings, "APP_RELEASE", "") or ""),
        checked=ct._when(timezone.now()),
        failing=sum(1 for r in results if not r.ok),
    )


def error_reports(user, arguments: dict) -> dict:
    """Error reports: the kinds of server errors, logged problems and failed jobs of the last
    ``hours``, with where in the code. Never a message, an address or a person (D45)."""
    from core import issue_log

    ct = _ct()
    hours = _whole(arguments, "hours", 1, MAX_HOURS) or 24
    # Counted in whole hours, so from the start of the first one.
    since = timezone.now() - datetime.timedelta(hours=hours)
    since = since.replace(minute=0, second=0, microsecond=0)

    def listed(rows: list[dict], *keys: str) -> dict:
        part = [
            {
                **{k: clean_log(str(r[k])) for k in keys if r.get(k)},
                "count": r["count"],
                "first": ct._when(r["first"]),
                "last": ct._when(r["last"]),
            }
            for r in rows[: ct.MAX_ROWS]
        ]
        return {"items": part, "total": len(rows), "shown": len(part)}

    code = ("exc_type", "where", "frames", "release")
    return {
        "hours": hours,
        "since": ct._when(since),
        "server_errors": listed(issue_log.server_errors(since), "route", "method", "status", *code),
        "logged_problems": listed(
            issue_log.logged_problems(since),
            "kind_label",
            "level",
            "source",
            "event",
            "details",
            *code,
        ),
        "failed_jobs": listed(issue_log.failed_jobs(since), "what", "task"),
        "page": ct._page_url("error_reports"),
        "note": ct.UNTRUSTED_NOTE,
    }
