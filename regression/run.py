#!/usr/bin/env python3
"""Full regression run: every check in the repo, one result per check, stable IDs.

The owner's standard command set (STANDARD.md 3.3, D90): the stages are this
project's own code; everything after them goes through regression/standard.py
(vendored unchanged from the standards repository):

    python3 regression/run.py check           # ci + unit, quiet: before a PR is marked ready
    python3 regression/run.py gate [paths]    # the builder's gate (gate.py), before a handback
    python3 regression/run.py gate --guards   # the whole-project guards only, after every change
    python3 regression/run.py readiness [--seed N] [--only shards|shuffle]
                                              # CI's two shards + one shuffled run (readiness.py)
    python3 regression/run.py                 # every regression stage except live and walkthrough
    python3 regression/run.py --stage unit    # some stages only (repeatable)
    python3 regression/run.py --stage walkthrough      # the walkthrough only
    python3 regression/run.py --with-walkthrough       # regression + walkthrough together
    python3 regression/run.py --stage simulation [--months 18] [--seed 47] [--fast]
                                              [--scenario all|none|<pack>,...]
                                              # the accelerated simulation (D102), never by default
    python3 regression/run.py --stage page --from-snapshot regression/out/simulation/month-12.dump
    LIVE_HOST=portal-dev.example.org python3 regression/run.py --stage live
    python3 regression/run.py brief [--full] [--walkthrough]    # reviewer briefs (standard.py)
    python3 regression/run.py report [--walkthrough | --simulation]   # the HTML reports
    python3 regression/run.py log [--walkthrough | --full-check | --simulation | --security-review]  # the log rows
    python3 regression/run.py summary         # at most 40 lines (standard.py)
    python3 regression/run.py manual KEY pass|fail --note "..."   # manual-log.yaml (standard.py)
    python3 regression/run.py guide-pictures [--check]   # retake the Help guides' pictures (weekly)

Stages run side by side in three lanes (ci | unit | page); live runs last, and only
when asked. The walkthrough stage (every role and page on a desktop and a phone,
regression/walkthrough.js) is not a default stage: it runs alone with --stage
walkthrough, or in a fourth lane with --with-walkthrough, on its own database
and port so it never collides with the page stage. Each stage writes out/<stage>.json
(the walkthrough: out/walkthrough-checks.json); logs go to out/logs/. See
regression/README.md.
"""

from __future__ import annotations

import argparse
import concurrent.futures
import contextlib
import json
import os
import re
import shutil
import signal
import socket
import subprocess  # nosec B404 - fixed command lists only
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET  # nosec B405 - parses our own pytest output
from datetime import UTC, datetime
from pathlib import Path

import yaml

sys.path.insert(0, str(Path(__file__).resolve().parent))
import standard  # vendored from the standards repository, never edited here)
import walk_baseline
import walk_progress

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
OUT = HERE / "out"
LOGS = OUT / "logs"
IDS = HERE / "ids"
PY = str(ROOT / ".venv" / "bin" / "python") if (ROOT / ".venv").exists() else sys.executable

PREFIX = {
    "ci": "CI",
    "unit": "UNIT",
    "page": "PAGE",
    "live": "LIVE",
    "manual": "MAN",
    "walkthrough": "WALK",
    "simulation": "SIM",
    "scenarios": "SCN",
}
ORDER = ["ci", "unit", "scenarios", "page", "live", "manual", "walkthrough", "simulation"]
# Plain `run.py`: the regression stages (live only when asked, walkthrough only
# with --stage walkthrough or --with-walkthrough).
DEFAULT_STAGES = ["ci", "unit", "scenarios", "page", "manual"]
PARALLEL = ("ci", "unit", "scenarios", "page", "walkthrough", "simulation")
# Ports can be moved (REGRESSION_PAGE_PORT, REGRESSION_WALK_PORT) so two checkouts can run at once.
PAGE_PORT = int(os.environ.get("REGRESSION_PAGE_PORT", "8011"))
WALK_PORT = int(os.environ.get("REGRESSION_WALK_PORT", "8012"))
PG_HOST = os.environ.get("REGRESSION_PG_HOST", "localhost")
PG_PORT = int(os.environ.get("REGRESSION_PG_PORT", "5432"))
# The simulation stage's crawl of its last snapshot (REGRESSION_SIM_CRAWL_PORT, _DB).
SIM_CRAWL_PORT = int(os.environ.get("REGRESSION_SIM_CRAWL_PORT", "8013"))
# Stage results go to out/<stage>.json, except where that name is taken:
# out/walkthrough.json is the walkthrough's inventory (role -> width -> pages).
RESULT_FILE = {"walkthrough": "walkthrough-checks.json", "simulation": "simulation-checks.json"}
# Options for the simulation stage and for crawling one of its snapshots (D102);
# set from the command line by chosen_stages().
OPTIONS: dict = {}


def now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


# --- Stable IDs -----------------------------------------------------------------------

_LINE = re.compile(r'^([A-Z]+-\d{3,})\s*:\s*(".*")\s*$')
_HIGH = re.compile(r"^# highest issued:\s*[A-Z]+-(\d+)\s*$")


class Ids:
    """ids/<stage>.yaml: `PREFIX-NNN: "key"`, append-only. New keys get the next number."""

    def __init__(self, stage: str):
        self.stage, self.prefix = stage, PREFIX[stage]
        self.path = IDS / f"{stage}.yaml"
        self.by_key: dict[str, str] = {}
        self.high = 0
        if self.path.exists():
            for line in self.path.read_text(encoding="utf-8").splitlines():
                if m := _HIGH.match(line):
                    self.high = max(self.high, int(m.group(1)))
                elif m := _LINE.match(line):
                    self.by_key[json.loads(m.group(2))] = m.group(1)
                    self.high = max(self.high, int(m.group(1).split("-")[1]))
        self.used: set[str] = set()

    def get(self, key: str) -> str:
        if key not in self.by_key:
            self.high += 1
            self.by_key[key] = f"{self.prefix}-{self.high:03d}"
        self.used.add(key)
        return self.by_key[key]

    def save(self) -> None:
        IDS.mkdir(exist_ok=True)
        lines = [
            f"# Stable check IDs for the {self.stage} stage (regression/run.py). Append-only: never",
            "# renumber or reuse an ID. Renamed a check? Edit its key here to keep its ID.",
            f"# highest issued: {self.prefix}-{self.high:03d}",
        ]
        for key, rid in sorted(self.by_key.items(), key=lambda kv: kv[1]):
            lines.append(f"{rid}: {json.dumps(key, ensure_ascii=False)}")
        self.path.write_text("\n".join(lines) + "\n", encoding="utf-8")


class Stage:
    def __init__(self, name: str):
        self.name = name
        self.ids = Ids(name)
        self.results: list[dict] = []
        self.started = now()

    def add(self, check: str, status: str, detail: str = "", evidence: str = "") -> None:
        self.results.append(
            {
                "id": self.ids.get(check),
                "key": check,  # the standard's name (standard.py reads "key")
                "check": check,
                "status": status,
                "detail": detail[:2000],
                "evidence": evidence,
            }
        )

    def finish(self, environment: dict | None = None) -> dict:
        # Keys this run no longer produced stay listed as skipped until removed.
        for key, rid in self.ids.by_key.items():
            if key not in self.ids.used:
                self.results.append(
                    {
                        "id": rid,
                        "key": key,
                        "check": key,
                        "status": "skip",
                        "detail": "not produced by this run",
                        "evidence": "",
                    }
                )
        self.ids.save()
        data = {
            "stage": self.name,
            "prefix": PREFIX[self.name],
            "started": self.started,
            "finished": now(),
            "environment": environment or {},
            "results": sorted(self.results, key=lambda r: r["id"]),
        }
        result_file = RESULT_FILE.get(self.name, f"{self.name}.json")
        (OUT / result_file).write_text(json.dumps(data, indent=1), encoding="utf-8")
        return data


# One generous limit for every stage (owner 2026-11-30): only a dead task is stopped.
# Tighter limits stopped full checks whose tests were passing. Network calls keep their
# own short timeouts (a dead host must not hang a run).
DEAD_TASK_SECONDS = 4 * 3600


def run(
    cmd, *, log: str, env=None, timeout: int | None = DEAD_TASK_SECONDS, cwd=ROOT
) -> tuple[int, str]:
    LOGS.mkdir(parents=True, exist_ok=True)
    try:
        proc = subprocess.run(  # nosec B603 - fixed command lists
            cmd,
            cwd=cwd,
            env={**os.environ, **(env or {})},
            capture_output=True,
            text=True,
            timeout=timeout,
        )
        text, code = proc.stdout + proc.stderr, proc.returncode
    except subprocess.TimeoutExpired as exc:
        text, code = f"timed out after {timeout}s\n{exc.stdout or ''}", 124
    except FileNotFoundError as exc:
        text, code = f"not installed: {exc}", 127
    (LOGS / log).write_text(text, encoding="utf-8")
    return code, text


def run_streaming(
    cmd, *, log: str, env=None, timeout: int | None = DEAD_TASK_SECONDS, cwd=ROOT, on_line=None
) -> tuple[int, str]:
    """Like run(), but hands each output line to ``on_line`` as it arrives (stdout and
    stderr together); the whole output still goes to the log file."""
    LOGS.mkdir(parents=True, exist_ok=True)
    lines: list[str] = []
    try:
        proc = subprocess.Popen(  # nosec B603 - fixed command lists
            cmd,
            cwd=cwd,
            env={**os.environ, **(env or {})},
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            errors="replace",
        )
    except FileNotFoundError as exc:
        text = f"not installed: {exc}"
        (LOGS / log).write_text(text, encoding="utf-8")
        return 127, text
    expired = threading.Event()

    def expire() -> None:
        expired.set()
        proc.kill()

    timer = threading.Timer(timeout, expire) if timeout else None
    if timer:
        timer.start()
    try:
        for line in proc.stdout:
            lines.append(line)
            if on_line:
                on_line(line.rstrip("\n"))
        code = proc.wait()
    finally:
        if timer:
            timer.cancel()
    text = "".join(lines)
    if expired.is_set():
        text, code = f"timed out after {timeout}s\n{text}", 124
    (LOGS / log).write_text(text, encoding="utf-8")
    return code, text


def tail(text: str, n: int = 12) -> str:
    return "\n".join(text.strip().splitlines()[-n:])


# --- ci ----------------------------------------------------------------------------------

DUMMY_PROD_ENV = {
    "DJANGO_SETTINGS_MODULE": "core.settings.production",
    "DJANGO_SECRET_KEY": "regression-check-only-" + "0123456789abcdef" * 3,
    "DJANGO_ALLOWED_HOSTS": "portal.example.org",
    "DATABASE_URL": "postgres://app:app@127.0.0.1:1/none",
    "DB_APP_ROLE": "app",
    "AUDIT_HASH_KEY": "k" * 40,
    "TRUSTED_PROXY_CIDRS": "172.30.50.10/32",
    "DJANGO_DEBUG": "false",
    # Production refuses to start without ClamAV and clean-scan downloads
    # (D57); HSTS defaults to a year there and mail is never redirected.
    "DEPLOYMENT_STAGE": "production",
    "DOCUMENT_SCANNER": "clamd",
    "DOCUMENT_CLAMD_ADDRESS": "clamav:3310",
    "DOCUMENT_REQUIRE_CLEAN_SCAN": "true",
    "EMAIL_REDIRECT_ALL_TO": "",
}
# check --deploy warnings accepted during the POC (see docs/security-review-2026-11.md).
ACCEPTED_DEPLOY_WARNINGS = {"security.W005", "security.W021", "hoa.W001"}


