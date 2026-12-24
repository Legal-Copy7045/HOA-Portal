#!/usr/bin/env python3
"""Stand-in review outcomes recorded (D-STAND-IN, owner 2026-12-19).

Our own review in Aikido's place is an independent Claude reviewer run by the release or builder
thread (regression/stand_in_review.py); it posts nothing on GitHub. Its findings and the thread's
outcome for each are committed in regression/reviews/stand-in/<branch>.json. This check, in
ci-result on pull requests, fails when a pull request that changes code has no such record, when the
reviewed commit is not in the head's history, when code the review never saw changed after it, or when
a critical, high or medium finding has no outcome: fixed, not-real (with the reason) or catch-up
(with its issue; never for critical or high). Read-only: the GitHub REST API with the job's
GITHUB_TOKEN (contents: read, pull-requests: read).

    GITHUB_TOKEN=... HEAD_SHA=... HEAD_REF=... python3 stand_in_check.py OWNER/REPO NUMBER
"""

from __future__ import annotations

import base64
import json
import os
import re
import sys
import urllib.error
import urllib.request

RECORDS = "regression/reviews/stand-in"
# The one switch (owner 2026-12-19, pre-production: "I'm ok with some edge case security issues to not
# fail a CI if they get caught up after"): "pre-production" lets an edge-case medium (insider-only,
# unlikely conditions, hardening) go to catch-up with its reason and issue; "production" (set on
# go-live day with DEPLOYMENT_STAGE=production) fixes every medium first, and holds every merge while a
# security catch-up issue is open. A 1.x VERSION (go-live with real owners) needs "production".
PHASE_FILE = f"{RECORDS}/PHASE"
PHASES = ("pre-production", "production")
HOLDS = ("critical", "high", "medium")
OUTCOMES = ("fixed", "not-real", "catch-up")
COMPARE_FILE_CAP = 300
# What counts as code: a pull request touching none of these (docs, records, requirements from
# Dependabot) needs no stand-in review.
# Release 0.142 review EXP-002: docker-compose files, .dockerignore, docker/ and the security
# allowlists (scoping, safe HTML, colors) are code too. Catch-up #316 EXP-003: so are the emails'
# text templates, the helper's guide files, stylesheets and the JSON the portal reads.
CODE = re.compile(
    r"(\.(py|html|js|css|sh|toml|conf)$|^\.github/|(^|/)Dockerfile|(^|/)(docker-)?compose[^/]*\.ya?ml$"
    r"|(^|/)templates/.*\.txt$|(^|/)guide_files/[^/]*\.txt$|^community/[^/]*\.json$"
    r"|(^|/)\.dockerignore$|^docker/|^core/[^/]*_allowlist\.yaml$|^infra/"
    r"|^requirements/|^\.env\.example$)"
)
BOTS = ("dependabot[bot]",)
# Tests that come with a fix are no new code for the review to see.
TESTS = re.compile(r"(^|/)tests/|(^|/)test_[^/]*\.py$")


def slug(branch: str) -> str:
    return re.sub(r"[^A-Za-z0-9._-]+", "-", branch).strip("-") or "branch"


def needs_review(files: list[str], author: str) -> bool:
    return author not in BOTS and any(CODE.search(f) for f in files)


def problems(record: dict, phase: str = "production") -> list[str]:
    """What still keeps the record from letting the merge through (empty: fine)."""
    out = []
    if record.get("status") != "done":
        out.append("the review did not finish (status is not done)")
    for f in record.get("findings", []):
        sev, outcome = f.get("severity", ""), f.get("outcome", "open")
        note, issue = str(f.get("note", "")).strip(), str(f.get("issue", "")).strip()
        name = f"{f.get('id', '?')} ({sev}) {f.get('title', '')}"[:160]
        if sev not in HOLDS:
            continue
        if outcome not in OUTCOMES:
            out.append(f"{name}: no outcome yet")
        elif outcome == "not-real" and not note:
            out.append(f"{name}: not-real needs the reason")
        elif outcome == "catch-up" and sev in ("critical", "high"):
            out.append(f"{name}: a {sev} finding is fixed before the merge, never queued")
        elif outcome == "catch-up" and phase != "pre-production":
            out.append(f"{name}: in production every medium is fixed before the merge")
        elif outcome == "catch-up" and not re.fullmatch(r"#\d+", issue):
            out.append(f"{name}: catch-up needs its issue (#N)")
        elif outcome == "catch-up" and not note:
            out.append(f"{name}: catch-up needs the reason it is an edge case (--note)")
    return out


def phase_problems(phase: str, version: str, open_security_catchups: list[str]) -> list[str]:
    """The go-live gate: a 1.x release needs the production phase, and production merges nothing
    while a security catch-up issue is still open."""
    out = []
    if phase not in PHASES:
        out.append(f"{PHASE_FILE} must say one of: {', '.join(PHASES)}")
    try:
        major = int(version.strip().split(".")[0])
    except ValueError:
        major = 0
    if major >= 1 and phase != "production":
        out.append(
            f"VERSION {version.strip()} is a go-live release: set {PHASE_FILE} to production"
        )
    if phase == "production" and open_security_catchups:
        out.append(
            "production: clear the open security catch-up issues first: "
            + ", ".join(open_security_catchups[:20])
        )
    return out


def closes(body: str) -> set[str]:
    """Issues a pull request body closes ("Closes #12", "fixes #3, resolves #4")."""
    return {
        f"#{n}"
        for n in re.findall(r"(?i)\b(?:close[sd]?|fix(?:e[sd])?|resolve[sd]?)\s+#(\d+)", body)
    }


