"""The mutation check on Bruce (owner 2026-12-08): .github/workflows/mutation.yml
is manual only, on CI's runner choice, with no limit under 3 hours, least
permissions, pinned actions, and the job summary and report artifact; its
database set-up is CI's own (.github/scripts/test_database.sh, kept the same
as ci.yml's "Throwaway database" step)."""

from __future__ import annotations

import re
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]
WORKFLOW = ROOT / ".github" / "workflows" / "mutation.yml"
SETUP = ROOT / ".github" / "scripts" / "test_database.sh"


def _wf():
    return yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))


def _triggers(wf):
    return wf[True] if True in wf else wf["on"]  # YAML 1.1 reads "on" as True


def test_the_workflow_exists_and_is_dispatch_only():
    triggers = _triggers(_wf())
    assert set(triggers) == {"workflow_dispatch"}, triggers
    inputs = triggers["workflow_dispatch"]["inputs"]
    assert inputs["functions"]["default"] == ""
    assert inputs["side_effects"]["type"] == "boolean"
    assert inputs["side_effects"]["default"] is False


def test_no_timeout_under_three_hours_and_least_permissions():
    wf = _wf()
    assert wf["permissions"] == {"contents": "read"}
    for name, job in wf["jobs"].items():
        assert job.get("timeout-minutes", 360) >= 180, name
        assert "permissions" not in job, name


def test_it_runs_where_ci_tests_run_and_on_githubs_runner_off_main():
    runs_on = _wf()["jobs"]["mutate"]["runs-on"]
    assert '"self-hosted","hoa-local"' in runs_on and "refs/heads/main" in runs_on
    assert "vars.LOCAL_RUNNER != 'off'" in runs_on and "ubuntu-24.04" in runs_on


def test_actions_are_pinned_by_commit_with_a_version_comment():
    for line in WORKFLOW.read_text(encoding="utf-8").splitlines():
        if re.match(r"\s*(- )?uses:", line):
            assert re.search(r"@[0-9a-f]{40}\s+# v\d", line), line.strip()


def test_inputs_reach_the_command_only_through_the_environment():
    steps = _wf()["jobs"]["mutate"]["steps"]
    check = next(s for s in steps if s.get("name") == "Mutation check")
    assert "${{" not in check["run"]
    assert "regression.scenarios.mutate" in check["run"] and "--no-side-effects" in check["run"]


def test_summary_and_report_are_published_even_when_mutants_survive():
    steps = _wf()["jobs"]["mutate"]["steps"]
    summary = next(s for s in steps if s.get("name") == "Summary")
    assert summary["if"] == "always()"
    assert "mutation-summary.md" in summary["run"] and "GITHUB_STEP_SUMMARY" in summary["run"]
    upload = next(s for s in steps if "actions/upload-artifact" in s.get("uses", ""))
    assert upload["if"] == "always()"
    assert "regression/out/mutation-report.json" in upload["with"]["path"]


def test_the_database_set_up_is_cis_own():
    """0.85.0: both workflows run the one script (the database in memory), each
    with its own container name and port, and remove the container at the end."""
    ci = yaml.safe_load((ROOT / ".github/workflows/ci.yml").read_text(encoding="utf-8"))
    ci_step = next(
        s for s in ci["jobs"]["test-shard"]["steps"] if "test_database.sh" in s.get("run", "")
    )
    job = _wf()["jobs"]["mutate"]
    step = next(s for s in job["steps"] if "test_database.sh" in s.get("run", ""))
    assert step["run"] == ci_step["run"] == "bash .github/scripts/test_database.sh"
    assert step["env"]["PG_IMAGE"] == ci_step["env"]["PG_IMAGE"]
    assert step["env"]["PG_NAME"] != ci_step["env"]["PG_NAME"]
    assert job["env"]["PGPORT"] == "55434" and "services" not in job
    cleanup = next(s for s in job["steps"] if s.get("name") == "Remove the throwaway database")
    assert cleanup["if"] == "always()" and step["env"]["PG_NAME"] in cleanup["run"]
    # 0.85.0 review (finding 7): each run's container has its own name.
    for s in (step, ci_step):
        assert s["env"]["PG_NAME"].endswith("-${{ github.run_id }}"), s["env"]["PG_NAME"]
    script = SETUP.read_text(encoding="utf-8")
    assert "bash docker/postgres/init-roles.sh" in script


def test_the_check_is_documented_with_how_to_run_it_on_bruce():
    for rel in ("regression/scenarios/README.md", "docs/claude/development.md"):
        text = (ROOT / rel).read_text(encoding="utf-8")
        assert "How to run it on Bruce" in text and "mutation" in text, rel
