"""0.60.1: the update agent records a result on every path.

0.60.0 dropped ``RESULT=succeeded`` from the success branch of
infra/poc/portal-agent.sh; under ``set -u`` the agent then stopped before it
recorded the result, so System status stayed "running" and refused every
later install. These tests run that part of the real script under
``set -euo pipefail`` with stand-ins for git, the update script and psql,
and check the recovery of a status left at "running"."""

from __future__ import annotations

import re
import shutil
import subprocess  # nosec B404 - runs the repository's own script text
from pathlib import Path

import pytest

AGENT = Path("infra/poc/portal-agent.sh")
BASH = shutil.which("bash") or "/bin/bash"


def _update_block() -> str:
    """From the update arguments to the line that records the result."""
    text = AGENT.read_text()
    start = text.index("  UPDATE_ARGS=()")
    end = text.index('  psql_run -v result="$RESULT"')
    return text[start:end]


def _run_block(tmp_path, update_ok: bool, tagged: bool) -> dict:
    app = tmp_path / "app"
    (app / "infra/poc").mkdir(parents=True)
    (app / "infra/poc/update-portal.sh").write_text(f"exit {0 if update_ok else 1}\n")
    (app / "VERSION").write_text("0.60.1\n")
    stubs = f"""
set -euo pipefail
APP_DIR={app}
LOG={tmp_path}/update.log
BRANCH=main
COMPOSE=(true)
check() {{ :; }}
g() {{
  case "$1" in
    rev-parse) echo abc1234 ;;
    describe) {"echo v0.60.1" if tagged else "return 1"} ;;
  esac
}}
"""
    script = stubs + _update_block() + 'printf "%s\\n%s\\n" "$RESULT" "$MESSAGE"\n'
    done = subprocess.run(  # noqa: S603  # nosec B603
        [BASH, "-c", script], capture_output=True, text=True, timeout=60, check=False
    )
    assert done.returncode == 0, done.stderr
    result, message = done.stdout.strip().splitlines()
    return {"result": result, "message": message}


@pytest.mark.parametrize("tagged", [True, False])
def test_a_successful_update_records_succeeded_with_the_version(tmp_path, tagged):
    out = _run_block(tmp_path, update_ok=True, tagged=tagged)
    assert out["result"] == "succeeded"
    if tagged:
        assert out["message"] == "Running v0.60.1 (abc1234)"
    else:
        assert out["message"] == "Running 0.60.1 pre-release (abc1234)"


def test_a_failed_update_records_failed(tmp_path):
    out = _run_block(tmp_path, update_ok=False, tagged=True)
    assert out["result"] == "failed"
    assert out["message"].startswith("See ")


def test_result_is_set_before_the_update_runs():
    block = _update_block()
    assert block.index("RESULT=failed") < block.index("update-portal.sh")


def test_a_status_left_running_is_recovered_by_the_next_run():
    """The agent holds its lock for the whole update, so a run that finds
    "running" knows the previous run stopped without a result: it records
    failed with the version now running, and the next install can start."""
    text = AGENT.read_text()
    branch = re.search(r'if \[ "\$STATE" = "running" \]; then(.*?)\nelif ', text, re.S)
    assert branch, "the agent must handle a status left at running"
    body = branch.group(1)
    assert "SET state = 'failed'" in body and "AND state = 'running'" in body
    assert "did not record its result" in body and "record_host_tasks" in body
    assert text.index('if [ "$STATE" = "running" ]') < text.index('elif [ "$STATE" = "requested" ]')
    assert "flock -n 9 || exit 0" in text  # the lock that makes "running" stale


def test_the_agent_parses():
    done = subprocess.run(  # noqa: S603  # nosec B603
        [BASH, "-n", str(AGENT)], capture_output=True, text=True, timeout=30, check=False
    )
    assert done.returncode == 0, done.stderr
