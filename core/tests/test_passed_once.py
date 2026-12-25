"""Each test runs once per CI job (0.91.1, core/tests/passed_once.py): the
affected step records only tests that passed (never skipped ones), the
whole-suite step of the same job and commit deselects exactly those, and a
stale, foreign or broken record deselects nothing."""

from __future__ import annotations

import json
import os
import subprocess  # nosec B404 - runs pytest on a small suite of its own
import sys
import textwrap
from pathlib import Path
from types import SimpleNamespace

import pytest

from core.child_env import child_env
from core.tests import passed_once

ROOT = Path(__file__).resolve().parents[2]
SHA = "a" * 40


@pytest.fixture
def ci(monkeypatch):
    monkeypatch.setenv("GITHUB_SHA", SHA)
    monkeypatch.setenv("GITHUB_REPOSITORY", "example/portal")


def _items(*ids):
    return [SimpleNamespace(nodeid=n) for n in ids]


class _Hook:
    def __init__(self):
        self.gone = []

    def pytest_deselected(self, items):
        self.gone += [i.nodeid for i in items]


def _config():
    return SimpleNamespace(hook=_Hook())


def test_what_is_written_is_read_back(tmp_path, ci):
    path = tmp_path / "p.json"
    passed_once.write(path, ["a.py::t1", "a.py::t2", "a.py::t1"])
    assert passed_once.read(path) == {"a.py::t1", "a.py::t2"}


@pytest.mark.parametrize(
    "change",
    [
        {"commit": "b" * 40},
        {"repository": "someone/else"},
        {"format": "other/1"},
        {"passed": "a.py::t1"},
    ],
)
def test_another_commit_repository_or_format_deselects_nothing(tmp_path, ci, change):
    path = tmp_path / "p.json"
    passed_once.write(path, ["a.py::t1"])
    data = json.loads(path.read_text())
    data.update(change)
    path.write_text(json.dumps(data))
    assert passed_once.read(path) == set()


@pytest.mark.parametrize("content", ["", "{", "[]", "null", '{"format": "hoa-passed-once/1"}'])
def test_a_broken_or_missing_file_deselects_nothing(tmp_path, ci, content):
    path = tmp_path / "p.json"
    assert passed_once.read(path) == set()
    path.write_text(content)
    assert passed_once.read(path) == set()


def test_no_commit_known_deselects_nothing(tmp_path, ci, monkeypatch):
    path = tmp_path / "p.json"
    passed_once.write(path, ["a.py::t1"])
    monkeypatch.setattr(passed_once, "_commit", lambda: "")
    assert passed_once.read(path) == set()


def test_only_recorded_tests_are_deselected_and_reported_as_deselected(tmp_path, ci, monkeypatch):
    path = tmp_path / "p.json"
    passed_once.write(path, ["a.py::t2", "a.py::not_collected"])
    monkeypatch.setenv(passed_once.ENV_IN, str(path))
    items = _items("a.py::t1", "a.py::t2", "a.py::t3")
    config = _config()
    passed_once.deselect(config, items)
    assert [i.nodeid for i in items] == ["a.py::t1", "a.py::t3"]
    assert config.hook.gone == ["a.py::t2"]


@pytest.mark.parametrize(
    "shard,deselects", [("", True), ("0/1", True), ("0/4", False), ("3/4", False)]
)
def test_only_an_unsplit_run_records_or_deselects(tmp_path, ci, monkeypatch, shard, deselects):
    """0.91.1 review BUG-002: --shard K/N picks by position, so the affected subset
    and the whole suite put a test in different shards; split runs keep every test."""
    path = tmp_path / "p.json"
    passed_once.write(path, ["a.py::t1"])
    monkeypatch.setenv(passed_once.ENV_IN, str(path))
    monkeypatch.setenv(passed_once.ENV_OUT, str(tmp_path / "out.json"))
    config = SimpleNamespace(hook=_Hook(), getoption=lambda name: shard)
    items = _items("a.py::t1", "a.py::t2")
    passed_once.deselect(config, items)
    assert len(items) == (1 if deselects else 2)
    registered = []
    config.pluginmanager = SimpleNamespace(register=lambda *a: registered.append(a))
    passed_once.configure(config)
    assert bool(registered) == deselects
    reporter = SimpleNamespace(stats={"passed": []})
    assert bool(passed_once.summary_lines(config, reporter)) == deselects


def test_without_the_variable_nothing_changes(monkeypatch):
    monkeypatch.delenv(passed_once.ENV_IN, raising=False)
    items = _items("a.py::t1")
    passed_once.deselect(_config(), items)
    assert len(items) == 1


