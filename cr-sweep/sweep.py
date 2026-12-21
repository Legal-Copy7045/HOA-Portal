#!/usr/bin/env python3
"""CodeRabbit whole-repo review sweep for Legal-Copy7045/HOA-Portal (owner ask 2026-12-19).

CodeRabbit only reviews pull request diffs, so each review area is shown to it as new code in a
throwaway, never-merged DRAFT pull request:

    base  claude/cr-sweep-base = snapshot of main with the area's files removed   (commit B_k)
    head  claude/cr-sweep-head = B_k + the files put back (tree == the snapshot)  (commit H_k)

Both refs only ever move forward (B_k's parent is H_{k-1}), so the whole sweep uses two branches and
never force-pushes. One area at a time: open the draft PR, comment "@coderabbitai review", wait for
CodeRabbit's check run, collect every finding, close the PR, next area.

Drafts run no CI here (ci.yml skips every job but a seconds-long ci-result for drafts), so Bruce and
the Sunday full suite are untouched. Never mark these PRs ready, never merge them.

Rate limits (CodeRabbit counts per developer, shared with release PRs):
  * check run "Review rate limited" or a CodeRabbit comment saying so -> wait the time it names
    (else 30, 45, 60 min), then ask again;
  * no check run within NO_RESPONSE_MIN of asking -> ask again after a backoff;
  * another PR's CodeRabbit review running, or a fresh "@coderabbitai review" on a release PR,
    or a hold/pause file -> wait before asking (release PRs go first).

Commands (state lives next to this file unless --state-dir):
  plan                    areas, file counts, PR count, rough hours (no network writes)
  dry-run                 plan + build every area's commits locally (no push) + verify each diff
                          + parse saved CodeRabbit samples + simulate the state machine offline
  start [--ref origin/main] [--only a,b]   fix the snapshot, then do the first tick
  tick [--minutes 8]      step for up to 8 min (fits a foreground call), printing one JSON line per
                          step (next_tick_utc, sleep_seconds, alerts); wake again at the last next_tick_utc
  run                     loop tick+sleep until done (for a machine that stays up)
  status                  progress, rate-limit log, findings so far
  hold MINUTES            don't ASK CodeRabbit for MINUTES (release thread about to ask)
  pause | resume          stop / restart asking (a review already running is still collected)
  report                  rewrite report.md from the collected findings
  issue AREA FINDING_ID [--security]   file one finding as a catch-up issue (dedupes by marker)
  weekly                  incremental sweep: files changed since the last sweep's snapshot, one catch-up
                          issue per area; then loops like run (Bruce's Sunday-night scheduled task)
  seed SHA                on a new host: record SHA as the last swept commit (no review)
  cleanup                 close any open sweep PR; prints the branch-delete command for Steve's PC
Standard library + git + gh only.
"""
from __future__ import annotations

import argparse
import fnmatch
import html
import json
import os
import re
import subprocess
import sys
import tempfile
import time
import urllib.parse
from datetime import UTC, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

REPO = "Legal-Copy7045/HOA-Portal"
OWNER_LOGIN = "Legal-Copy7045"
BOT = "coderabbitai[bot]"
BASE_BRANCH = "claude/cr-sweep-base"
HEAD_BRANCH = "claude/cr-sweep-head"
LABEL = "cr-sweep"
SYNC_BRANCH = "claude/cr-sweep-state"  # progress + findings pushed here (pass --sync-branch none to stop)
MAX_FILES = 90  # CodeRabbit skips PRs over 100 files on this plan; keep a margin
NO_RESPONSE_MIN = 15  # no CodeRabbit check run this long after asking -> ask again
STUCK_MIN = 75  # a review running this long -> ask again
RATE_DEFAULT_WAITS = [30, 45, 60]  # minutes, when CodeRabbit names no wait
BACKOFF_NO_RESPONSE = [20, 40, 60]
MAX_ASKS = 8  # per area, then the area is marked failed and the sweep moves on
COURTESY_RECENT_MIN = 25  # a release PR asked CodeRabbit this recently -> let it go first
try:
    ET = ZoneInfo("America/New_York")
except Exception:  # Windows without the tzdata package: Eastern standard time is close enough for logs
    from datetime import timezone
    ET = timezone(timedelta(hours=-5), "ET")

# UTF-8 everywhere (Windows defaults to cp1252, and CodeRabbit writes emoji and dashes).
_read_text, _write_text = Path.read_text, Path.write_text
Path.read_text = lambda self, encoding="utf-8", errors=None: _read_text(self, encoding=encoding, errors=errors)
Path.write_text = lambda self, data, encoding="utf-8", errors=None, newline=None: _write_text(
    self, data, encoding=encoding, errors=errors, newline=newline)
HERE = Path(__file__).resolve().parent
ATTRIBUTION = (
    '<!-- claude-projects-attribution: {"github_login":"Legal-Copy7045"} -->\n'
    "_Requested by **Steve** · [project thread](https://claude.ai/code/project/chan_015y3ge8u2Js2UM9tH8Je9X7"
    "?thread=cmsg_015y3ge8u2Js2UM9tH8Je9X72kC4eSGPJGN7AhBYy8GcYr)_\n\n"
)

# ---------------------------------------------------------------------------------------------
# Areas, most important first (coordinator brief 2026-12-19). First matching area wins; every
# .html template goes to "templates" whatever folder it is in. Areas over MAX_FILES split into
# parts by path order.
AREAS: list[tuple[str, str, list[str]]] = [
    ("signin-security", "Sign-in, MFA, recovery, invitations, permission map, elevation, keys, settings", [
        "accounts/**", "core/middleware.py", "core/policy.py", "core/policy_mfa.py", "core/fresh_mfa.py",
        "core/fresh_resume.py", "core/reauth_purpose.py", "core/elevation.py", "core/breakglass.py",
        "core/security_level.py", "core/security_views.py", "core/credentials.py", "core/credential_checks.py",
        "core/credential_stages.py", "core/keys_views.py", "core/kek_rotation.py", "core/conflicts.py",
        "core/approval_rules.py", "core/approval_rules_views.py", "core/sole_board.py", "core/setup_mode.py",
        "core/rule_guard.py", "core/role_map.py", "core/role_map_views.py", "core/settings/**",
        "core/static_headers.py", "core/net.py", "core/agent_seal.py", "core/resume_views.py",
        "core/recovery_kit.py", "core/make_production.py",
    ]),
    ("payments", "Online payments, autopay batch engine, refunds, chargebacks, bank feeds", [
        "payments/**", "ledger/bankfeeds/**", "ledger/chargeback*.py", "ledger/double_payments.py",
        "ledger/allocation.py", "ledger/autopost.py",
    ]),
    ("ledger-money", "Ledger and books, dues, fees, interest, append-only money and audit records", [
        "ledger/**", "core/money.py", "core/append_only.py", "core/record_chain.py", "core/db_roles.py",
        "audit/**",
    ]),
    ("no-login-pages", "Pages without sign-in (vendor form, ballot photo page), public endpoints, errors", [
        "operations/onboarding*.py", "operations/vendor_*.py", "operations/demo_vendor_onboarding.py",
        "governance/amendment_paper*.py", "governance/ballot_links.py", "governance/checkin.py",
        "core/views.py", "core/urls.py", "core/health.py", "core/errors.py", "core/error_report_views.py",
        "core/error_words.py", "comms/pwa_views.py", "comms/bounce_views.py", "analytics/middleware.py",
        "*/urls.py",
    ]),
    ("scoping", "Who sees what: scoping, people, search, exports, dashboards, reports", [
        "core/scoping*", "core/people.py", "core/my_items*.py", "core/search*.py", "core/page_search.py",
        "core/lists.py", "core/exports.py", "core/bulk*.py", "core/maskcopy*", "core/subject_timeline.py",
        "core/mixins.py", "core/context_processors.py", "core/board_matrix*.py", "core/hub_views.py",
        "core/dashboard*.py", "core/needs.py", "core/navigation.py", "core/waiting_strip.py",
        "core/workflow*.py", "core/decisions*.py", "core/batch_decisions.py", "core/activity*.py",
        "core/models.py", "*/search.py", "compliance/**", "reports/**", "analytics/**",
    ]),
    ("governance", "Votes, elections, meetings, amendments, minutes, surveys", ["governance/**"]),
    ("mail-notices", "Email, texts, push, paper and print mail payloads (SES, SMTP2Go, print mail), inbox", [
        "comms/**", "core/email*.py", "core/outbound.py", "core/task_mail.py", "core/imb.py",
        "core/followups.py",
    ]),
    ("uploads-pdf", "Uploads, virus scan, PDFs (pypdf limits), e-sign, documents, ARC", [
        "documents/**", "arc/**", "core/uploads.py", "core/pdf*.py", "core/report_pdf.py",
        "core/file_store.py", "core/qr.py", "core/preview.py", "core/*_allowlist.yaml",
    ]),
    ("infra-ci", "Server scripts, Docker, deployment, CI workflows and scripts, dependencies", [
        ".github/**", "infra/**", "docker/**", "Dockerfile", "docker-compose*.yml", "scripts/**",
        "requirements/**", "pyproject.toml", ".env.example", ".dockerignore", ".gitleaks.toml",
    ]),
    ("operations", "Requests, vendors, reimbursements, volunteering, register", ["operations/**"]),
    ("community-ai", "Community settings, setup wizard, help assistant (AI), demo data", [
        "community/**", "core/ai*.py",
    ]),
    ("core-rest", "Everything else in core", ["core/**", "manage.py"]),
    ("templates", "Page and email templates, browser scripts", ["static/**", "*.html"]),
    ("rest", "Anything not matched above", ["**"]),
]
CODE_EXT = {".py", ".html", ".js", ".sh", ".yml", ".yaml", ".toml", ".conf", ".sql", ".in", ".css"}
SKIP_PATTERNS = [
    "*/tests/*", "tests/*", "*/test_*.py", "*/migrations/*", "docs/*", "regression/*", "*.md",
    "community/guide_files/*", "*/fixtures/*", ".coderabbit.yaml",
]
CODE_NAMES = {"Dockerfile", ".env.example", ".dockerignore"}


