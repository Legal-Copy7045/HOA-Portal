"""The suite runs on the owner's PC (D160): a self-hosted runner labelled
hoa-local takes the test job for this repository's own branches and the
weekly and manual runs, as one job over every core; a fork's pull request,
Dependabot's, or LOCAL_RUNNER=off goes to GitHub's runners in two shards.
The where-step is run here with bash for each case. No database needed."""

from __future__ import annotations

import json
import shutil
import subprocess  # nosec B404 - runs the workflow's own step with bash
from pathlib import Path

import pytest
import yaml

CI = Path(".github/workflows/ci.yml")
BASH = shutil.which("bash")
LOCAL = ["self-hosted", "hoa-local"]


def _ci() -> dict:
    return yaml.safe_load(CI.read_text())


def _where_step() -> dict:
    return next(s for s in _ci()["jobs"]["changes"]["steps"] if s.get("id") == "where")


def where(*, own_branch: bool, local_runner: str, author: str = "a-maintainer") -> dict:
    """The where-step's outputs for one case, as the later jobs read them."""
    if BASH is None:
        pytest.skip("bash not installed")
    import tempfile

    with tempfile.TemporaryDirectory() as tmp:
        out = Path(tmp) / "out"
        out.write_text("")
        subprocess.run(  # noqa: S603  # nosec B603
            [BASH, "-e", "-c", _where_step()["run"]],
            env={
                "PATH": "/usr/bin:/bin",
                "GITHUB_OUTPUT": str(out),
                "OWN_BRANCH": "true" if own_branch else "false",
                "AUTHOR": author,
                "LOCAL_RUNNER": local_runner,
            },
            check=True,
            capture_output=True,
            text=True,
            timeout=30,
        )
        lines = dict(line.split("=", 1) for line in out.read_text().splitlines() if line)
    return {key: json.loads(value) for key, value in lines.items()}


def test_own_branches_and_scheduled_runs_use_the_pc_as_one_job():
    for setting in ("", "on", "anything"):
        got = where(own_branch=True, local_runner=setting)
        assert got == {"test_runner": LOCAL, "test_shards": ["0/1"]}


@pytest.mark.parametrize(
    ("own_branch", "local_runner", "author"),
    [
        (False, "", "someone-else"),  # a fork's pull request: never the PC
        (False, "on", "someone-else"),
        (True, "off", "a-maintainer"),  # the owner's off-switch
        (True, "OFF", "a-maintainer"),
        (True, "", "dependabot[bot]"),  # new package versions never run on the PC
    ],
)
def test_forks_dependabot_and_the_off_switch_use_github_in_two_shards(
    own_branch, local_runner, author
):
    got = where(own_branch=own_branch, local_runner=local_runner, author=author)
    assert got == {"test_runner": "ubuntu-24.04", "test_shards": ["0/2", "1/2"]}


def test_the_step_reads_the_event_not_the_branch_name():
    env = _where_step()["env"]
    assert env["OWN_BRANCH"] == (
        "${{ github.event_name != 'pull_request' || "
        "github.event.pull_request.head.repo.full_name == github.repository }}"
    )
    assert env["AUTHOR"] == "${{ github.event.pull_request.user.login }}"
    assert env["LOCAL_RUNNER"] == "${{ vars.LOCAL_RUNNER }}"
    # Values reach the script only through the environment, never pasted into it.
    assert "${{" not in _where_step()["run"]


def test_the_test_job_runs_where_the_step_said_and_the_rest_stays_on_github():
    ci = _ci()
    jobs = ci["jobs"]
    outputs = jobs["changes"]["outputs"]
    assert outputs["test_runner"] == "${{ steps.where.outputs.test_runner }}"
    assert outputs["test_shards"] == "${{ steps.where.outputs.test_shards }}"
    job = jobs["test-shard"]
    assert job["runs-on"] == "${{ fromJSON(needs.changes.outputs.test_runner) }}"
    shards = "${{ fromJSON(needs.changes.outputs.test_shards) }}"
    assert job["strategy"]["matrix"]["shard"] == shards
    assert job["strategy"]["fail-fast"] is False
    # Only the test job may go to the PC; summaries, image, pages and the gate stay on GitHub.
    for name, other in jobs.items():
        if name != "test-shard" and "runs-on" in other:
            assert other["runs-on"] == "ubuntu-24.04", name
    # No job widens permissions for this (the release job alone writes).
    assert ci["permissions"] == {"contents": "read"}
    assert "permissions" not in job


def test_the_pc_job_keeps_postgres_on_loopback_and_off_the_usual_port():
    job = _ci()["jobs"]["test-shard"]
    assert job["services"]["postgres"]["ports"] == ["127.0.0.1:55432:5432"]
    assert job["env"]["PGPORT"] == "55432"
    assert job["env"]["DATABASE_URL"].endswith("@localhost:55432/hoa")
    migrations = next(s for s in job["steps"] if s.get("name") == "Missing migrations")
    assert migrations["if"] == "startsWith(matrix.shard, '0/')"  # once per run, either runner


def test_the_owner_and_developer_docs_explain_the_runner():
    manual = Path("docs/manual/sysadmin-setup.md").read_text()
    for words in ("LOCAL_RUNNER", "hoa-local", "Require approval for all external contributors"):
        assert words in manual, words
    dev = Path("docs/claude/development.md").read_text()
    assert "LOCAL_RUNNER" in dev and "hoa-local" in dev and "template" in dev
    decision = Path("docs/decisions.md").read_text().split("## D160.", 1)[1]
    assert "LOCAL_RUNNER" in decision and "fork" in decision
