"""The Claude connector's read of Failed work (D-CONNECTOR, owner 2026-12-30: "Yes add it").

The same lists as the page (``core.failed_work.shown``): what the portal could not finish by
itself, how often it failed and what to do, with the error the portal kept. Read only: running
something again or taking it off the list stays on the page.

The error text leaves only cleaned: passwords, keys and tokens first (``core.log_clean``, as the
Error reports file), then names, home addresses and contact details (D-CONNECTOR-NAMES), then
server addresses. A server task's text is for those who may see server tasks, and a background
job's error class and place in the code for sysadmins, as on the portal's pages.
"""

from __future__ import annotations

import datetime
import re

from accounts import connector_names as names
from accounts.connector_reads import _ct, _hide_contacts, _page

# Server addresses are masked generously (a masked word rather than a leaked address): any run
# of hex digits, colons, dots and zone ids with two or more colons (every IPv6 form, with or
# without a port), except a clock time or a line number, then every dotted IPv4 address.
_IP6_RUN = re.compile(r"[0-9A-Fa-f.:]*:[0-9A-Fa-f.]*:[0-9A-Fa-f.:]*(?:%[\w.]+)?")
_CLOCK = re.compile(r"\d{1,2}:\d{2}(?::\d{2})?")
_LINE_NUMBER = re.compile(r":\d{1,6}:")
_IP4 = re.compile(r"(?<!\d)(?:\d{1,3}\.){3}\d{1,3}(?!\d)")
READ = 20_000  # characters of a stored text that are looked at; far more than is kept
STATES = {
    "open": "Needs someone",
    "trying": "The portal is trying again",
    "ended": "Over (the last two weeks)",
}


def _no_server_address(match: re.Match) -> str:
    token = match[0]
    plain = _CLOCK.fullmatch(token.rstrip(".:")) or _LINE_NUMBER.fullmatch(token)
    return token if plain else "[address]"


def clean_error(text: str) -> names.Shown:
    """``text`` as it may leave the portal: its last lines, where the error is."""
    from core.log_clean import clean_text

    text = clean_text((text or "")[-READ:], READ)
    text = names.mask(_hide_contacts(text))
    text = _IP4.sub("[address]", _IP6_RUN.sub(_no_server_address, text)).strip()
    most = _ct().MAX_TEXT
    if len(text) > most:
        # Whole lines only: half a line could be half of a masked name or of "Lot 12".
        kept = text[-most:]
        text = "…\n" + kept.partition("\n")[2] if "\n" in kept else "…"
    return names.Shown(text)


def _server_error(row) -> str:
    """What the server wrote when this task failed: its result, then its last lines."""
    from core import failed_work
    from core.models import HostTask, UpdateStatus
    from core.server_task_views import HistoryRow

    if row.name == failed_work.UPDATE:
        update = UpdateStatus.objects.filter(state="failed", state_changed_at=row.last_at).first()
        return update.message if update else ""
    failed = HostTask.objects.filter(kind=row.name, state=HostTask.State.FAILED)
    task = failed.filter(finished_at=row.last_at).order_by("-pk").first()
    if task is None:
        return ""
    shown = HistoryRow(task)
    # The result is often the output's last line: once is enough.
    parts = [shown.tail] if shown.summary and shown.summary in shown.tail else []
    return "\n".join(p for p in (parts or [shown.tail, shown.summary]) if p)


def _job_error(row) -> str:
    """The class of error and where in the code, from Error reports (kept a week). The
    message itself is never kept: it can hold personal data (D45)."""
    from core.models import IssueRecord

    minute = datetime.timedelta(minutes=1)
    found = (
        IssueRecord.objects.filter(
            kind="job", source=row.name[:120], first_seen__lte=row.last_at + minute
        )
        .filter(last_seen__gte=row.first_at - minute)
        .exclude(exc_type="")
        .order_by("-last_seen", "-pk")
        .first()
    )
    if found is None:
        return ""
    return f"{found.exc_type} at {found.where}" if found.where else found.exc_type


def _error(row, may_see_tasks: bool, technical: bool) -> tuple[str, str]:
    """The error of one row, and why there is none."""
    from core.models import BackgroundRun, FailedWork

    source = FailedWork.Source
    if row.source == source.SERVER:
        if not may_see_tasks:
            return "", "Only those who may see server tasks get the server's text."
        text = _server_error(row)
    elif row.source == source.RUN:
        text = (
            BackgroundRun.objects.filter(pk=row.ref).values_list("error", flat=True).first() or ""
        )
    elif row.source == source.JOB:
        if not technical:
            return "", "Only a sysadmin sees a background job's error, under Error reports."
        text = _job_error(row)
    else:
        return "", "A health check: what is wrong is what the title says."
    return (text, "") if text else ("", "The portal kept no error text for this one.")


def failed_work(user, arguments: dict) -> dict:
    """The Failed work page: what needs someone first, then what is being tried again, then
    the last two weeks."""
    from core import failed_work as work
    from core import policy

    ct = _ct()
    may_see_tasks = policy.can(user, "system.view_tasks")
    technical = policy.can(user, "system.view_status")
    lists = work.shown(user)
    found = [(state, item) for state in STATES for item in lists[state]]
    rows = []
    for state, item in found[: ct.MAX_ROWS]:
        row = item.row
        error, none = _error(row, may_see_tasks, technical)
        out = {
            # The portal's own fixed words; only the error can quote anything else.
            "what": names.Shown(item.title),
            "state": STATES[state],
            "failed_times": row.count,
            "first_failed": ct._when(row.first_at),
            "last_failed": ct._when(row.last_at),
            "error": clean_error(error),
        }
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
    return _page(rows, len(found), "failed_work", needs_someone=len(lists["open"]))