def _report(nodeid, when, outcome, xfail=False):
    report = SimpleNamespace(
        nodeid=nodeid,
        when=when,
        passed=outcome == "passed",
        failed=outcome == "failed",
        skipped=outcome == "skipped",
    )
    if xfail:
        report.wasxfail = "expected"
    return report


def test_the_recorder_keeps_only_tests_that_passed_every_phase(tmp_path, ci):
    path = tmp_path / "p.json"
    rec = passed_once.Recorder(path)
    for nodeid, phases in {
        "m::ok": ["passed", "passed", "passed"],
        "m::skipped": ["passed", "skipped", "passed"],
        "m::setup_skip": ["skipped", None, "passed"],
        "m::failed": ["passed", "failed", "passed"],
        "m::teardown_failed": ["passed", "passed", "failed"],
    }.items():
        for when, outcome in zip(("setup", "call", "teardown"), phases, strict=True):
            if outcome:
                rec.pytest_runtest_logreport(_report(nodeid, when, outcome))
    rec.pytest_runtest_logreport(_report("m::xpass", "call", "passed", xfail=True))
    rec.pytest_sessionfinish(None, pytest.ExitCode.TESTS_FAILED)
    assert passed_once.read(path) == {"m::ok"}


def test_an_interrupted_run_records_nothing(tmp_path, ci):
    path = tmp_path / "p.json"
    rec = passed_once.Recorder(path)
    rec.pytest_runtest_logreport(_report("m::ok", "call", "passed"))
    rec.pytest_sessionfinish(None, pytest.ExitCode.INTERRUPTED)
    assert not path.exists()


def test_workers_never_record(tmp_path, monkeypatch):
    monkeypatch.setenv(passed_once.ENV_OUT, str(tmp_path / "p.json"))
    registered = []
    config = SimpleNamespace(
        workerinput={"workerid": "gw0"},
        pluginmanager=SimpleNamespace(register=lambda *a: registered.append(a)),
    )
    passed_once.configure(config)
    assert registered == []


# --- With pytest-xdist itself -----------------------------------------------------------------

SUITE = """
import os
import pytest

def _log(name):
    with open(os.environ["RAN_LOG"], "a") as fh:
        fh.write(name + "\\n")

{tests}

def test_skipped_one():
    _log("test_skipped_one")
    pytest.skip("not a pass")
"""

CONFTEST = """
from core.tests import passed_once

def pytest_configure(config):
    passed_once.configure(config)

def pytest_collection_modifyitems(config, items):
    passed_once.deselect(config, items)
"""


def _run(tmp_path, env, *args):
    return subprocess.run(  # noqa: S603  # nosec B603 - this interpreter, a fixed command
        [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", "-n", "2",
         "--dist", "worksteal", "-o", "addopts=", "--rootdir", str(tmp_path), *args],
        cwd=tmp_path, env=child_env(env), capture_output=True, text=True, timeout=3 * 3600,
    )  # fmt: skip


def test_under_xdist_each_test_runs_once_and_skipped_ones_run_again(tmp_path, ci):
    """The affected step runs part of the suite and records what passed; the
    whole-suite step then runs every other test, including the skipped one,
    and every test has run at least once."""
    tests = "\n".join(f"def test_{i}():\n    _log('test_{i}')\n" for i in range(40))
    (tmp_path / "test_suite.py").write_text(SUITE.replace("{tests}", tests))
    (tmp_path / "conftest.py").write_text(textwrap.dedent(CONFTEST))
    log = tmp_path / "ran.log"
    record = tmp_path / "tmp" / "affected-passed.json"
    base = {
        **os.environ,
        "PYTHONPATH": str(ROOT),
        "RAN_LOG": str(log),
        "GITHUB_SHA": SHA,
        "GITHUB_REPOSITORY": "example/portal",
    }
    for key in (passed_once.ENV_IN, passed_once.ENV_OUT, "GITHUB_STEP_SUMMARY"):
        base.pop(key, None)
    affected = [f"test_suite.py::test_{i}" for i in range(10)] + ["test_suite.py::test_skipped_one"]
    first = _run(tmp_path, {**base, passed_once.ENV_OUT: str(record)}, *affected)
    assert first.returncode == 0, first.stdout[-2000:]
    assert passed_once.read(record) == {f"test_suite.py::test_{i}" for i in range(10)}

    log.unlink()
    second = _run(tmp_path, {**base, passed_once.ENV_IN: str(record)}, "test_suite.py")
    assert second.returncode == 0, second.stdout[-2000:]
    ran = log.read_text().splitlines()
    assert sorted(ran) == sorted([f"test_{i}" for i in range(10, 40)] + ["test_skipped_one"])
    # Under xdist the workers deselect; the controlling process prints the
    # passed-once line from the record (root conftest), so the total is shown.
    assert "30 passed" in second.stdout
    assert "1 skipped" in second.stdout  # the skipped one ran again, still not a pass
