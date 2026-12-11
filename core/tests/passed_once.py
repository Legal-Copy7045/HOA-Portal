"""Each test runs once per CI job (0.91.1, owner 2026-12-10, release speed-up D).

CI's test job runs the affected tests first (regression/tools/affected_tests.py)
and then the whole suite. Before 0.91.1 the whole suite ran the affected tests
again: on 0.90.0 that was 5,513 tests and 15 minutes run twice. Now:

* The affected step sets ``HOA_TEST_PASSED_OUT=<file>``. Its controlling
  process records every test that **passed**: setup, call and teardown all
  passed, not skipped, not an expected failure. A skipped test is not a passed
  test (the owner's standing rule), so it is not recorded and runs again in the
  whole suite. The file is written only when the run ended normally.
* The whole-suite step sets ``HOA_TEST_PASSED_IN=<the same file>``. After
  ``--shard`` has picked this shard's tests, the recorded ones are deselected
  (pytest reports them as deselected, never as skipped) and a line says how
  many, on the terminal and in the job summary, with the total that passed
  across both steps. Every other test runs as before.
* Only for an unsplit run (no ``--shard``, or ``--shard 0/1`` as on the owner's PC):
  ``--shard K/N`` picks every Nth test of whatever was collected, so the affected
  subset and the whole suite put a test in different shards and a record could not
  be matched to this shard's tests (0.91.1 review BUG-002). Split runs on GitHub's
  runners record nothing and deselect nothing: the affected tests run twice there.
* The file names the repository and the commit (``GITHUB_SHA``, else
  ``git rev-parse HEAD``). A missing, unreadable, corrupt or foreign file (other
  format, repository or commit) deselects nothing: the whole suite runs.

Nothing here changes which tests exist or whether they pass: a test either
passed in the affected step of this job, on this commit, or runs in the full
step. Locally neither variable is set and nothing changes.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess  # nosec B404 - reads the checked-out commit
from pathlib import Path

import pytest

ENV_OUT = "HOA_TEST_PASSED_OUT"
ENV_IN = "HOA_TEST_PASSED_IN"
FORMAT = "hoa-passed-once/1"


def _commit() -> str:
    sha = os.environ.get("GITHUB_SHA", "").strip()
    if sha:
        return sha
    try:
        git = shutil.which("git")
        if git is None:
            return ""
        return subprocess.run(  # noqa: S603  # nosec B603
            [git, "rev-parse", "HEAD"],
            capture_output=True,
            text=True,
            check=True,
            timeout=3 * 3600,
        ).stdout.strip()
    except (OSError, subprocess.SubprocessError):
        return ""


def _repository() -> str:
    return os.environ.get("GITHUB_REPOSITORY", "")


def _path(env: str) -> Path | None:
    value = os.environ.get(env, "").strip()
    return Path(value) if value else None


def read(path: Path | None) -> set[str]:
    """The ids recorded at ``path`` for this repository and commit; else none."""
    if path is None:
        return set()
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError, UnicodeDecodeError):
        return set()
    if not isinstance(data, dict) or data.get("format") != FORMAT:
        return set()
    commit = _commit()
    if not commit or data.get("commit") != commit or data.get("repository", "") != _repository():
        return set()
    passed = data.get("passed")
    if not isinstance(passed, list):
        return set()
    return {n for n in passed if isinstance(n, str) and "::" in n}


def write(path: Path, nodeids) -> None:
    data = {
        "format": FORMAT,
        "repository": _repository(),
        "commit": _commit(),
        "passed": sorted(set(nodeids)),
    }
    path.parent.mkdir(parents=True, exist_ok=True)
    partial = path.with_name(f".{path.name}.{os.getpid()}.part")
    try:
        partial.write_text(json.dumps(data, indent=1), encoding="utf-8")
        partial.replace(path)
    finally:
        partial.unlink(missing_ok=True)


class Recorder:
    """Controlling process of the affected step: who passed."""

    def __init__(self, path: Path):
        self.path = path
        self.good: set[str] = set()  # call passed
        self.bad: set[str] = set()  # any phase failed or skipped, or an xfail

    def pytest_runtest_logreport(self, report):
        if report.failed or report.skipped or hasattr(report, "wasxfail"):
            self.bad.add(report.nodeid)
        elif report.when == "call" and report.passed:
            self.good.add(report.nodeid)

    def pytest_sessionfinish(self, session, exitstatus):
        if exitstatus not in (pytest.ExitCode.OK, pytest.ExitCode.TESTS_FAILED):
            return  # interrupted or nothing ran: record nothing, the full run runs all
        try:
            write(self.path, self.good - self.bad)
        except OSError as exc:
            print(f"passed-once: not recorded ({type(exc).__name__})")


def unsplit(config) -> bool:
    """True when this run is not one shard of several (``--shard`` absent or N = 1)."""
    try:
        value = (config.getoption("--shard") or "").strip()
    except (ValueError, AttributeError):
        return True
    if not value:
        return True
    _, _, n = value.partition("/")
    return n.strip() == "1"


def configure(config) -> None:
    path = _path(ENV_OUT)
    if path is None or getattr(config, "workerinput", None) is not None or not unsplit(config):
        return
    config.pluginmanager.register(Recorder(path), "hoa_passed_once_recorder")


def deselect(config, items: list) -> None:
    """Drop the tests that passed in this job's affected step (after the shard)."""
    if not unsplit(config):
        return
    passed = read(_path(ENV_IN))
    if not passed:
        return
    gone = [item for item in items if item.nodeid in passed]
    if not gone:
        return
    config.hook.pytest_deselected(items=gone)
    items[:] = [item for item in items if item.nodeid not in passed]


def summary_lines(config, terminalreporter) -> list[str]:
    """For the controlling process: how many were not run again, and the total."""
    if _path(ENV_IN) is None or not unsplit(config):
        return []
    earlier = read(_path(ENV_IN))
    passed_here = len(terminalreporter.stats.get("passed", []))
    if not earlier:
        return ["passed-once: no usable record from the affected step; every test ran here"]
    return [
        f"passed-once: {len(earlier)} tests passed in the affected step of this job and "
        f"were not run again; {passed_here} passed here; {len(earlier) + passed_here} "
        "passed in all (skipped tests are never counted as passed)"
    ]
