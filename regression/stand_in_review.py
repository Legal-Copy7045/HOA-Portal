#!/usr/bin/env python3
"""Stand-in review: our own independent review in Aikido's place (D-STAND-IN, owner 2026-12-19).

Aikido stopped reviewing pull requests on 2026-12-18 (free plan out of credits). The owner: "imitate it's
functionality and provide the same review approach to the PRs", then "is doing it via github comments
the most efficient, or should you just do your own independent review by a different method?" and
"your review should be ahead of CR, so that you can fix anything you find before CR finds it."

So the stand-in posts nothing on GitHub. A fresh, read-only Claude reviewer (Opus), given only this
brief and the code (never the builder's reasoning), writes a findings file; the thread fixes each
real finding and records an outcome for every one; the record is committed and ci-result's step
"Stand-in review outcomes recorded" (.github/scripts/stand_in_check.py) holds the merge while a
critical, high or medium finding has none. Only then is CodeRabbit asked to review the cleaned-up head.

    python3 regression/stand_in_review.py brief [--base origin/main] [--pass both|design|logic]
    python3 regression/stand_in_review.py record FINDINGS.json [...]      # into the branch's record
    python3 regression/stand_in_review.py outcome ID fixed|not-real|catch-up [--note ...] [--issue #N]
    python3 regression/stand_in_review.py check                           # what CI checks, locally
    python3 regression/stand_in_review.py wait N [--timeout 30]           # CodeRabbit's review done?
    python3 regression/stand_in_review.py status N                        # CodeRabbit: running, unanswered

Two passes, two fresh reviewers side by side (D-STAND-IN-LOGIC, owner 2026-12-19: "tune yourself to be
better at finding what CR is finding"): `brief.md`, the design pass above (permissions, scoping, security),
and `brief-logic.md`, a line-level logic pass with a checklist built from what CodeRabbit found after our
review on releases 0.142 and 0.143 (re-checks after a lock, stale forms, state filters in scheduled jobs,
caps against settings, side effects a rollback leaves behind, seeded rows against keep_config and the
masked copy, the regression suite's wiring). `record` takes both findings files.

Findings files use the regression suite's findings schema (standard.FINDINGS_SCHEMA), so the
release security review's own bugs/claims/exposure files (CI-014) can be recorded as they are
instead of running a second reviewer.
"""

from __future__ import annotations

import argparse
import fnmatch
import json
import re
import subprocess  # nosec B404 - runs gh and git only, fixed argument lists
import sys
import time
from datetime import UTC, datetime
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
OUT = HERE / "out" / "stand-in"
sys.path.insert(0, str(ROOT / ".github" / "scripts"))
sys.path.insert(0, str(HERE))

import aikido_threads  # noqa: E402
import stand_in_check  # noqa: E402

RECORDS = ROOT / stand_in_check.RECORDS

TASK = """Your task (stand-in review, in place of Aikido's pull request review): review ONLY what this branch
changes, as Aikido's AI code review did: security issues and logic bugs that a person could hit, at medium
severity and up, plus lows worth a catch-up item. You are independent: you get this brief and the code, not
the builder's notes; judge the code as it is. Look for: authorization gaps (a role, a lot or a person reached
out of scope, a self-grant, a manager deciding, own matters), injection (SQL, template, header, command), unsafe
HTML, CSRF or anonymous reach, secrets or personal data in logs, append-only records edited in place, money not in
integer cents or rounding that loses a cent, race conditions and double submits, missing rate limits on sign-in
or codes, unchecked uploads, SSRF, workflow injection or over-broad permissions in .github/, and plain logic bugs
(wrong condition, wrong field, an off-by-one, a path that crashes, a check that never runs). Skip style, naming,
missing docs and anything the diff did not touch. Every finding names `file` and `line`, says what goes wrong in
`scenario`, and the fix in `recommendation`. Severity: critical (anyone can take data or money now), high (a
signed-in person can reach beyond their role, or money or a record goes wrong), medium (a real weakness that
needs a condition), low (hardening), info. Reviewer name in the JSON: "stand-in". Ids: SIR-001 onward.
"""