def reviewable(path: str) -> bool:
    if any(fnmatch.fnmatch(path, p) for p in SKIP_PATTERNS):
        return False
    name = path.rsplit("/", 1)[-1]
    if name in CODE_NAMES or path.startswith("requirements/"):
        return True
    return os.path.splitext(name)[1] in CODE_EXT


def _match(path: str, pattern: str) -> bool:
    if pattern == "**":
        return True
    if pattern.endswith("/**"):
        return path.startswith(pattern[:-2])
    return fnmatch.fnmatch(path, pattern)


def classify(files: list[str]) -> list[dict]:
    """Ordered chunks: [{id, area, title, files}] each with at most MAX_FILES files."""
    buckets: dict[str, list[str]] = {a[0]: [] for a in AREAS}
    for f in sorted(files):
        if not reviewable(f):
            continue
        if f.endswith(".html"):
            buckets["templates"].append(f)
            continue
        for name, _t, pats in AREAS:
            if any(_match(f, p) for p in pats):
                buckets[name].append(f)
                break
    chunks = []
    for name, title, _p in AREAS:
        fs = buckets[name]
        if not fs:
            continue
        n = -(-len(fs) // MAX_FILES)
        size = -(-len(fs) // n)
        for i in range(n):
            part = fs[i * size:(i + 1) * size]
            cid = name if n == 1 else f"{name}-{i + 1}"
            chunks.append({"id": cid, "area": name, "title": title + ("" if n == 1 else f" (part {i + 1} of {n})"),
                           "files": part})
    return chunks


# ---------------------------------------------------------------------------------------------
# Time, state, log
def now() -> datetime:
    return datetime.now(UTC).replace(microsecond=0)


def iso(t: datetime | None) -> str | None:
    return t.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ") if t else None


def parse_t(s: str | None) -> datetime | None:
    return datetime.strptime(s, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=UTC) if s else None


def et(t: datetime | str | None) -> str:
    if isinstance(t, str):
        t = parse_t(t)
    return t.astimezone(ET).strftime("%a %I:%M %p ET").replace(" 0", " ") if t else "-"


class Store:
    def __init__(self, d: Path):
        self.dir = d
        d.mkdir(parents=True, exist_ok=True)
        (d / "findings").mkdir(exist_ok=True)
        self.path = d / "state.json"

    def load(self) -> dict | None:
        return json.loads(self.path.read_text()) if self.path.exists() else None

    def save(self, st: dict) -> None:
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(st, indent=1))
        os.replace(tmp, self.path)

    def log(self, area: str, event: str, detail: str = "") -> None:
        line = f"| {et(now())} | {iso(now())} | {area} | {event} | {detail} |\n"
        p = self.dir / "RUNLOG.md"
        if not p.exists():
            p.write_text("# CodeRabbit sweep run log\n\n| Time (ET) | UTC | Area | Event | Detail |\n|---|---|---|---|---|\n")
        with p.open("a", encoding="utf-8") as fh:
            fh.write(line)

    def hold_until(self) -> datetime | None:
        p = self.dir / "HOLD"
        if p.exists():
            t = parse_t(p.read_text().strip())
            if t and t > now():
                return t
        return None

    def paused(self) -> bool:
        return (self.dir / "PAUSE").exists()


# ---------------------------------------------------------------------------------------------
# GitHub and git
class GH:
    """Thin gh-api wrapper; FakeGH in the dry run replaces it."""

    def api(self, path: str, method: str = "GET", fields: dict | None = None, paginate: bool = False):
        out = []
        page = 1
        while True:
            p = path
            if method == "GET" and paginate:
                p += ("&" if "?" in p else "?") + f"per_page=100&page={page}"
            cmd = ["gh", "api", "-X", method, p]
            for k, v in (fields or {}).items():
                if isinstance(v, bool):
                    cmd += ["-F", f"{k}={'true' if v else 'false'}"]
                elif isinstance(v, list):
                    for item in v:
                        cmd += ["-f", f"{k}[]={item}"]
                else:
                    cmd += ["-f", f"{k}={v}"]
            for attempt in range(4):
                r = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace")
                if r.returncode == 0:
                    break
                if "404" in r.stderr or "422" in r.stderr or "403" in r.stderr:
                    raise RuntimeError(f"gh api {method} {p}: {r.stderr.strip()[:300]}")
                time.sleep(5 * (attempt + 1))
            else:
                raise RuntimeError(f"gh api {method} {p}: {r.stderr.strip()[:300]}")
            data = json.loads(r.stdout) if r.stdout.strip() else None
            if not paginate:
                return data
            items = data.get("check_runs", data) if isinstance(data, dict) else data
            out += items
            if len(items) < 100:
                return out
            page += 1

    # helpers used by the state machine
    def check_runs(self, sha: str) -> list[dict]:
        runs = self.api(f"repos/{REPO}/commits/{sha}/check-runs", paginate=True)
        return [r for r in runs if (r.get("app") or {}).get("slug") == "coderabbitai"]

    def issue_comments(self, pr: int) -> list[dict]:
        return self.api(f"repos/{REPO}/issues/{pr}/comments", paginate=True)

    def review_comments(self, pr: int) -> list[dict]:
        return self.api(f"repos/{REPO}/pulls/{pr}/comments", paginate=True)

    def reviews(self, pr: int) -> list[dict]:
        return self.api(f"repos/{REPO}/pulls/{pr}/reviews", paginate=True)

    def open_pulls(self) -> list[dict]:
        return self.api(f"repos/{REPO}/pulls?state=open", paginate=True)

    def create_pr(self, title: str, body: str) -> int:
        pr = self.api(f"repos/{REPO}/pulls", "POST",
                      {"title": title, "head": HEAD_BRANCH, "base": BASE_BRANCH, "body": body, "draft": True})
        n = pr["number"]
        # No assignee and no review request (owner 2026-12-19: too many emails); label only.
        for path, fields in ((f"repos/{REPO}/issues/{n}/labels", {"labels": [LABEL]}),):
            try:
                self.api(path, "POST", fields)
            except RuntimeError:
                pass  # best effort
        return n

    def comment(self, pr: int, body: str) -> None:
        self.api(f"repos/{REPO}/issues/{pr}/comments", "POST", {"body": body})

    def close_pr(self, pr: int) -> None:
        self.api(f"repos/{REPO}/pulls/{pr}", "PATCH", {"state": "closed"})


def sync_state(repo: Path, store: "Store", branch: str) -> None:
    """Commit state.json, RUNLOG.md, report.md and findings/ under cr-sweep/ to `branch` and push, so a
    Claude session elsewhere can read progress (git fetch origin <branch>)."""
    files = [p for p in [store.dir / "state.json", store.dir / "RUNLOG.md", store.dir / "report.md",
                         *sorted((store.dir / "findings").glob("*.json")), HERE / "sweep.py", HERE / "RUNBOOK.md",
                         *sorted((HERE / "fixtures").glob("*.json"))] if p.exists()]
    with tempfile.TemporaryDirectory() as td:
        env = {"GIT_INDEX_FILE": os.path.join(td, "index"),
               "GIT_AUTHOR_NAME": "Legal-Copy7045", "GIT_COMMITTER_NAME": "Legal-Copy7045",
               "GIT_AUTHOR_EMAIL": "323378128+Legal-Copy7045@users.noreply.github.com",
               "GIT_COMMITTER_EMAIL": "323378128+Legal-Copy7045@users.noreply.github.com"}
        for p in files:
            blob = git(repo, "hash-object", "-w", str(p))
            base = store.dir if p.is_relative_to(store.dir) else HERE
            rel = "cr-sweep/" + p.relative_to(base).as_posix()
            git(repo, "update-index", "--add", "--cacheinfo", f"100644,{blob},{rel}", env=env)
        tree = git(repo, "write-tree", env=env)
        parent = remote_sha(repo, branch)
        if parent:
            git(repo, "fetch", "-q", "origin", branch)
            if git(repo, "rev-parse", f"{parent}^{{tree}}") == tree:
                return
        args = ["commit-tree", tree, "-m", f"CodeRabbit sweep state {iso(now())}"]
        if parent:
            args += ["-p", parent]
        c = git(repo, *args, env=env)
        git(repo, "push", "-q", "origin", f"{c}:refs/heads/{branch}")


def git(repo: Path, *args: str, env: dict | None = None, inp: str | None = None) -> str:
    r = subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True, input=inp,
                       encoding="utf-8", errors="replace",
                       env={**os.environ, **(env or {})})
    if r.returncode:
        raise RuntimeError(f"git {' '.join(args[:3])}: {r.stderr.strip()[:400]}")
    return r.stdout.strip()


