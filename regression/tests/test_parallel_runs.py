"""Parallel test runs (D160): the suite runs under pytest-xdist, one test
database per worker; `--shard K/N` picks the shard first and the workers share
it; run.py's unit stage and CI use the workers. No database needed."""

from __future__ import annotations

import os
import re
import subprocess  # nosec B404 - fixed command lists only
import sys
from pathlib import Path

import pytest
import yaml

from core.child_env import child_env
from regression import run

ROOT = run.ROOT


def test_workers_default_to_one_fewer_than_the_cores(monkeypatch):
    monkeypatch.delenv("PYTEST_WORKERS", raising=False)
    monkeypatch.setattr(os, "process_cpu_count", lambda: 16, raising=False)
    monkeypatch.setattr(os, "cpu_count", lambda: 16)
    assert run.pytest_workers() == 15
    monkeypatch.setattr(os, "process_cpu_count", lambda: 1, raising=False)
    monkeypatch.setattr(os, "cpu_count", lambda: 1)
    assert run.pytest_workers() == 1
    monkeypatch.setattr(os, "process_cpu_count", lambda: None, raising=False)
    monkeypatch.setattr(os, "cpu_count", lambda: None)
    assert run.pytest_workers() == 1


def test_pytest_workers_overrides_the_default(monkeypatch):
    monkeypatch.setenv("PYTEST_WORKERS", "6")
    assert run.pytest_workers() == 6
    monkeypatch.setenv("PYTEST_WORKERS", " 1 ")
    assert run.pytest_workers() == 1
    for bad in ("0", "-2", "auto", "two", "1.5"):
        monkeypatch.setenv("PYTEST_WORKERS", bad)
        with pytest.raises(ValueError, match="PYTEST_WORKERS"):
            run.pytest_workers()


def test_one_worker_is_a_plain_run():
    assert run.pytest_parallel_args(1) == []
    assert run.pytest_parallel_args(3) == ["-n", "3", "--dist", "worksteal"]


def _unit_stage(tmp_path, monkeypatch, workers: str | None):
    calls = []

    def fake_run(cmd, *, log, env=None, timeout=None, cwd=None):
        calls.append({"cmd": cmd, "log": log, "env": env, "timeout": timeout})
        return 0, "ok"

    monkeypatch.setattr(run, "OUT", tmp_path)
    monkeypatch.setattr(run, "IDS", tmp_path)
    monkeypatch.setattr(run, "run", fake_run)
    monkeypatch.delenv("REGRESSION_UNIT_TIMEOUT", raising=False)
    monkeypatch.delenv("REGRESSION_DATABASE_URL", raising=False)
    if workers is None:
        monkeypatch.delenv("PYTEST_WORKERS", raising=False)
    else:
        monkeypatch.setenv("PYTEST_WORKERS", workers)
    st = run.Stage("unit")
    run.stage_unit(st)
    return st, calls


def test_the_unit_stage_runs_every_test_file_once_over_the_workers(tmp_path, monkeypatch):
    st, calls = _unit_stage(tmp_path, monkeypatch, "3")
    (call,) = calls
    cmd = call["cmd"]
    assert cmd[cmd.index("-n") + 1] == "3"
    files = [c for c in cmd if c.endswith(".py") and "/tests/" in c]
    assert files == [str(f.relative_to(ROOT)) for f in run._test_files()]
    assert "core/tests/test_url_matrix.py" in files
    # Each worker makes test_<this>_gw<N> from it; the dead-task limit is kept.
    assert call["env"]["DATABASE_URL"] == "postgres://hoa_owner:hoa_owner@localhost:5432/hoa_reg"
    assert call["env"]["SIM_SMOKE"] in ("0", os.environ.get("SIM_SMOKE", "0"))
    assert call["timeout"] == run.DEAD_TASK_SECONDS == 4 * 3600
    assert not [r for r in st.results if r["status"] == "fail"]


def test_one_worker_runs_the_unit_stage_in_one_process(tmp_path, monkeypatch):
    _st, calls = _unit_stage(tmp_path, monkeypatch, "1")
    assert "-n" not in calls[0]["cmd"]


def test_a_bad_worker_count_fails_the_stage_and_runs_nothing(tmp_path, monkeypatch):
    st, calls = _unit_stage(tmp_path, monkeypatch, "lots")
    assert calls == []
    assert [(r["check"], r["status"]) for r in st.results] == [("pytest workers", "fail")]


def test_ci_spreads_each_shard_over_the_runner_cores():
    ci = yaml.safe_load((ROOT / ".github/workflows/ci.yml").read_text())
    job = ci["jobs"]["test-shard"]
    run_line = " ".join(s.get("run", "") for s in job["steps"])
    assert re.search(r'--shard "\$SHARD" -n auto --dist worksteal', run_line)
    assert "test_shards" in job["strategy"]["matrix"]["shard"]  # 2 on GitHub, 1 on the PC


def test_xdist_is_a_pinned_hashed_dev_requirement():
    text = (ROOT / "requirements/dev.txt").read_text()
    block = re.search(
        r"^pytest-xdist==(\d+\.\d+\.\d+) \\\n(\s+--hash=sha256:\w+ \\?\n)+", text, re.M
    )
    assert block, "pytest-xdist must be pinned with hashes in requirements/dev.txt"
    assert re.search(r"^execnet==\S+ \\\n\s+--hash=", text, re.M)


def test_a_shard_is_chosen_first_and_then_shared_by_the_workers(tmp_path):
    """`--shard K/N -n 2`: both workers collect the same shard (conftest.py) and
    share it out, so every test of the shard runs once and no other test runs."""
    nodes = [
        "core/tests/test_ci_shards.py::test_every_item_lands_in_exactly_one_shard",
        "core/tests/test_ci_shards.py::test_shard_option_is_checked",
        "core/tests/test_ci_shards.py::test_ci_runs_every_shard",
    ]
    env = {k: v for k, v in os.environ.items() if not k.startswith("PYTEST_XDIST")}
    env.pop("PYTEST_ADDOPTS", None)
    seen = {}
    for k in (0, 1):
        proc = subprocess.run(  # nosec B603 - fixed command list
            [
                sys.executable,
                "-m",
                "pytest",
                "-p",
                "no:cacheprovider",
                "-n",
                "2",
                "-v",
                "--shard",
                f"{k}/2",
                *nodes,
            ],
            cwd=ROOT,
            env=child_env(env),
            capture_output=True,
            text=True,
            timeout=3 * 3600,
            check=False,
        )
        out = proc.stdout + proc.stderr
        assert proc.returncode == 0, out[-3000:]
        assert re.search(r"\b2 workers\b", out), out[-3000:]
        seen[k] = sorted(set(re.findall(r"PASSED (\S+::\w+)", out)))
    assert seen[0] == sorted([nodes[0], nodes[2]])
    assert seen[1] == [nodes[1]]


def test_the_docs_name_the_command_and_the_variable():
    dev = (ROOT / "docs/claude/development.md").read_text()
    assert "PYTEST_WORKERS" in dev and "-n auto" in dev
    assert Path(ROOT / "docs/decisions.md").read_text().count("Parallel test runs") >= 1