LOGIC_TASK = """Your task (stand-in review, LINE-LEVEL LOGIC PASS): another reviewer covers permissions, scoping and
security design. You hunt the detailed logic slips that a line-by-line reviewer such as CodeRabbit finds after a
design review: code that is allowed and well meant but does the wrong thing in a case the author did not test.
Review ONLY what this branch changes, but read each changed function whole (`git diff -U40 {base}..HEAD -- FILE`),
then grep for its callers, for every other reader and writer of each model, field, setting and status value it
touches, and follow them into other apps, scripts, migrations and templates. Claims need the exact code path.

Work through this checklist on every changed Python file and template (services and views first):
1. Re-check after the lock. After select_for_update or a lock(), is every earlier check repeated on the locked
   row: permission (the activity, committee or role may have changed), deadline or expiry, status (closed, done,
   cancelled, ended, superseded), holder, version? Does a form submit the version or state the person SAW (terms
   version, amount, choice), or does the service take whatever is newest at submit time?
2. Concurrency. Count-then-insert limits (per day, per person, fair-share caps) with no lock on the counted thing;
   two paths changing the same rows under different locks; lock order that differs between functions (a deadlock
   is a 500 page); an observation fetched before the lock and written after a newer one (a stale poll result
   replacing a terminal status); an early return on "unchanged" that skips a reconcile step another writer needs.
3. Every state. For each status or enum the code branches on, is every value handled (paused is not on; closed
   still has assigned work; skipped is not chosen; legacy rows with no status row; a person who lost
   eligibility since)? Scheduled jobs and reminders: does the filter drop rows that still need the job, or keep
   rows whose message promises an action the target view refuses?
4. Boundaries. A setting's allowed range against hard-coded caps, cutoffs and windows elsewhere (a form accepts 31,
   a job stops at 30); off-by-one in day counts; an earlier length or format check that blocks the new path; a
   "never repeat" pick from a pool of one.
5. Side effects a rollback leaves behind. Files written to storage, emails or texts sent, dedupe or notice rows
   committed before delivery succeeds, session markers left set: what happens when a later step fails, or the
   person abandons the flow and comes back another way?
6. Data lifecycle across the repository. A migration that seeds rows against core/keep_config.py (append-only
   rows refuse import) and infra/poc/reseed-demo.sh; core/maskcopy*.py masking a field this code matches on
   (descriptions, external ids); demo data commands; ownership transfer and former owners; payment moves and
   reversals that look like refunds.
7. Request plumbing. A new view against accounts/middleware.py (MFA and setup routes it lets through); add_error
   on an unbound form; a link or button shown to someone the target view refuses (403 or 404); a template that
   shows a value contrary to its setting or to what was actually saved.
8. What the words promise. Docstrings, help text, emails, docs/manual, docs/claude and .coderabbit.yaml path
   instructions that describe this behavior: does the code do exactly that? A message that tells a person to do
   something the code will refuse is a bug.
9. The regression suite's wiring (low unless CI fails on it): a new regression/catalogue/*.yaml registered where
   regression/scenarios/test_catalogue_guard.py looks (matrix.FUNCTIONS, catalogue_map.yaml); catalogue `match`
   patterns that match the real test names; regression/manual.yaml steps a person can actually complete;
   regression/scenarios/matrix.py mutation `equivalent` entries for grants that cannot change a result.
10. Error paths. A deadlock, IntegrityError, DoesNotExist or provider error escaping as a 500; the first call of a
   loop outside its try.

Report every real slip, including lows (most of these are low or medium on the scale below; a slip that loses
money, a record, a notice the law requires, or breaks a release script is medium or high). Skip style, naming,
refactors and anything the diff did not touch. Every finding names `file` and `line`, says in `scenario` the exact
steps that go wrong, and gives the fix in `recommendation`. Severity: critical (anyone can take data or money
now), high (a signed-in person can reach beyond their role, or money or a record goes wrong), medium (a real
weakness or wrong result that needs a condition), low (a slip with a small effect), info. Reviewer name in the
JSON: "stand-in". Ids: SIR-501 onward (the design pass uses SIR-001 onward).
"""

# CodeRabbit's free plan skips a pull request with more than 100 changed files (0.142's 127 were skipped);
# the owner 2026-12-19: release pull requests stay under 100 files.
CODERABBIT_FILE_LIMIT = 100