def remote_sha(repo: Path, branch: str) -> str | None:
    out = git(repo, "ls-remote", "origin", f"refs/heads/{branch}")
    return out.split()[0] if out else None


QUIET = {  # fewer comments and emails on sweep PRs only (the config is read from the PR's head)
    "in_progress_fortune": False, "suggested_labels": False, "auto_apply_labels": False,
    "suggested_reviewers": False, "auto_assign_reviewers": False, "related_issues": False, "related_prs": False,
    "estimate_code_review_effort": False, "changed_files_summary": False, "sequence_diagrams": False,
    "enable_prompt_for_ai_agents": False, "poem": False, "high_level_summary": False,
    "collapse_walkthrough": True, "review_progress": True,
}
SWEEP_NOTE = ("This pull request shows EXISTING code as new so it can be reviewed once as a whole (review-only "
              "sweep, never merged). Review it as production code: security and logic bugs a person could hit, "
              "with a severity. Skip style.")


def quiet_config(repo: Path, snapshot: str) -> str | None:
    """Blob id of a quieter .coderabbit.yaml (main's, plus QUIET and a sweep note), or None."""
    try:
        import yaml
        text = git(repo, "show", f"{snapshot}:.coderabbit.yaml")
        cfg = yaml.safe_load(text) or {}
    except Exception:
        return None
    rv = cfg.setdefault("reviews", {})
    rv.update(QUIET)
    rv["path_instructions"] = [{"path": "**", "instructions": SWEEP_NOTE}] + list(rv.get("path_instructions") or [])
    cfg.setdefault("chat", {})["auto_reply"] = False
    out = "# CodeRabbit sweep only (quiet): never merged.\n" + yaml.safe_dump(cfg, sort_keys=False, width=110)
    return git(repo, "hash-object", "-w", "--stdin", inp=out)


def build_pair(repo: Path, snapshot: str, parent: str, files: list[str]) -> tuple[str, str]:
    """B = snapshot minus files (child of parent); H = snapshot plus the files (child of B). Both carry the
    quiet .coderabbit.yaml, so it is not in the diff."""
    quiet = quiet_config(repo, snapshot)
    with tempfile.TemporaryDirectory() as td:
        env = {"GIT_INDEX_FILE": os.path.join(td, "index"),
               "GIT_AUTHOR_NAME": "Legal-Copy7045", "GIT_COMMITTER_NAME": "Legal-Copy7045",
               "GIT_AUTHOR_EMAIL": "323378128+Legal-Copy7045@users.noreply.github.com",
               "GIT_COMMITTER_EMAIL": "323378128+Legal-Copy7045@users.noreply.github.com"}
        git(repo, "read-tree", snapshot, env=env)
        if quiet:
            git(repo, "update-index", "--cacheinfo", f"100644,{quiet},.coderabbit.yaml", env=env)
        head_tree = git(repo, "write-tree", env=env)
        for i in range(0, len(files), 200):
            git(repo, "update-index", "--force-remove", "--", *files[i:i + 200], env=env)
        base_tree = git(repo, "write-tree", env=env)
        b = git(repo, "commit-tree", base_tree, "-p", parent, "-m",
                f"CodeRabbit sweep base: snapshot {snapshot[:7]} without {len(files)} files (never merge)", env=env)
        h = git(repo, "commit-tree", head_tree, "-p", b, "-m",
                f"CodeRabbit sweep: show {len(files)} files of {snapshot[:7]} as new (never merge)", env=env)
    return b, h


def verify_pair(repo: Path, b: str, h: str, files: list[str]) -> None:
    diff = set(git(repo, "diff", "--name-only", b, h).splitlines())
    if diff != set(files):
        raise RuntimeError(f"diff mismatch: {len(diff ^ set(files))} files differ")


def push_pair(repo: Path, b: str, h: str) -> None:
    for attempt in range(4):
        try:
            git(repo, "push", "origin", f"{b}:refs/heads/{BASE_BRANCH}", f"{h}:refs/heads/{HEAD_BRANCH}")
            return
        except RuntimeError:
            if attempt == 3:
                raise
            time.sleep(2 ** (attempt + 1))


