#!/usr/bin/env python3
"""No reviewer has the last word (owner 2026-12-18, D-AIKIDO-LAST; stand-in 2026-12-19, D-STAND-IN).

Fails when any review conversation that a reviewer started on the pull request is not
resolved and still waits for us. Reviewers:
- Aikido's app: waits while Aikido spoke last, other than its own closing note ("Based on
  your feedback, we ignored this issue..."): a new finding, or a follow-up ("Partially
  fixed... This issue remains because...") after our reply.
- The stand-in review (regression/stand_in_review.py): a comment by the repository owner's
  account carrying the `<!-- stand-in-review` marker; the same rule as Aikido (a stand-in
  note starting with a check mark closes it). A marker from any other account counts for
  nothing (a public repository: anyone can comment).
- CodeRabbit's app, if the owner installs it: waits only while nobody but CodeRabbit has
  written in the conversation (it acknowledges our replies with chat, which is no follow-up).
Read-only: GitHub's GraphQL API with the job's GITHUB_TOKEN (pull-requests: read). Run by
ci-result on pull requests, and again by aikido-recheck.yml whenever a review comment or
conversation changes.

    GITHUB_TOKEN=... python3 aikido_threads.py OWNER/REPO NUMBER
"""

from __future__ import annotations

import json
import os
import sys
import urllib.request
from datetime import UTC, datetime

# The Aikido app's exact logins (GraphQL names an app without "[bot]"); 0.140.0 review
# EXP-001: never a substring match, so a look-alike account can't speak for Aikido.
BOTS = frozenset({"aikido-pr-checks", "aikido-pr-checks[bot]"})
CODERABBIT = frozenset({"coderabbitai", "coderabbitai[bot]"})
STAND_IN = "<!-- stand-in-review"
# CodeRabbit's own check run on the head commit: in progress while its review runs, completed when
# its review (with its inline comments) is posted. 13.5 minutes for 76 files on PR 286 (2026-12-19).
CODERABBIT_CHECK = "CodeRabbit"
CODERABBIT_APP = "coderabbitai"
CODERABBIT_WAIT_MINUTES = 30  # longer than this: stuck, noted, no longer waited for
# Aikido's own closing note in a conversation (it ignored or saw the issue fixed).
CLOSING = (":white_check_mark:", "\u2705")

QUERY = """
query($owner: String!, $name: String!, $number: Int!, $after: String) {
  repository(owner: $owner, name: $name) {
    pullRequest(number: $number) {
      reviewThreads(first: 100, after: $after) {
        pageInfo { hasNextPage endCursor }
        nodes {
          isResolved
          path
          line
          opener: comments(first: 1) { nodes { author { login } body url } }
          everyone: comments(first: 100) { nodes { author { login } } }
          latest: comments(last: 1) { nodes { author { login } body url } }
        }
      }
    }
  }
}
"""


def _login(comment: dict | None) -> str:
    return (((comment or {}).get("author") or {}).get("login") or "").lower()


def _is_bot(comment: dict | None) -> bool:
    return _login(comment) in BOTS


def _is_stand_in(comment: dict | None, owner: str) -> bool:
    """The stand-in review speaks only through the repository owner's account, with its marker."""
    return (
        bool(owner)
        and _login(comment) == owner.lower()
        and STAND_IN in ((comment or {}).get("body") or "")
    )


def reviewer(first: dict | None, owner: str) -> str:
    if _is_bot(first):
        return "Aikido"
    if _is_stand_in(first, owner):
        return "Stand-in"
    if _login(first) in CODERABBIT:
        return "CodeRabbit"
    return ""


def waiting(threads: list[dict], owner: str = "") -> list[dict]:
    """The reviewers' conversations that still wait for us (see the module's notes)."""
    out = []
    for t in threads:
        first = (t.get("opener") or {}).get("nodes") or [None]
        last = (t.get("latest") or {}).get("nodes") or [None]
        who = reviewer(first[0], owner)
        if t.get("isResolved") or not who:
            continue
        if who == "CodeRabbit":
            people = {_login(c) for c in (t.get("everyone") or {}).get("nodes") or []}
            if people - CODERABBIT:
                continue
        elif not (_is_bot(last[0]) if who == "Aikido" else _is_stand_in(last[0], owner)):
            continue
        if (last[0].get("body") or "").lstrip().startswith(CLOSING):
            continue
        out.append(
            {
                "who": who,
                "path": t.get("path") or "",
                "line": t.get("line"),
                "title": _title(first[0].get("body") or ""),
                "said": _title(last[0].get("body") or ""),
                "url": last[0].get("url") or "",
            }
        )
    return out