def stage_ci(st: Stage) -> None:
    tools = Path(PY).parent
    checks = [
        ("ruff lint", [str(tools / "ruff"), "check", "."]),
        ("ruff format", [str(tools / "ruff"), "format", "--check", "."]),
        ("bandit security scan", [str(tools / "bandit"), "-q", "-c", "pyproject.toml", "-r", "."]),
        # The workflows and dependabot.yml (0.124.0): offline, under a second.
        (
            "workflow security (zizmor)",
            [str(tools / "zizmor"), "--offline", "--no-progress", "."],
        ),
        (
            "migrations up to date",
            [
                PY,
                "manage.py",
                "makemigrations",
                "--check",
                "--dry-run",
                "--settings=core.settings.test",
            ],
        ),
    ]
    for name, cmd in checks:
        code, text = run(cmd, log=f"ci-{name.replace(' ', '-')}.log")
        st.add(
            name,
            "pass" if code == 0 else "fail",
            "" if code == 0 else tail(text),
            f"regression/out/logs/ci-{name.replace(' ', '-')}.log",
        )

    code, text = run(
        [
            str(tools / "pip-audit"),
            "--strict",
            # One written exception (owner 2026-12-22, until 2027-01-15; the same in ci.yml,
            # core/tests/test_pip_audit_ignores.py): Pillow CVE-2026-137940, no fix yet;
            # only an ImageMath divide on a crafted TIFF, which the portal never runs.
            "--ignore-vuln",
            "CVE-2026-137940",
            "-r",
            "requirements/base.txt",
            "-r",
            "requirements/dev.txt",
        ],
        log="ci-pip-audit.log",
    )
    offline = "ConnectionError" in text or "Max retries" in text or "Name or service" in text
    st.add(
        "dependency audit (pip-audit)",
        "skip" if offline else ("pass" if code == 0 else "fail"),
        "no network for the vulnerability database" if offline else tail(text),
        "regression/out/logs/ci-pip-audit.log",
    )

    code, text = run(
        [PY, "manage.py", "check", "--deploy"], env=DUMMY_PROD_ENV, log="ci-check-deploy.log"
    )
    found = set(re.findall(r"\(([a-z]+\.[A-Z]\d{3})\)", text))
    unexpected = found - ACCEPTED_DEPLOY_WARNINGS
    st.add(
        "production settings pass check --deploy",
        "pass" if code == 0 and not unexpected else "fail",
        f"unexpected: {sorted(unexpected)}" if unexpected else f"accepted: {sorted(found)}",
        "regression/out/logs/ci-check-deploy.log",
    )

    # The standard's version check and privacy guard (.github/scripts, D90).
    for name, script, log in (
        ("versions (VERSION, CHANGELOG.md, versions.yaml)", "check_versions.py", "ci-versions.log"),
        ("privacy guard", "privacy_guard.py", "ci-privacy.log"),
    ):
        code, text = run(
            [PY, str(ROOT / ".github" / "scripts" / script)],
            env={"DEFAULT_BRANCH": "main"},
            log=log,
        )
        st.add(
            name,
            "pass" if code == 0 else "fail",
            "" if code == 0 else tail(text),
            f"regression/out/logs/{log}",
        )

    # A release needs a full check when one is due: weekly, every 5 releases, a
    # material security or accounting change, a major release (release_logs.py, D91).
    code, text = run([PY, str(HERE / "release_logs.py")], log="ci-release-logs.log")
    st.add(
        "regression logs current for the release",
        "pass" if code == 0 else "fail",
        "" if code == 0 else tail(text),
        "regression/out/logs/ci-release-logs.log",
    )

    # Repository hygiene.
    tracked = subprocess.run(  # nosec B603 B607
        ["git", "ls-files"], cwd=ROOT, capture_output=True, text=True, check=False
    ).stdout.splitlines()
    env_files = [
        f for f in tracked if re.search(r"(^|/)\.env($|\.)", f) and not f.endswith(".env.example")
    ]
    st.add("no .env files tracked", "fail" if env_files else "pass", ", ".join(env_files))
    workflows = list((ROOT / ".github" / "workflows").glob("*.yml"))
    unpinned = [
        f"{w.name}: {u}"
        for w in workflows
        for u in re.findall(r"uses:\s*(\S+)", w.read_text(encoding="utf-8"))
        # An action by commit; a container step by image digest (0.124.0 weekly scan); this
        # repository's own reusable workflow runs at the caller's commit.
        if not re.search(r"@[0-9a-f]{40}$", u)
        and not re.fullmatch(r"docker://[\w./-]+@sha256:[0-9a-f]{64}", u)
        and not u.startswith("./.github/workflows/")
    ]
    st.add("CI actions pinned to commits", "fail" if unpinned else "pass", "; ".join(unpinned))
    perms = all("permissions:" in w.read_text(encoding="utf-8") for w in workflows)
    st.add("CI workflows declare permissions", "pass" if perms else "fail")
    no_prt = all("pull_request_target" not in w.read_text(encoding="utf-8") for w in workflows)
    st.add("no pull_request_target", "pass" if no_prt else "fail")
    ignored = (
        subprocess.run(  # nosec B603 B607
            ["git", "check-ignore", "-q", "regression/out/x"], cwd=ROOT, check=False
        ).returncode
        == 0
    )
    st.add("regression output git-ignored", "pass" if ignored else "fail")


# --- unit --------------------------------------------------------------------------------


def _test_files() -> list[Path]:
    return sorted(p for p in ROOT.glob("*/tests/test_*.py") if ".venv" not in p.parts)


def pytest_workers() -> int:
    """How many pytest-xdist workers the unit stage uses (D160): PYTEST_WORKERS when
    set (a whole number, 1 runs in one process), else one fewer than the cores this
    process may use, at least 1. Each worker has its own test database."""
    value = os.environ.get("PYTEST_WORKERS", "").strip()
    if value:
        if not value.isdigit() or int(value) < 1:
            raise ValueError(f"PYTEST_WORKERS must be a whole number of 1 or more, not {value!r}")
        return int(value)
    cores = getattr(os, "process_cpu_count", os.cpu_count)() or 1
    return max(1, cores - 1)


