"""The outside watcher (0.65.0, .github/workflows/watcher.yml).

Every 10 minutes, from GitHub's own runners (never the server's), GET
https://<host>/healthz for each host in the repository variable WATCH_HOSTS.
A host counts as down only after it has failed every check for ALERT_MINUTES
(25) in a row: a run that finds hosts failing keeps checking all of them
together once a minute (in parallel, one window for every failing host, so
two hosts down at once are both reported within the run and the job's
timeout), and stops waiting for a host the moment it answers. Then it opens one issue,
"Site down: <host>" with the `watcher` label, which GitHub emails to the
repository's watchers. When the host answers again, a later run comments and
closes the issue. A host that already has an open issue is checked once, with
no waiting. Standard library only; the issue calls use the run's GITHUB_TOKEN
(issues: write)."""

from __future__ import annotations

import json
import os
import re
import sys
import time
import urllib.error
import urllib.request
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime

DEFAULT_HOSTS = "portal-dev.oakcreekhoa.com"
ALERT_MINUTES = 25
INTERVAL_SECONDS = 60
LABEL = "watcher"
TITLE = "Site down: {host}"
HOST_RE = re.compile(r"^(?=.{1,253}$)([a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,63}$")


def parse_hosts(value: str | None) -> list[str]:
    """Hosts from WATCH_HOSTS (commas or spaces); anything not a plain DNS
    name is dropped with a note (never a URL, path, port or address)."""
    hosts: list[str] = []
    for item in re.split(r"[\s,]+", (value or "").strip().lower()):
        if not item:
            continue
        if HOST_RE.fullmatch(item):
            if item not in hosts:
                hosts.append(item)
        else:
            print(f"Ignoring {item!r} in WATCH_HOSTS: not a host name.")
    return hosts or [DEFAULT_HOSTS]


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None  # a redirect (e.g. to a sign-in page) is not healthy


def healthy(host: str, timeout: float = 20) -> bool:
    """True when https://<host>/healthz answers 200 with {"status": "ok"}."""
    opener = urllib.request.build_opener(_NoRedirect)
    request = urllib.request.Request(  # nosec B310 - https only, host checked
        f"https://{host}/healthz", headers={"User-Agent": "site-watcher"}
    )
    try:
        with opener.open(request, timeout=timeout) as response:  # nosec B310
            if response.status != 200:
                return False
            answer = json.loads(response.read(4096) or b"{}")
            return isinstance(answer, dict) and answer.get("status") == "ok"
    except (urllib.error.URLError, OSError, ValueError):
        return False


def _check_all(hosts: list[str], check: Callable[[str], bool]) -> dict[str, bool]:
    """Check every host at once (each check has its own timeout)."""
    if len(hosts) <= 1:
        return {h: check(h) for h in hosts}
    with ThreadPoolExecutor(max_workers=min(len(hosts), 8)) as pool:
        return dict(zip(hosts, pool.map(check, hosts), strict=True))


def down_for_whole_window(
    hosts: list[str],
    check: Callable[[str], bool],
    *,
    minutes: int = ALERT_MINUTES,
    interval: float = INTERVAL_SECONDS,
    sleep: Callable[[float], None] = time.sleep,
    now: Callable[[], float] = time.monotonic,
) -> set[str]:
    """Keep checking the failing hosts, all together once a minute, for one
    window of `minutes`; a host drops out as soon as it answers. Returns the
    hosts that failed every check (down for the whole window)."""
    failing = list(hosts)
    deadline = now() + minutes * 60
    while failing and now() < deadline:
        sleep(interval)
        answers = _check_all(failing, check)
        failing = [h for h in failing if not answers[h]]
    return set(failing)


class GitHub:
    """The four issue calls the watcher needs (REST, GITHUB_TOKEN)."""

    def __init__(self, repo: str, token: str, api: str = "https://api.github.com"):
        self.base = f"{api}/repos/{repo}"
        self.token = token

    def _call(self, method: str, path: str, body: dict | None = None):
        request = urllib.request.Request(  # noqa: S310  # nosec B310 - the GitHub API only
            self.base + path,
            method=method,
            data=json.dumps(body).encode() if body is not None else None,
            headers={
                "Authorization": f"Bearer {self.token}",
                "Accept": "application/vnd.github+json",
                "User-Agent": "site-watcher",
            },
        )
        with urllib.request.urlopen(request, timeout=30) as response:  # noqa: S310  # nosec B310
            raw = response.read()
            return json.loads(raw) if raw else None

    def open_issues(self) -> dict[str, int]:
        """Open watcher issues by title -> number."""
        issues = self._call("GET", f"/issues?state=open&labels={LABEL}&per_page=100") or []
        return {i["title"]: i["number"] for i in issues if "pull_request" not in i}

    def ensure_label(self) -> None:
        try:
            self._call(
                "POST",
                "/labels",
                {"name": LABEL, "color": "b60205", "description": "Opened by the outside watcher"},
            )
        except urllib.error.HTTPError as exc:
            if exc.code != 422:  # 422: it exists already
                raise

    def open_issue(self, title: str, body: str) -> None:
        self.ensure_label()
        self._call("POST", "/issues", {"title": title, "body": body, "labels": [LABEL]})

    def close_issue(self, number: int, comment: str) -> None:
        self._call("POST", f"/issues/{number}/comments", {"body": comment})
        self._call("PATCH", f"/issues/{number}", {"state": "closed", "state_reason": "completed"})


def _stamp() -> str:
    return datetime.now(UTC).strftime("%Y-%m-%d %H:%M UTC")


def run(
    hosts: list[str],
    github,
    check: Callable[[str], bool] = healthy,
    wait: Callable[[list[str], Callable[[str], bool]], set[str]] = down_for_whole_window,
) -> dict[str, str]:
    """One watcher run; returns each host's outcome (for the log and tests)."""
    open_issues = github.open_issues()
    outcome: dict[str, str] = {}
    new_failures: list[str] = []
    since = _stamp()
    for host in hosts:
        title = TITLE.format(host=host)
        number = open_issues.get(title)
        if check(host):
            if number is not None:
                github.close_issue(
                    number, f"Back up: https://{host}/healthz answered at {_stamp()}. Closing."
                )
                outcome[host] = "recovered"
            else:
                outcome[host] = "up"
            continue
        if number is not None:
            outcome[host] = "still down"  # already reported: no waiting, no new email
            continue
        new_failures.append(host)
    # One window for every newly failing host, checked together (BUG-005).
    down = wait(new_failures, check) if new_failures else set()
    for host in new_failures:
        if host not in down:
            outcome[host] = "brief failure"
            continue
        github.open_issue(
            TITLE.format(host=host),
            f"https://{host}/healthz has not answered since {since} "
            f"({ALERT_MINUTES} minutes of failed checks from GitHub's runners, once a "
            "minute).\n\nThis issue closes by itself when the site answers again. "
            "See docs/runbook.md for what to check on the server.",
        )
        outcome[host] = "alerted"
    return {h: outcome[h] for h in hosts}


def main() -> int:
    hosts = parse_hosts(os.environ.get("WATCH_HOSTS"))
    github = GitHub(os.environ["GITHUB_REPOSITORY"], os.environ["GITHUB_TOKEN"])
    outcome = run(hosts, github)
    for host, state in outcome.items():
        print(f"{host}: {state}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
