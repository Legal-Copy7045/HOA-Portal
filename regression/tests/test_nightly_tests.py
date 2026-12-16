"""The nightly test run (D-WALK-LOWS, owner 2026-12-16: "can a full test run overnight with the
walk, so that any failures are reported and fixed"): the workflow
(.github/workflows/nightly-tests.yml) and its list (.github/scripts/nightly_tests.py)."""

import importlib.util
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]
WORKFLOW = ROOT / ".github" / "workflows" / "nightly-tests.yml"


def _script():
    spec = importlib.util.spec_from_file_location(
        "nightly_tests_script", ROOT / ".github" / "scripts" / "nightly_tests.py"
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


nightly_tests = _script()


def _wf():
    return yaml.safe_load(WORKFLOW.read_text())


def test_started_by_hand_on_main_only_on_the_pcs_test_runner():
    """Never on pull requests or pushes, never on GitHub's runners (minutes are limited), main
    only, and not while LOCAL_RUNNER is off."""
    wf = _wf()
    on = wf.get("on") or wf.get(True)
    assert set(on) == {"workflow_dispatch"} and not on["workflow_dispatch"]
    assert wf["permissions"] == {"contents": "read"}
    assert wf["concurrency"] == {"group": "nightly-tests", "cancel-in-progress": False}
    assert set(wf["jobs"]) == {"tests"}
    job = wf["jobs"]["tests"]
    assert job["runs-on"] == ["self-hosted", "hoa-local"]
    assert "github.ref == 'refs/heads/main'" in job["if"]
    assert "vars.LOCAL_RUNNER != 'off'" in job["if"]
    assert "legal-copy7045/hoa-portal" in job["if"]
    assert job["timeout-minutes"] >= 180
    checkout = job["steps"][0]
    assert checkout["with"] == {"ref": "refs/heads/main", "persist-credentials": False}
    text = WORKFLOW.read_text()
    assert "pull_request" not in text.split("\non:", 1)[1]


def test_runs_the_whole_suite_like_a_readiness_run():
    job = _wf()["jobs"]["tests"]
    env = job["env"]
    assert env["HOA_TEST_SHUFFLE_SEED"] == "random" and env["HOA_TEST_DB_TEMPLATE"] == "0"
    assert env["SIM_SMOKE"] == "0"
    runs = [s.get("run", "") for s in job["steps"]]
    pytest_run = next(r for r in runs if "pytest " in r)
    assert "--shard" not in pytest_run and "-n auto" in pytest_run and "@" not in pytest_run
    assert "HOA_TEST_PASSED_IN" not in WORKFLOW.read_text()  # every test runs
    remove = next(s for s in job["steps"] if s.get("name") == "Remove the throwaway database")
    notice = next(s for s in job["steps"] if s.get("name") == "Nightly tests notice")
    assert remove["if"] == "always()" and notice["if"] == "always()"
    assert "nightly_tests.py" in notice["run"]


def test_the_list_names_failing_tests_by_id_only():
    text = (
        "lots of output\n"
        "=== short test summary info ===\n"
        "FAILED arc/tests/test_x.py::test_a - AssertionError: Morgan's page text\n"
        "ERROR core/tests/test_y.py::test_b - RuntimeError: 100% broken\n"
        "FAILED arc/tests/test_x.py::test_a - AssertionError: again\n"
        "=== 2 failed, 26000 passed in 3000.00s ===\n"
    )
    assert nightly_tests.failing(text) == [
        "FAILED arc/tests/test_x.py::test_a",
        "ERROR core/tests/test_y.py::test_b",
    ]
    notice, summary = nightly_tests.report(text)
    assert notice.startswith("::notice title=Nightly tests: 2 failing::")
    assert "Morgan" not in notice and "broken" not in notice and "%0A" in notice
    assert summary[0] == "### Nightly tests: 2 failing"


def test_a_clean_night_and_a_night_that_did_not_run():
    notice, _ = nightly_tests.report("=== 26000 passed in 3000.00s ===\n")
    assert notice == "::notice title=Nightly tests: all passed::26000 passed in 3000.00s"
    notice, _ = nightly_tests.report("")
    assert notice.startswith("::notice title=Nightly tests: no result::")


def test_a_long_list_is_cut(tmp_path, monkeypatch, capsys):
    lines = "\n".join(f"FAILED a/tests/test_z.py::test_{n}" for n in range(80))
    out = tmp_path / "pytest-output.txt"
    out.write_text(f"short test summary info\n{lines}\n", encoding="utf-8")
    summary = tmp_path / "summary.md"
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(summary))
    assert nightly_tests.main([str(out)]) == 0
    printed = capsys.readouterr().out
    assert printed.count("%0A") == nightly_tests.LIMIT and "and 20 more" in printed
    assert "### Nightly tests: 80 failing" in summary.read_text(encoding="utf-8")


def test_documented_for_the_owner_and_in_the_development_rules():
    dev = (ROOT / "docs" / "claude" / "development.md").read_text()
    assert "nightly-tests.yml" in dev
    manual = (ROOT / "docs" / "manual" / "sysadmin-setup.md").read_text()
    assert "nightly-tests.yml" in manual