# ---------------------------------------------------------------------------------------------
# Reading CodeRabbit
WAIT_RE = re.compile(r"wait\s*\**\s*((?:\d+\s*(?:hours?|minutes?|seconds?)[\s,and]*)+)", re.I)
RATE_RE = re.compile(r"rate[ -]limit", re.I)


def parse_wait(text: str) -> int | None:
    """Seconds CodeRabbit asks us to wait ("Please wait **24 minutes and 13 seconds**")."""
    m = WAIT_RE.search(text or "")
    if not m:
        return None
    secs = 0
    for n, unit in re.findall(r"(\d+)\s*(hour|minute|second)", m.group(1), re.I):
        secs += int(n) * {"hour": 3600, "minute": 60, "second": 1}[unit.lower()]
    return secs or None


def _clean(s: str) -> str:
    s = re.sub(r"<[^>]+>", "", s)
    return html.unescape(re.sub(r"\s+", " ", s)).strip()


SEV_ORDER = {"critical": 0, "major": 1, "minor": 2, "trivial": 3, "nitpick": 4, "info": 5}


def parse_findings(inline: list[dict], reviews: list[dict]) -> list[dict]:
    found = []
    for c in inline:
        if c.get("user", {}).get("login", BOT) != BOT or c.get("in_reply_to_id"):
            continue
        body = c.get("body", "")
        m = re.search(r"</picture>\s*(Critical|Major|Minor|Trivial|Nitpick|Info)\*\*", body)
        sev = (m.group(1) if m else "unknown").lower()
        if not m:
            m2 = re.search(r"\b(Critical|Major|Minor|Trivial|Nitpick)\b", body[:400])
            sev = m2.group(1).lower() if m2 else "unknown"
        cat = re.search(r"\*\*\s*·\s*\*\*([^*]+)\*\*", body)
        titles = [t for t in re.findall(r"^\*\*([^*<]{4,})\*\*\s*$", body, re.M)]
        found.append({"kind": "inline", "severity": sev, "category": cat.group(1).strip() if cat else "",
                      "path": c.get("path"), "line": c.get("line") or c.get("original_line"),
                      "title": _clean(titles[0]) if titles else _clean(body.split("\n\n", 2)[-1])[:160],
                      "url": c.get("html_url"),
                      "text": _clean(re.split(r"<!-- ai-agent|<details>", body)[0])[:1500]})
    for r in reviews:
        if r.get("user", {}).get("login", BOT) != BOT:
            continue
        body = r.get("body") or ""
        for row in re.findall(r"actionable-architecture-row:start -->(.*?)<!-- actionable-architecture-row:end",
                              body, re.S):
            sev = re.search(r"severity:(\w+)", row)
            div = re.search(r"<div>(.*?)</div>", row, re.S)
            text = _clean(div.group(1) if div else row)
            found.append({"kind": "architecture", "severity": (sev.group(1) if sev else "unknown").lower(),
                          "category": "Architecture", "path": None, "line": None, "title": text[:160],
                          "url": r.get("html_url"), "text": text[:1500]})
    found.sort(key=lambda f: (SEV_ORDER.get(f["severity"], 9), f["path"] or "", f["line"] or 0))
    for i, f in enumerate(found, 1):
        f["id"] = f"F{i:03d}"
    return found


SEC_WORDS = re.compile(r"secur|auth|permission|scop|inject|xss|csrf|ssrf|secret|token|leak|bypass|exploit|"
                       r"anonymous|sign.?in|mfa|password|privilege|escalat|traversal|upload|unsafe", re.I)


def alerts_for(chunk: dict, findings: list[dict]) -> list[str]:
    out = []
    for f in findings:
        if f["severity"] == "critical" or (f["severity"] == "major" and SEC_WORDS.search(f["title"] + f["category"]
                                                                                         + f["text"][:400])):
            out.append(f"{chunk['id']} {f['id']} {f['severity'].upper()}: {f['title']} ({f['url']})")
    return out


# ---------------------------------------------------------------------------------------------
# The state machine
def other_review_busy(gh: GH, st: dict) -> str | None:
    """A release (or any other) PR's CodeRabbit review is running or was just asked for."""
    cutoff = now() - timedelta(minutes=COURTESY_RECENT_MIN)
    for pr in gh.open_pulls():
        if pr["head"]["ref"] == HEAD_BRANCH:
            continue
        sha = pr["head"]["sha"]
        runs = gh.check_runs(sha)
        if any(r["status"] != "completed" for r in runs):
            return f"PR {pr['number']}'s CodeRabbit review is running"
        updated = parse_t(pr["updated_at"])
        if updated and updated < cutoff:
            continue
        asks = [c for c in gh.issue_comments(pr["number"])
                if "@coderabbitai review" in (c.get("body") or "") and parse_t(c["created_at"]) >= cutoff]
        if asks:
            asked = max(parse_t(c["created_at"]) for c in asks)
            if not any(r["status"] == "completed" and parse_t(r.get("started_at")) and
                       parse_t(r["started_at"]) >= asked - timedelta(seconds=30) for r in runs):
                return f"PR {pr['number']} asked CodeRabbit at {et(asked)}"
    return None


def current(st: dict) -> dict | None:
    for c in st["chunks"]:
        if c["phase"] not in ("done", "failed"):
            return c
    return None