def too_big(count: int) -> str:
    if count <= CODERABBIT_FILE_LIMIT:
        return ""
    return (
        f"WARNING: {count} changed files, over CodeRabbit's {CODERABBIT_FILE_LIMIT}: it will skip this "
        "pull request. A release folds fewer branches (owner 2026-12-19: release pull requests stay under "
        f"{CODERABBIT_FILE_LIMIT} files; split it into more, smaller releases)."
    )


def _git(*args: str) -> str:
    return subprocess.run(  # nosec B603 B607
        ["git", *args], cwd=ROOT, capture_output=True, text=True, check=True
    ).stdout.strip()


def _gh(path: str):
    out = subprocess.run(  # nosec B603 B607
        ["gh", "api", path], capture_output=True, text=True, check=False
    )
    if out.returncode:
        raise SystemExit(f"gh api {path} failed: {out.stderr.strip()[:400]}")
    return json.loads(out.stdout) if out.stdout.strip() else None


def _pages(path: str) -> list:
    items, page = [], 1
    while True:
        got = _gh(f"{path}{'&' if '?' in path else '?'}per_page=100&page={page}") or []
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


def record_path(branch: str | None = None) -> Path:
    branch = branch or _git("rev-parse", "--abbrev-ref", "HEAD")
    return RECORDS / f"{stand_in_check.slug(branch)}.json"


# --------------------------------------------------------------------------- the review record


def merge(record: dict, findings: list[dict]) -> dict:
    """Add new findings. One reported again (same file and title) is never listed twice: the brief asks
    for a repeat only when its fix is incomplete, so it opens again (severity and line from the new
    report, the old outcome kept as history). Only what the record needs is kept: no description or
    scenario in a public repository."""
    known = {
        (f.get("file", ""), _norm(f.get("title", ""))): f for f in record.setdefault("findings", [])
    }
    have = set(known)
    taken = {f.get("id") for f in record["findings"]}
    for f in findings:
        key = (f.get("file", ""), _norm(f.get("title", "")))
        if key in known and known[key]["outcome"] != "open":
            old = known[key]
            was = f"{old['outcome']}: {old.get('note', '')}".strip()
            old["history"] = [*old.get("history", []), was][-5:]
            old.update(
                outcome="open", severity=f.get("severity", old["severity"]), line=f.get("line")
            )
            old.pop("note", None)
            old.pop("issue", None)
            continue
        if key in have:
            continue
        have.add(key)
        ident = f.get("id") or "SIR-001"
        while ident in taken:
            ident = _next_id(taken)
        taken.add(ident)
        record["findings"].append(
            {
                "id": ident,
                "severity": f.get("severity", "medium"),
                "title": " ".join(str(f.get("title", "")).split())[:200],
                "file": f.get("file", ""),
                "line": f.get("line"),
                "outcome": "open",
            }
        )
    return record


def _norm(text: str) -> str:
    return " ".join(str(text).lower().split())


def _next_id(taken: set) -> str:
    n = 1 + max((int(i[4:]) for i in taken if re.fullmatch(r"SIR-\d+", str(i))), default=0)
    return f"SIR-{n:03d}"


def set_outcome(record: dict, ident: str, outcome: str, note: str = "", issue: str = "") -> dict:
    if outcome not in stand_in_check.OUTCOMES:
        raise SystemExit(f"outcome is one of {', '.join(stand_in_check.OUTCOMES)}")
    for f in record.get("findings", []):
        if f.get("id") == ident:
            f["outcome"] = outcome
            if note:
                f["note"] = " ".join(note.split())[:300]
            if issue:
                f["issue"] = issue
            return record
    raise SystemExit(f"No finding {ident} in the record.")


def _load(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}


def _save(path: Path, record: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(record, indent=1) + "\n", encoding="utf-8")


# --------------------------------------------------------------------------- commands


