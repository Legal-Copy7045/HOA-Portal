#!/usr/bin/env python3
"""Re-run ci-result of a pull request's latest finished CI run (aikido-recheck.yml, D-AIKIDO-LAST).

Standard library only: the PC's runners have no gh (D-CI-BRUCE). Reads GITHUB_TOKEN, REPO, PR and SHA (the
commit the review or comment is about). Nothing else is re-run; the other jobs' results are kept."""

from __future__ import annotations

import json
import os
import time
import urllib.request

API = "https://api.github.com"
WAITS = 20  # times 15 seconds: five minutes


def call(path: str, method: str = "GET"):
    request = urllib.request.Request(  # noqa: S310 - a fixed https address
        f"{API}/{path}",
        method=method,
        headers={
            "Authorization": f"Bearer {os.environ['GITHUB_TOKEN']}",
            "Accept": "application/vnd.github+json",
            "User-Agent": "hoa-portal-recheck",
        },
    )
    with urllib.request.urlopen(request, timeout=60) as answer:  # noqa: S310  # nosec B310
        body = answer.read()
    return json.loads(body) if body else None


def recheck(repo: str, pr: str, sha: str, call=call, sleep=time.sleep) -> tuple[int, str]:
    """(exit code, what was done)."""

    def newer() -> bool:
        # A review of an older commit that ends after a push: re-running that commit's ci-result would
        # cancel the new commit's CI (one concurrency group per pull request; catch-up #442).
        return call(f"repos/{repo}/pulls/{pr}")["head"]["sha"] != sha

    def latest() -> dict | None:
        runs = call(
            f"repos/{repo}/actions/workflows/ci.yml/runs?event=pull_request&head_sha={sha}&per_page=1"
        )["workflow_runs"]
        return runs[0] if runs else None

    def result(run: dict) -> dict | None:
        jobs = call(f"repos/{repo}/actions/runs/{run['id']}/jobs?per_page=100")["jobs"]
        return next((j for j in jobs if j["name"] == "ci-result"), None)

    gone = "The pull request has a newer commit: its own CI reads the conversations."
    if newer():
        return 0, gone
    run = latest()
    if run is None:
        return 0, "No CI run for this commit yet: its ci-result will read the conversations."
    # A run whose ci-result has not finished reads the conversations at its end. One whose ci-result
    # has finished read them before this change: wait for the run to end (ci-result is its last job, so
    # seconds), as a job of a running run cannot be re-run, then re-run ci-result.
    for _ in range(WAITS):
        if run["status"] == "completed":
            break
        job = result(run)
        # Not started, whichever attempt: it may be waiting for the very runner this job holds.
        # In a first attempt one that runs was left alone before as well: it reads them at its end.
        if (
            job is None
            or job["status"] not in ("completed", "in_progress")
            or (run["run_attempt"] == 1 and job["status"] != "completed")
        ):
            return 0, "CI is still running: its ci-result will read the conversations."
        sleep(15)
        run = latest() or run
    if run["status"] != "completed":
        return 1, "The CI run is still going five minutes after its ci-result."
    if newer():  # a push during the wait
        return 0, gone
    job = result(run)
    if job is None:
        return 0, f"No ci-result job in run {run['id']}."
    call(f"repos/{repo}/actions/jobs/{job['id']}/rerun", "POST")
    return 0, f"Re-ran ci-result (run {run['id']})."


def main() -> int:
    # Give a burst of comments (one review, several conversations) a moment to land together.
    time.sleep(20)
    code, text = recheck(os.environ["REPO"], os.environ["PR"], os.environ["SHA"])
    print(text)
    return code


if __name__ == "__main__":
    raise SystemExit(main())