def after_review(compare: dict, record: dict, pr_files: list[str] | None = None) -> list[str]:
    """What the head adds after the reviewed commit that the review never saw: the reviewed commit must
    be an ancestor of the head (not a record left by an older branch of the same name), and code changed
    since then must be in a file a finding names (a fix); anything else needs the review again."""
    if compare.get("status") not in ("ahead", "identical"):
        return ["the reviewed commit is not part of this pull request's history: review it again"]
    if len(compare.get("files", [])) >= COMPARE_FILE_CAP:
        # GitHub's compare lists at most 300 files: past that, later code can't be
        # seen, so the review is asked again (catch-up #295 EXP-004).
        return [
            f"{COMPARE_FILE_CAP} or more files changed after the review (more than GitHub's "
            "compare can list): review again (brief, record)"
        ]
    # Only a finding that was fixed explains a later change to its file (catch-up #295
    # EXP-004): a file named by a not-real or queued finding is no excuse.
    named = {f.get("file", "") for f in record.get("findings", []) if f.get("outcome") == "fixed"}
    late = [
        f["filename"]
        for f in compare.get("files", [])
        if CODE.search(f["filename"])
        and not TESTS.search(f["filename"])
        and f["filename"] not in named
        # main merged into the branch after the review is no change of this pull request's (SIR-009)
        and (pr_files is None or f["filename"] in pr_files)
    ]
    return [f"{name} changed after the review: review again (brief, record)" for name in late]


def _get(url: str, token: str):
    req = urllib.request.Request(  # noqa: S310 - fixed https URL
        url,
        headers={
            "Authorization": f"Bearer {token}",
            "Accept": "application/vnd.github+json",
            "User-Agent": "hoa-portal-stand-in-check",
        },
    )
    with urllib.request.urlopen(req, timeout=30) as resp:  # nosec B310 # noqa: S310
        return json.load(resp)


def _text(repo: str, path: str, sha: str, token: str) -> str:
    try:
        got = _get(f"https://api.github.com/repos/{repo}/contents/{path}?ref={sha}", token)
    except urllib.error.HTTPError as err:
        if err.code == 404:
            return ""
        raise
    return base64.b64decode(got["content"]).decode("utf-8", "replace")


def _files(repo: str, number: int, token: str) -> list[str]:
    names, page = [], 1
    while True:
        got = _get(
            f"https://api.github.com/repos/{repo}/pulls/{number}/files?per_page=100&page={page}",
            token,
        )
        names += [f["filename"] for f in got]
        if len(got) < 100:
            return names
        page += 1


def _safe(text: str) -> str:
    return text.replace("::", ": :").replace("\r", " ").replace("\n", " ")


def main(argv: list[str]) -> int:
    repo, number = argv[1], int(argv[2])
    token = os.environ.get("GITHUB_TOKEN") or os.environ.get("GH_TOKEN") or ""
    sha, ref = os.environ.get("HEAD_SHA", ""), os.environ.get("HEAD_REF", "")
    if not (token and sha and ref):
        print("Stand-in review: missing token, head commit or head branch.")
        return 1
    pr = _get(f"https://api.github.com/repos/{repo}/pulls/{number}", token)
    pr_files = _files(repo, number, token)
    # The go-live gate runs on every pull request, code or not (SIR-012: a VERSION-only 1.0.0 bump).
    phase = _text(repo, PHASE_FILE, sha, token).strip() or "production"
    version = _text(repo, "VERSION", sha, token)
    security = []
    if phase == "production":
        open_ = _get(
            f"https://api.github.com/repos/{repo}/issues?labels=catch-up,security&state=open&per_page=100",
            token,
        )
        security = [f"#{i['number']}" for i in open_ if "pull_request" not in i]
        # The pull request that closes an issue is not held by it (SIR-013).
        security = [n for n in security if n not in closes(pr.get("body") or "")]
    gate = phase_problems(phase, version, security)
    print(f"Phase: {phase}.")
    if not needs_review(pr_files, (pr.get("user") or {}).get("login", "")):
        print("Stand-in review: this pull request changes no code; none needed.")
        for line in gate:
            print(_safe(f"- {line}"))
        return 1 if gate else 0
    path = f"{RECORDS}/{slug(ref)}.json"
    try:
        got = _get(f"https://api.github.com/repos/{repo}/contents/{path}?ref={sha}", token)
    except urllib.error.HTTPError as err:
        if err.code != 404:
            raise
        print(f"Stand-in review: no record at {path}. Run regression/stand_in_review.py (brief,")
        print("the reviewer, record) and commit the record with each finding's outcome.")
        return 1
    record = json.loads(base64.b64decode(got["content"]))
    todo = problems(record, phase) + gate
    reviewed = str(record.get("reviewed_commit", ""))
    if not re.fullmatch(r"[0-9a-f]{40}", reviewed):
        todo.append("the record names no reviewed commit")
    else:
        compare = _get(f"https://api.github.com/repos/{repo}/compare/{reviewed}...{sha}", token)
        todo += after_review(compare, record, pr_files)
    lows = [
        f
        for f in record.get("findings", [])
        if f.get("severity") not in HOLDS and f.get("outcome", "open") == "open"
    ]
    counts = {}
    for f in record.get("findings", []):
        counts[f.get("severity", "?")] = counts.get(f.get("severity", "?"), 0) + 1
    summary = ", ".join(f"{n} {s}" for s, n in counts.items()) or "no findings"
    print(f"Stand-in review of {str(record.get('reviewed_commit', ''))[:7]}: {summary}.")
    if lows:
        print(f"{len(lows)} low or info finding(s) without an outcome (not blocking).")
    if not todo:
        print("Every critical, high and medium finding has its outcome.")
        return 0
    for line in todo:
        # Record text is branch content: never a workflow command.
        print(_safe(f"- {line}"))
    return 1


if __name__ == "__main__":
    sys.exit(main(sys.argv))