def _safe(text: str) -> str:
    return text.replace("::", ": :").replace("\r", " ").replace("\n", " ")


def _title(body: str) -> str:
    line = body.strip().splitlines()[0] if body.strip() else ""
    return line.replace("**", "")[:160]


def _threads(repo: str, number: int, token: str) -> list[dict]:
    owner, name = repo.split("/", 1)
    threads, after = [], None
    while True:
        data = json.dumps(
            {
                "query": QUERY,
                "variables": {"owner": owner, "name": name, "number": number, "after": after},
            }
        ).encode()
        req = urllib.request.Request(  # noqa: S310 - fixed https URL
            "https://api.github.com/graphql",
            data=data,
            headers={
                "Authorization": f"Bearer {token}",
                "Content-Type": "application/json",
                "User-Agent": "hoa-portal-aikido-threads",
            },
        )
        with urllib.request.urlopen(req, timeout=30) as resp:  # nosec B310 # noqa: S310
            body = json.load(resp)
        if body.get("errors"):
            raise SystemExit(f"GitHub refused the query: {body['errors']}")
        page = body["data"]["repository"]["pullRequest"]["reviewThreads"]
        threads += page["nodes"]
        if not page["pageInfo"]["hasNextPage"]:
            return threads
        after = page["pageInfo"]["endCursor"]


def coderabbit_running(runs: list[dict], now: datetime) -> tuple[bool, str]:
    """(still running, note) from the head commit's check runs: a CodeRabbit review that was asked
    for and has not finished holds the merge, up to CODERABBIT_WAIT_MINUTES after it started."""
    mine = [
        r
        for r in runs
        if r.get("name") == CODERABBIT_CHECK
        and ((r.get("app") or {}).get("slug") or "").lower() == CODERABBIT_APP
    ]
    if not mine:
        return False, "CodeRabbit: no review on this commit."
    open_ = [r for r in mine if r.get("status") != "completed"]
    if not open_:
        return False, "CodeRabbit: review finished."
    started = min(r.get("started_at") or "" for r in open_)
    try:
        age = (now - datetime.fromisoformat(started.replace("Z", "+00:00"))).total_seconds() / 60
    except ValueError:
        age = 0.0
    if age > CODERABBIT_WAIT_MINUTES:
        return False, f"CodeRabbit: review still running after {age:.0f} minutes; not waited for."
    return True, f"CodeRabbit: review still running ({age:.0f} minutes); wait for its comments."


def _check_runs(repo: str, sha: str, token: str) -> list[dict]:
    req = urllib.request.Request(  # noqa: S310 - fixed https URL
        f"https://api.github.com/repos/{repo}/commits/{sha}/check-runs?per_page=100",
        headers={
            "Authorization": f"Bearer {token}",
            "Accept": "application/vnd.github+json",
            "User-Agent": "hoa-portal-aikido-threads",
        },
    )
    with urllib.request.urlopen(req, timeout=30) as resp:  # nosec B310 # noqa: S310
        return json.load(resp).get("check_runs", [])


def main(argv: list[str]) -> int:
    repo, number = argv[1], int(argv[2])
    token = os.environ.get("GITHUB_TOKEN") or os.environ.get("GH_TOKEN") or ""
    if not token:
        print("No token: cannot read the review conversations.")
        return 1
    open_ = waiting(_threads(repo, number, token), repo.split("/", 1)[0])
    sha = os.environ.get("HEAD_SHA", "")
    running, note = (
        coderabbit_running(_check_runs(repo, sha, token), datetime.now(UTC)) if sha else (False, "")
    )
    if note:
        print(note)
    if not open_:
        print("Reviews: no conversation (Aikido, stand-in, CodeRabbit) is waiting for an answer.")
        return 1 if running else 0
    print(f"Reviews: {len(open_)} conversation(s) wait for an answer:")
    for t in open_:
        where = f"{t['path']}:{t['line']}" if t["line"] else t["path"]
        # Comment text is untrusted: never a workflow command (no "::" reaches the log).
        print(_safe(f"- {t['who']} {where}: {t['title']} -- last: {t['said']} {t['url']}"))
    print(
        "Answer each (fix, or reply with the reason) or resolve it; this check re-runs by itself."
    )
    return 1


if __name__ == "__main__":
    sys.exit(main(sys.argv))