def tick(st: dict, store: Store, gh: GH, repo: Path, push: bool = True) -> dict:
    """Advance by at most one step. Returns {sleep_seconds, event, alerts}."""
    t = now()
    c = current(st)
    if not c:
        if not st.get("finished_at"):
            st["finished_at"] = iso(t)
            store.log("-", "sweep finished", summary_line(st))
            write_report(st, store)
        return {"sleep_seconds": None, "event": "finished", "alerts": []}
    wait_until = parse_t(c.get("wait_until"))
    if wait_until and wait_until > t:
        return {"sleep_seconds": int((wait_until - t).total_seconds()) + 5, "event": f"waiting ({c.get('wait_reason')})",
                "alerts": []}

    if c["phase"] == "pending":
        parent = remote_sha(repo, HEAD_BRANCH) if push else None
        parent = parent or st["snapshot"]
        if push:
            git(repo, "fetch", "-q", "origin", parent)
        b, h = build_pair(repo, st["snapshot"], parent, c["files"])
        verify_pair(repo, b, h, c["files"])
        if push:
            push_pair(repo, b, h)
        body = (ATTRIBUTION + f"**Review only. Never merge, never mark ready.** CodeRabbit whole-repo sweep, area "
                f"`{c['id']}` ({c['title']}): {len(c['files'])} files of main at {st['snapshot'][:7]} shown as new "
                "so CodeRabbit reviews them. Drafts run no CI here. This PR is closed as soon as its findings are "
                "collected.\n\nGenuine findings go to catch-up issues.\n\n🤖 Generated with "
                "[Claude Code](https://claude.com/claude-code)")
        c["pr"] = gh.create_pr(f"CodeRabbit sweep (review only, do not merge): {c['id']}", body)
        c.update(phase="opened", head_sha=h, base_sha=b, opened_at=iso(t))
        store.log(c["id"], "PR opened", f"#{c['pr']}, {len(c['files'])} files")
        # CodeRabbit posts its "no automatic reviews" note on open; give it a moment before asking.
        c["wait_until"], c["wait_reason"] = iso(t + timedelta(seconds=60)), "letting the PR settle"
        return {"sleep_seconds": 65, "event": "opened", "alerts": []}

    if c["phase"] in ("opened", "retry"):
        if store.paused():
            return {"sleep_seconds": 600, "event": "paused (PAUSE file)", "alerts": []}
        hold = store.hold_until()
        if hold:
            return {"sleep_seconds": int((hold - t).total_seconds()) + 5, "event": f"hold until {et(hold)}",
                    "alerts": []}
        busy = other_review_busy(gh, st)
        if busy:
            if c.get("yield_note") != busy:
                store.log(c["id"], "yielding to release PR", busy)
                c["yield_note"] = busy
            return {"sleep_seconds": 300, "event": f"yield: {busy}", "alerts": []}
        if c.get("asks", 0) >= MAX_ASKS:
            c["phase"] = "failed"
            store.log(c["id"], "gave up", f"{MAX_ASKS} asks without a review; PR #{c['pr']} closed")
            gh.close_pr(c["pr"])
            return {"sleep_seconds": 5, "event": "failed", "alerts": []}
        gh.comment(c["pr"], "@coderabbitai review\n\n---\n_Generated by [Claude Code](https://claude.ai/code)_")
        c["asks"] = c.get("asks", 0) + 1
        c.update(phase="requested", requested_at=iso(t), wait_until=None, yield_note=None)
        c.setdefault("first_requested_at", iso(t))
        store.log(c["id"], "asked CodeRabbit", f"ask {c['asks']}")
        return {"sleep_seconds": 120, "event": "asked", "alerts": []}

    if c["phase"] in ("requested", "reviewing"):
        asked = parse_t(c["requested_at"])
        runs = [r for r in gh.check_runs(c["head_sha"])
                if parse_t(r.get("started_at")) and parse_t(r["started_at"]) >= asked - timedelta(seconds=5)]
        runs.sort(key=lambda r: r["started_at"])
        run = runs[-1] if runs else None
        bot_texts = [cm.get("body") or "" for cm in gh.issue_comments(c["pr"])
                     if (cm.get("user") or {}).get("login") == BOT and parse_t(cm.get("updated_at")) and
                     parse_t(cm["updated_at"]) >= asked - timedelta(seconds=5)]
        title = ((run or {}).get("output") or {}).get("title") or ""
        if run and run["status"] != "completed":
            if c["phase"] != "reviewing":
                c.update(phase="reviewing", review_started_at=run["started_at"])
                store.log(c["id"], "review running", f"started {et(run['started_at'])}")
            if t - parse_t(run["started_at"]) > timedelta(minutes=STUCK_MIN):
                store.log(c["id"], "review stuck", f"running over {STUCK_MIN} min; asking again")
                c.update(phase="retry")
                return {"sleep_seconds": 5, "event": "stuck", "alerts": []}
            return {"sleep_seconds": 240, "event": "reviewing", "alerts": []}
        limited = (run and ("rate limit" in title.lower() or run.get("conclusion") == "neutral")) or \
            (not run and any(RATE_RE.search(x) for x in bot_texts))
        if limited:
            secs = next((s for s in (parse_wait(x) for x in bot_texts) if s), None)
            n = c.get("rate_hits", 0)
            secs = secs + 90 if secs else RATE_DEFAULT_WAITS[min(n, len(RATE_DEFAULT_WAITS) - 1)] * 60
            c["rate_hits"] = n + 1
            until = t + timedelta(seconds=secs)
            st.setdefault("rate_events", []).append({"area": c["id"], "at": iso(t), "wait_seconds": secs,
                                                     "named_by_coderabbit": bool(next((1 for x in bot_texts if parse_wait(x)), None)),
                                                     "since_last_review_end": st.get("last_review_end")})
            c.update(phase="retry", wait_until=iso(until), wait_reason="CodeRabbit rate limit")
            store.log(c["id"], "rate limited", f"waiting {secs // 60} min, asking again at {et(until)}")
            return {"sleep_seconds": secs + 5, "event": "rate limited", "alerts": []}
        if run and run.get("conclusion") == "skipped":
            low = title.lower()
            if ("file" in low or "large" in low or "size" in low or "limit" in low) and len(c["files"]) > 1:
                half = len(c["files"]) // 2
                i = st["chunks"].index(c)
                parts = [dict(id=f"{c['id']}a", area=c["area"], title=c["title"] + " (split)", files=c["files"][:half],
                              phase="pending"),
                         dict(id=f"{c['id']}b", area=c["area"], title=c["title"] + " (split)", files=c["files"][half:],
                              phase="pending")]
                st["chunks"][i + 1:i + 1] = parts
                c["phase"] = "failed"
                c["note"] = f"skipped by CodeRabbit ({title}); split in two"
                gh.close_pr(c["pr"])
                store.log(c["id"], "skipped, splitting", title)
                return {"sleep_seconds": 5, "event": "split", "alerts": []}
            store.log(c["id"], "skipped", f"{title}; asking again later")
            c.update(phase="retry", wait_until=iso(t + timedelta(minutes=10)), wait_reason="skipped run")
            return {"sleep_seconds": 605, "event": "skipped", "alerts": []}
        if run and run["status"] == "completed":
            c.update(phase="collecting", review_started_at=c.get("review_started_at") or run["started_at"],
                     review_finished_at=run.get("completed_at"), conclusion=run.get("conclusion"))
            st["last_review_end"] = run.get("completed_at")
            store.log(c["id"], "review finished", f"{title or run.get('conclusion')}, "
                      f"{minutes(run['started_at'], run.get('completed_at'))} min")
            c["wait_until"], c["wait_reason"] = iso(t + timedelta(seconds=90)), "letting comments land"
            return {"sleep_seconds": 95, "event": "finished review", "alerts": []}
        if t - asked > timedelta(minutes=NO_RESPONSE_MIN):
            n = c.get("silent", 0)
            mins = BACKOFF_NO_RESPONSE[min(n, len(BACKOFF_NO_RESPONSE) - 1)]
            c["silent"] = n + 1
            st.setdefault("rate_events", []).append({"area": c["id"], "at": iso(t), "wait_seconds": mins * 60,
                                                     "named_by_coderabbit": False, "no_response": True,
                                                     "since_last_review_end": st.get("last_review_end")})
            c.update(phase="retry", wait_until=iso(t + timedelta(minutes=mins)), wait_reason="no response")
            store.log(c["id"], "no response", f"nothing {NO_RESPONSE_MIN} min after asking; asking again in {mins} min")
            return {"sleep_seconds": mins * 60 + 5, "event": "no response", "alerts": []}
        return {"sleep_seconds": 120, "event": "waiting for CodeRabbit to start", "alerts": []}

    if c["phase"] == "collecting":
        findings = parse_findings(gh.review_comments(c["pr"]), gh.reviews(c["pr"]))
        (store.dir / "findings" / f"{c['id']}.json").write_text(json.dumps(
            {"chunk": {k: c.get(k) for k in ("id", "area", "title", "pr")}, "files": c["files"],
             "findings": findings}, indent=1))
        counts: dict[str, int] = {}
        for f in findings:
            counts[f["severity"]] = counts.get(f["severity"], 0) + 1
        c["counts"] = counts
        alerts = alerts_for(c, findings)
        c["alerts"] = alerts
        gh.close_pr(c["pr"])
        c.update(phase="done", done_at=iso(t))
        store.log(c["id"], "findings collected, PR closed",
                  ", ".join(f"{v} {k}" for k, v in sorted(counts.items(), key=lambda kv: SEV_ORDER.get(kv[0], 9)))
                  or "no findings")
        write_report(st, store)
        if st.get("file_issues") and findings:
            try:
                c["issue"] = file_area_issue(gh, st, c, findings, alerts)
                store.log(c["id"], "catch-up issue", f"#{c['issue']}")
            except Exception as e:
                store.log(c["id"], "catch-up issue failed", str(e)[:200])
        return {"sleep_seconds": 5, "event": "collected", "alerts": alerts}
    raise RuntimeError(f"unknown phase {c['phase']}")


