#!/usr/bin/env python3
"""Timing failures never block a release (D-TIMING, owner 2026-12-19: "these little issues need
to just be bypassed and then picked up in the next run, if they fail a second time, put into a
cleanup PR ... a page not loading fully for a test, a timing issue isn't a reason to start a
whole test run again").

    python3 regression/flaky.py retry-tests pytest-output.txt   # CI test job, after a failure
    python3 regression/flaky.py record                          # CI job flaky-record

``retry-tests`` reads pytest's short summary, runs the failed tests once more, alone, in one
process, and exits 0 when every one of them passes the second time: a test that fails in the
whole run and passes alone failed from timing or from another test's leftovers, not from the
portal. Each is named in one warning on the run (``Timing failure (not blocking)``, test ids
only). A test that fails again, a collection error, or more than ``MAX_TESTS`` failures (that
is not a flake) leaves the exit code 1 and the job red, as before.

The walk's flows are classed by ``walk_baseline.py gate`` (``walk_baseline.timing``) and named
in the same warning.

``record`` keeps the record across runs: it reads this run's ``Timing failure`` warnings from
every job and keeps one GitHub issue per check, labelled ``flaky``. The first failure opens it;
the second (the issue is still open) adds the ``catch-up`` label, so the next catch-up release
fixes the cause; later ones add a comment. Check names and the run's link only: never a
message, which can carry page text. Closing the issue (the fix shipped) starts the count again.
Standard library only.
"""

from __future__ import annotations

import json
import os
import subprocess  # nosec B404 - pytest only, fixed arguments plus test ids from its own output
import sys
import urllib.request
from pathlib import Path

TITLE = "Timing failure (not blocking)"
# More failures than this in one job is not a flake: the job stays red without a retry.
MAX_TESTS = 10
# At most this many checks are recorded from one run.
MAX_RECORD = 20
LABEL = "flaky"
CATCH_UP = "catch-up"
ISSUE_PREFIX = "Timing failure: "


def failing(text: str) -> list[str]:
    """The ids of pytest's short summary 'FAILED <id>' / 'ERROR <id>' lines, in order, once each."""
    seen: list[str] = []
    if "short test summary info" not in text:
        return seen
    for line in text.split("short test summary info", 1)[1].splitlines():
        parts = line.split(" ", 2)
        if len(parts) >= 2 and parts[0] in ("FAILED", "ERROR") and parts[1] not in seen:
            seen.append(parts[1])
    return seen


def retryable(ids: list[str]) -> str:
    """Why these failures are not retried ('' when they are)."""
    if not ids:
        return "no failed test found in the output"
    if len(ids) > MAX_TESTS:
        return f"{len(ids)} tests failed (more than {MAX_TESTS} is not a flake)"
    odd = [i for i in ids if "::" not in i]
    if odd:
        return f"{odd[0]} did not collect (an error in the code, not a flake)"
    return ""


def _escape(text: str) -> str:
    return text.replace("%", "%25").replace("\r", "").replace("\n", " ")


def warning(kind: str, checks: list[str]) -> str:
    """The run's warning line naming the checks bypassed as timing failures ('' for none)."""
    if not checks:
        return ""
    body = "%0A".join(_escape(f"{kind}: {c}") for c in checks[:MAX_RECORD])
    return f"::warning title={TITLE} ({len(checks)})::{body}"


def _summary(lines: list[str]) -> None:
    path = os.environ.get("GITHUB_STEP_SUMMARY")
    if path:
        with open(path, "a", encoding="utf-8") as fh:
            fh.write("\n".join(lines) + "\n")


def retry_tests(output: Path) -> int:
    ids = failing(output.read_text(encoding="utf-8", errors="replace"))
    why = retryable(ids)
    if why:
        print(f"Not retried: {why}.", flush=True)
        return 1
    print(f"Retrying {len(ids)} failed test(s) once, alone (D-TIMING):", flush=True)
    for i in ids:
        print(f"  {i}", flush=True)
    env = dict(os.environ)
    # The retry records nothing for the full run and deselects nothing (core/tests/passed_once.py).
    env.pop("HOA_TEST_PASSED_OUT", None)
    env.pop("HOA_TEST_PASSED_IN", None)
    code = subprocess.call(  # nosec B603 B607
        ["pytest", "-p", "no:cacheprovider", "-rfE", "-n", "0", *ids], env=env
    )
    if code != 0:
        print(f"Failed again when retried alone (exit {code}): this blocks the release.")
        return 1
    print(f"Passed when retried alone: {len(ids)} timing failure(s), not blocking.")
    line = warning("test", ids)
    if os.environ.get("GITHUB_ACTIONS") == "true":
        print(line)
    _summary(
        [f"### {TITLE}", "Failed in the run, passed when retried alone (recorded as flaky):"]
        + [f"- `{i}`" for i in ids]
    )
    return 0


# --- record ---------------------------------------------------------------------------------


def checks_from(message: str) -> list[str]:
    """The 'kind: check' lines of one Timing failure warning."""
    return [line.strip() for line in message.splitlines() if ": " in line.strip()]


