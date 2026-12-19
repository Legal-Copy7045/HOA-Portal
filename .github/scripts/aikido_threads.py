#!/usr/bin/env python3
"""Aikido must never have the last word (owner 2026-12-18, D-AIKIDO-LAST).

Fails when any review conversation that Aikido's bot started on the pull request
is not resolved and ends with a message from Aikido that is not its own closing
note ("Based on your feedback, we ignored this issue..."): a new finding nobody
answered, or a follow-up ("Partially fixed... This issue remains because...")
after our reply. Read-only: GitHub's GraphQL API with the job's GITHUB_TOKEN
(pull-requests: read). Run by ci-result on pull requests, and again by
aikido-recheck.yml whenever a review comment or conversation changes.

    GITHUB_TOKEN=... python3 aikido_threads.py OWNER/REPO NUMBER
"""

from __future__ import annotations

import json
import os
import sys
import urllib.request

# The Aikido app's exact logins (GraphQL names an app without "[bot]"); 0.140.0 review
# EXP-001: never a substring match, so a look-alike account can't speak for Aikido.
BOTS = frozenset({"aikido-pr-checks", "aikido-pr-checks[bot]"})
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
          latest: comments(last: 1) { nodes { author { login } body url } }
        }
      }
    }
  }
}
"""


def _is_bot(comment: dict | None) -> bool:
    login = ((comment or {}).get("author") or {}).get("login") or ""
    return login.lower() in BOTS


def waiting(threads: list[dict]) -> list[dict]:
    """The conversations Aikido started where Aikido spoke last and nobody closed it."""
    out = []
    for t in threads:
        first = (t.get("opener") or {}).get("nodes") or [None]
        last = (t.get("latest") or {}).get("nodes") or [None]
        if t.get("isResolved") or not _is_bot(first[0]) or not _is_bot(last[0]):
            continue
        if (last[0].get("body") or "").lstrip().startswith(CLOSING):
            continue
        out.append(
            {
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


def main(argv: list[str]) -> int:
    repo, number = argv[1], int(argv[2])
    token = os.environ.get("GITHUB_TOKEN") or os.environ.get("GH_TOKEN") or ""
    if not token:
        print("No token: cannot read the review conversations.")
        return 1
    open_ = waiting(_threads(repo, number, token))
    if not open_:
        print("Aikido: no conversation is waiting for an answer.")
        return 0
    print(f"Aikido: {len(open_)} conversation(s) end with Aikido and wait for an answer:")
    for t in open_:
        where = f"{t['path']}:{t['line']}" if t["line"] else t["path"]
        # Comment text is untrusted: never a workflow command (no "::" reaches the log).
        print(_safe(f"- {where}: {t['title']} -- last: {t['said']} {t['url']}"))
    print(
        "Answer each (fix, or reply with the reason) or resolve it; this check re-runs by itself."
    )
    return 1


if __name__ == "__main__":
    sys.exit(main(sys.argv))