def file_area_issue(gh: GH, st: dict, c: dict, findings: list[dict], alerts: list[str]) -> int:
    """One catch-up issue per reviewed area (weekly sweeps): every Critical/Major listed, Minors counted.
    Dedupes by a marker with the snapshot and area."""
    marker = f"cr-sweep:{st['snapshot'][:7]}:{c['id']}"
    hits = gh.api("search/issues?q=" + urllib.parse.quote(f'repo:{REPO} is:issue "{marker}"'))
    if hits and hits.get("total_count"):
        return hits["items"][0]["number"]
    big = [f for f in findings if f["severity"] in ("critical", "major")]
    small = len(findings) - len(big)
    lines = [f"<!-- {marker} -->",
             f"Weekly CodeRabbit sweep of files changed since `{(st.get('since') or '')[:7]}` (main at "
             f"`{st['snapshot'][:7]}`), area `{c['id']}`, PR #{c['pr']} (closed, review only).", "",
             "Each item is CodeRabbit's claim: verify before fixing. Wrong ones: note why and tick them off.", ""]
    for f in big:
        where = f"`{f['path']}:{f['line']}` " if f.get("path") else ""
        lines.append(f"- [ ] **{f['severity']}** {where}{f['title']} ([comment]({f['url']}))")
    if small:
        lines.append(f"\n{small} Minor/Trivial findings: see PR #{c['pr']}.")
    lines += ["", "---", "_Generated by [Claude Code](https://claude.ai/code)_"]
    labels = ["catch-up"] + (["security"] if alerts else [])
    iss = gh.api(f"repos/{REPO}/issues", "POST", {
        "title": f"CodeRabbit weekly sweep {st['snapshot'][:7]}: {c['id']} ({len(big)} major, {small} minor)",
        "body": "\n".join(lines), "labels": labels})
    return iss["number"]


def changed_files(repo: Path, since: str, snap: str) -> list[str]:
    out = git(repo, "diff", "--name-only", "--diff-filter=AMR", f"{since}..{snap}")
    return [f for f in out.splitlines() if f]


def weekly(repo: Path, store: "Store", ref: str) -> int:
    """Start an incremental sweep of files changed since the last sweep's snapshot. Returns 0 when started
    (or nothing to do), 3 when a sweep is still running."""
    st = store.load()
    if st and current(st) and not st.get("finished_at"):
        print("The last sweep has not finished: carrying it on before any new one.")
        return 3
    since = (st or {}).get("snapshot")
    if not since:
        print("No earlier sweep: run start for a full sweep first.")
        return 1
    snap = git(repo, "rev-parse", ref)
    if snap == since:
        store.log("-", "weekly: nothing changed", f"main still {snap[:7]}")
        return 0
    files = changed_files(repo, since, snap)
    chunks = classify(files)
    hist = store.dir / "history" / since[:7]
    hist.mkdir(parents=True, exist_ok=True)
    for name in ("state.json", "report.md"):
        if (store.dir / name).exists():
            os.replace(store.dir / name, hist / name)
    for f in (store.dir / "findings").glob("*.json"):
        (hist / "findings").mkdir(exist_ok=True)
        os.replace(f, hist / "findings" / f.name)
    for c in chunks:
        c["phase"] = "pending"
    st = {"snapshot": snap, "since": since, "kind": "weekly", "file_issues": True,
          "started_at": iso(now()), "chunks": chunks}
    if not chunks:
        st["finished_at"] = iso(now())
    store.save(st)
    store.log("-", "weekly sweep started", f"{since[:7]}..{snap[:7]}: {len(files)} changed files, "
              f"{len(chunks)} areas")
    return 0


def minutes(a: str | None, b: str | None) -> float | None:
    if not a or not b:
        return None
    return round((parse_t(b) - parse_t(a)).total_seconds() / 60, 1)


def summary_line(st: dict) -> str:
    done = [c for c in st["chunks"] if c["phase"] == "done"]
    tot: dict[str, int] = {}
    for c in done:
        for k, v in (c.get("counts") or {}).items():
            tot[k] = tot.get(k, 0) + v
    return (f"{len(done)}/{len(st['chunks'])} areas reviewed; findings "
            + (", ".join(f"{v} {k}" for k, v in sorted(tot.items(), key=lambda kv: SEV_ORDER.get(kv[0], 9))) or "none")
            + f"; rate-limit waits {len(st.get('rate_events', []))}")


def write_report(st: dict, store: Store) -> None:
    lines = ["# CodeRabbit whole-repo sweep report", "",
             f"Snapshot: main at `{st['snapshot'][:7]}`. Started {et(st.get('started_at'))}"
             + (f", finished {et(st['finished_at'])}." if st.get("finished_at") else " (running)."), "",
             summary_line(st), "", "## Areas", "",
             "| # | Area | Files | PR | Asked | Review start | Minutes | Asks | Rate hits | Findings |",
             "|---|---|---|---|---|---|---|---|---|---|"]
    for i, c in enumerate(st["chunks"], 1):
        cnt = ", ".join(f"{v} {k}" for k, v in sorted((c.get("counts") or {}).items(),
                                                       key=lambda kv: SEV_ORDER.get(kv[0], 9)))
        lines.append(f"| {i} | {c['id']} | {len(c['files'])} | {('#' + str(c['pr'])) if c.get('pr') else '-'} | "
                     f"{et(c.get('first_requested_at'))} | {et(c.get('review_started_at'))} | "
                     f"{minutes(c.get('review_started_at'), c.get('review_finished_at')) or '-'} | {c.get('asks', 0)} | "
                     f"{c.get('rate_hits', 0)} | {cnt or (c['phase'] if c['phase'] != 'done' else 'none')} |")
    ev = st.get("rate_events", [])
    lines += ["", "## How CodeRabbit rate-limited us", ""]
    done = [c for c in st["chunks"] if c.get("review_finished_at")]
    if len(done) >= 2:
        first = parse_t(done[0]["review_started_at"])
        last = parse_t(done[-1]["review_finished_at"])
        hrs = max((last - first).total_seconds() / 3600, 0.01)
        lines.append(f"- {len(done)} reviews in {hrs:.1f} h = {len(done) / hrs:.2f} reviews per hour overall.")
    durs = [minutes(c["review_started_at"], c["review_finished_at"]) for c in done]
    if durs:
        lines.append(f"- Review time: {min(durs)} to {max(durs)} min, average {sum(durs) / len(durs):.1f} min.")
    lines.append(f"- Rate-limit or no-response waits: {len(ev)}"
                 + (f", total {sum(e['wait_seconds'] for e in ev) // 60} min." if ev else "."))
    for e in ev:
        kind = "no response" if e.get("no_response") else "rate limited"
        named = " (time named by CodeRabbit)" if e.get("named_by_coderabbit") else ""
        lines.append(f"  - {et(e['at'])} {e['area']}: {kind}, waited {e['wait_seconds'] // 60} min{named}; "
                     f"previous review ended {et(e.get('since_last_review_end'))}.")
    lines += ["", "## Findings", ""]
    for c in st["chunks"]:
        p = store.dir / "findings" / f"{c['id']}.json"
        if not p.exists():
            continue
        fs = json.loads(p.read_text())["findings"]
        lines.append(f"### {c['id']} (PR #{c.get('pr')}): {len(fs)}")
        for f in fs:
            where = f"`{f['path']}:{f['line']}` " if f.get("path") else ""
            lines.append(f"- **{f['id']} {f['severity']}** {where}{f['title']} ([comment]({f['url']}))"
                         + (f" - issue #{f['issue']}" if f.get("issue") else ""))
        lines.append("")
    (store.dir / "report.md").write_text("\n".join(lines) + "\n")


