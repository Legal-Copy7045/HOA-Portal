"""Task #91 (0.65.0): an update decides "nothing to do", and the agent records
"Update installed", only when the running web container reports the version.

An interrupted update had left the checkout at v0.63.0 while web still served
0.62.0; update-portal.sh then said "Already at ... Nothing to do" and the agent
recorded "Update installed: Running v0.63.0". These tests run the lib.sh
helpers against a real git repository with a stand-in for docker compose, and
the update script's decision block with stand-ins for its helpers."""

from __future__ import annotations

import shutil
import subprocess  # nosec B404 - runs the repository's own script text
from pathlib import Path

import pytest

from core.child_env import child_env

POC = Path("infra/poc")
BASH = shutil.which("bash") or "/bin/bash"
GIT = shutil.which("git")

pytestmark = pytest.mark.skipif(GIT is None, reason="git not installed")


def _git(repo: Path, *args: str) -> str:
    done = subprocess.run(  # noqa: S603  # nosec B603
        [GIT, "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@example.test", *args],
        capture_output=True,
        text=True,
        check=True,
    )
    return done.stdout.strip()


@pytest.fixture
def repo(tmp_path) -> dict[str, str]:
    """c1 (code), c2 (documentation only), c3 (code), each tagged."""
    path = tmp_path / "repo"
    path.mkdir()
    _git(path, "init", "-q", "-b", "main")
    commits = {}
    for name, file in (("c1", "app.py"), ("c2", "docs/notes.md"), ("c3", "app.py")):
        target = path / file
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(f"{name}\n")
        _git(path, "add", "-A")
        _git(path, "commit", "-q", "-m", name)
        commits[name] = _git(path, "rev-parse", "HEAD")
    _git(path, "tag", "v0.62.0", commits["c1"])
    _git(path, "tag", "v0.63.0", commits["c3"])
    return {"path": str(path), **commits}


def _lib(repo: dict[str, str], running: str, snippet: str) -> subprocess.CompletedProcess:
    script = f"""
set -euo pipefail
source infra/poc/lib.sh
fake_compose() {{ [ -n "$RUNNING" ] && printf '%s\\n' "$RUNNING"; }}
COMPOSE=(fake_compose)
g() {{ git -C {repo["path"]} "$@"; }}
{snippet}
"""
    return subprocess.run(  # noqa: S603  # nosec B603
        [BASH, "-c", script],
        capture_output=True,
        text=True,
        timeout=3 * 3600,
        check=False,
        env=child_env({"PATH": "/usr/bin:/bin", "RUNNING": running, "UPDATE_POLL_SECONDS": "0"}),
    )


@pytest.mark.parametrize(
    ("running", "target", "current"),
    [
        ("c3", "c3", True),  # the same version
        ("c1", "c3", False),  # the stopped update: code at c3, web on c1
        ("c2", "c3", False),
        ("c1", "c2", True),  # only documentation differs: no restart needed
        ("", "c3", False),  # web not running
        ("dev", "c3", False),  # a local build that does not say
        ("deadbeefdeadbeef", "c3", False),  # a commit this checkout does not know
        ("c3", "c1", False),  # newer than the target is not the target
    ],
)
def test_running_is_current_asks_the_web_container(repo, running, target, current):
    value = repo[running][:7] if running in repo else running
    done = _lib(repo, value, f"running_is_current {repo[target]}")
    assert (done.returncode == 0) is current, done.stderr


def test_running_label_names_the_release_or_the_commit(repo):
    assert _lib(repo, repo["c1"][:7], "running_label").stdout.strip() == (
        f"v0.62.0 ({repo['c1'][:7]})"
    )
    assert _lib(repo, repo["c2"][:7], "running_label").stdout.strip() == f"commit {repo['c2'][:7]}"
    assert _lib(repo, "", "running_label").stdout.strip() == "a version it could not read"


def test_running_commit_keeps_hex_only(repo):
    done = _lib(repo, "ab12cd3; rm -rf /", "running_commit")
    assert done.stdout.strip() == "ab12cd3f"


def test_wait_running_current_gives_up_after_its_time(repo):
    stale = _lib(repo, repo["c1"][:7], f"wait_running_current {repo['c3']} 0")
    assert stale.returncode == 1
    fresh = _lib(repo, repo["c3"][:7], f"wait_running_current {repo['c3']} 0")
    assert fresh.returncode == 0


# --- update-portal.sh's decision ----------------------------------------------------------


def _decision_block() -> str:
    text = (POC / "update-portal.sh").read_text()
    start = text.index('if [ "$OLD" = "$NEW" ]; then')
    end = text.index("START=$(date +%s)")
    return text[start:end]


def _decide(
    *, same: bool, current: bool, force: int = 0, down: str = ""
) -> subprocess.CompletedProcess:
    script = f"""
set -euo pipefail
DOCS_ONLY_RE='^(docs/)'
OLD=abc1234; NEW={"abc1234" if same else "def5678"}; LABEL="release v0.63.0"; FORCE={force}
running_is_current() {{ {"return 0" if current else "return 1"}; }}
running_label() {{ echo "v0.62.0 (0ld1234)"; }}
portal_services_down() {{ printf '%s' "{down}"; }}
g() {{ case "$1" in diff) echo app.py ;; *) : ;; esac; }}
{_decision_block()}
echo REBUILD
"""
    return subprocess.run(  # noqa: S603  # nosec B603
        [BASH, "-c", script], capture_output=True, text=True, timeout=3 * 3600, check=False
    )


def test_nothing_to_do_only_when_the_running_portal_is_the_target_too():
    done = _decide(same=True, current=True)
    assert done.returncode == 0 and "Nothing to do." in done.stdout
    assert "REBUILD" not in done.stdout


def test_a_worker_that_is_down_is_something_to_do():
    """CodeRabbit sweep: web alone being current never meant the update worked."""
    done = _decide(same=True, current=True, down="worker")
    assert "not every service is running (worker)" in done.stdout
    assert done.stdout.strip().endswith("REBUILD") and "Nothing to do" not in done.stdout


def test_a_checkout_already_at_the_target_rebuilds_when_web_is_older():
    done = _decide(same=True, current=False)
    assert done.returncode == 0, done.stderr
    assert "Nothing to do" not in done.stdout
    assert "running v0.62.0 (0ld1234), not abc1234" in done.stdout
    assert done.stdout.strip().endswith("REBUILD")


def test_force_still_rebuilds():
    assert _decide(same=True, current=True, force=1).stdout.strip().endswith("REBUILD")


def test_the_update_checks_the_running_version_after_starting():
    text = (POC / "update-portal.sh").read_text()
    after = text[text.index('bash "$APP_DIR/infra/poc/start-portal.sh"') :]
    assert 'wait_running_current HEAD "${UPDATE_VERIFY_SECONDS:-180}"' in after
    assert "exit 3" in after
    assert after.index("wait_running_current") < after.index('echo "Done: the portal is running')
    # The documentation-only shortcut also asks what is running.
    assert 'running_is_current "$NEW"' in text


def test_the_agent_reads_what_web_runs_for_status_and_recovery():
    agent = (POC / "portal-agent.sh").read_text()
    check = agent[agent.index("check() {") : agent.index("soak_refusal() {")]
    assert "running_is_current HEAD" in check and "running_commit" in check
    recovery = agent[agent.index('if [ "$STATE" = "running" ]') :]
    recovery = recovery[: recovery.index('elif [ "$STATE" = "requested" ]')]
    assert 'NOW="$(running_label)"' in recovery