def plan(checks: list[str], open_issues: list[dict]) -> list[tuple[str, str, int | None]]:
    """What to do for each check: ('open', check, None) for a first failure,
    ('second', check, number) when its issue is open without the catch-up label,
    ('again', check, number) after that."""
    by_title = {i["title"]: i for i in open_issues}
    todo: list[tuple[str, str, int | None]] = []
    for check in dict.fromkeys(checks):
        issue = by_title.get(issue_title(check))
        if issue is None:
            todo.append(("open", check, None))
        elif CATCH_UP in {lab["name"] for lab in issue.get("labels", [])}:
            todo.append(("again", check, issue["number"]))
        else:
            todo.append(("second", check, issue["number"]))
    return todo[:MAX_RECORD]


def issue_title(check: str) -> str:
    return (ISSUE_PREFIX + check)[:250]


class GitHub:
    def __init__(self, token: str, repo: str, api: str = "https://api.github.com") -> None:
        self.token, self.repo, self.api = token, repo, api.rstrip("/")

    def call(self, method: str, path: str, body: dict | None = None):
        url = path if path.startswith("https://") else f"{self.api}/{path.lstrip('/')}"
        if not url.startswith(self.api + "/"):
            raise ValueError("only the GitHub API is called")
        data = json.dumps(body).encode() if body is not None else None
        req = urllib.request.Request(url, data=data, method=method)
        req.add_header("Authorization", f"Bearer {self.token}")
        req.add_header("Accept", "application/vnd.github+json")
        req.add_header("X-GitHub-Api-Version", "2022-11-28")
        with urllib.request.urlopen(req, timeout=30) as resp:  # nosec B310
            raw = resp.read()
        return json.loads(raw) if raw else None

    def pages(self, path: str, key: str | None = None, most: int = 5) -> list:
        out: list = []
        sep = "&" if "?" in path else "?"
        for page in range(1, most + 1):
            got = self.call("GET", f"{path}{sep}per_page=100&page={page}")
            items = got[key] if key else got
            out += items
            if len(items) < 100:
                break
        return out


def run_checks(gh: GitHub, run_id: str) -> list[str]:
    """Every check named in this run's Timing failure warnings."""
    checks: list[str] = []
    for job in gh.pages(f"repos/{gh.repo}/actions/runs/{run_id}/jobs", "jobs"):
        url = job.get("check_run_url") or ""
        if not url:
            continue
        for note in gh.pages(url + "/annotations", most=2):
            if str(note.get("title", "")).startswith(TITLE):
                checks += checks_from(note.get("message", ""))
    return checks


def record(env: dict | None = None, gh: GitHub | None = None) -> int:
    env = os.environ if env is None else env
    repo, run_id = env.get("GITHUB_REPOSITORY", ""), env.get("GITHUB_RUN_ID", "")
    if not (repo and run_id and (gh or env.get("GITHUB_TOKEN"))):
        print("Nothing recorded: not on GitHub Actions.")
        return 0
    gh = gh or GitHub(
        env["GITHUB_TOKEN"], repo, env.get("GITHUB_API_URL", "https://api.github.com")
    )
    checks = run_checks(gh, run_id)
    if not checks:
        print("No timing failures in this run.")
        return 0
    link = f"{env.get('GITHUB_SERVER_URL', 'https://github.com')}/{repo}/actions/runs/{run_id}"
    where = env.get("FLAKY_WHERE", "") or env.get("GITHUB_REF_NAME", "")
    issues = gh.pages(f"repos/{gh.repo}/issues?state=open&labels={LABEL}")
    for action, check, number in plan(checks, issues):
        if action == "open":
            got = gh.call(
                "POST",
                f"repos/{gh.repo}/issues",
                {
                    "title": issue_title(check),
                    "labels": [LABEL],
                    "body": (
                        f"`{check}` failed from timing in [this run]({link}) ({where}) and did not "
                        "block the release (D-TIMING). It runs again in the next release's CI and "
                        "the nightly walk. A second timing failure while this issue is open adds "
                        f"the `{CATCH_UP}` label: the next catch-up release fixes the cause. Close "
                        "this issue when the fix ships."
                    ),
                },
            )
            print(f"first timing failure: {check} (issue #{got['number']})")
        else:
            text = f"Failed from timing again in [this run]({link}) ({where})."
            if action == "second":
                text += f" Second failure: labelled `{CATCH_UP}` for the next catch-up release."
                gh.call("POST", f"repos/{gh.repo}/issues/{number}/labels", {"labels": [CATCH_UP]})
            gh.call("POST", f"repos/{gh.repo}/issues/{number}/comments", {"body": text})
            print(f"{action} timing failure: {check} (issue #{number})")
    return 0


def main(argv: list[str]) -> int:
    if argv[:1] == ["retry-tests"] and len(argv) == 2:
        return retry_tests(Path(argv[1]))
    if argv == ["record"]:
        try:
            return record()
        except Exception as exc:  # the record never turns a run red
            print(f"::warning title=Timing failures not recorded::{type(exc).__name__}")
            return 0
    print(__doc__.split("\n\n", 2)[1])
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
