#!/usr/bin/env python3
"""Stand-in review: our own inline pull request review in Aikido's place (D-STAND-IN, owner 2026-12-19).

Aikido stopped reviewing pull requests on 2026-12-18 (free plan out of credits). Steve: "imitate it's
functionality and provide the same review approach to the PRs". The review itself is a Claude reviewer
(Opus) in the release or builder thread, read-only, on the pull request's diff; this script writes its
brief, posts its findings as inline review conversations on the pull request, posts its re-check
follow-ups, and lists what still waits for an answer. ci-result's "Review conversations answered" step
(.github/scripts/aikido_threads.py) holds the merge while a stand-in conversation ends with the stand-in.

    python3 regression/stand_in_review.py brief [--base origin/main] [--pr N]
    python3 regression/stand_in_review.py post N FINDINGS.json [...] [--dry-run]
    python3 regression/stand_in_review.py status N
    python3 regression/stand_in_review.py wait N [--timeout 30]   # until CodeRabbit's review is done

A stand-in comment is one the repository owner's account posted (the threads post with it) whose body
carries the marker below; a reply without the marker is our answer. Findings files use the regression
suite's findings schema (standard.FINDINGS_SCHEMA: id, severity, title, file, line, description, ...)
plus `rechecks` [{fp, fixed, note}] for the re-check after fixes, so the release security review's
own bugs/claims/exposure findings (CI-014) can be posted as they are. GitHub through `gh api` (REST).
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import subprocess  # nosec B404 - runs gh and git only, fixed argument lists
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
OUT = HERE / "out" / "stand-in"

MARKER = "<!-- stand-in-review"
MARKER_RE = re.compile(r"<!-- stand-in-review fp=([0-9a-f]{12}) sev=([a-z]+) -->")
CLOSED = (
    "\u2705"  # a stand-in note starting with a check mark closes the conversation (as Aikido's did)
)
ICON = {
    "critical": ":red_circle:",
    "high": ":orange_circle:",
    "medium": ":yellow_circle:",
    "low": ":large_blue_circle:",
    "info": ":white_circle:",
}
HOLDS = ("critical", "high", "medium")  # later rounds: only these, when genuine, hold the merge
POSTED = ("critical", "high", "medium", "low")  # info is left out, as Aikido left it out
FOOTER = (
    "<sub>Stand-in review (in place of Aikido, D-STAND-IN). Answer with the fix or the reason; "
    'a low or hardening item gets "queued for catch-up" and an issue.</sub>'
)

TASK = """Your task (stand-in review, in place of Aikido's pull request review): review ONLY what this pull request
changes, as Aikido's AI code review did: security issues and logic bugs that a person could hit, at medium
severity and up, plus lows worth a catch-up item. Look for: authorization gaps (a role, a lot or a person reached
out of scope, a self-grant, a manager deciding, own matters), injection (SQL, template, header, command), unsafe
HTML, CSRF or anonymous reach, secrets or personal data in logs, append-only records edited in place, money not in
integer cents or rounding that loses a cent, race conditions and double submits, missing rate limits on sign-in
or codes, unchecked uploads, SSRF, workflow injection or over-broad permissions in .github/, and plain logic bugs
(wrong condition, wrong field, an off-by-one, a path that crashes, a check that never runs). Skip style, naming,
missing docs and anything the diff did not touch. Every finding names `file` and `line` on the NEW side of the
diff (a line this pull request added or changed whenever possible), says what goes wrong in `scenario`, and the
fix in `recommendation`. Severity: critical (anyone can take data or money now), high (a signed-in person can
reach beyond their role, or money or a record goes wrong), medium (a real weakness that needs a condition),
low (hardening), info (not posted). Reviewer name in the JSON: "stand-in". Ids: SIR-001 onward.
"""


# --------------------------------------------------------------------------- helpers


def fingerprint(finding: dict) -> str:
    """Stable across rounds: the file and the title, not the line (lines move as fixes land)."""
    key = f"{finding.get('file', '')}|{' '.join(str(finding.get('title', '')).lower().split())}"
    return hashlib.sha256(key.encode()).hexdigest()[:12]


def marker(fp: str, sev: str) -> str:
    return f"<!-- stand-in-review fp={fp} sev={sev} -->"


def _git(*args: str) -> str:
    return subprocess.run(  # nosec B603 B607
        ["git", *args], cwd=ROOT, capture_output=True, text=True, check=True
    ).stdout.strip()


def _gh(path: str, method: str = "GET", payload: dict | None = None):
    cmd = ["gh", "api", "-X", method, path]
    if payload is not None:
        cmd += ["--input", "-"]
    out = subprocess.run(  # nosec B603 B607
        cmd,
        input=json.dumps(payload) if payload is not None else None,
        capture_output=True,
        text=True,
        check=False,
    )
    if out.returncode:
        raise SystemExit(f"gh api {method} {path} failed: {out.stderr.strip()[:400]}")
    return json.loads(out.stdout) if out.stdout.strip() else None


def _pages(path: str) -> list:
    """Every page by hand (`--paginate` can stop after the first page here)."""
    items, page = [], 1
    sep = "&" if "?" in path else "?"
    while True:
        got = _gh(f"{path}{sep}per_page=100&page={page}") or []
        items += got
        if len(got) < 100:
            return items
        page += 1


def repo() -> str:
    url = _git("remote", "get-url", "origin")
    m = re.search(r"github\.com[:/]([^/]+/[^/.]+?)(?:\.git)?/?$", url) or re.search(
        r"/git/([^/]+/[^/.]+?)(?:\.git)?/?$", url
    )
    if not m:
        raise SystemExit(f"Cannot tell the GitHub repository from origin {url!r}")
    return m.group(1)


def commentable(patch: str) -> set[int]:
    """New-side line numbers a review comment can sit on (added and context lines of each hunk)."""
    lines, right = set(), 0
    for row in (patch or "").splitlines():
        hunk = re.match(r"@@ -\d+(?:,\d+)? \+(\d+)(?:,\d+)? @@", row)
        if hunk:
            right = int(hunk.group(1))
            continue
        if row.startswith("-") or row.startswith("\\"):
            continue
        lines.add(right)
        right += 1
    return lines


def comment_body(f: dict, fp: str, where_note: str = "") -> str:
    sev = f.get("severity", "medium")
    head = (
        f"{ICON.get(sev, '')} **{sev.capitalize()}** - **{_one_line(f.get('title', 'Finding'))}**"
    )
    if sev == "critical":
        # A public repository: the way in stays out of the comment until the fix is pushed.
        parts = [
            head,
            "",
            "Details are kept in the release thread until the fix is pushed (public repository).",
        ]
    else:
        parts = [head, ""]
        if where_note:
            parts += [where_note, ""]
        parts.append(str(f.get("description", "")).strip())
        if f.get("scenario"):
            parts += ["", f"**What goes wrong:** {str(f['scenario']).strip()}"]
        if f.get("recommendation"):
            parts += ["", f"**Fix:** {str(f['recommendation']).strip()}"]
    ident = f.get("id", "")
    parts += ["", f"{FOOTER} {ident}".rstrip(), marker(fp, sev)]
    return "\n".join(parts)


def _one_line(text: str) -> str:
    return " ".join(str(text).split())[:160]


def load(files: list[str]) -> tuple[list[dict], list[dict]]:
    findings, rechecks = [], []
    for name in files:
        data = json.loads(Path(name).read_text(encoding="utf-8"))
        for item in data if isinstance(data, list) else [data]:
            findings += item.get("findings", [])
            rechecks += item.get("rechecks", [])
    return findings, rechecks


# --------------------------------------------------------------------------- threads


def threads(comments: list[dict], owner: str) -> list[dict]:
    """The pull request's review conversations the stand-in started, oldest first, each with its
    stand-in fingerprint, severity, its root comment id and its latest comment."""
    roots: dict[int, list[dict]] = {}
    for c in sorted(comments, key=lambda c: (c.get("created_at", ""), c["id"])):
        root = c.get("in_reply_to_id") or c["id"]
        roots.setdefault(root, []).append(c)
    out = []
    for root, convo in roots.items():
        first = convo[0]
        m = _stand_in(first, owner)
        if not m:
            continue
        last = convo[-1]
        out.append(
            {
                "root": root,
                "fp": m.group(1),
                "severity": m.group(2),
                "path": first.get("path", ""),
                "title": _title(first.get("body", "")),
                "last_by_stand_in": bool(_stand_in(last, owner)),
                "closed": bool(_stand_in(last, owner))
                and (last.get("body") or "").lstrip().startswith(CLOSED),
                "replies": [c.get("body", "") for c in convo[1:] if not _stand_in(c, owner)],
                "url": last.get("html_url", ""),
            }
        )
    return out


def _stand_in(comment: dict, owner: str):
    """Only the repository owner's account speaks for the stand-in: a marker pasted by anyone
    else on this public repository is an ordinary comment."""
    login = ((comment.get("user") or {}).get("login") or "").lower()
    if login != owner.lower():
        return None
    return MARKER_RE.search(comment.get("body") or "")


def _title(body: str) -> str:
    line = body.strip().splitlines()[0] if body.strip() else ""
    return line.replace("**", "")[:160]


def waiting(convos: list[dict]) -> list[dict]:
    """Conversations that end with the stand-in (a finding or a 'remains' follow-up) and are not closed."""
    return [t for t in convos if t["last_by_stand_in"] and not t["closed"]]


def to_recheck(convos: list[dict]) -> list[dict]:
    """Conversations we answered that the stand-in has not looked at again yet."""
    return [t for t in convos if not t["last_by_stand_in"]]


# --------------------------------------------------------------------------- commands


def cmd_brief(args) -> int:
    from standard import FINDINGS_SCHEMA, PREAMBLE, load_yaml, profile

    base = _git("merge-base", args.base, "HEAD")
    changed = _git("diff", "--name-only", f"{base}..HEAD").splitlines()
    schema = json.loads(json.dumps(FINDINGS_SCHEMA))
    schema["properties"]["reviewer"] = {"enum": ["stand-in"]}
    schema["properties"]["rechecks"] = {
        "type": "array",
        "description": "re-check only: one entry per earlier finding listed below",
        "items": {
            "type": "object",
            "required": ["fp", "fixed"],
            "properties": {
                "fp": {"type": "string"},
                "fixed": {
                    "type": "boolean",
                    "description": "fully fixed, or answered with a reason that holds",
                },
                "note": {
                    "type": "string",
                    "description": "fixed: how; not fixed: why the issue remains",
                },
            },
        },
    }
    prof = profile()
    text = PREAMBLE.format(
        root=ROOT,
        name=prof.get("name", ROOT.name),
        type=prof.get("type", "project"),
        schema=json.dumps(schema),
    )
    text += "\n" + TASK
    text += f"\nThe pull request's changes: `git diff {base[:12]}..HEAD` ({len(changed)} files):\n"
    text += "".join(f"- {f}\n" for f in changed[:400])
    claims = load_yaml(HERE / "claims.yaml", []) or []
    import fnmatch

    picked = [
        c
        for c in claims
        if any(fnmatch.fnmatch(f, g) for f in changed for g in c.get("code", ["*"]))
    ]
    if picked:
        text += (
            "\nSecurity claims whose code this changes (a broken one is a finding):\n"
            + "".join(f"- {c['id']}: {c['claim']}\n" for c in picked)
        )
    if args.pr:
        owner_ = repo().split("/")[0]
        convos = threads(_pages(f"repos/{repo()}/pulls/{args.pr}/comments"), owner_)
        again = [t for t in convos if not t["closed"]]
        if again:
            text += (
                "\nRe-check (the earlier round's findings still open). For each, read the code now and our "
                "replies, and add a `rechecks` entry: fixed true when the fix is complete or the reason "
                "given holds (a low queued for catch-up with an issue holds); fixed false with the reason "
                "it remains. Report only NEW problems in `findings` (an earlier one is never repeated).\n"
            )
            for t in again:
                said = " | ".join(_one_line(r) for r in t["replies"][-2:]) or "no reply yet"
                text += f"- fp {t['fp']} ({t['severity']}, {t['path']}): {t['title']} -- our reply: {said}\n"
    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / "brief.md").write_text(text, encoding="utf-8")
    print(
        f"brief: {OUT / 'brief.md'} ({len(changed)} files, base {base[:12]}); findings go to {OUT / 'findings.json'}"
    )
    return 0


def plan(
    findings: list[dict], files: list[dict], convos: list[dict], first_file: str
) -> list[dict]:
    """What to post: new findings only (by fingerprint), each anchored on its line in the diff, else on
    its file, else (outside this pull request) on the pull request's first file with a note."""
    seen = {t["fp"] for t in convos}
    lines = {f["filename"]: commentable(f.get("patch", "")) for f in files}
    out = []
    for f in findings:
        sev = f.get("severity", "medium")
        if sev not in POSTED:
            continue
        fp = fingerprint(f)
        if fp in seen:
            continue
        seen.add(fp)
        path, line = f.get("file", ""), f.get("line")
        if path in lines and isinstance(line, int) and line in lines[path]:
            out.append({"path": path, "line": line, "side": "RIGHT", "body": comment_body(f, fp)})
        elif path in lines:
            note = f"_At line {line}, outside the changed lines._" if line else ""
            out.append({"path": path, "subject_type": "file", "body": comment_body(f, fp, note)})
        else:
            where = f"{path}:{line}" if path and line else (path or "the repository")
            note = f"_About `{where}`, which this pull request does not change._"
            out.append(
                {"path": first_file, "subject_type": "file", "body": comment_body(f, fp, note)}
            )
    return out


def follow_ups(rechecks: list[dict], convos: list[dict], head: str) -> list[dict]:
    """The re-check's answers, one per open conversation: closed with a check mark, or 'remains'."""
    by_fp = {t["fp"]: t for t in convos if not t["closed"]}
    out = []
    for r in rechecks:
        t = by_fp.get(r.get("fp", ""))
        if not t:
            continue
        note = str(r.get("note", "")).strip()
        if r.get("fixed"):
            body = f"{CLOSED} Re-checked at {head[:7]}: resolved. {note}".rstrip()
        else:
            body = f"Partially fixed or not fixed at {head[:7]}.\n\nThis issue remains because {note or '...'}"
        out.append({"root": t["root"], "body": f"{body}\n\n{marker(t['fp'], t['severity'])}"})
    return out


def cmd_post(args) -> int:
    rp = repo()
    owner_ = rp.split("/")[0]
    pr = _gh(f"repos/{rp}/pulls/{args.number}")
    head = pr["head"]["sha"]
    files = _pages(f"repos/{rp}/pulls/{args.number}/files")
    if not files:
        raise SystemExit("The pull request changes no files.")
    convos = threads(_pages(f"repos/{rp}/pulls/{args.number}/comments"), owner_)
    findings, rechecks = load(args.findings)
    new = plan(findings, files, convos, files[0]["filename"])
    replies = follow_ups(rechecks, convos, head)
    inline = [c for c in new if "line" in c]
    on_file = [c for c in new if "line" not in c]
    counts: dict[str, int] = {}
    for c in new:
        sev = MARKER_RE.search(c["body"]).group(2)
        counts[sev] = counts.get(sev, 0) + 1
    summary = ", ".join(f"{n} {s}" for s, n in counts.items()) or "no new findings"
    if args.dry_run:
        print(
            json.dumps(
                {"head": head, "review": inline, "file_comments": on_file, "replies": replies},
                indent=1,
            )
        )
        return 0
    if new or not replies:
        body = f"**Stand-in review** of {head[:7]}: {summary}." + (
            " Nothing to report at medium or above." if not new else ""
        )
        _gh(
            f"repos/{rp}/pulls/{args.number}/reviews",
            "POST",
            {"commit_id": head, "event": "COMMENT", "body": body, "comments": inline},
        )
    for c in on_file:
        _gh(f"repos/{rp}/pulls/{args.number}/comments", "POST", {"commit_id": head, **c})
    for r in replies:
        _gh(
            f"repos/{rp}/pulls/{args.number}/comments/{r['root']}/replies",
            "POST",
            {"body": r["body"]},
        )
    print(
        f"Stand-in review on #{args.number} at {head[:7]}: {summary}; {len(replies)} re-check answer(s)."
    )
    return 0


def coderabbit_open(comments: list[dict]) -> list[dict]:
    """CodeRabbit's conversations nobody but CodeRabbit has written in (the merge check's rule)."""
    roots: dict[int, list[dict]] = {}
    for c in sorted(comments, key=lambda c: (c.get("created_at", ""), c["id"])):
        roots.setdefault(c.get("in_reply_to_id") or c["id"], []).append(c)
    out = []
    for convo in roots.values():
        people = {((c.get("user") or {}).get("login") or "").lower() for c in convo}
        if people == {"coderabbitai[bot]"}:
            out.append(convo[0])
    return out


def _coderabbit_check(rp: str, head: str):
    from datetime import UTC, datetime

    sys.path.insert(0, str(ROOT / ".github" / "scripts"))
    import aikido_threads

    runs = (_gh(f"repos/{rp}/commits/{head}/check-runs?per_page=100") or {}).get("check_runs", [])
    return aikido_threads.coderabbit_running(runs, datetime.now(UTC))


def cmd_wait(args) -> int:
    """Wait for CodeRabbit's review of the head commit (its check run 'CodeRabbit' completes when its
    review and inline comments are posted), up to --timeout minutes; then report and go on."""
    import time

    rp = repo()
    deadline = time.monotonic() + args.timeout * 60
    while True:
        head = _gh(f"repos/{rp}/pulls/{args.number}")["head"]["sha"]
        running, note = _coderabbit_check(rp, head)
        if not running or time.monotonic() > deadline:
            print(note if not running else f"{note} Gave up waiting after {args.timeout} minutes.")
            return 0
        time.sleep(60)


def cmd_status(args) -> int:
    rp = repo()
    comments = _pages(f"repos/{rp}/pulls/{args.number}/comments")
    convos = threads(comments, rp.split("/")[0])
    wait, again = waiting(convos), to_recheck(convos)
    head = _gh(f"repos/{rp}/pulls/{args.number}")["head"]["sha"]
    running, note = _coderabbit_check(rp, head)
    rabbit = coderabbit_open(comments)
    print(note)
    print(f"CodeRabbit conversations nobody has answered: {len(rabbit)}.")
    for c in rabbit:
        print(f"- CODERABBIT {c.get('path')}:{c.get('line')} {c.get('html_url', '')}")
    print(
        f"Stand-in conversations on #{args.number}: {len(convos)}; waiting for our answer: {len(wait)}; "
        f"answered, waiting for the re-check: {len(again)}."
    )
    for t in wait:
        hold = "holds the merge" if t["severity"] in HOLDS else "low: queue for catch-up"
        print(f"- WAITING ({hold}) {t['path']}: {t['title']} {t['url']}")
    for t in again:
        print(f"- RE-CHECK {t['path']}: {t['title']} {t['url']}")
    return 1 if (wait or rabbit or running) else 0


def main(argv: list[str]) -> int:
    sys.path.insert(0, str(HERE))
    p = argparse.ArgumentParser(prog="stand_in_review.py")
    sub = p.add_subparsers(dest="cmd", required=True)
    b = sub.add_parser("brief")
    b.add_argument("--base", default="origin/main")
    b.add_argument("--pr", type=int)
    po = sub.add_parser("post")
    po.add_argument("number", type=int)
    po.add_argument("findings", nargs="+")
    po.add_argument("--dry-run", action="store_true")
    s = sub.add_parser("status")
    s.add_argument("number", type=int)
    w = sub.add_parser("wait")
    w.add_argument("number", type=int)
    w.add_argument("--timeout", type=int, default=30, help="minutes")
    args = p.parse_args(argv)
    cmds = {"brief": cmd_brief, "post": cmd_post, "status": cmd_status, "wait": cmd_wait}
    return cmds[args.cmd](args)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