# ---------------------------------------------------------------------------------------------
# Offline dry run
class FakeGH(GH):
    """Scripted CodeRabbit + GitHub for the dry run. Script per area: list of outcomes per ask."""

    def __init__(self, script: dict[str, list[str]], sample: dict):
        self.script, self.sample = script, sample
        self.prs: dict[int, dict] = {}
        self.n = 900
        self.clock = now()

    def _t(self, mins: float) -> str:
        return iso(now() + timedelta(minutes=mins))

    def open_pulls(self):
        return [{"number": 1, "head": {"ref": "claude/release", "sha": "r1"}, "updated_at": self._t(-120)}]

    def create_pr(self, title, body):
        self.n += 1
        self.prs[self.n] = {"title": title, "runs": [], "comments": [], "asks": 0, "closed": False,
                            "id": title.rsplit(": ", 1)[-1]}
        return self.n

    def comment(self, pr, body):
        p = self.prs[pr]
        outcome = self.script.get(p["id"], ["ok"])[min(p["asks"], len(self.script.get(p["id"], ["ok"])) - 1)]
        p["asks"] += 1
        if outcome == "ok":
            p["runs"].append({"status": "completed", "conclusion": "success", "started_at": self._t(0),
                              "completed_at": self._t(12), "output": {"title": "Finished"},
                              "app": {"slug": "coderabbitai"}, "head_sha": "x"})
        elif outcome == "ratelimit":
            p["runs"].append({"status": "completed", "conclusion": "neutral", "started_at": self._t(0),
                              "completed_at": self._t(0), "output": {"title": "Review rate limited"},
                              "app": {"slug": "coderabbitai"}})
            p["comments"].append({"user": {"login": BOT}, "updated_at": self._t(0), "created_at": self._t(0),
                                  "body": "<!-- rate limited by coderabbit.ai -->\n> [!WARNING]\n> ## Rate limit "
                                          "exceeded\n> Please wait **24 minutes and 13 seconds** before requesting "
                                          "another review."})
        elif outcome == "toolarge":
            p["runs"].append({"status": "completed", "conclusion": "skipped", "started_at": self._t(0),
                              "completed_at": self._t(0), "output": {"title": "Review skipped: too many files"},
                              "app": {"slug": "coderabbitai"}})
        # "silent": nothing at all

    def check_runs(self, sha):
        for p in self.prs.values():
            if p.get("sha") == sha:
                return p["runs"]
        return []

    def issue_comments(self, pr):
        return self.prs[pr]["comments"] if pr in self.prs else []

    def review_comments(self, pr):
        return [dict(x, user={"login": BOT}) for x in self.sample["inline"]]

    def reviews(self, pr):
        return [{"user": {"login": BOT}, "body": self.sample["review"], "html_url": "https://example.invalid/r"}]

    def close_pr(self, pr):
        self.prs[pr]["closed"] = True


def dry_run(repo: Path, ref: str) -> int:
    global now
    files = git(repo, "ls-tree", "-r", "--name-only", ref).splitlines()
    chunks = classify(files)
    snapshot = git(repo, "rev-parse", ref)
    print(f"Snapshot {ref} = {snapshot[:7]}; {len(chunks)} areas/PRs")
    parent = snapshot
    for c in chunks:
        b, h = build_pair(repo, snapshot, parent, c["files"])
        verify_pair(repo, b, h, c["files"])
        other = set(git(repo, "diff", "--name-only", snapshot, h).splitlines())
        assert other <= {".coderabbit.yaml"}, other
        git(repo, "merge-base", "--is-ancestor", parent, b)  # fast-forward chain
        parent = h
        print(f"  ok  {c['id']:<22} {len(c['files']):>3} files  diff verified, head == snapshot + quiet config")
    assert all(len(c["files"]) <= MAX_FILES for c in chunks)
    assert len({f for c in chunks for f in c["files"]}) == sum(len(c["files"]) for c in chunks), "file in 2 areas"

    # parsers on real CodeRabbit output saved from PR 306
    fx = HERE / "fixtures" / "pr306-sample.json"
    if fx.exists():
        sample = json.loads(fx.read_text())
    else:  # installer may have copied sweep.py alone: read the fixture from the tooling branch
        try:
            sample = json.loads(git(repo, "show", f"origin/{SYNC_BRANCH}:cr-sweep/fixtures/pr306-sample.json"))
        except Exception:
            sample = None
    if sample is None:
        print("  parse/simulate: skipped (no fixtures/pr306-sample.json; not needed for weekly runs)")
        print(f"DRY RUN OK (builds only). {len(chunks)} PRs.")
        return 0
    fs = parse_findings([dict(x, user={"login": BOT}) for x in sample["inline"]],
                        [{"user": {"login": BOT}, "body": sample["review"], "html_url": "u"}])
    sev = [f["severity"] for f in fs]
    print(f"  parse: {len(fs)} findings from the PR 306 sample: {sev}")
    assert "major" in sev and "minor" in sev and all(f["title"] for f in fs)
    assert parse_wait("Please wait **24 minutes and 13 seconds** before requesting") == 24 * 60 + 13
    assert parse_wait("wait **1 hour and 2 minutes**") == 3720
    assert parse_wait("no number here") is None

    # simulate the state machine offline: rate limit, silence, too-large split, success
    with tempfile.TemporaryDirectory() as td:
        store = Store(Path(td))
        sim = [dict(c, phase="pending") for c in chunks[:4]]
        script = {sim[0]["id"]: ["ratelimit", "ok"], sim[1]["id"]: ["silent", "ok"], sim[2]["id"]: ["toolarge"]}
        gh = FakeGH(script, sample)
        st = {"snapshot": snapshot, "started_at": iso(now()), "chunks": sim}
        real_create = gh.create_pr

        def create(title, body, _real=real_create):
            n = _real(title, body)
            gh.prs[n]["sha"] = current(st)["head_sha_pending"]
            return n
        gh.create_pr = create
        steps = 0
        real_now = now
        fake_clock = [real_now()]
        now = lambda: fake_clock[0]  # noqa: E731
        try:
            orig_build = build_pair

            def tracking_build(*a, **k):
                b, h = orig_build(*a, **k)
                current(st)["head_sha_pending"] = h
                return b, h
            globals()["build_pair"] = tracking_build
            while steps < 400:
                r = tick(st, store, gh, repo, push=False)
                steps += 1
                if r["event"] == "finished":
                    break
                fake_clock[0] += timedelta(seconds=r["sleep_seconds"] or 5)
        finally:
            now = real_now
            globals()["build_pair"] = orig_build
        phases = {c["id"]: c["phase"] for c in st["chunks"]}
        print(f"  simulate: {steps} ticks; phases {phases}")
        print(f"  simulate: rate events {[(e['area'], e['wait_seconds']) for e in st.get('rate_events', [])]}")
        assert phases[sim[0]["id"]] == "done" and phases[sim[1]["id"]] == "done"
        assert phases[sim[2]["id"]] == "failed" and any(k.endswith("a") for k in phases), "split expected"
        assert all(p["closed"] for p in gh.prs.values()), "every PR closed"
        log = (Path(td) / "RUNLOG.md").read_text()
        assert "rate limited" in log and "no response" in log and "splitting" in log
        print("  simulate: rate limit waited 24m13s+90s, silence retried, too-large split, every PR closed")
    hours = len(chunks) * 1.05
    print(f"DRY RUN OK. {len(chunks)} PRs; at ~1 review/hour about {hours:.0f} h of wall time.")
    return 0


