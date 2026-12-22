"""The weekly whole-suite run's list (D-WALK-LOWS, owner 2026-12-16: "if we're scanning each
release, let's just do it weekly"): ci.yml's Sunday run on main names its failing tests in one
notice (regression/weekly_tests.py) for the next release to fix."""

import importlib.util
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]


def _script():
    spec = importlib.util.spec_from_file_location(
        "weekly_tests_script", ROOT / "regression" / "weekly_tests.py"
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


weekly_tests = _script()


def test_the_whole_suite_runs_weekly_and_posts_its_notice():
    # The "Weekly tests notice" step shipped in 0.126.0, the first release after 0.120.2 to
    # change workflows (owner 2026-12-16): only on the schedule, after pytest.
    ci = yaml.safe_load((ROOT / ".github" / "workflows" / "ci.yml").read_text())
    on = ci.get("on") or ci.get(True)
    assert on["schedule"] == [{"cron": "17 3 * * 0"}]  # Sundays, unchanged
    assert not (ROOT / ".github" / "workflows" / "nightly-tests.yml").exists()
    steps = ci["jobs"]["test-shard"]["steps"]
    names = [s.get("name") for s in steps]
    notice = steps[names.index("Weekly tests notice")]
    assert names.index("pytest") < names.index("Weekly tests notice") < names.index("Test summary")
    assert notice["if"] == "always() && github.event_name == 'schedule'"
    assert "regression/weekly_tests.py pytest-output.txt" in notice["run"]  # one run (D-CI-HALF)


def test_the_list_names_failing_tests_by_id_only():
    text = (
        "lots of output\n"
        "=== short test summary info ===\n"
        "FAILED arc/tests/test_x.py::test_a - AssertionError: Morgan's page text\n"
        "ERROR core/tests/test_y.py::test_b - RuntimeError: 100% broken\n"
        "FAILED arc/tests/test_x.py::test_a - AssertionError: again\n"
        "=== 2 failed, 26000 passed in 3000.00s ===\n"
    )
    assert weekly_tests.failing(text) == [
        "FAILED arc/tests/test_x.py::test_a",
        "ERROR core/tests/test_y.py::test_b",
    ]
    notice, summary = weekly_tests.report(text)
    assert notice.startswith("::notice title=Weekly tests: 2 failing::")
    assert "Morgan" not in notice and "broken" not in notice and "%0A" in notice
    assert summary[0] == "### Weekly tests: 2 failing"


def test_a_clean_week_and_a_week_that_did_not_run():
    notice, _ = weekly_tests.report("=== 26000 passed in 3000.00s ===\n")
    assert notice == "::notice title=Weekly tests: all passed::26000 passed in 3000.00s"
    notice, _ = weekly_tests.report("")
    assert notice.startswith("::notice title=Weekly tests: no result::")


def test_the_affected_tests_output_is_read_when_the_full_run_never_started(tmp_path, capsys):
    affected = tmp_path / "affected-output.txt"
    affected.write_text("short test summary info\nFAILED a/tests/test_z.py::test_q - x\n")
    assert weekly_tests.main([str(tmp_path / "pytest-output.txt"), str(affected)]) == 0
    assert "Weekly tests: 1 failing::FAILED a/tests/test_z.py::test_q" in capsys.readouterr().out


def test_a_long_list_is_cut(tmp_path, monkeypatch, capsys):
    lines = "\n".join(f"FAILED a/tests/test_z.py::test_{n}" for n in range(80))
    out = tmp_path / "pytest-output.txt"
    out.write_text(f"short test summary info\n{lines}\n", encoding="utf-8")
    summary = tmp_path / "summary.md"
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(summary))
    assert weekly_tests.main([str(out)]) == 0
    printed = capsys.readouterr().out
    assert printed.count("%0A") == weekly_tests.LIMIT and "and 20 more" in printed
    assert "### Weekly tests: 80 failing" in summary.read_text(encoding="utf-8")


def test_documented_in_the_development_rules():
    dev = (ROOT / "docs" / "claude" / "development.md").read_text()
    assert "weekly_tests.py" in dev and "Weekly tests" in dev
