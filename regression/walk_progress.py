"""Progress lines of the walkthrough stage (0.89.0, owner 2026-12-09).

walkthrough.js prints ``WALK-PROGRESS {json}`` lines to stderr; ``run.py`` streams them
to the console as short readable lines while the whole log still goes to the log file.
Every line is parsed strictly and rebuilt from checked parts, so only a role name,
counts and the elapsed time can reach the console: never a session, cookie, code,
password, email, host, path or query string, whatever the input says.
"""

from __future__ import annotations

import json
import re

PREFIX = "WALK-PROGRESS "
EVENTS = ("start", "page", "done")
ROLE_RE = re.compile(r"[a-z][a-z0-9_]{0,23}")
MAX_COUNT = 99_999
MAX_SECONDS = 7 * 24 * 3600
MAX_LINE = 600


def _count(value, low: int = 0) -> int | None:
    if isinstance(value, bool) or not isinstance(value, int):
        return None
    return value if low <= value <= MAX_COUNT else None


def clock(seconds: int) -> str:
    """12:34 (minutes and seconds), or 1:02:03 from an hour on."""
    hours, rest = divmod(int(seconds), 3600)
    minutes, secs = divmod(rest, 60)
    return f"{hours}:{minutes:02d}:{secs:02d}" if hours else f"{minutes:02d}:{secs:02d}"


def format_progress(line: str) -> str | None:
    """The console line for one raw output line, or None when it is not a valid progress line."""
    if not isinstance(line, str) or len(line) > MAX_LINE or not line.startswith(PREFIX):
        return None
    try:
        data = json.loads(line[len(PREFIX) :])
    except ValueError:
        return None
    if not isinstance(data, dict):
        return None
    event, role = data.get("event"), data.get("role")
    if event not in EVENTS or not isinstance(role, str) or not ROLE_RE.fullmatch(role):
        return None
    number, total = _count(data.get("n"), 1), _count(data.get("of"), 1)
    seconds = data.get("s")
    if number is None or total is None or number > total:
        return None
    if isinstance(seconds, bool) or not isinstance(seconds, int) or not 0 <= seconds <= MAX_SECONDS:
        return None
    head = f"[role {number}/{total} {role}]"
    if event == "start":
        return f"{head} started, {clock(seconds)} elapsed"
    page, pages = _count(data.get("page")), _count(data.get("pages"))
    if page is None or pages is None or page > pages:
        return None
    if event == "page":
        return f"{head} page {page}/{pages}, {clock(seconds)} elapsed"
    return f"{head} done, {pages} pages, {clock(seconds)} elapsed"