# ---------------------------------------------------------------------------------------------
def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("cmd")
    ap.add_argument("args", nargs="*")
    ap.add_argument("--repo", default=os.environ.get("HOA_REPO", "/home/user/HOA-Portal"))
    ap.add_argument("--state-dir", default=str(HERE))
    ap.add_argument("--ref", default="origin/main")
    ap.add_argument("--only", default="")
    ap.add_argument("--security", action="store_true")
    ap.add_argument("--sync-branch", default=SYNC_BRANCH, help="run/tick: push state + findings to this branch")
    ap.add_argument("--minutes", type=float, default=8, help="tick: keep stepping this long, then return")
    a = ap.parse_args(argv)
    repo, store, gh = Path(a.repo), Store(Path(a.state_dir)), GH()

    if a.cmd in ("plan", "dry-run", "start"):
        git(repo, "fetch", "-q", "origin", "main")
    if a.cmd == "plan":
        chunks = classify(git(repo, "ls-tree", "-r", "--name-only", a.ref).splitlines())
        for i, c in enumerate(chunks, 1):
            print(f"{i:>2}. {c['id']:<22} {len(c['files']):>3} files  {c['title']}")
        print(f"{len(chunks)} PRs, {sum(len(c['files']) for c in chunks)} files")
        return 0
    if a.cmd == "dry-run":
        return dry_run(repo, a.ref)
    if a.cmd == "start":
        st = store.load()
        if st and current(st) and not st.get("finished_at"):
            print("A sweep is already running; use tick/status (or delete state.json to restart).")
        else:
            snap = git(repo, "rev-parse", a.ref)
            chunks = classify(git(repo, "ls-tree", "-r", "--name-only", snap).splitlines())
            if a.only:
                keep = set(a.only.split(","))
                chunks = [c for c in chunks if c["id"] in keep or c["area"] in keep]
            for c in chunks:
                c["phase"] = "pending"
            st = {"snapshot": snap, "started_at": iso(now()), "chunks": chunks}
            store.save(st)
            store.log("-", "sweep started", f"main {snap[:7]}, {len(chunks)} areas")
        a.cmd = "tick"
    if a.cmd == "seed":  # a new host: record the last swept commit so `weekly` starts from it
        if store.load():
            print("state.json already exists; not seeding.")
            return 1
        git(repo, "fetch", "-q", "origin", "main")
        since = git(repo, "rev-parse", a.args[0])
        store.save({"snapshot": since, "started_at": iso(now()), "finished_at": iso(now()), "chunks": [],
                    "kind": "seed"})
        store.log("-", "seeded", f"last swept commit {since[:7]}")
        print(f"Seeded: next weekly sweep reviews changes since {since[:7]}")
        return 0
    if a.cmd == "weekly":
        git(repo, "fetch", "-q", "origin", "main")
        rc = weekly(repo, store, a.ref)
        if rc not in (0, 3):
            return rc
        a.cmd = "run"
    if a.cmd in ("tick", "run"):
        lock = store.dir / "LOCK"
        if lock.exists():
            held = parse_t(lock.read_text().split()[-1]) if lock.read_text().strip() else None
            if held and held > now():
                print(f"Another runner holds the sweep until {et(held)}; exiting.")
                return 0
        deadline = time.monotonic() + a.minutes * 60
        while True:
            st = store.load()
            if not st:
                print("No sweep started.")
                return 1
            try:
                r = tick(st, store, gh, repo)
            except Exception as e:  # keep going: log, retry in 5 min
                store.log((current(st) or {}).get("id", "-"), "error, retrying in 5 min", str(e)[:300])
                r = {"sleep_seconds": 300, "event": f"error: {e}", "alerts": []}
            store.save(st)
            r["next_tick_utc"] = iso(now() + timedelta(seconds=r["sleep_seconds"])) if r["sleep_seconds"] else None
            r["area"] = (current(st) or {}).get("id")
            print(json.dumps(r), flush=True)
            if r["sleep_seconds"] is None:
                lock.unlink(missing_ok=True)
            else:  # held until the next step is due, plus 20 min of slack
                lock.write_text(f"{os.getpid()} {iso(now() + timedelta(seconds=r['sleep_seconds'] + 1200))}")
            if a.sync_branch != "none" and not r["event"].startswith(
                    ("reviewing", "waiting", "yield", "paused", "hold")):
                try:
                    sync_state(repo, store, a.sync_branch)
                except Exception as e:
                    print(json.dumps({"sync_error": str(e)[:300]}), flush=True)
                    store.log("-", "progress push failed", str(e)[:200])
            if r["sleep_seconds"] is None:
                return 0
            if a.cmd == "tick" and time.monotonic() + r["sleep_seconds"] > deadline:
                return 0  # caller wakes again at next_tick_utc
            time.sleep(r["sleep_seconds"])
    if a.cmd == "status":
        st = store.load()
        if not st:
            print("No sweep started.")
            return 0
        c = current(st)
        print(summary_line(st))
        if c:
            print(f"Now: {c['id']} phase {c['phase']}" + (f", PR #{c['pr']}" if c.get("pr") else "")
                  + (f", waiting until {et(c['wait_until'])} ({c.get('wait_reason')})" if c.get("wait_until") else ""))
        if store.paused():
            print("PAUSED (PAUSE file)")
        if store.hold_until():
            print(f"Hold until {et(store.hold_until())}")
        return 0
    if a.cmd == "hold":
        mins = int(a.args[0]) if a.args else 30
        (store.dir / "HOLD").write_text(iso(now() + timedelta(minutes=mins)))
        print(f"Holding new CodeRabbit asks until {et(now() + timedelta(minutes=mins))}")
        return 0
    if a.cmd == "pause":
        (store.dir / "PAUSE").write_text(iso(now()))
        store.log("-", "paused")
        return 0
    if a.cmd == "resume":
        (store.dir / "PAUSE").unlink(missing_ok=True)
        (store.dir / "HOLD").unlink(missing_ok=True)
        store.log("-", "resumed")
        return 0
    if a.cmd == "report":
        write_report(store.load(), store)
        print(store.dir / "report.md")
        return 0
    if a.cmd == "issue":
        area, fid = a.args[0], a.args[1]
        p = store.dir / "findings" / f"{area}.json"
        data = json.loads(p.read_text())
        f = next(x for x in data["findings"] if x["id"] == fid)
        marker = f"<!-- cr-sweep:{area}:{fid}:{f.get('path')}:{f.get('line')} -->"
        q = f'repo:{REPO} is:issue "cr-sweep:{area}:{fid}"'
        hits = gh.api("search/issues?q=" + urllib.parse.quote(q))
        if hits and hits.get("total_count"):
            print(f"Already filed: #{hits['items'][0]['number']}")
            return 0
        where = f"`{f['path']}:{f['line']}`\n\n" if f.get("path") else ""
        body = (f"{marker}\nCodeRabbit whole-repo sweep, area `{area}`, {f['severity']}: {where}{f['text']}\n\n"
                f"Comment: {f['url']}\n\n---\n_Generated by [Claude Code](https://claude.ai/code)_")
        labels = ["catch-up"] + (["security"] if a.security else [])
        iss = gh.api(f"repos/{REPO}/issues", "POST", {"title": f"CodeRabbit sweep: {f['title'][:110]}", "body": body,
                                                      "labels": labels})
        f["issue"] = iss["number"]
        p.write_text(json.dumps(data, indent=1))
        print(f"Filed #{iss['number']}")
        return 0
    if a.cmd == "cleanup":
        for pr in gh.open_pulls():
            if pr["head"]["ref"] == HEAD_BRANCH:
                gh.close_pr(pr["number"])
                print(f"Closed #{pr['number']}")
        print(f"Delete the two sweep branches from a PC (this cloud can't): git push origin --delete "
              f"{BASE_BRANCH} {HEAD_BRANCH} claude/cr-sweep-pushtest")
        return 0
    ap.error(f"unknown command {a.cmd}")
    return 2


if __name__ == "__main__":
    sys.exit(main())