def walk_parallelism() -> dict:
    """How wide the walkthrough runs (0.110, owner 2026-12-14: as fast as possible on Bruce,
    14 cores / 48 GB). From the cores this process may use unless set:
    WALK_SERVER_WORKERS server processes (gunicorn workers, 2 threads each), WALK_CONCURRENCY
    roles crawled at once (each opens its desktop and phone page side by side), WALK_FLOW_LANES
    copies of the demo database the multi-person flows are shared out over."""
    cores = getattr(os, "process_cpu_count", os.cpu_count)() or 1

    def env_int(name: str, default: int) -> int:
        value = os.environ.get(name, "").strip()
        if not value:
            return default
        if not value.isdigit() or int(value) < 1:
            raise ValueError(f"{name} must be a whole number of 1 or more, not {value!r}")
        return int(value)

    return {
        "server_workers": env_int("WALK_SERVER_WORKERS", max(2, min(12, cores - 2))),
        "concurrency": env_int("WALK_CONCURRENCY", max(3, min(11, cores // 2 + 1))),
        "flow_lanes": env_int("WALK_FLOW_LANES", max(1, min(6, cores // 3))),
    }


def pytest_parallel_args(workers: int) -> list[str]:
    """The pytest arguments for `workers` workers: none for one (a plain run).
    worksteal (D160): an idle worker takes tests queued for a busy one, so a long
    file (the URL matrix) does not leave the others waiting; measured faster than
    the default `load` (16 min against 20 on a sample)."""
    return ["-n", str(workers), "--dist", "worksteal"] if workers > 1 else []


def stage_unit(st: Stage) -> None:
    try:
        workers = pytest_workers()
    except ValueError as exc:
        st.add("pytest workers", "fail", str(exc))
        return
    base = os.environ.get(
        "REGRESSION_DATABASE_URL", "postgres://hoa_owner:hoa_owner@localhost:5432/hoa"
    )
    xml = OUT / "unit.xml"
    xml.unlink(missing_ok=True)
    # One run spread over the workers (pytest-xdist, D160); each worker builds its
    # own test database, test_<name>_reg_gw<N>. It replaces the three hand-balanced lanes.
    code, text = run(
        [
            PY,
            "-m",
            "pytest",
            "-q",
            "-p",
            "no:cacheprovider",
            *pytest_parallel_args(workers),
            "--junitxml",
            str(xml),
            *[str(f.relative_to(ROOT)) for f in _test_files()],
        ],
        # The simulation smoke is not on a release's path (owner, 2026-11-29): the
        # simulation stage runs it; SIM_SMOKE=1 here asks for it anyway.
        env={
            "DATABASE_URL": f"{base}_reg",
            "DJANGO_SETTINGS_MODULE": "core.settings.test",
            "SIM_SMOKE": os.environ.get("SIM_SMOKE", "0"),
        },
        log="unit.log",
        # The dead-task limit (4 hours); REGRESSION_UNIT_TIMEOUT seconds overrides it.
        timeout=int(os.environ.get("REGRESSION_UNIT_TIMEOUT") or DEAD_TASK_SECONDS),
    )
    failed_in_xml = 0
    if xml.exists():
        for case in ET.parse(xml).getroot().iter("testcase"):  # nosec B314
            path = (case.get("classname") or "").replace(".", "/")
            key = f"{path}.py::{case.get('name')}"
            node = case.find("failure")
            if node is None:
                node = case.find("error")
            if node is not None:
                st.add(
                    key, "fail", (node.get("message") or "")[:500], "regression/out/logs/unit.log"
                )
                failed_in_xml += 1
            elif case.find("skipped") is not None:
                st.add(key, "skip", case.find("skipped").get("message") or "")
            else:
                st.add(key, "pass")
    if code not in (0, 1) or (code == 1 and not failed_in_xml):
        st.add("pytest ran", "fail", tail(text), "regression/out/logs/unit.log")


# --- scenarios (B083) ------------------------------------------------------------------------

SCENARIOS = "regression/scenarios"


def scenario_key(case_name: str, file: str) -> str:
    """A scenario check's name: the file's area and the test with its persona
    (``scenarios: finance::test_x[treasurer]``), stable across runs."""
    area = file.removeprefix("test_").removesuffix(".py")
    return f"scenarios: {area}::{case_name}"


def stage_scenarios(st: Stage) -> None:
    """The persona suite (regression/scenarios, B083): every function walked as
    every persona it concerns, outcomes and side effects asserted; then the
    role x function coverage report (out/scenarios-coverage.md and .json).
    One pytest over the workers like the unit stage, on its own database
    (``<REGRESSION_DATABASE_URL>_scn``) so it runs beside the unit stage."""
    try:
        workers = pytest_workers()
    except ValueError as exc:
        st.add("pytest workers", "fail", str(exc))
        return
    base = os.environ.get(
        "REGRESSION_DATABASE_URL", "postgres://hoa_owner:hoa_owner@localhost:5432/hoa"
    )
    xml = OUT / "scenarios.xml"
    xml.unlink(missing_ok=True)
    shutil.rmtree(OUT / "scenarios", ignore_errors=True)
    # Repeatability (owner 2026-12-08): every run walks the scenarios in a seeded,
    # shuffled order (modules and the tests within each); the seed is in the check's
    # detail, so a failure can be repeated: SCENARIO_SHUFFLE=<seed> pytest regression/scenarios.
    seed = os.environ.get("SCENARIO_SHUFFLE") or datetime.now(UTC).strftime("%Y%m%d%H%M")
    started = time.time()
    code, text = run(
        [
            PY,
            "-m",
            "pytest",
            "-q",
            "-p",
            "no:cacheprovider",
            *pytest_parallel_args(workers),
            "--junitxml",
            str(xml),
            SCENARIOS,
        ],
        env={
            "DATABASE_URL": f"{base}_scn",
            "DJANGO_SETTINGS_MODULE": "core.settings.test",
            "SCENARIO_SHUFFLE": seed,
        },
        log="scenarios.log",
        timeout=int(os.environ.get("REGRESSION_UNIT_TIMEOUT") or DEAD_TASK_SECONDS),
    )
    minutes = (time.time() - started) / 60
    failed_in_xml = 0
    if xml.exists():
        for case in ET.parse(xml).getroot().iter("testcase"):  # nosec B314
            file = (case.get("classname") or "").rsplit(".", 1)[-1] + ".py"
            key = scenario_key(case.get("name") or "", file)
            node = case.find("failure")
            if node is None:
                node = case.find("error")
            if node is not None:
                st.add(
                    key,
                    "fail",
                    (node.get("message") or "")[:500],
                    "regression/out/logs/scenarios.log",
                )
                failed_in_xml += 1
            elif case.find("skipped") is not None:
                st.add(key, "skip", case.find("skipped").get("message") or "")
            else:
                st.add(key, "pass")
    if code not in (0, 1) or (code == 1 and not failed_in_xml):
        st.add("scenarios ran", "fail", tail(text), "regression/out/logs/scenarios.log")
    st.add(
        "scenarios: pass in a shuffled order",
        "fail" if failed_in_xml else "pass",
        f"seed {seed}: SCENARIO_SHUFFLE={seed} pytest regression/scenarios repeats this order",
        "regression/out/logs/scenarios.log",
    )
    # The coverage report: every function x persona (regression/scenarios/matrix.py).
    mcode, mtext = run(
        [PY, "-m", "regression.scenarios.matrix", "--check"],
        env={"DJANGO_SETTINGS_MODULE": "core.settings.test"},
        log="scenarios-matrix.log",
        timeout=DEAD_TASK_SECONDS,
    )
    st.add(
        "scenarios: every function in the matrix has a scenario",
        "pass" if mcode == 0 else "fail",
        f"{tail(mtext, 3)} ({minutes:.1f} min)",
        "regression/out/scenarios-coverage.md",
    )


# --- page --------------------------------------------------------------------------------

PAGE_SETTINGS = "regression.page_settings"


def _port_free(port: int) -> bool:
    with socket.socket() as s:
        return s.connect_ex(("127.0.0.1", port)) != 0


def _start_server(
    port: int, env: dict, log: str, workers: int = 1, host: str = "127.0.0.1"
) -> subprocess.Popen:
    """The demo site's server on `port`, waited for until it answers on the port.

    `host` is the address it listens on: loopback, except the weekly scan's site
    (regression/weekly_scan.py), which the scanners' containers reach over the job's
    own network."""
    # 0.110 (owner 2026-12-14: "I'd want it to run as fast as possible"): the walk serves its
    # browsers from several server processes (gunicorn, no --preload: each worker starts its own
    # fake services), so its parallel crawlers are not queued behind one Python process.
    if workers > 1:
        cmd = [
            PY, "-m", "gunicorn", "core.wsgi:application", "-b", f"{host}:{port}",
            "-w", str(workers), "--threads", "2", "--timeout", "300", "--graceful-timeout", "5",
        ]  # fmt: skip
    else:
        cmd = [PY, "manage.py", "runserver", f"{host}:{port}", "--noreload"]
    server = subprocess.Popen(  # nosec B603
        cmd,
        cwd=ROOT,
        env={**os.environ, **env},
        stdout=open(LOGS / f"{log}-server.log", "w"),  # noqa: SIM115
        stderr=subprocess.STDOUT,
        start_new_session=True,
    )
    for _ in range(60):
        if not _port_free(port):
            break
        time.sleep(0.5)
    return server


def _demo_site(
    st: Stage,
    *,
    db: str,
    port: int,
    log: str,
    sessions: list[str],
    snapshot: str = "",
    prefix="",
    extra: dict | None = None,
    workers: int = 1,
    host: str = "127.0.0.1",
):
    """Fresh demo database (or the simulation `snapshot`), one session per
    role, and a server on `port`.

    Returns (env, server process), or None after recording the step that failed.
    """
    env = {
        "DJANGO_SETTINGS_MODULE": PAGE_SETTINGS,
        "PYTHONPATH": str(ROOT),
        # REGRESSION_PG_HOST / _PORT: the nightly walkthrough reaches its own throwaway
        # Postgres as the job service "postgres" (.github/workflows/nightly-walkthrough.yml).
        "DATABASE_URL": f"postgres://hoa_owner:hoa_owner@{PG_HOST}:{PG_PORT}/{db}",
        # One connection per request (D201): the threaded server otherwise keeps one per
        # thread for 10 minutes, and the flows' many browsers filled Postgres's 100 slots.
        "DATABASE_CONN_MAX_AGE": "0",
        **(extra or {}),
    }
    steps = [
        ("fresh database", [PY, "regression/page_setup.py", "reset-db", db]),
        ("cache table", [PY, "manage.py", "createcachetable"]),
        ("migrate", [PY, "manage.py", "migrate", "--noinput"]),
        ("seed demo community", [PY, "manage.py", "seed_demo"]),
        ("sessions for each role", [PY, "regression/page_setup.py", *sessions]),
    ]
    snapshot = snapshot or OPTIONS.get("from_snapshot")
    if snapshot:
        # A simulation snapshot instead of the demo seed (D102): restored as is,
        # its stored files copied beside it; then migrate (a no-op) and sessions.
        steps[1:4] = [
            (
                "restore simulation snapshot",
                [PY, "regression/page_setup.py", "restore", db, snapshot],
            ),
            ("migrate", [PY, "manage.py", "migrate", "--noinput"]),
        ]
    for name, cmd in steps:
        code, text = run(cmd, env=env, log=f"{log}-{name.replace(' ', '-')}.log")
        if code != 0:
            st.add(
                f"{prefix}setup: {name}",
                "fail",
                tail(text),
                f"regression/out/logs/{log}-{name.replace(' ', '-')}.log",
            )
            return None
    if not _port_free(port):
        st.add(f"{prefix}setup: server port free", "fail", f"port {port} is in use")
        return None
    server = _start_server(port, env, log, workers, host)
    return env, server


def stage_page(st: Stage) -> None:
    if shutil.which("node") is None:
        st.add("browser available", "skip", "node not installed")
        return
    site = _demo_site(
        st,
        db=os.environ.get("REGRESSION_PAGES_DB", "hoa_reg_pages"),
        port=PAGE_PORT,
        log="page",
        sessions=["sessions", str(OUT / "page-sessions.json")],
    )
    if site is None:
        return
    env, server = site
    try:
        if not _crawl(st, PAGE_PORT, OUT / "page-sessions.json", OUT / "pages.json", "page-crawl"):
            return
        # Passkey sign-in end to end (WebAuthn needs a host name, not an IP).
        totp_cmd = f"{PY} {HERE / 'page_setup.py'} totp"
        _code, text = run(
            [
                "node",
                str(HERE / "passkey.js"),
                f"http://localhost:{PAGE_PORT}",
                str(OUT / "passkey-user.json"),
                totp_cmd,
            ],
            env=env,
            log="page-passkey.log",
        )
        lines = [ln for ln in text.splitlines() if ln.startswith("{")]
        for line in lines:
            item = json.loads(line)
            st.add(
                item["check"],
                item["status"],
                item.get("detail", ""),
                "regression/out/logs/page-passkey.log",
            )
        if not lines:
            st.add(
                "passkey: flow completed",
                "fail",
                tail(text),
                "regression/out/logs/page-passkey.log",
            )
    finally:
        os.killpg(server.pid, signal.SIGTERM)


def _crawl(st: Stage, port: int, sessions: Path, results: Path, log: str, prefix="") -> bool:
    """pages.js against the server on `port`; each of its checks into `st`."""
    results.unlink(missing_ok=True)
    _code, text = run(
        ["node", str(HERE / "pages.js"), f"http://127.0.0.1:{port}", str(sessions), str(results)],
        log=f"{log}.log",
    )
    if not results.exists():
        st.add(f"{prefix}crawl ran", "fail", tail(text), f"regression/out/logs/{log}.log")
        return False
    for item in json.loads(results.read_text(encoding="utf-8")):
        st.add(
            f"{prefix}{item['check']}",
            item["status"],
            item.get("detail", ""),
            f"regression/out/logs/{log}.log",
        )
    return True


def crawl_snapshot(st: Stage, data: dict) -> None:
    """Every simulation run crawls its last snapshot (0.47.0 backlog): the
    page stage's crawl (pages.js, six roles, desktop and phone) on months of
    simulated data, which finds what the demo data cannot (long lists, long
    names, former owners with history). Its checks join the stage's as
    "snapshot crawl month N: ..."; a failure is a finding like any other."""
    snaps = [s for s in data.get("snapshots") or [] if s.get("ok") and s.get("path")]
    if not snaps:
        st.add("snapshot crawl", "skip", "no snapshot (a run shorter than six months)")
        return
    if shutil.which("node") is None:
        st.add("snapshot crawl", "skip", "node not installed")
        return
    snap = max(snaps, key=lambda s: s["month"])
    prefix = f"snapshot crawl month {snap['month']}: "
    sessions = OUT / "simulation-page-sessions.json"
    site = _demo_site(
        st,
        db=os.environ.get("REGRESSION_SIM_CRAWL_DB", "hoa_sim_crawl"),
        port=SIM_CRAWL_PORT,
        log="sim-crawl",
        sessions=["snapshot-sessions", str(sessions)],
        snapshot=str((ROOT / snap["path"]).resolve()),
        prefix=prefix,
    )
    if site is None:
        return
    _env, server = site
    try:
        _crawl(st, SIM_CRAWL_PORT, sessions, OUT / "simulation-pages.json", "sim-crawl", prefix)
    finally:
        os.killpg(server.pid, signal.SIGTERM)


# --- walkthrough -------------------------------------------------------------------------


def stage_walkthrough(st: Stage) -> None:
    """Every role, every menu and hub page, desktop and phone: inventory + UX checks."""
    global WALK_WIDTH
    WALK_WIDTH = walk_parallelism()
    print(
        "walkthrough width: {server_workers} server processes, {concurrency} roles at once, "
        "{flow_lanes} flow lanes".format(**WALK_WIDTH),
        flush=True,
    )
    if shutil.which("node") is None:
        st.add("browser available", "skip", "node not installed")
        return
    scope = walk_scope_plan(st)
    if scope is False:
        return
    # The page crawl is the nightly whole walk's only (D-WALK-LOWS, owner 2026-12-16: "yes" to
    # "move the crawl to the nightly run only, and keep the scoped flows per release"): a pull
    # request's walk runs its flows and guide checks; its pages wait for the night (their layout
    # findings could not stop it anyway). WALK_CRAWL=on crawls the scope's pages too (a builder).
    crawl = scope is None or os.environ.get("WALK_CRAWL", "").lower() == "on"
    if scope is not None and not ((crawl and scope["pages"]) or scope["flows"] or scope["guides"]):
        st.add("walk scope: something to walk", "pass", "no flow or guide in this change's scope")
        return
    shots = OUT / "walkthrough"
    # Every walk (with a crawl or not): what is in out/ now is not this run's (catch-up #258).
    set_earlier_crawl_aside()
    walk_db = os.environ.get("REGRESSION_WALK_DB", "hoa_reg_walk")
    site = _demo_site(
        st,
        db=walk_db,
        port=WALK_PORT,
        log="walk",
        sessions=["walk-sessions", str(OUT / "walk-sessions.json")],
        # D201: the AI and virus scanner faked in the server's own process (never a real
        # call), so the insurance declarations flow reads its page and a refused upload is
        # refused as a real scanner would (regression/fake_services.py).
        extra={"REGRESSION_FAKE_SERVICES": "1"},
        workers=WALK_WIDTH["server_workers"],
    )
    if site is None:
        return
    _env, server = site
    servers = {"main": server}
    # The board effort pass (D133, regression/effort.yaml and effort.js): the
    # spec as JSON for node, the persona's authenticator secret and the code command.
    effort = yaml.safe_load((HERE / "effort.yaml").read_text(encoding="utf-8"))
    (OUT / "effort-spec.json").write_text(json.dumps(effort), encoding="utf-8")
    (OUT / "walkthrough-effort.json").unlink(missing_ok=True)
    node_env = {
        **_env,
        "WALK_CONCURRENCY": str(WALK_WIDTH["concurrency"]),
        "WALK_EFFORT_SPEC": str(OUT / "effort-spec.json"),
        "WALK_EFFORT_SECRETS": str(OUT / "walk-secrets.json"),
        "WALK_TOTP_CMD": f"{PY} {HERE / 'page_setup.py'} totp",
    }
    if scope is not None:
        node_env["WALK_SCOPE"] = str(WALK_SCOPE_FILE)
    started = time.time()

    def show(line: str) -> None:
        shown = walk_progress.format_progress(line)
        if shown:
            print(shown, flush=True)

    try:
        if not crawl:
            # A printed line, not a check: a new skip would read as "new since the baseline".
            print("walk: no page crawl (pages are crawled by the nightly whole walk)", flush=True)
        else:
            _code, text = run_streaming(
                [
                    "node",
                    str(HERE / "walkthrough.js"),
                    f"http://127.0.0.1:{WALK_PORT}",
                    str(OUT / "walk-sessions.json"),
                    str(OUT / "walkthrough.json"),
                    str(shots),
                    str(OUT / "walkthrough-crawl.json"),
                ],
                log="walk-crawl.log",
                env=node_env,
                on_line=show,
            )
            print(
                f"walkthrough stage took {walk_progress.clock(int(time.time() - started))}",
                flush=True,
            )
            crawled = OUT / "walkthrough-crawl.json"
            if not crawled.exists():
                st.add("walkthrough ran", "fail", tail(text), "regression/out/logs/walk-crawl.log")
                return
            for item in json.loads(crawled.read_text(encoding="utf-8")):
                st.add(
                    item["check"],
                    item["status"],
                    item.get("detail", ""),
                    item.get("evidence") or "regression/out/logs/walk-crawl.log",
                )
        # The Help guides' pictures and words (owner 2026-12-12) on a demo site of their own,
        # side by side with the flows: on the walk's site the effort pass has approved the
        # invoice they picture and the flows' scene signs board and committee members out
        # (0.110: every board and ARC picture was "asked to sign in again").
        # Their checks are kept aside and added after the flows (IDs are handed out in order).
        guide_found: list[tuple] = []
        guides = threading.Thread(target=guide_checks_fresh, args=(guide_found,), daemon=True)
        guides_on = scope is None or scope["guides"]
        if guides_on:
            guides.start()
        # D201: every multi-person flow end to end, then the dark-mode phone pass.
        walk_flows(
            st,
            _env,
            f"http://127.0.0.1:{WALK_PORT}",
            servers=servers,
            db=walk_db,
            only=None if scope is None else scope["flows"],
            crawled=crawl,
        )
        if guides_on:
            guides.join()
        for found in guide_found:
            st.add(*found)
        baseline_check(st)
    finally:
        for proc in servers.values():
            with contextlib.suppress(ProcessLookupError):
                os.killpg(proc.pid, signal.SIGTERM)
        (OUT / "flow-people.json").unlink(missing_ok=True)


# The crawl's inventory, screenshots and checks (catch-up #258).
CRAWL_OUTPUTS = ("walkthrough.json", "walkthrough-crawl.json", "walkthrough")
EARLIER_CRAWL = OUT / "walkthrough-earlier"


def set_earlier_crawl_aside() -> None:
    """Before a walk: the last complete crawl (its walkthrough.json written at the end, with
    its screenshots) moves to out/walkthrough-earlier/ (the one before is dropped) rather than
    being deleted, so a walk that stops part way (a restart, a killed run) or does not crawl
    (a pull request's walk) never leaves the report with neither and never passes an older
    crawl off as its own (catch-up #258; the 2026-12-17 full check lost both before its report
    was built). A partial crawl (screenshots, no walkthrough.json) is deleted and the earlier
    complete one kept. The flows' own failure shots (walkthrough/flows/) are not kept."""
    if not (OUT / "walkthrough.json").exists():
        shutil.rmtree(OUT / "walkthrough", ignore_errors=True)
        (OUT / "walkthrough-crawl.json").unlink(missing_ok=True)
        return
    shutil.rmtree(EARLIER_CRAWL, ignore_errors=True)
    EARLIER_CRAWL.mkdir(parents=True)
    for name in CRAWL_OUTPUTS:
        if (OUT / name).exists():
            shutil.move(str(OUT / name), str(EARLIER_CRAWL / name))
    shutil.rmtree(EARLIER_CRAWL / "walkthrough" / "flows", ignore_errors=True)


# D-WALK-NIGHTLY (owner 2026-12-15): a pull request's walk covers what it changes
# (regression/walk_scope.py); the whole walk runs nightly on main.
WALK_SCOPE_FILE = OUT / "walk-scope.json"


def walk_scope_plan(st: Stage):
    """The pull request's walk plan when WALK_SCOPE_BASE names the commit it is compared with
    (CI's walk job; a builder can set it too): written to regression/out/walk-scope.json for
    walkthrough.js and the gate. None for the whole walk (unset); False when the plan failed."""
    WALK_SCOPE_FILE.unlink(missing_ok=True)
    base = os.environ.get("WALK_SCOPE_BASE", "").strip()
    if not base:
        return None
    if not re.fullmatch(r"[A-Za-z0-9._/-]{1,200}", base) or ".." in base:
        st.add("walk scope: planned", "fail", "WALK_SCOPE_BASE must be a commit or branch name")
        return False
    OUT.mkdir(exist_ok=True)
    code, text = run(
        [PY, "regression/walk_scope.py", "write", str(WALK_SCOPE_FILE), base], log="walk-scope.log"
    )
    print(text.strip(), flush=True)
    if code != 0 or not WALK_SCOPE_FILE.exists():
        st.add("walk scope: planned", "fail", tail(text), "regression/out/logs/walk-scope.log")
        return False
    return json.loads(WALK_SCOPE_FILE.read_text(encoding="utf-8"))


GUIDE_PORT = int(os.environ.get("REGRESSION_GUIDE_PORT", "8014"))
WALK_WIDTH: dict = {"server_workers": 1, "concurrency": 3, "flow_lanes": 1}


def guide_scene(env: dict) -> tuple[bool, str]:
    """Switch on the optional features the guides picture (guide_shots.yaml ``features``:
    online payments, autopay), on the demo site's database, before any picture is taken.
    In the walk the flows may have switched them back off (0.100.0)."""
    proc = subprocess.run(  # nosec B603
        [PY, "regression/page_setup.py", "guide-scene", str(HERE / "guide_shots.yaml")],
        cwd=ROOT,
        env={**os.environ, **env},
        capture_output=True,
        text=True,
        check=False,
    )
    return proc.returncode == 0, (proc.stdout + proc.stderr).strip()[-2000:]


class _Kept:
    """Checks kept aside by a side thread, added to the stage afterwards (Stage.add is not
    thread-safe: it hands out IDs)."""

    def __init__(self, into: list):
        self.into = into

    def add(self, check: str, status: str, detail: str = "", evidence: str = "") -> None:
        self.into.append((check, status, detail, evidence))


def guide_checks_fresh(found: list) -> None:
    """guide_checks on a fresh demo site of their own (the database and port of
    `run.py guide-pictures`), so nothing the walk did before changes what they picture.
    Its checks go into `found` as (check, status, detail, evidence)."""
    st = _Kept(found)
    sessions = OUT / "guide-sessions.json"
    site = _demo_site(
        st,
        db=os.environ.get("REGRESSION_GUIDE_DB", "hoa_reg_guide"),
        port=GUIDE_PORT,
        log="guide",
        sessions=["walk-sessions", str(sessions)],
        prefix="guide pictures: ",
        extra={"REGRESSION_FAKE_SERVICES": "1"},
    )
    if site is None:
        return
    env, server = site
    try:
        guide_checks(st, f"http://127.0.0.1:{GUIDE_PORT}", sessions, env)
    finally:
        with contextlib.suppress(ProcessLookupError):
            os.killpg(server.pid, signal.SIGTERM)
        sessions.unlink(missing_ok=True)
        (OUT / "guide-sessions-secrets.json").unlink(missing_ok=True)


def guide_checks(st: Stage, base: str, sessions: Path, env: dict) -> None:
    """The Help guides' pictures and words (owner 2026-12-12), in check mode: one check per
    picture taken and per guide task whose [[labels]] must still be on its pages. Saving is
    `run.py guide-pictures` (a release step)."""
    import guide_pictures

    ok, text = guide_scene(env)
    if not ok:
        st.add("guide pictures: the scene was set", "fail", text, "regression/out/logs/")
        return

    out = OUT / "guide-pictures"
    found = guide_pictures.capture(base, sessions, out, OUT / "guide-pictures.json", env=env)
    if not found:
        st.add("guide pictures: the capture ran", "fail", "no results", "regression/out/logs/")
        return
    for check, status, detail in guide_pictures.picture_checks(found) + guide_pictures.word_checks(
        found
    ):
        st.add(check, status, detail, "regression/out/guide-pictures/")


def guide_pictures_cmd(argv: list[str]) -> int:
    """`run.py guide-pictures [--check]`: a fresh demo site, every guide picture retaken,
    the changed ones saved to community/guide_files/pictures/ with this VERSION in the
    manifest, and the guides' words checked against the pages. A release step (owner
    2026-12-12, docs/claude/development.md)."""
    import guide_pictures

    check_only = "--check" in argv
    OUT.mkdir(exist_ok=True)
    LOGS.mkdir(exist_ok=True)
    st = Stage("walkthrough")
    sessions = OUT / "guide-sessions.json"
    site = _demo_site(
        st,
        db=os.environ.get("REGRESSION_GUIDE_DB", "hoa_reg_guide"),
        port=GUIDE_PORT,
        log="guide",
        sessions=["walk-sessions", str(sessions)],
        extra={"REGRESSION_FAKE_SERVICES": "1"},
    )
    if site is None:
        for r in st.results:
            print(f"{r['check']}: {r['detail']}")
        return 1
    env, server = site
    try:
        ok, text = guide_scene(env)
        if not ok:
            print(f"guide pictures: the scene could not be set:\n{text}")
            return 1
        out = OUT / "guide-pictures"
        found = guide_pictures.capture(
            f"http://127.0.0.1:{GUIDE_PORT}", sessions, out, OUT / "guide-pictures.json", env=env
        )
    finally:
        os.killpg(server.pid, signal.SIGTERM)
        sessions.unlink(missing_ok=True)
        (OUT / "guide-sessions-secrets.json").unlink(missing_ok=True)
    if not found:
        print("guide pictures: the capture did not run (see the output above)")
        return 1
    guide_pictures.attach_files(found, OUT / "guide-pictures")
    checks = guide_pictures.picture_checks(found) + guide_pictures.word_checks(found)
    failed = [c for c in checks if c[1] == "fail"]
    for check, status, detail in checks:
        if status != "pass":
            print(f"{status.upper()} {check}: {detail}")
    if failed and not check_only:
        # The manifest is stamped only when every picture and word check passed, so a
        # release can't pass test_guides with stale pictures (0.100.0 review BUG-003).
        print("nothing saved: fix the failing guide checks first")
    elif not check_only:
        saved = guide_pictures.save(found, standard.version())
        print(
            f"saved {len(saved['written'])} changed picture(s); {saved['kept']} in the guides; "
            f"manifest stamped {standard.version()}"
        )
    print(f"{len(checks) - len(failed)} of {len(checks)} guide checks pass")
    return 1 if failed else 0


def baseline_check(st: Stage) -> None:
    """0.98.0: this walk against the stored baseline (regression/baselines/walk.json,
    walk_baseline.py). A warning, never a failure, when a check that passed there does not
    pass now: a subset walk or another machine can differ. Save a new baseline after a whole
    walk with `python3 regression/walk_baseline.py save`."""
    diff = walk_baseline.compare_results(st.results)
    if not diff:
        st.add("baseline: no new failures", "skip", "no stored baseline")
        return
    print(f"since {diff['since']}: {len(diff['new'])} new, {len(diff['fixed'])} fixed", flush=True)
    detail = "; ".join(diff["new"][:20]) + (" ..." if len(diff["new"]) > 20 else "")
    st.add(
        "baseline: no new failures",
        "warn" if diff["new"] else "pass",
        f"since {diff['since']}: {len(diff['new'])} new ({detail})" if diff["new"] else "",
        "regression/baselines/walk.json",
    )


# The flows' people's sign-ins (regression/flows/scene.py): removed as soon as the flows end.
FLOW_PEOPLE = "flow-people.json"


def _flow_keys() -> list[tuple[int, str]]:
    """(order, key) of every flow (regression/flows/*.flow.js), read from the files."""
    keys = []
    for f in sorted((HERE / "flows").glob("*.flow.js")):
        text = f.read_text(encoding="utf-8")
        key = re.search(r"key:\s*'([a-z0-9_]+)'", text)
        order = re.search(r"order:\s*(\d+)", text)
        if key:
            keys.append((int(order.group(1)) if order else 99, key.group(1)))
    return sorted(keys)


def flow_lanes(keys: list[str], lanes: int, seconds: dict[str, float]) -> list[list[str]]:
    """Share the flows out over `lanes` lanes, longest first onto the least-loaded lane
    (`seconds`: each flow's time in an earlier walk; an unknown flow counts as the average).
    Each lane runs its flows in their own order (run.js sorts them)."""
    lanes = max(1, min(lanes, len(keys)))
    known = [seconds[k] for k in keys if k in seconds]
    guess = sum(known) / len(known) if known else 60.0
    load = [0.0] * lanes
    out: list[list[str]] = [[] for _ in range(lanes)]
    for key in sorted(keys, key=lambda k: (-seconds.get(k, guess), k)):
        i = load.index(min(load))
        out[i].append(key)
        load[i] += seconds.get(key, guess)
    return [lane for lane in out if lane]


# Each flow's seconds in a measured walk (0.110), to share the flows out evenly over the lanes.
FLOW_SECONDS = HERE / "baselines" / "flow-seconds.json"


def walk_flows(
    st: Stage,
    env: dict,
    base: str,
    *,
    servers: dict | None = None,
    db: str = "",
    only: list[str] | None = None,
    crawled: bool = True,
) -> None:
    """The nightly walk's multi-person flows and the dark-mode phone pass (D201, owner
    2026-12-10), after the crawl, on the same throwaway demo site.

    Each flow (regression/flows/*.flow.js) runs end to end in a real browser, each person
    signed in as themselves in their own context; one check per flow, "flow: <title>", fails
    with the step that failed (a red flow makes the walk red). Every page the crawl and the
    flows opened is then checked in dark mode at 390 px wide with axe-core color-contrast:
    one check per role (or flow person) and page type, "dark phone: <who> <page> color
    contrast", a warning when it has violations. WALK_FLOWS=off skips both;
    WALK_FLOWS_ONLY=key,key runs only those flows.

    Lanes (0.110, owner 2026-12-14: as fast as possible): with WALK_FLOW_LANES above 1 the
    flows are shared out over that many copies of the demo database, each with its own
    server, and the lanes and the crawl's dark pass run side by side. Lane 1 is the walk's
    own database and server."""
    if os.environ.get("WALK_FLOWS", "on").lower() == "off":
        st.add("flows: run", "skip", "WALK_FLOWS=off")
        return
    flows_out, dark_out = OUT / "walk-flows.json", OUT / "walk-dark.json"
    for stale in (flows_out, dark_out):
        stale.unlink(missing_ok=True)
    # Failure shots beside the crawl's, so the report copies them the same way (shots/flows/).
    shots = OUT / "walkthrough" / "flows"
    shutil.rmtree(shots, ignore_errors=True)
    named = os.environ.get("WALK_FLOWS_ONLY", "").strip()
    keys = [k for _o, k in _flow_keys() if not named or k in named.split(",")]
    if only is not None:  # a pull request's scope (D-WALK-NIGHTLY)
        keys = [k for k in keys if k in only]
    if not keys:
        st.add("flows: run", "skip", "no flow in this change's scope")
        if crawled:
            _dark_only(st, env, base, dark_out)
        return
    seconds = {}
    if FLOW_SECONDS.exists():
        seconds = json.loads(FLOW_SECONDS.read_text(encoding="utf-8"))
    want = WALK_WIDTH.get("flow_lanes", 1) if servers is not None and db else 1
    lanes = flow_lanes(keys, want, seconds)
    started = time.time()
    lane_sites = [(env, base)]
    cloned: list[str] = []

    def lane_run(i: int, again: list[str] | None = None) -> Path:
        """Lane i's flows, or (``again``) those flows retried alone on lane 1 (D-WALK-LOWS)."""
        lane_env, lane_base = lane_sites[i]
        people = OUT / (FLOW_PEOPLE if i == 0 else f"flow-people-lane{i + 1}.json")
        out = flows_out if len(lanes) == 1 else OUT / f"walk-flows-lane{i + 1}.json"
        subset = ",".join(lanes[i])
        tag = "" if i == 0 else f"-lane{i + 1}"
        if again is not None:
            out, subset, tag = OUT / "walk-flows-retry.json", ",".join(again), "-retry"
        out.unlink(missing_ok=True)
        try:
            code, text = run(
                [PY, "regression/page_setup.py", "flow-scene", str(people), subset],
                env=lane_env,
                log=f"walk-flow-scene{tag}.log",
            )
            if code != 0:
                st.add(
                    f"flows: scene set{tag.replace('-', ' ')}",
                    "fail",
                    tail(text),
                    f"regression/out/logs/walk-flow-scene{tag}.log",
                )
                return out
            run_streaming(
                ["node", str(HERE / "flows" / "run.js"), lane_base, str(people), str(out),
                 str(shots / "retry" if again is not None else shots), "--only", subset],
                log=f"walk-flows{tag}.log",
                env=lane_env,
                on_line=lambda line: line.startswith("FLOW ") and print(line, flush=True),
            )  # fmt: skip
        finally:
            people.unlink(missing_ok=True)
        return out

    def dark_run() -> None:
        run(
            [
                "node",
                str(HERE / "flows" / "dark.js"),
                base,
                str(OUT / "walk-sessions.json"),
                str(OUT / "walkthrough.json"),
                str(dark_out),
            ],
            env=env,
            log="walk-dark.log",
        )

    try:
        if len(lanes) > 1:
            # A copy needs a database nobody is connected to: the walk's server stops meanwhile.
            os.killpg(servers["main"].pid, signal.SIGTERM)
            servers["main"].wait(timeout=60)
            for i in range(2, len(lanes) + 1):
                code, text = run(
                    [PY, "regression/page_setup.py", "clone-db", db, f"{db}_lane{i}"],
                    env=env,
                    log=f"walk-lane{i}-clone.log",
                )
                if code != 0:
                    st.add(f"flows: lane {i} copied", "fail", tail(text))
                    break
                cloned.append(f"{db}_lane{i}")
            copied = len(cloned) + 1
            if copied < len(lanes):  # fewer copies than lanes: the rest go to the last lane made
                lanes = [*lanes[: copied - 1], [k for lane in lanes[copied - 1 :] for k in lane]]
            workers = max(2, WALK_WIDTH["server_workers"] // len(lanes))
            # Its own log: the crawl's walk-server.log stays readable (0.110 review BUG-004).
            servers["main"] = _start_server(WALK_PORT, env, "walk-flows-server", workers)
            for i in range(2, len(lanes) + 1):
                url = env["DATABASE_URL"].rsplit("/", 1)[0] + f"/{db}_lane{i}"
                lane_env = {**env, "DATABASE_URL": url}
                port = WALK_PORT + 20 + i
                if not _port_free(port):  # never send a lane's flows to someone else's server
                    raise RuntimeError(f"port {port} for flow lane {i} is in use")
                servers[f"lane{i}"] = _start_server(port, lane_env, f"walk-lane{i}", workers)
                lane_sites.append((lane_env, f"http://127.0.0.1:{port}"))
            print(
                f"flows in {len(lanes)} lanes: " + " | ".join(",".join(x) for x in lanes),
                flush=True,
            )
        with concurrent.futures.ThreadPoolExecutor(max_workers=len(lanes)) as pool:
            outs = [f.result() for f in [pool.submit(lane_run, i) for i in range(len(lanes))]]
        if len(lanes) > 1:
            merged = {"seconds": int(time.time() - started), "flows": [], "dark": []}
            for out in outs:
                if out.exists():
                    part = json.loads(out.read_text(encoding="utf-8"))
                    merged["flows"] += part.get("flows", [])
                    merged["dark"] += part.get("dark", [])
            if any(o.exists() for o in outs):
                order = {k: n for n, (_o, k) in enumerate(_flow_keys())}
                merged["flows"].sort(key=lambda f: order.get(f["key"], 999))
                flows_out.write_text(json.dumps(merged, indent=1), encoding="utf-8")
        # A flow that failed (or never reported) runs once more, alone, on lane 1 (D-WALK-LOWS,
        # owner 2026-12-16): a flake costs minutes, not a second walk. Passing the second time
        # is listed as flaky ("flow retried:"); failing again stops the release as before.
        again = flows_to_retry(flows_out, keys)
        if again:
            print(f"flows retried alone: {','.join(again)}", flush=True)
            merge_retry(flows_out, lane_run(0, again))
    finally:
        # Whatever happened, no lane server or database copy is left behind (0.110 review BUG-002).
        for name in [n for n in servers if n.startswith("lane")]:
            with contextlib.suppress(ProcessLookupError):
                os.killpg(servers.pop(name).pid, signal.SIGTERM)
        for name in cloned:
            run(
                [PY, "regression/page_setup.py", "drop-db", name], env=env, log="walk-lane-drop.log"
            )
    print(f"flows took {walk_progress.clock(int(time.time() - started))}", flush=True)
    flows = _flow_results(st, flows_out)
    # A flow planned but never reported fails, so a crashed lane cannot pass the gate (0.110 review
    # BUG-001). The dark pass runs after every flow, on settled data (BUG-003).
    ran = {f.get("key") for f in flows.get("flows", [])}
    for key in keys:
        if flows and key not in ran:
            st.add(f"flows: {key} ran", "fail", "planned but no result", "regression/out/logs/")
    # Without a crawl in this run (a pull request's walk, D-WALK-LOWS) only the flows' own pages
    # are checked in dark mode: an earlier walk's inventory left in out/ is not this run's.
    crawled = crawled and (OUT / "walkthrough.json").exists()
    if crawled:
        dark_run()
    pages = flows.get("dark", [])
    if dark_out.exists():
        pages = json.loads(dark_out.read_text(encoding="utf-8")).get("pages", []) + pages
    elif crawled:
        st.add(
            "dark phone: the pass ran", "fail", "no results", "regression/out/logs/walk-dark.log"
        )
    for page in pages:
        st.add(*dark_check(page), "regression/out/logs/walk-dark.log")


def _dark_only(st: Stage, env: dict, base: str, dark_out: Path) -> None:
    """The dark-mode phone pass over the crawl's pages, with no flows before it (nothing to do
    when nothing was crawled)."""
    if not (OUT / "walkthrough.json").exists():
        return
    run(
        [
            "node",
            str(HERE / "flows" / "dark.js"),
            base,
            str(OUT / "walk-sessions.json"),
            str(OUT / "walkthrough.json"),
            str(dark_out),
        ],
        env=env,
        log="walk-dark.log",
    )
    if not dark_out.exists():
        st.add(
            "dark phone: the pass ran", "fail", "no results", "regression/out/logs/walk-dark.log"
        )
        return
    for page in json.loads(dark_out.read_text(encoding="utf-8")).get("pages", []):
        st.add(*dark_check(page), "regression/out/logs/walk-dark.log")


# At most this many flows are retried: more failures than that is not a flake (D-WALK-LOWS).
FLOW_RETRIES = 3
# Flows whose scene a retry cannot set again on the same data (D-WALK-LOWS check 2026-12-16):
# their retry failing elsewhere says nothing about timing (D-TIMING). None since catch-up #260
# (statements_mail and base_calendar set themselves again); a new flow that cannot goes here.
NOT_REPEATABLE: frozenset[str] = frozenset()


def flows_to_retry(flows_out: Path, keys: list[str]) -> list[str]:
    """The planned flows that failed or never reported, in plan order; none when more than
    FLOW_RETRIES did, or when there are no results at all (a crash is not a flake)."""
    if not flows_out.exists():
        return []
    got = {f.get("key"): f for f in json.loads(flows_out.read_text(encoding="utf-8"))["flows"]}
    again = [k for k in keys if k not in got or got[k].get("status") != "pass"]
    return again if len(again) <= FLOW_RETRIES else []


def merge_retry(flows_out: Path, retry_out: Path) -> None:
    """Fold the retry's results into the walk's: a flow that passed the second time takes the
    second run's record, marked ``retried`` with the first try's detail; one that failed again
    keeps the first record, marked the same. The retry's dark pages join the rest."""
    data = json.loads(flows_out.read_text(encoding="utf-8"))
    if not retry_out.exists():
        return
    again = json.loads(retry_out.read_text(encoding="utf-8"))
    by_key = {f["key"]: n for n, f in enumerate(data["flows"])}
    for rec in again.get("flows", []):
        n = by_key.get(rec["key"])
        first = data["flows"][n] if n is not None else None
        why = (first or {}).get("detail") or "planned but no result"
        if rec.get("status") == "pass" or first is None:
            rec["retried"] = why
            if n is None:
                data["flows"].append(rec)
            else:
                data["flows"][n] = rec
        else:
            first["retried"] = why
            # Where the retry failed (D-TIMING): another step than the first try's is timing.
            first["retry_step"] = rec.get("failed_step", 0)
    data["dark"] = data.get("dark", []) + again.get("dark", [])
    flows_out.write_text(json.dumps(data, indent=1), encoding="utf-8")


def _elsewhere(flow: dict) -> bool:
    """The retry alone failed at another step than the first try (both known): the flow does
    not fail the same way twice, so it failed from timing (D-TIMING). Not for flows a retry
    cannot set up again (NOT_REPEATABLE)."""
    first, again = flow.get("failed_step") or 0, flow.get("retry_step") or 0
    return flow.get("key") not in NOT_REPEATABLE and first > 0 and again > 0 and first != again


def _flow_results(st: Stage, flows_out: Path) -> dict:
    if not flows_out.exists():
        st.add("flows ran", "fail", "no results", "regression/out/logs/walk-flows.log")
        return {}
    data = json.loads(flows_out.read_text(encoding="utf-8"))
    for flow in data.get("flows", []):
        detail = flow.get("detail") or f"{len(flow.get('steps', []))} steps in {flow['seconds']} s"
        if flow.get("retried") and flow["status"] != "pass":
            if _elsewhere(flow):
                detail += (
                    f" (failed at a different step when retried alone: step {flow['retry_step']})"
                )
            else:
                detail += " (failed again when retried alone)"
        st.add(
            f"flow: {flow['title']}", flow["status"], detail, "regression/out/logs/walk-flows.log"
        )
        if flow.get("retried") and flow["status"] == "pass":
            # The first try's failure, kept beside the pass (D-WALK-LOWS): flaky, fix the cause.
            st.add(
                f"{walk_baseline.RETRIED}{flow['title']}",
                "warn",
                f"first try: {flow['retried']}",
                "regression/out/logs/walk-flows.log",
            )
        # 0.110: every page the flow's people landed on, after every step, passes the layout
        # rules (regression/layout_rules.js; the states the crawl of the seed never sees).
        layout = flow.get("layout") or []
        st.add(
            f"flow layout: {flow['title']}",
            "fail" if layout else "pass",
            "; ".join(
                f"{f['who']} {f['width']} {f['page']} (step {f['step']}): {f['finding']}"
                for f in layout[:8]
            ),
            "regression/out/walk-flows.json",
        )
    return data


def dark_check(page: dict) -> tuple[str, str, str]:
    """(check, status, detail) of one page of the dark-mode phone pass: a warning when axe-core
    finds text below the WCAG AA contrast, or when the page could not be checked."""
    check = f"dark phone: {page['who']} {page['key']} color contrast"
    if page.get("error"):
        return check, "warn", f"not checked: {page['error']}"
    if not page.get("nodes"):
        return check, "pass", ""
    worst = [
        f'"{n.get("text") or n.get("target")}" {n.get("ratio")}:1 ({n.get("fg")} on {n.get("bg")})'
        for v in page.get("violations", [])
        for n in v.get("nodes", [])
    ]
    return check, "warn", f"{page['nodes']} element(s) below WCAG AA: " + "; ".join(worst[:6])


# --- simulation (D102) -----------------------------------------------------------------


SIM_MONTHS_RANGE = (1, 24)
# An event kind the scenario runs expecting success may be refused now and
# then (a probe is separate); more than this share of its runs refused fails
# the stage (review BUG-006, 0.47.0). Tasks are never expected to be refused.
REFUSAL_SHARE_LIMIT = 0.25
REFUSAL_MIN_RUNS = 4


def sim_months(value) -> int:
    """The simulated months, 1 to 24 (review EXP-003, 0.47.0)."""
    text = str(value).strip()
    lo, hi = SIM_MONTHS_RANGE
    if not (text.isascii() and text.isdigit()) or not lo <= int(text) <= hi:
        raise argparse.ArgumentTypeError(f"months must be a whole number from {lo} to {hi}")
    return int(text)


def sim_scenario(value) -> str:
    """The scenario packs (``all``, ``none`` or names separated by commas),
    checked against scenario/packs/names.py."""
    import importlib.util

    path = HERE / "simulation" / "scenario" / "packs" / "names.py"
    spec = importlib.util.spec_from_file_location("run_pack_names", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    try:
        names = mod.parse(str(value))
    except ValueError as exc:
        raise argparse.ArgumentTypeError(str(exc)) from exc
    return ",".join(names) if names else "none"


def stage_simulation(st: Stage) -> None:
    """The accelerated simulation: months of community life on a moved clock,
    with the invariants checked every simulated day (regression/simulation/)."""
    try:
        months = sim_months(OPTIONS.get("months") or os.environ.get("SIM_MONTHS", "18"))
    except argparse.ArgumentTypeError as exc:
        st.add("simulation ran", "fail", str(exc), "regression/simulation/sim.py")
        return
    cmd = [
        PY,
        str(HERE / "simulation" / "sim.py"),
        "--months",
        str(months),
        "--seed",
        str(OPTIONS.get("seed") or os.environ.get("SIM_SEED", "47")),
        "--dataset",
        OPTIONS.get("dataset") or os.environ.get("SIM_DATASET", "fresh_start"),
        "--db",
        os.environ.get("REGRESSION_SIM_DB", "hoa_sim"),
    ]
    if OPTIONS.get("fast"):
        cmd.append("--fast")
    scenario = OPTIONS.get("scenario") or os.environ.get("SIM_SCENARIO", "all")
    cmd += ["--scenario", scenario]
    if OPTIONS.get("keep_going"):
        cmd.append("--keep-going")
    results = OUT / "simulation.json"
    results.unlink(missing_ok=True)
    # The weekly full check on GitHub gives the simulation the job's time (REGRESSION_SIM_TIMEOUT,
    # full-check.yml); elsewhere the usual dead-task limit.
    _code, text = run(
        cmd,
        log="simulation.log",
        timeout=int(os.environ.get("REGRESSION_SIM_TIMEOUT") or DEAD_TASK_SECONDS),
    )
    if not results.exists():
        st.add("simulation ran", "fail", tail(text), "regression/out/logs/simulation.log")
        return
    data = json.loads(results.read_text(encoding="utf-8"))
    st.add(
        "simulation ran to the end",
        "fail" if data["stopped"] else "pass",
        data["stopped"] or f"through {data['simulated_through']}",
        "regression/out/simulation.html",
    )
    write_adversarial_findings(data)
    for row in simulation_checks(data):
        st.add(*row)
        if row[0] == "adversarial summary":
            print(f"adversarial summary: {row[2]}", flush=True)
    crawl_snapshot(st, data)


def simulation_checks(data: dict) -> list[tuple[str, str, str, str]]:
    """The stage's checks from a simulation.json: one per invariant, one per
    kind of event (ran without crashing), each probe, snapshots, year ends."""
    evidence = "regression/out/simulation.html"
    out = []
    breaks: dict[str, list] = {}
    for f in data["failures"]:
        breaks.setdefault(f["invariant"], []).append(f)
    monthly = set(data.get("monthly_checks") or {})
    for key in sorted(set(data["invariants"]) | monthly | set(breaks)):
        first = (breaks.get(key) or [None])[0]
        out.append(
            (
                f"invariant: {key}",
                "fail" if first else "pass",
                f"{first['date']} after {first['event']}: {first['problem']}"
                if first
                else _held(data, key),
                evidence,
            )
        )
    kinds: set[str] = set()
    for month in data["timeline"]:
        for k in month["events"]:
            kinds.add(k.split(" (", 1)[0])
    errors: dict[str, dict] = {}
    for e in data["errors"]:
        errors.setdefault(e["event"], e)
    for kind in sorted(kinds | set(errors)):
        e = errors.get(kind)
        out.append(
            (
                f"event: {kind}",
                "fail" if e else "pass",
                f"{e['date']}: {e['detail'].splitlines()[0]}" if e else "",
                evidence,
            )
        )
    jobs = data["job_failures"]
    out.append(
        (
            "no background job failed",
            "fail" if jobs else "pass",
            f"{jobs[0]['date']} {jobs[0]['job']}" if jobs else "",
            evidence,
        )
    )
    blocked = data.get("outbound_blocked") or {}
    out.append(
        (
            "no outbound network call",
            "fail" if blocked else "pass",
            ", ".join(f"{k} x{v}" for k, v in sorted(blocked.items()))[:300],
            evidence,
        )
    )
    out.extend(refusal_checks(data))
    for p in data["probes"]:
        out.append((f"probe refused: {p['event']}", p["status"], p["detail"][:300], evidence))
    out.extend(adversarial_checks(data))
    out.append(adversarial_summary(data))
    for snap in data["snapshots"]:
        out.append(
            (
                f"snapshot month {snap['month']}",
                "pass" if snap["ok"] else "fail",
                snap["detail"],
                snap["path"],
            )
        )
    for name, p in sorted((data.get("packs") or {}).items()):
        out.append(
            (
                f"scenario pack: {name}",
                "pass" if p["ran"] else "skip",
                f"from month {p['anchor_month']}, {p['events']} event(s)"
                if p["ran"]
                else p["reason"],
                evidence,
            )
        )
    first_year = int(data["options"]["start"][:4])
    for fy, y in (data.get("year_end") or {}).get("years", {}).items():
        out.append(
            (
                f"year-end package, fiscal year {int(fy) - first_year + 1} of the run",
                "pass" if y["year_closed"] else "fail",
                f"{y['package_files']} files",
                evidence,
            )
        )
    return out


def adversarial_checks(data: dict) -> list[tuple[str, str, str, str]]:
    """One check per attempt of the adversarial finance pack (owner, 2026-11-29;
    regression/simulation/scenario/adversarial.py, ``adversarial: <attempt>``;
    the second set, advsim.py, ``advsim: <attempt>``): fail when any run of it
    went through unnoticed, skip when no run had anything to try it on."""
    evidence = "regression/out/simulation.html"
    by: dict[str, list] = {}
    for r in data.get("adversarial") or []:
        by.setdefault(r["attempt"], []).append(r)
    out = []
    for name in sorted(by):
        rows = by[name]
        bad = [r for r in rows if r["status"] == "fail"]
        ran = [r for r in rows if r["status"] == "pass"]
        first = (bad or ran or rows)[0]
        status = "fail" if bad else ("pass" if ran else "skip")
        # The second set (0.60.0, advsim.py) has its own prefix and catalogue entry.
        prefix = "advsim" if first.get("pack") == "0.60" else "adversarial"
        out.append(
            (
                f"{prefix}: {name}",
                status,
                f"{first['date']} as {first['role']} (expected {first['expect']}): "
                f"{first['detail']}"[:400],
                evidence,
            )
        )
    return out


ADVSIM_FINDINGS = OUT / "advsim-findings.json"


def adversarial_tally(data: dict) -> dict:
    """The adversarial attempts in short (owner, 2026-11-29; 0.60.0): one
    entry per attempt (its worst run), counts by what the portal did
    (refused, recorded, detected), skipped, and the gaps (went through
    unnoticed, or crashed), per set ("0.54", "0.60")."""
    by: dict[str, list] = {}
    for r in data.get("adversarial") or []:
        by.setdefault(r["attempt"], []).append(r)
    tally = {
        "scenarios": len(by),
        "outcomes": {"refused": 0, "recorded": 0, "detected": 0},
        "skipped": 0,
        "packs": {},
        "gaps": [],
    }
    for name in sorted(by):
        rows = by[name]
        bad = [r for r in rows if r["status"] == "fail"]
        ran = [r for r in rows if r["status"] == "pass"]
        first = (bad or ran or rows)[0]
        pack = first.get("pack") or "0.54"
        tally["packs"][pack] = tally["packs"].get(pack, 0) + 1
        if bad:
            tally["gaps"].append(
                {
                    "attempt": name,
                    "role": first["role"],
                    "expected": first["expect"],
                    "date": first["date"],
                    "pack": pack,
                    "detail": first["detail"][:600],
                }
            )
        elif ran:
            outcome = first.get("outcome") or first["expect"]
            tally["outcomes"][outcome] = tally["outcomes"].get(outcome, 0) + 1
        else:
            tally["skipped"] += 1
    return tally


def write_adversarial_findings(data: dict) -> None:
    """The tally and its gaps for the run (ids and words only)."""
    t = adversarial_tally(data)
    if not t["scenarios"]:
        return
    ADVSIM_FINDINGS.parent.mkdir(parents=True, exist_ok=True)
    ADVSIM_FINDINGS.write_text(json.dumps(t, indent=2) + "\n", encoding="utf-8")


def adversarial_summary(data: dict) -> tuple[str, str, str, str]:
    """One check: the attempts, outcome by kind, the gaps (the stage writes
    them to regression/out/advsim-findings.json, ``write_adversarial_findings``)."""
    t = adversarial_tally(data)
    o = t["outcomes"]
    words = (
        f"{t['scenarios']} attempt(s): {o['refused']} refused, {o['recorded']} recorded, "
        f"{o['detected']} detected, {t['skipped']} skipped, {len(t['gaps'])} gap(s)"
    )
    status = "fail" if t["gaps"] else ("pass" if t["scenarios"] else "skip")
    if t["gaps"]:
        words += "; first: " + t["gaps"][0]["attempt"]
    return ("adversarial summary", status, words[:400], "regression/out/advsim-findings.json")


def _held(data: dict, key: str) -> str:
    monthly = data.get("monthly_checks") or {}
    if key in monthly:
        return f"held {monthly[key]} month end(s)"
    return f"held {data['invariants'].get(key, 0)} day(s)"


def refusal_checks(data: dict) -> list[tuple[str, str, str, str]]:
    """Refusals per kind (review BUG-006, 0.47.0): a scheduled task refused
    fails; an event kind refused in more than REFUSAL_SHARE_LIMIT of at least
    REFUSAL_MIN_RUNS runs fails (an error class the engine counts as a
    refusal may hide a crash)."""
    evidence = "regression/out/simulation.html"
    runs: dict[str, int] = {}
    for month in data["timeline"]:
        for k, n in month["events"].items():
            runs[k.split(" (", 1)[0]] = runs.get(k.split(" (", 1)[0], 0) + n
    refused: dict[str, list] = {}
    for r in data.get("refusals") or []:
        refused.setdefault(r["event"], []).append(r)
    out = []
    for kind in sorted(refused):
        rows = refused[kind]
        total = max(runs.get(kind, 0), len(rows))
        first = rows[0]["detail"].splitlines()[0][:200] if rows[0].get("detail") else ""
        if kind.startswith("task "):
            status = "fail"
        else:
            share = len(rows) / total if total else 1.0
            status = "fail" if total >= REFUSAL_MIN_RUNS and share > REFUSAL_SHARE_LIMIT else "pass"
        out.append(
            (
                f"refusals: {kind}",
                status,
                f"{len(rows)} of {total} run(s) refused; first: {first}",
                evidence,
            )
        )
    return out


# --- live (read-only) ---------------------------------------------------------------------


def _is_cloudflare_access(location: str) -> bool:
    """A redirect to the Cloudflare Access sign-in: the host itself must be
    cloudflareaccess.com or a subdomain of it (not just contain the name)."""
    host = (urllib.parse.urlsplit(location).hostname or "").lower()
    return host == "cloudflareaccess.com" or host.endswith(".cloudflareaccess.com")


def _get(url: str, headers: dict | None = None):
    req = urllib.request.Request(url, headers=headers or {})
    opener = urllib.request.build_opener(_NoRedirect)
    try:
        with opener.open(req, timeout=20) as resp:  # nosec B310 - https only, fixed hosts
            return resp.status, dict(resp.headers), resp.read()
    except urllib.error.HTTPError as exc:
        return exc.code, dict(exc.headers), exc.read()


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def stage_live(st: Stage) -> None:
    host = os.environ.get("LIVE_HOST", "")
    if not host:
        st.add("live host configured", "skip", "set LIVE_HOST (never stored in the repo)")
        return
    try:
        status, headers, _ = _get(f"https://{host}/healthz")
    except OSError as exc:
        st.add(
            "site reachable over HTTPS", "skip", f"not reachable from here: {type(exc).__name__}"
        )
    else:
        st.add("site reachable over HTTPS", "pass", f"HTTP {status}")
        location = headers.get("Location", "") or headers.get("location", "")
        behind_access = status in (302, 303) and _is_cloudflare_access(location)
        st.add(
            "POC is behind Cloudflare Access",
            "pass" if behind_access else "fail",
            f"HTTP {status} -> {location[:80]}",
        )
        try:
            status, _, _ = _get(f"http://{host}/healthz")
            st.add(
                "plain HTTP does not serve the portal",
                "pass" if status in (301, 302, 307, 308, 403) else "fail",
                f"HTTP {status}",
            )
        except OSError:
            st.add("plain HTTP does not serve the portal", "pass", "no plain-HTTP listener")
    # Cloudflare API (credentials injected by the session's proxy; GET only).
    api = "https://api.cloudflare.com/client/v4"
    try:
        apex = ".".join(host.split(".")[-2:])
        _, _, body = _get(f"{api}/zones?name={apex}")
        zone = json.loads(body)["result"][0]
        _, _, body = _get(f"{api}/zones/{zone['id']}/dns_records?name={host}")
        record = json.loads(body)["result"][0]
        st.add(
            "DNS record is proxied through Cloudflare",
            "pass" if record.get("proxied") else "fail",
            record.get("type", ""),
        )
        _, _, body = _get(f"{api}/zones/{zone['id']}/settings/min_tls_version")
        tls = json.loads(body)["result"]["value"]
        st.add("minimum TLS 1.2 or higher", "pass" if tls in ("1.2", "1.3") else "fail", tls)
        account = zone["account"]["id"]
        _, _, body = _get(f"{api}/accounts/{account}/cfd_tunnel?is_deleted=false")
        tunnels = json.loads(body)["result"]
        target = record.get("content", "").split(".")[0]
        tunnel = next((t for t in tunnels if t["id"] == target), None)
        st.add(
            "tunnel healthy",
            "pass" if tunnel and tunnel.get("status") == "healthy" else "fail",
            (tunnel or {}).get("status", "tunnel not found"),
        )
        _, _, body = _get(f"{api}/accounts/{account}/access/apps")
        apps = [
            a for a in json.loads(body).get("result") or [] if a.get("domain", "").startswith(host)
        ]
        st.add(
            "Access application covers the host", "pass" if apps else "fail", f"{len(apps)} app(s)"
        )
    except (OSError, KeyError, IndexError, ValueError) as exc:
        st.add(
            "Cloudflare configuration readable",
            "skip",
            f"API not available here: {type(exc).__name__}",
        )


# --- manual ------------------------------------------------------------------------------


def stage_manual(st: Stage) -> None:
    """manual.yaml: "needs a person" unless `run.py manual KEY pass|fail` recorded a
    result for this version in manual-log.yaml (STANDARD.md 3.1)."""
    path = HERE / "manual-log.yaml"
    log = (yaml.safe_load(path.read_text(encoding="utf-8")) if path.exists() else None) or {}
    version = (ROOT / "VERSION").read_text(encoding="utf-8").strip()
    for item in yaml.safe_load((HERE / "manual.yaml").read_text(encoding="utf-8")) or []:
        rec = log.get(item["key"]) or {}
        if rec.get("version") == version and rec.get("result") in ("pass", "fail"):
            st.add(item["key"], rec["result"], f"{rec.get('date', '')}: {rec.get('note', '')}")
        else:
            last = item.get("last", "not done yet")
            st.add(item["key"], "manual", f"{item['check']} (last: {last})")


STAGES = {
    "ci": stage_ci,
    "unit": stage_unit,
    "page": stage_page,
    "live": stage_live,
    "manual": stage_manual,
    "walkthrough": stage_walkthrough,
    "simulation": stage_simulation,
    "scenarios": stage_scenarios,
}


def chosen_stages(argv: list[str] | None = None) -> list[str]:
    """The stages a command line asks for, in ORDER.

    The default is the regression stages: no live (needs LIVE_HOST) and no
    walkthrough (`--stage walkthrough` alone, or `--with-walkthrough` to add it).
    """
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("--stage", action="append", choices=ORDER)
    parser.add_argument(
        "--with-walkthrough",
        action="store_true",
        help="also run the walkthrough stage, in a lane of its own beside the others",
    )
    sim = parser.add_argument_group("simulation stage (D102)")
    sim.add_argument("--months", type=sim_months, help="simulated months, 1 to 24 (default 18)")
    sim.add_argument("--seed", type=int, help="the scenario's seed (default 47)")
    sim.add_argument("--dataset", choices=["fresh_start", "blank"])
    sim.add_argument("--fast", action="store_true", help="fewer optional events")
    sim.add_argument("--keep-going", action="store_true", help="do not stop at the first break")
    sim.add_argument(
        "--scenario",
        type=sim_scenario,
        help="scenario packs: all (default), none, or names separated by commas "
        "(regression/simulation/scenario/packs/)",
    )
    sim.add_argument(
        "--from-snapshot",
        help="page or walkthrough stage: crawl a simulation snapshot instead of the demo seed",
    )
    args = parser.parse_args(argv)
    OPTIONS.update(
        months=args.months,
        seed=args.seed,
        dataset=args.dataset,
        fast=args.fast,
        keep_going=args.keep_going,
        scenario=args.scenario,
        from_snapshot=str(Path(args.from_snapshot).resolve()) if args.from_snapshot else "",
    )
    chosen = set(args.stage or DEFAULT_STAGES)
    if args.with_walkthrough:
        chosen.add("walkthrough")
    return [s for s in ORDER if s in chosen]


# --- after the stages: the standard's tooling (STANDARD.md 3.3) ----------------------------

TOOLING = {
    "brief",
    "report",
    "log",
    "summary",
    "manual",
    "schema",
    "walkthrough-due",
    "full-check-due",
}


def report_tz() -> str:
    """The reports' time zone (D125): REPORT_TZ when set, else the community's own
    time zone (Community details, read with the portal's code; skipped quietly when
    there is no database to ask), else profile.yaml's report_tz, else UTC."""
    chosen = os.environ.get("REPORT_TZ")
    if chosen:
        return chosen
    try:
        out = subprocess.run(  # nosec B603
            [
                sys.executable,
                "manage.py",
                "shell",
                "-c",
                "from community import site_time; print('TZ=' + site_time.name())",
            ],
            cwd=ROOT,
            capture_output=True,
            text=True,
            check=False,
        ).stdout
    except (OSError, subprocess.SubprocessError):
        out = ""
    for line in out.splitlines():
        if line.startswith("TZ=") and line[3:].strip():
            return line[3:].strip()
    return standard.profile().get("report_tz", "UTC")


def report(argv: list[str]) -> int:
    """`run.py report [--walkthrough]`: this project's own reports (they read the
    standard findings files too), in REPORT_TZ, else the community's time zone."""
    parser = argparse.ArgumentParser(prog="run.py report")
    parser.add_argument("--walkthrough", action="store_true")
    parser.add_argument("--simulation", action="store_true")
    parser.add_argument("--no-thumbs", action="store_true")
    args = parser.parse_args(argv)
    env = {"REPORT_TZ": report_tz()}
    if args.simulation:
        return subprocess.run(  # nosec B603
            [sys.executable, str(HERE / "simulation" / "report.py")], cwd=ROOT, check=False
        ).returncode
    script = "walkthrough_report.py" if args.walkthrough else "report.py"
    cmd = [sys.executable, str(HERE / script)] + (["--no-thumbs"] if args.no_thumbs else [])
    code = subprocess.run(cmd, cwd=ROOT, env={**os.environ, **env}, check=False).returncode  # nosec B603
    return code


def _walk_counts() -> tuple[int, int, int, int]:
    """Roles, page types, failing WALK- checks and reviewer findings of the last walkthrough
    (this project's inventory is {"roles": {role: {desktop|phone: {menu, pages}}}})."""
    inventory = (
        json.loads((OUT / "walkthrough.json").read_text())
        if (OUT / "walkthrough.json").exists()
        else {}
    )
    roles = inventory.get("roles", {})
    pages = sum(len((w.get("desktop") or {}).get("pages", [])) for w in roles.values())
    checks = OUT / "walkthrough-checks.json"
    failing = (
        sum(1 for r in json.loads(checks.read_text()).get("results", []) if r["status"] == "fail")
        if checks.exists()
        else 0
    )
    sys.path.insert(0, str(HERE))
    import walkthrough_report

    findings = len(walkthrough_report.merged_findings(OUT).get("findings", []))
    return len(roles), pages, failing, findings


def log(argv: list[str]) -> int:
    """`run.py log [--walkthrough | --full-check]`: the standard rows in RUNS.md and
    WALKTHROUGHS.md (standard.py's helpers; the walkthrough counts read this
    project's inventory)."""
    parser = argparse.ArgumentParser(prog="run.py log")
    parser.add_argument("--walkthrough", action="store_true")
    parser.add_argument("--full-check", action="store_true")
    parser.add_argument("--simulation", action="store_true")
    parser.add_argument("--security-review", action="store_true")
    args = parser.parse_args(argv)
    if args.simulation:
        return log_simulation()
    if args.security_review:
        return log_security_review()
    if not args.walkthrough or args.full_check:
        # standard.cmd_log writes its own WALKTHROUGHS.md row on a full check, from an
        # inventory shape this project does not use (5 roles, 0 pages); this project
        # writes the walkthrough row below, so only the RUNS.md row comes from there.
        add_row = standard.add_row
        standard.add_row = lambda path, *a, **k: (
            None if Path(path).name == "WALKTHROUGHS.md" else add_row(path, *a, **k)
        )
        try:
            standard.cmd_log(argparse.Namespace(walkthrough=False, full_check=args.full_check))
        finally:
            standard.add_row = add_row
    if args.walkthrough or args.full_check:
        sha, ver = standard.git("rev-parse", "--short", "HEAD"), standard.version()
        date = datetime.now(UTC).strftime("%Y-%m-%d %H:%M")
        roles, pages, failing, findings = _walk_counts()
        rep = standard.link("walkthrough") + (
            " · " + standard.link("regression") if args.full_check else ""
        )
        row = [date, f"`{sha}`", ver, str(roles), str(pages), str(failing), str(findings), rep]
        standard.add_row(HERE / "WALKTHROUGHS.md", standard.WALKS_HEADER, "Walkthroughs", row)
        print("logged in regression/WALKTHROUGHS.md")
    return 0


def log_security_review() -> int:
    """`run.py log --security-review` (owner, 2026-12-01): the lighter check a
    release that changes security or money code needs between weekly full checks
    (release_logs.py rule 3): the three security reviewers on the changes since
    the last logged run. One RUNS.md row; no stages ran, so their columns say so."""
    sha, ver = standard.git("rev-parse", "--short", "HEAD"), standard.version()
    date = datetime.now(UTC).strftime("%Y-%m-%d %H:%M")
    brief = standard.OUT / "brief.json"
    meta = json.loads(brief.read_text()) if brief.is_file() else {}
    reviews = standard.load_findings(["bugs", "claims", "exposure"])
    # EXP-004 (0.56.0 review): a row only when all three reviewers finished on
    # this brief: each findings file present, status done, written after the brief.
    briefed = brief.stat().st_mtime if brief.is_file() else None
    missing = []
    for name, review in zip(("bugs", "claims", "exposure"), reviews, strict=True):
        path = standard.OUT / "findings" / f"{name}.json"
        stale = briefed is None or not path.is_file() or path.stat().st_mtime < briefed
        if review.get("status") != "done" or stale:
            missing.append(name)
    if missing:
        print(
            "No security review logged: run `run.py brief`, then the reviewers; not finished "
            "on this brief: " + ", ".join(missing),
            file=sys.stderr,
        )
        return 1
    fc = standard.findings_counts(reviews)
    audit = f"{meta.get('audit', 'delta')} (security review)"
    found = ", ".join(f"{n} {k}" for k, n in fc.items() if n) or "none"
    row = [
        date,
        f"`{sha}`",
        ver,
        audit,
        "-",
        "-",
        "-",
        "-",
        "no stages run",
        found,
        standard.link("regression"),
    ]
    standard.add_row(HERE / "RUNS.md", standard.RUNS_HEADER, "Regression runs", row)
    print("logged in regression/RUNS.md (security review)")
    return 0


SIMS_HEADER = (
    "| Date (UTC) | Commit | Version | Months | Seed | Dataset | Simulated through | Events "
    "| Invariant breaks | Event errors | Failed jobs | Minutes |"
)


def log_simulation() -> int:
    """`run.py log --simulation`: one row in SIMULATIONS.md (counts only)."""
    path = OUT / "simulation.json"
    if not path.exists():
        print("no regression/out/simulation.json to log")
        return 1
    d = json.loads(path.read_text(encoding="utf-8"))
    o = d["options"]
    sha, ver = standard.git("rev-parse", "--short", "HEAD"), standard.version()
    events = sum(sum(m["events"].values()) for m in d["timeline"])
    row = [
        datetime.now(UTC).strftime("%Y-%m-%d %H:%M"),
        f"`{sha}`",
        ver,
        str(o["months"]) + (" (fast)" if o["fast"] else ""),
        str(o["seed"]),
        o["dataset"],
        d["simulated_through"],
        str(events),
        str(len(d["failures"])),
        str(len(d["errors"])),
        str(len(d["job_failures"])),
        f"{d['timings'].get('total_seconds', 0) / 60:.0f}",
    ]
    standard.add_row(HERE / "SIMULATIONS.md", SIMS_HEADER, "Simulations", row)
    print("logged in regression/SIMULATIONS.md")
    return 0


def tooling(argv: list[str]) -> int:
    if argv[0] == "report":
        return report(argv[1:])
    if argv[0] == "log":
        return log(argv[1:])
    if argv[0] == "full-check-due":
        # This project's rule (release_logs.py, kept under beyond:) answers the
        # standard's question the same way: exit 0 and the reasons if due, 3 if not.
        import release_logs

        return release_logs.full_check_due(argv[1:])
    return standard.main(argv)


def main() -> int:
    if len(sys.argv) > 1 and sys.argv[1] == "gate":
        # The builder's gate (regression/gate.py, docs/claude/development.md).
        import gate

        return gate.main(sys.argv[2:])
    if len(sys.argv) > 1 and sys.argv[1] == "readiness":
        # CI's two shards and one shuffled whole-suite run (regression/readiness.py,
        # First-pass quality 2).
        import readiness

        return readiness.main(sys.argv[2:])
    if len(sys.argv) > 1 and sys.argv[1] == "guide-pictures":
        return guide_pictures_cmd(sys.argv[2:])
    if len(sys.argv) > 1 and sys.argv[1] in TOOLING:
        return tooling(sys.argv[1:])
    check = len(sys.argv) > 1 and sys.argv[1] == "check"
    chosen = ["ci", "unit"] if check else chosen_stages()
    OUT.mkdir(exist_ok=True)
    LOGS.mkdir(exist_ok=True)
    started = time.time()

    def go(name):
        st = Stage(name)
        try:
            STAGES[name](st)
        except Exception as exc:  # a broken stage is a result, not a crash
            st.add(f"{PREFIX[name]}-RUN", "fail", f"{type(exc).__name__}: {exc}")
        data = st.finish({"python": sys.version.split()[0]})
        # One line per stage and the failing checks (full output in out/logs/).
        standard.print_stage_line(data, quiet=True)
        if name == "walkthrough":
            print("walkthrough done", flush=True)  # /full-check starts its reviewers on this
        return data

    lanes = [[s] for s in PARALLEL if s in chosen]
    with concurrent.futures.ThreadPoolExecutor(max(1, len(lanes))) as pool:
        results = list(pool.map(lambda lane: [go(s) for s in lane], lanes))
    for name in ("live", "manual"):
        if name in chosen:
            results.append([go(name)])
    failed = sum(1 for lane in results for d in lane for r in d["results"] if r["status"] == "fail")
    print(f"done in {(time.time() - started) / 60:.1f} min; {failed} failing check(s)")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
