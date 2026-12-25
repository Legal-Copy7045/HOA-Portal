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

from core.child_env import child_env

AGENT = Path("infra/poc/portal-agent.sh")
BASH = shutil.which("bash") or "/bin/bash"


def _update_block() -> str:
    """From the update arguments to the line that records the result."""
    text = AGENT.read_text()
    start = text.index("  UPDATE_ARGS=()")
    end = text.index('  psql_run -v result="$RESULT"')
    return text[start:end]


def _run_block(
    tmp_path,
    update_ok: bool,
    tagged: bool,
    *,
    running_ok: bool = True,
    rc: int | None = None,
    reason: str = "",
) -> dict:
    app = tmp_path / "app"
    (app / "infra/poc").mkdir(parents=True)
    code = rc if rc is not None else (0 if update_ok else 1)
    say = f"echo 'REASON: {reason}'\n" if reason else ""
    (app / "infra/poc/update-portal.sh").write_text(f"{say}exit {code}\n")
    (app / "VERSION").write_text("0.60.1\n")
    stubs = f"""
set -euo pipefail
source infra/poc/lib.sh
APP_DIR={app}
LOG={tmp_path}/update.log
BRANCH=main
COMPOSE=(true)
check() {{ :; }}
running_is_current() {{ {"return 0" if running_ok else "return 1"}; }}
running_label() {{ echo "v0.62.0 (0ld1234)"; }}
g() {{
  case "$1" in
    rev-parse) echo abc1234 ;;
    describe) {"echo v0.60.1" if tagged else "return 1"} ;;
  esac
}}
"""
    script = stubs + _update_block() + 'printf "%s\\n%s\\n" "$RESULT" "$MESSAGE"\n'
    done = subprocess.run(  # noqa: S603  # nosec B603
        [BASH, "-c", script],
        capture_output=True,
        text=True,
        timeout=3 * 3600,
        check=False,
        env=child_env(
            {"PATH": "/usr/bin:/bin", "UPDATE_CONFIRM_SECONDS": "0", "UPDATE_POLL_SECONDS": "0"}
        ),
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
    # 0.80.0: plain words and where to look, never the log's path (D117).
    assert out["message"].startswith("Not installed: the update stopped before it finished.")
    assert "/var/log" not in out["message"] and "Show the last update log" in out["message"]


@pytest.mark.parametrize(("rc", "reason"), [(0, ""), (3, "not-running-new")])
def test_an_update_whose_portal_still_runs_the_old_version_records_failed(tmp_path, rc, reason):
    """Task #91: the checkout reached v0.60.1 but web still served v0.62.0's
    predecessor; the agent recorded "Update installed". Now success needs the
    running web container to report the version, and the message says plainly
    what is running."""
    out = _run_block(tmp_path, update_ok=True, tagged=True, running_ok=False, rc=rc, reason=reason)
    assert out["result"] == "failed"
    assert out["message"].startswith("Not installed: after the update the portal is still running")
    assert "v0.62.0 (0ld1234)" in out["message"] and "v0.60.1 (abc1234)" in out["message"]
    # D117: no script or OS command in what the portal shows.
    assert ".sh" not in out["message"] and "sudo" not in out["message"]


def test_an_update_that_waited_for_another_stays_requested(tmp_path):
    """Catch-up 0.179.4: nothing was tried, so it is neither failed nor marked tried."""
    out = _run_block(tmp_path, update_ok=False, tagged=True, rc=16, reason="update-running")
    assert out["result"] == "requested" and out["message"].startswith("Waiting: another update")
    text = AGENT.read_text()
    early, late = text.split("UPDATE_RC=$?", 1)
    assert early.index("SELECT auto_install_commit") < early.index("auto_install_commit = latest")
    assert late.index('TRIED="${TRIED_BEFORE:-}"') < late.index(
        "SET auto_install_commit = :'tried'"
    )
    timeline = text[text.index("# The incident timeline (D74)") :]
    assert timeline.index('if [ "$RESULT" != requested ]') < timeline.index("INSERT INTO")


def test_update_installed_is_written_only_on_verified_success():
    text = AGENT.read_text()
    block = _update_block()
    assert "wait_running_current HEAD" in block
    assert block.index('[ "$UPDATE_RC" -eq 0 ] && wait_running_current HEAD') < block.index(
        "RESULT=succeeded"
    )
    timeline = text[text.index("# The incident timeline (D74)") :]
    assert 'if [ "$RESULT" = succeeded ]; then TL_STATE=info; TL_TEXT="Update installed' in timeline
    assert "/var/log" not in timeline.split("\n  # The requester", 1)[0]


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
        [BASH, "-n", str(AGENT)], capture_output=True, text=True, timeout=3 * 3600, check=False
    )
    assert done.returncode == 0, done.stderr
