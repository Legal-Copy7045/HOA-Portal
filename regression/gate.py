#!/usr/bin/env python3
"""The builder's gate: the cross-cutting checks every branch must pass before
it is handed back for integration (docs/claude/development.md, "Builder gate").

    python3 regression/run.py gate [pytest args for the branch's own tests]
    python3 regression/run.py gate --guards   # the whole-project guards only (~2 min)

It runs, in order, and stops at nothing (one summary at the end):

1. ruff check and ruff format --check;
2. makemigrations --check;
3. a secrets scan of the commits not yet on origin/main: gitleaks with the
   default branch's .gitleaks.toml when gitleaks is installed, otherwise a
   built-in scan for key-shaped strings in the added lines;
4. the cross-cutting tests (GATE_TESTS) plus any test paths given, as a
   non-root user when run as root, because CI runs without root.

Exit 0 when everything passed, 1 otherwise. Standard library only.
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess  # nosec B404 - fixed command lists on this checkout
import sys
import tempfile
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
PY = sys.executable
TOOLS = Path(PY).parent

# Tests that check the whole project rather than one feature: the ones that
# failed late in 0.48.0 and 0.49.0 because builders ran only their own tests.
GATE_TESTS = (
    "core/tests/test_url_matrix.py",
    "core/tests/test_role_map.py",
    "core/tests/test_ux_nav.py",
    "core/tests/test_no_scripts_on_portal.py",
    "core/tests/test_append_only_coverage.py",
    # Row locks the runtime role is refused (0.51.0 production bug).
    "core/tests/test_no_row_locks_on_append_only.py",
    "core/tests/test_demo_review_045.py",
    "core/tests/test_demo_review_045_walk.py",
    "core/tests/test_nav_streamline.py",
    "core/tests/test_image_pins.py",
    "core/tests/test_claude_md.py",
    "community/tests/test_setup_wizard_guard.py",
    "community/tests/test_authorization.py::test_permission_matrix",
    "regression/tests/test_ids_files.py",
    "regression/tests/test_standard_contract.py",
    # The server helper and off-site backups: missed by 0.49.0's and 0.50.0's merges.
    "core/tests/test_offsite.py",
    "core/tests/test_host_tasks_agent.py",
    # The whole-project guards that failed late in 0.86.0 to 0.88.0 (First-pass
    # quality, owner 2026-12-09): wording, the email inventory, the persona
    # catalogue, the rule guard, keep_config, the masked copy and the query budgets.
    "core/tests/test_us_english.py",
    "comms/tests/test_email_inventory.py",
    "regression/scenarios/test_catalogue_guard.py",
    "core/tests/test_rule_guard.py",
    "core/tests/test_keep_config.py",
    "core/tests/test_maskcopy.py",
    "core/tests/test_query_budget.py",
    "core/tests/test_board_activity.py::test_the_page_stays_within_its_query_budget",
    # Tests that read today's date freeze it (First-pass quality 3).
    "core/tests/test_frozen_dates.py",
    # 0.90.0: every scoping bypass and every piece of unescaped HTML has its reason.
    "core/tests/test_scoping_inventory.py",
    "core/tests/test_safe_html_inventory.py",
    "core/tests/test_css_dark_mode_guard.py",
    # 0.91.0: no merge-conflict markers in tracked files (three survived 0.88.0 to 0.90.0).
    "core/tests/test_conflict_markers_guard.py",
    "core/tests/test_referrer_policy_guard.py",
)

# The fast gate (`run.py gate --guards`, 0.90.0): only the whole-project
# guards, about two minutes, run after every change; the full gate above runs
# before a handback (docs/claude/development.md, "Lean test passes").
GUARD_TESTS = (
    "core/tests/test_us_english.py",
    "comms/tests/test_email_inventory.py",
    "regression/scenarios/test_catalogue_guard.py",
    "core/tests/test_rule_guard.py",
    "core/tests/test_keep_config.py",
    "core/tests/test_maskcopy.py",
    "core/tests/test_query_budget.py",
    "core/tests/test_frozen_dates.py",
    # Every scoping bypass and every piece of unescaped HTML has its reason.
    "core/tests/test_scoping_inventory.py",
    "core/tests/test_safe_html_inventory.py",
    # Hard-coded colors in static/css and :hover backgrounds (dark mode on a phone).
    "core/tests/test_css_dark_mode_guard.py",
    "core/tests/test_conflict_markers_guard.py",
    "core/tests/test_referrer_policy_guard.py",
    "core/tests/test_url_matrix.py::test_every_named_url_is_classified",
    "core/tests/test_claude_md.py",
    "community/tests/test_setup_wizard_guard.py",
    "regression/tests/test_ids_files.py",
)

# The gate's own workers (pytest-xdist): each copies the kept, migrated
# template database (core/tests/template_db.py), so a run after the first skips
# `migrate` (about six minutes in one process on a 4-core machine). GATE_WORKERS
# sets the number; 1 runs in one process.
GATE_WORKERS = 3

# Key-shaped strings (the fallback when gitleaks is not installed). Fictional
# values in tests must be split ("rk_test_" + "...") so they never match.
SECRET_PATTERNS = (
    re.compile(r"\b(?:sk|rk|pk)_(?:live|test|prod)_[A-Za-z0-9]{10,}"),
    re.compile(r"\bwhsec_[A-Za-z0-9]{10,}"),
    re.compile(r"\bAKIA[0-9A-Z]{16}\b"),
    re.compile(r"-----BEGIN (?:RSA |EC |OPENSSH |)PRIVATE KEY-----"),
    re.compile(r"\bgh[pousr]_[A-Za-z0-9]{36,}"),
    re.compile(r"\bxox[abprs]-[A-Za-z0-9-]{10,}"),
    re.compile(r"\bAIza[0-9A-Za-z_-]{35}\b"),
)


def _run(cmd: list[str], **kw) -> tuple[int, str]:
    proc = subprocess.run(  # nosec B603
        cmd, cwd=ROOT, capture_output=True, text=True, check=False, **kw
    )
    return proc.returncode, (proc.stdout + proc.stderr).strip()


def lint() -> tuple[bool, str]:
    ruff = str(TOOLS / "ruff") if (TOOLS / "ruff").exists() else "ruff"
    a, out_a = _run([ruff, "check", "."])
    b, out_b = _run([ruff, "format", "--check", "."])
    ok = a == 0 and b == 0
    return ok, "clean" if ok else (out_a + "\n" + out_b)[-1500:]


def migrations() -> tuple[bool, str]:
    # The test settings: no server .env is needed to check for missing migrations.
    code, out = _run(
        [PY, "manage.py", "makemigrations", "--check", "--dry-run", "--settings=core.settings.test"]
    )
    return code == 0, "no changes" if code == 0 else out[-1500:]


def _range() -> str:
    code, base = _run(["git", "merge-base", "origin/main", "HEAD"])
    return f"{base}..HEAD" if code == 0 and base else "HEAD~50..HEAD"


def added_line_hits(diff: str) -> list[str]:
    """Key-shaped strings on added lines of a ``git log -p`` / diff text."""
    hits = []
    commit = ""
    path = ""
    for line in diff.splitlines():
        if line.startswith("commit "):
            commit = line.split()[1][:9]
        elif line.startswith("+++ b/"):
            path = line[6:]
        elif line.startswith("+") and not line.startswith("+++"):
            for pattern in SECRET_PATTERNS:
                if pattern.search(line):
                    hits.append(f"{commit} {path}: {pattern.pattern[:30]}")
    return hits


def secrets() -> tuple[bool, str]:
    span = _range()
    gitleaks = shutil.which("gitleaks")
    if gitleaks:
        with tempfile.TemporaryDirectory() as tmp:
            config = Path(tmp) / "gitleaks.toml"
            code, text = _run(["git", "show", "origin/main:.gitleaks.toml"])
            args = [gitleaks, "git", ".", "--redact", "--no-banner", f"--log-opts={span}"]
            if code == 0:
                config.write_text(text + "\n")
                args += ["-c", str(config)]
            code, out = _run(args)
        return code == 0, "gitleaks: no leaks" if code == 0 else out[-1500:]
    code, diff = _run(["git", "log", "-p", "--no-color", span])
    hits = added_line_hits(diff) if code == 0 else [f"git log failed: {diff[-300:]}"]
    note = "built-in scan (gitleaks not installed)"
    return not hits, f"{note}: none" if not hits else note + ":\n" + "\n".join(hits[:20])


def _as_ci(cmd: list[str], env: dict) -> list[str]:
    """CI runs without root: when this runs as root, run the tests as nobody."""
    if os.geteuid() != 0 or not shutil.which("runuser"):
        return cmd
    try:
        import pwd

        pwd.getpwnam("nobody")
    except KeyError:
        return cmd
    # The suite's own output folder must be writable by the unprivileged user
    # (regression/out is git-ignored scratch space).
    for folder in (HERE / "out", HERE / "out" / "logs"):
        folder.mkdir(exist_ok=True)
        folder.chmod(0o777)  # nosec B103 - git-ignored scratch output
    home = Path(tempfile.gettempdir()) / "hoa-gate-nobody"
    home.mkdir(exist_ok=True)
    home.chmod(0o777)  # nosec B103 - a scratch folder for the unprivileged test user
    env["HOME"] = str(home)
    # git refuses a checkout another user owns ("dubious ownership"): the guards
    # that list files with git (test_us_english) trust this one checkout only.
    env["GIT_CONFIG_COUNT"] = "1"
    env["GIT_CONFIG_KEY_0"] = "safe.directory"
    env["GIT_CONFIG_VALUE_0"] = str(ROOT)
    # E-6 (0.90.0): never put a value on the command line, where `ps` shows it
    # to every user (DATABASE_URL carries the password). runuser without
    # --login keeps the caller's environment, which tests() passes to the
    # process; -w names the variables kept (it would keep them under --login
    # too). Only HOME, which runuser resets and which holds no secret, is set
    # through env(1).
    names = ",".join(sorted(k for k in env if k not in RUNUSER_RESETS))
    return [
        "runuser",
        "-u",
        "nobody",
        "-w",
        names,
        "--",
        "env",
        f"HOME={home}",
        *cmd,
        f"--basetemp={home}/bt",
    ]


# runuser sets these itself (and ignores them in -w).
RUNUSER_RESETS = frozenset({"HOME", "SHELL", "USER", "LOGNAME", "PATH"})


def gate_workers() -> int:
    value = os.environ.get("GATE_WORKERS", "").strip()
    if value.isdigit() and int(value) >= 1:
        return int(value)
    cores = getattr(os, "process_cpu_count", os.cpu_count)() or 1
    return max(1, min(GATE_WORKERS, cores - 1))


def worker_args(workers: int) -> list[str]:
    return ["-n", str(workers), "--dist", "worksteal"] if workers > 1 else []


def tests(extra: list[str], *, guards: bool = False) -> tuple[bool, str]:
    chosen = GUARD_TESTS if guards else GATE_TESTS
    present = [t for t in chosen if (ROOT / t.split("::")[0]).exists()]
    cmd = [PY, "-m", "pytest", "-q", "-p", "no:cacheprovider", *worker_args(gate_workers())]
    cmd += [*present, *extra]
    env = {
        k: os.environ[k]
        for k in (
            "PATH",
            "DATABASE_URL",
            "DJANGO_SETTINGS_MODULE",
            "LANG",
            "HOA_TEST_DB_TEMPLATE",
            "HOA_TEST_NOW",
        )
        if k in os.environ
    }
    code, out = _run(_as_ci(cmd, env), env={**os.environ, **env})
    tail = "\n".join(out.splitlines()[-25:])
    return code == 0, tail


def main(argv: list[str] | None = None) -> int:
    extra = list(argv or [])
    guards = "--guards" in extra
    extra = [a for a in extra if a != "--guards"]
    name = "gate --guards" if guards else "gate"
    started = time.monotonic()
    results = []
    for step_name, step in (("lint", lint), ("migrations", migrations), ("secrets", secrets)):
        ok, detail = step()
        results.append((step_name, ok, detail))
        print(f"{'PASS' if ok else 'FAIL'}  {step_name}: {detail.splitlines()[0] if ok else ''}")
        if not ok:
            print(detail)
    ok, detail = tests(extra, guards=guards)
    results.append(("tests", ok, detail))
    print(f"{'PASS' if ok else 'FAIL'}  {'guard ' if guards else ''}tests (as CI runs them)")
    print(detail)
    failed = [step for step, ok, _ in results if not ok]
    took = f"{time.monotonic() - started:.0f} s"
    print(
        f"{name}: passed in {took}"
        if not failed
        else f"{name}: FAILED ({', '.join(failed)}) in {took}"
    )
    return 0 if not failed else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