def cmd_brief(args) -> int:
    from standard import FINDINGS_SCHEMA, PREAMBLE, load_yaml, profile

    if _git("status", "--porcelain", "--untracked-files=no"):
        raise SystemExit("Commit first: the review is of a commit, and the record names it.")
    base = _git("merge-base", args.base, "HEAD")
    changed = _git("diff", "--name-only", f"{base}..HEAD").splitlines()
    schema = json.loads(json.dumps(FINDINGS_SCHEMA))
    schema["properties"]["reviewer"] = {"enum": ["stand-in"]}
    prof = profile()
    text = PREAMBLE.format(
        root=ROOT,
        name=prof.get("name", ROOT.name),
        type=prof.get("type", "project"),
        schema=json.dumps(schema),
    )
    shared = f"\nThe branch's changes: `git diff {base[:12]}..HEAD` ({len(changed)} files):\n"
    shared += "".join(f"- {f}\n" for f in changed[:400])
    claims = load_yaml(HERE / "claims.yaml", []) or []
    picked = [
        c
        for c in claims
        if any(fnmatch.fnmatch(f, g) for f in changed for g in c.get("code", ["*"]))
    ]
    if picked:
        shared += (
            "\nSecurity claims whose code this changes (a broken one is a finding):\n"
            + "".join(f"- {c['id']}: {c['claim']}\n" for c in picked)
        )
    rec = _load(record_path())
    if rec.get("findings"):
        shared += (
            "\nAn earlier round found the items below; read their outcome and the code now. Report a "
            "listed one again only if its fix is incomplete (same title, say why it remains), and any NEW "
            "problem:\n"
        ) + "".join(
            f"- {f['id']} ({f['severity']}, {f['file']}): {f['title']} -- {f.get('outcome')}"
            f"{': ' + f['note'] if f.get('note') else ''}\n"
            for f in rec["findings"]
        )
    OUT.mkdir(parents=True, exist_ok=True)
    written = []
    for name, task, wanted in (
        ("brief.md", TASK, args.pass_ in ("both", "design")),
        (
            "brief-logic.md",
            LOGIC_TASK.replace("{base}", base[:12]),
            args.pass_ in ("both", "logic"),
        ),
    ):
        if wanted:
            (OUT / name).write_text(text + "\n" + task + shared, encoding="utf-8")
            written.append(str(OUT / name))
        else:
            (OUT / name).unlink(missing_ok=True)
    # The commit the reviewer is briefed on: record names it, not whatever HEAD is by then.
    (OUT / "brief.json").write_text(
        json.dumps({"commit": _git("rev-parse", "HEAD"), "base": base}), encoding="utf-8"
    )
    print(
        f"brief: {', '.join(written)} ({len(changed)} files, base {base[:12]}). One fresh reviewer per "
        f"brief, side by side; they write {OUT / 'findings.json'} and {OUT / 'findings-logic.json'}."
    )
    warning = too_big(len(changed))
    if warning:
        print(warning)
    return 0


def cmd_record(args) -> int:
    path = record_path()
    rec = _load(path)
    briefed = _load(OUT / "brief.json").get("commit")
    if not briefed:
        raise SystemExit("No brief: run `stand_in_review.py brief` before the reviewer.")
    findings, status = [], "done"
    for name in args.findings:
        data = json.loads(Path(name).read_text(encoding="utf-8"))
        for item in data if isinstance(data, list) else [data]:
            findings += item.get("findings", [])
            if item.get("status") != "done":
                status = "failed"
    rec.update(
        {
            "branch": _git("rev-parse", "--abbrev-ref", "HEAD"),
            "reviewed_commit": briefed,
            "reviewed_at": datetime.now(UTC).strftime("%Y-%m-%d %H:%M UTC"),
            "reviewer": args.reviewer,
            "status": status,
            # How many reviewers' findings came in: two, unless a pass was skipped (#321).
            "passes": len(args.findings),
        }
    )
    merge(rec, findings)
    _save(path, rec)
    open_ = [f for f in rec["findings"] if f["outcome"] == "open"]
    print(
        f"record: {path.relative_to(ROOT)}; {len(rec['findings'])} finding(s), {len(open_)} open."
    )
    for f in open_:
        print(f"- {f['id']} {f['severity']}: {f['title']} ({f['file']}:{f.get('line')})")
    return 0


def cmd_outcome(args) -> int:
    path = record_path()
    _save(path, set_outcome(_load(path), args.id, args.outcome, args.note or "", args.issue or ""))
    print(f"{args.id}: {args.outcome}")
    return 0


