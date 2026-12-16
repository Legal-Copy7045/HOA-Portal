"""The readiness run (regression/readiness.py, First-pass quality 2): CI's two
shards in CI's order and one shuffled whole-suite run, with a printed seed."""

from __future__ import annotations

from pathlib import Path

from regression import gate, readiness


def test_the_plan_is_cis_two_shards_then_one_shuffled_run():
    runs = readiness.plan("", 4711, 3)
    assert [name for name, _ in runs] == ["shard 0/2", "shard 1/2", "shuffled (seed 4711)"]
    for _name, args in runs:
        assert args[args.index("-n") + 1] == "3" and "worksteal" in args
    assert runs[0][1][-2:] == ["--shard", "0/2"] and "--shuffle-seed" not in runs[0][1]
    assert runs[2][1][-2:] == ["--shuffle-seed", "4711"] and "--shard" not in runs[2][1]


def test_only_and_one_worker():
    assert [n for n, _ in readiness.plan("shuffle", 7, 1)] == ["shuffled (seed 7)"]
    assert "-n" not in readiness.plan("shuffle", 7, 1)[0][1]
    assert len(readiness.plan("shards", 7, 2)) == 2


def test_a_new_seed_each_run_and_the_database_is_its_own(monkeypatch):
    assert len({readiness.new_seed() for _ in range(5)}) > 1
    monkeypatch.delenv("DATABASE_URL", raising=False)
    # The weekly CI run sets SIM_SMOKE=1 (a red weekly run since 2026-11-29): readiness keeps a
    # value already set and only defaults to 0.
    monkeypatch.delenv("SIM_SMOKE", raising=False)
    monkeypatch.setenv("REGRESSION_DATABASE_URL", "postgres://u:p@localhost:5432/x")
    env = readiness.environment()
    assert env["DATABASE_URL"].endswith("/x_ready") and env["SIM_SMOKE"] == "0"


def test_the_summary_and_failures_are_read_from_pytests_output():
    text = (
        "....F\n"
        "FAILED a/tests/test_x.py::test_y - AssertionError\n"
        "ERROR b/tests/test_z.py::test_w\n"
        "==== 1 failed, 4 passed, 1 error in 12.34s ====\n"
        "shuffle: seed 9\n"
    )
    assert readiness.summary_line(text) == "1 failed, 4 passed, 1 error in 12.34s"
    assert readiness.failures(text) == [
        "FAILED a/tests/test_x.py::test_y - AssertionError",
        "ERROR b/tests/test_z.py::test_w",
    ]


def test_run_py_offers_readiness_and_the_gate_runs_on_the_kept_template():
    text = (Path(gate.HERE) / "run.py").read_text()
    assert '"readiness"' in text and "readiness.main" in text
    assert gate.worker_args(1) == []
    assert gate.worker_args(3) == ["-n", "3", "--dist", "worksteal"]


def test_the_gate_has_the_late_failing_guards():
    """First-pass quality 5: every whole-project guard that failed late in
    0.86.0 to 0.88.0 runs in the gate."""
    for guard in (
        "core/tests/test_us_english.py",
        "comms/tests/test_email_inventory.py",
        "regression/scenarios/test_catalogue_guard.py",
        "core/tests/test_rule_guard.py",
        "core/tests/test_keep_config.py",
        "core/tests/test_maskcopy.py",
        "core/tests/test_query_budget.py",
        "core/tests/test_board_activity.py::test_the_page_stays_within_its_query_budget",
        "core/tests/test_host_tasks_agent.py",
        "core/tests/test_frozen_dates.py",
    ):
        assert guard in gate.GATE_TESTS, guard


def test_every_run_names_its_failures_errors_and_skips():
    # 0.91.0 integration: the shuffled run reported "3 skipped" without names.
    for _name, args in readiness.plan("", 7, 2):
        assert "-rfEs" in args