def cmd_check(_args) -> int:
    path = record_path()
    if not path.is_file():
        print(f"No stand-in record at {path.relative_to(ROOT)}.")
        return 1
    phase_file = ROOT / stand_in_check.PHASE_FILE
    phase = phase_file.read_text().strip() if phase_file.is_file() else "production"
    version = (ROOT / "VERSION").read_text() if (ROOT / "VERSION").is_file() else ""
    todo = stand_in_check.problems(_load(path), phase) + stand_in_check.phase_problems(
        phase, version, []
    )
    if _load(path).get("passes") == 1:
        print("Note: the last review recorded one pass, not two (code and logic).")
    print(f"Phase: {phase} (open security catch-up issues are checked in CI).")
    for line in todo:
        print(f"- {line}")
    if not todo:
        print("Every critical, high and medium finding has its outcome.")
    return 1 if todo else 0


def coderabbit_open(comments: list[dict], owner: str) -> list[dict]:
    """CodeRabbit's conversations the repository owner's account has not answered (the merge check's
    rule: another bot or a passer-by is no answer)."""
    roots: dict[int, list[dict]] = {}
    for c in sorted(comments, key=lambda c: (c.get("created_at", ""), c["id"])):
        roots.setdefault(c.get("in_reply_to_id") or c["id"], []).append(c)
    out = []
    for convo in roots.values():
        people = {((c.get("user") or {}).get("login") or "").lower() for c in convo}
        if convo[0]["user"]["login"].lower() == "coderabbitai[bot]" and owner.lower() not in people:
            out.append(convo[0])
    return out


def _coderabbit(rp: str, number: int):
    head = _gh(f"repos/{rp}/pulls/{number}")["head"]["sha"]
    runs = (_gh(f"repos/{rp}/commits/{head}/check-runs?per_page=100") or {}).get("check_runs", [])
    return aikido_threads.coderabbit_running(runs, datetime.now(UTC))


def cmd_wait(args) -> int:
    """Wait for CodeRabbit's review of the head commit (its check run 'CodeRabbit' completes when its
    review and inline comments are posted), up to --timeout minutes; then report and go on."""
    rp = repo()
    warning = too_big(int((_gh(f"repos/{rp}/pulls/{args.number}") or {}).get("changed_files") or 0))
    if warning:
        print(warning)
    deadline = time.monotonic() + args.timeout * 60
    while True:
        running, note = _coderabbit(rp, args.number)
        if not running or time.monotonic() > deadline:
            print(note if not running else f"{note} Gave up waiting after {args.timeout} minutes.")
            return 0
        time.sleep(60)


def cmd_status(args) -> int:
    rp = repo()
    running, note = _coderabbit(rp, args.number)
    # GitHub's own answer: a checkout may still name the account's earlier name.
    owner = ((_gh(f"repos/{rp}") or {}).get("owner") or {}).get("login") or rp.split("/")[0]
    rabbit = coderabbit_open(_pages(f"repos/{rp}/pulls/{args.number}/comments"), owner)
    print(note)
    print(f"CodeRabbit conversations nobody has answered: {len(rabbit)}.")
    for c in rabbit:
        print(f"- {c.get('path')}:{c.get('line')} {c.get('html_url', '')}")
    return 1 if (rabbit or running) else 0


def main(argv: list[str]) -> int:
    p = argparse.ArgumentParser(prog="stand_in_review.py")
    sub = p.add_subparsers(dest="cmd", required=True)
    b = sub.add_parser("brief")
    b.add_argument("--base", default="origin/main")
    b.add_argument(
        "--pass",
        dest="pass_",
        choices=("both", "design", "logic"),
        default="both",
        help="both (default): the design brief and the line-level logic brief",
    )
    r = sub.add_parser("record")
    r.add_argument("findings", nargs="+")
    r.add_argument("--reviewer", default="stand-in", help="or release-security-review")
    o = sub.add_parser("outcome")
    o.add_argument("id")
    o.add_argument("outcome", choices=stand_in_check.OUTCOMES)
    o.add_argument("--note")
    o.add_argument("--issue", help="#N, for catch-up")
    sub.add_parser("check")
    w = sub.add_parser("wait")
    w.add_argument("number", type=int)
    w.add_argument("--timeout", type=int, default=30, help="minutes")
    s = sub.add_parser("status")
    s.add_argument("number", type=int)
    args = p.parse_args(argv)
    cmds = {
        "brief": cmd_brief,
        "record": cmd_record,
        "outcome": cmd_outcome,
        "check": cmd_check,
        "wait": cmd_wait,
        "status": cmd_status,
    }
    return cmds[args.cmd](args)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
