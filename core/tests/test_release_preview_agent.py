"""Use preview (D198) on the server side, against real git repositories with
stand-ins for docker, sudo and the rebuild:

* update-portal.sh --preview-tag installs only a preview/<version>-<n> tag
  that exists on GitHub (here a local "origin") and is on a claude/integ-*
  branch there, on the local branch "preview"; it refuses the production
  stage, a branch name, another shape, a tag elsewhere and a moved tag;
* the plain update afterwards goes back to the newest release, when the
  preview is newer than the release and when the two have diverged;
* the agent's check records the newest preview that checks out (never one on
  another branch, never on the production stage) and the preview that runs,
  and keeps the release check working while a preview runs;
* the server-task allowlist passes a checked tag and commit, and refuses the
  production stage and anything else."""

from __future__ import annotations

import json
import os
import shutil
import subprocess  # nosec B404 - runs the repository's own scripts
from pathlib import Path

import pytest

from core.tests.script_env import script_env

POC = Path("infra/poc")
ROOT = Path(__file__).resolve().parents[2]
BASH = shutil.which("bash") or "/bin/bash"
GIT = shutil.which("git")
AGENT = (POC / "portal-agent.sh").read_text()
TASKS = (POC / "host-tasks.sh").read_text()
UPDATE = (POC / "update-portal.sh").read_text()

needs_git = pytest.mark.skipif(GIT is None, reason="git not installed")


def _git(repo: Path, *args: str) -> str:
    done = subprocess.run(  # noqa: S603  # nosec B603
        [GIT, "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@example.test", *args],
        capture_output=True,
        text=True,
        check=True,
    )
    return done.stdout.strip()


def _commit(repo: Path, files: dict[str, str], message: str) -> str:
    for name, text in files.items():
        path = repo / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", message)
    return _git(repo, "rev-parse", "HEAD")


def _script(path: Path, body: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("#!/usr/bin/env bash\n" + body)
    path.chmod(0o755)


CHANGELOG = "# Changelog\n\n## 0.89.0 — 2026-12-09\n\n- The release.\n"
DRAFT = (
    "# Changelog\n\n## Unreleased: 0.90.0 (draft)\n\n- New: Use preview.\n"
    "- Action needed: take a backup.\n\n## 0.89.0 — 2026-12-09\n\n- The release.\n"
)


@pytest.fixture
def world(tmp_path) -> dict:
    """GitHub (a bare origin) with the release v0.89.0 on main, two previews
    on claude/integ-0900 and a newer preview tag on another branch; the
    server's checkout at the release; fake docker, sudo, id and rebuild."""
    work = tmp_path / "work"
    work.mkdir()
    _git(work, "init", "-q", "-b", "main")
    release = _commit(
        work, {"VERSION": "0.89.0\n", "CHANGELOG.md": CHANGELOG, "app.py": "v = 1\n"}, "release"
    )
    _git(work, "tag", "v0.89.0")
    _git(work, "checkout", "-q", "-b", "claude/integ-0900")
    p1 = _commit(work, {"CHANGELOG.md": DRAFT, "app.py": "v = 2\n"}, "integration one")
    _git(work, "tag", "preview/0.90.0-1")
    p2 = _commit(work, {"app.py": "v = 3\n"}, "integration two")
    _git(work, "tag", "preview/0.90.0-2")
    _git(work, "checkout", "-q", "-b", "feature", release)
    rogue = _commit(work, {"app.py": "v = 99\n"}, "not integrated")
    _git(work, "tag", "preview/0.90.0-9")
    _git(work, "checkout", "-q", "main")
    origin = tmp_path / "origin.git"
    subprocess.run(  # noqa: S603  # nosec B603
        [GIT, "clone", "-q", "--bare", str(work), str(origin)], check=True
    )
    app = tmp_path / "app"
    subprocess.run(  # noqa: S603  # nosec B603
        [GIT, "clone", "-q", "--branch", "main", str(origin), str(app)], check=True
    )
    # The scripts under test, untracked in the checkout (as on the server,
    # where they are the checkout's own; here the repository is a stand-in).
    (app / "infra" / "poc").mkdir(parents=True)
    for name in ("update-portal.sh", "lib.sh", "release_notes.py"):
        shutil.copy(POC / name, app / "infra" / "poc" / name)
    running = tmp_path / "running"
    running.write_text(release[:12] + "\n")
    _script(
        app / "infra" / "poc" / "start-portal.sh",
        f'git -C "{app}" rev-parse --short=12 HEAD > "{running}"\necho "started"\n',
    )
    (app / ".env").write_text("DEPLOYMENT_STAGE=poc\nCOMPOSE_FILE=a\n")
    bin_dir = tmp_path / "bin"
    _script(bin_dir / "id", 'if [ "${1:-}" = "-u" ]; then echo 0; else /usr/bin/id "$@"; fi\n')
    _script(
        bin_dir / "sudo",
        'while [ "${1:-}" = "-u" ] || [ "${1:-}" = "-H" ]; do\n'
        '  if [ "$1" = "-u" ]; then shift 2; else shift; fi\ndone\nexec "$@"\n',
    )
    _script(
        bin_dir / "docker",
        f'case "$*" in\n  *"printenv APP_VERSION"*) cat "{running}" ;;\n'
        '  *" ps -a --format "*) for s in postgres web worker; do echo "$s|running|"; done ;;\n'
        "esac\nexit 0\n",
    )
    return {
        "work": work,
        "origin": origin,
        "app": app,
        "running": running,
        "bin": bin_dir,
        "release": release,
        "p1": p1,
        "p2": p2,
        "rogue": rogue,
    }


def _update(world: dict, *args: str) -> subprocess.CompletedProcess:
    env = script_env(
        {
            "PATH": f"{world['bin']}:/usr/bin:/bin",
            "HOME": str(world["app"].parent),
            "UPDATE_POLL_SECONDS": "0",
            "UPDATE_VERIFY_SECONDS": "1",
            # The tags this server has seen: this test's own, never the machine's file, which a
            # run as root would write and the next run would read as a moved tag.
            "TAG_SEEN_FILE": str(world["app"].parent / "release-tags"),
            "GIT_CONFIG_GLOBAL": "/dev/null",
            "GIT_CONFIG_SYSTEM": "/dev/null",
        }
    )
    # A checkout owned by another user is fine for git in this test only.
    env["GIT_CONFIG_COUNT"] = "1"
    env["GIT_CONFIG_KEY_0"] = "safe.directory"
    env["GIT_CONFIG_VALUE_0"] = "*"
    return subprocess.run(  # noqa: S603  # nosec B603
        [BASH, str(world["app"] / "infra" / "poc" / "update-portal.sh"), *args],
        capture_output=True,
        text=True,
        timeout=3 * 3600,
        check=False,
        env=env,
    )


def _reason(done: subprocess.CompletedProcess) -> str:
    lines = [ln for ln in done.stdout.splitlines() if ln.startswith("REASON: ")]
    return lines[-1].split(" ", 1)[1] if lines else ""


def _head(world: dict) -> tuple[str, str]:
    app = world["app"]
    return _git(app, "rev-parse", "--abbrev-ref", "HEAD"), _git(app, "rev-parse", "HEAD")


def _running(world: dict) -> str:
    return world["running"].read_text().strip()


# --- update-portal.sh --preview-tag --------------------------------------------------------


@needs_git
def test_a_preview_installs_on_its_own_branch_and_leaves_main_at_the_release(world):
    done = _update(world, "--preview-tag", "preview/0.90.0-2", "--preview-commit", world["p2"])
    assert done.returncode == 0, done.stdout + done.stderr
    assert _reason(done) == "installed"
    assert _head(world) == ("preview", world["p2"])
    assert world["p2"].startswith(_running(world))
    assert _git(world["app"], "rev-parse", "main") == world["release"]
    assert (
        "Done: the portal is running" in done.stdout and "preview preview/0.90.0-2" in done.stdout
    )


@needs_git
def test_back_to_the_release_from_a_preview_newer_than_the_release(world):
    """The release is an ancestor of the preview ("newer than release"):
    the plain update switches to main and rebuilds the release."""
    assert _update(world, "--preview-tag", "preview/0.90.0-1").returncode == 0
    done = _update(world)
    assert done.returncode == 0, done.stdout + done.stderr
    assert _reason(done) == "installed"
    assert _head(world) == ("main", world["release"])
    assert world["release"].startswith(_running(world))


@needs_git
def test_back_to_the_release_after_the_release_moved_on_diverged(world):
    """A hotfix release on main that the preview does not have: the preview
    and the release have diverged, and going back still installs it."""
    assert _update(world, "--preview-tag", "preview/0.90.0-2").returncode == 0
    work = world["work"]
    _git(work, "checkout", "-q", "main")
    hotfix = _commit(work, {"VERSION": "0.89.1\n", "fix.py": "x = 1\n"}, "hotfix")
    _git(work, "tag", "v0.89.1")
    _git(work, "push", "-q", str(world["origin"]), "main", "v0.89.1")
    done = _update(world)
    assert done.returncode == 0, done.stdout + done.stderr
    assert _reason(done) == "installed"
    assert _head(world) == ("main", hotfix)


@needs_git
def test_a_second_preview_replaces_the_first(world):
    assert _update(world, "--preview-tag", "preview/0.90.0-2").returncode == 0
    done = _update(world, "--preview-tag", "preview/0.90.0-1")
    assert done.returncode == 0, done.stdout + done.stderr
    assert _head(world) == ("preview", world["p1"])


@needs_git
def test_the_same_preview_again_is_nothing_to_do(world):
    assert _update(world, "--preview-tag", "preview/0.90.0-2").returncode == 0
    done = _update(world, "--preview-tag", "preview/0.90.0-2")
    assert done.returncode == 0 and _reason(done) == "already-current"


@needs_git
@pytest.mark.parametrize(
    "env",
    [
        "DEPLOYMENT_STAGE=production\n",
        "",
        "OTHER=1\n",
        # Security review E-5: two stage lines (compose and the script could
        # read different ones), or a stage that is not "poc".
        "DEPLOYMENT_STAGE=poc\nDEPLOYMENT_STAGE=production\n",
        "DEPLOYMENT_STAGE=local\n",
    ],
)
def test_the_production_stage_is_refused(world, env):
    """Production, or a server that does not say (the settings' default)."""
    (world["app"] / ".env").write_text(env)
    done = _update(world, "--preview-tag", "preview/0.90.0-2")
    assert done.returncode == 10 and _reason(done) == "preview-refused"
    assert _head(world) == ("main", world["release"])


@needs_git
def test_a_tag_on_another_branch_is_refused(world):
    done = _update(world, "--preview-tag", "preview/0.90.0-9")
    assert done.returncode == 12 and _reason(done) == "preview-not-integration"
    assert _head(world) == ("main", world["release"])


@needs_git
def test_a_tag_not_on_github_is_refused(world):
    done = _update(world, "--preview-tag", "preview/0.90.0-7")
    assert done.returncode == 11 and _reason(done) == "preview-missing"


@needs_git
def test_a_tag_moved_since_it_was_chosen_is_refused(world):
    done = _update(world, "--preview-tag", "preview/0.90.0-2", "--preview-commit", world["p1"])
    assert done.returncode == 11 and _reason(done) == "preview-missing"
    assert _head(world) == ("main", world["release"])


@needs_git
@pytest.mark.parametrize(
    "args",
    [
        ["--preview-tag", "claude/integ-0900"],
        ["--preview-tag", "main"],
        ["--preview-tag", "preview/0.90.0-1;id"],
        ["--preview-tag", "v0.90.0"],
        ["--preview-tag", "preview/0.90.0-1", "--ref", "main"],
        ["--preview-commit", "a" * 40],
        ["--preview-tag", "preview/0.90.0-1", "--preview-commit", "HEAD"],
    ],
)
def test_never_a_branch_or_another_shape(world, args):
    done = _update(world, *args)
    assert done.returncode == 2, done.stdout + done.stderr
    assert _head(world) == ("main", world["release"])


@needs_git
def test_the_plain_update_on_main_still_says_newer_than_release(world):
    """Unchanged: main's tip deployed on purpose stays (exit 4)."""
    work = world["work"]
    _git(work, "checkout", "-q", "main")
    _commit(work, {"later.py": "y = 1\n"}, "after the release")
    _git(work, "push", "-q", str(world["origin"]), "main")
    assert _update(world, "--ref", "main").returncode == 0
    done = _update(world)
    assert done.returncode == 4 and _reason(done) == "newer-than-release"


# --- lib.sh helpers -------------------------------------------------------------------------


def _lib(snippet: str, repo: Path | None = None) -> subprocess.CompletedProcess:
    g = f'g() {{ git -C "{repo}" "$@"; }}' if repo else ""
    return subprocess.run(  # noqa: S603  # nosec B603
        [BASH, "-c", f"set -euo pipefail\nsource infra/poc/lib.sh\n{g}\n{snippet}\n"],
        capture_output=True,
        text=True,
        timeout=3 * 3600,
        check=False,
        env={"PATH": "/usr/bin:/bin", "GIT_CONFIG_GLOBAL": "/dev/null"},
    )


@pytest.mark.parametrize(
    "stage,allowed", [("poc", True), ("local", False), ("production", False), ("", False)]
)
def test_preview_allowed_only_on_a_poc_install(stage, allowed):
    """Security review E-5: exactly "poc" (a server's stage is "production"
    or "poc"); anything else, empty included, is refused."""
    assert (_lib(f'preview_allowed "{stage}"').returncode == 0) is allowed


def test_the_newest_preview_tag_by_version_then_number():
    done = _lib(
        "printf 'preview/0.90.0-2\\npreview/0.90.0-10\\nv1.0.0\\npreview/0.9.9-99\\n"
        "preview/x\\npreview/0.90.0-1;id\\n' | pick_preview_tag"
    )
    assert done.stdout.strip() == "preview/0.90.0-10"
    assert _lib("printf 'v1.0.0\\n' | pick_preview_tag").returncode == 1


def test_tags_and_commits_from_a_listing():
    sha, peeled = "a" * 40, "b" * 40
    listing = (
        f"{sha}\\trefs/tags/preview/0.90.0-1\\n{'c' * 40}\\trefs/tags/preview/0.90.0-2\\n"
        f"{'d' * 40}\\trefs/tags/preview/0.90.0-2^{{}}\\n"
    )
    done = _lib(f"printf '{listing}' | preview_tags_from_refs")
    assert done.stdout.split() == ["preview/0.90.0-1", "preview/0.90.0-2"]
    assert (
        _lib(f"printf '{listing}' | preview_sha_from_refs preview/0.90.0-1").stdout.strip() == sha
    )
    # An annotated tag: its peeled commit.
    two = _lib(f"printf '{listing}' | preview_sha_from_refs preview/0.90.0-2").stdout.strip()
    assert two == "d" * 40 and peeled != two
    assert _lib(f"printf '{listing}' | preview_sha_from_refs preview/0.90.0-3").returncode == 1


@needs_git
def test_verified_only_on_an_integration_branch(world):
    app = world["app"]
    for tag, sha, ok in (
        ("preview/0.90.0-2", world["p2"], True),
        ("preview/0.90.0-9", world["rogue"], False),
        ("preview/0.90.0-2", world["p1"], False),  # the tag names another commit
    ):
        done = _lib(f'preview_fetch "{tag}" && preview_verified "{tag}" "{sha}"', app)
        assert (done.returncode == 0) is ok, (tag, done.stderr)


# --- The agent's check (portal-agent.sh) ----------------------------------------------------


def _function(text: str, name: str) -> str:
    start = text.index(f"{name}() {{")
    return text[start : text.index("\n}\n", start) + 3]


def _record_preview(world: dict, stage: str, branch: str = "main") -> dict:
    """Run the agent's record_preview with a fake psql that writes the offer."""
    psql_out = world["app"].parent / "psql.out"
    psql_out.write_text("")
    (world["app"] / ".env").write_text(f"DEPLOYMENT_STAGE={stage}\n" if stage else "")
    script = f"""
PSQL_OUT="{psql_out}"
set -euo pipefail
source "{ROOT}/infra/poc/lib.sh"
APP_DIR="{world["app"]}"
REPO_OWNER=root
BRANCH="{branch}"
RUN_BASE=HEAD
g() {{ git -C "{world["app"]}" "$@"; }}
psql_run() {{
  local a
  for a in "$@"; do case "$a" in offer=*|rt=*) printf '%s\\n' "$a" >>"$PSQL_OUT" ;; esac; done
  cat >/dev/null
}}
{_function(AGENT, "record_preview")}
record_preview
"""
    done = subprocess.run(  # noqa: S603  # nosec B603
        [BASH, "-c", script],
        capture_output=True,
        text=True,
        timeout=3 * 3600,
        check=False,
        env=script_env({"PATH": "/usr/bin:/bin", "GIT_CONFIG_GLOBAL": "/dev/null"}),
    )
    assert done.returncode == 0, done.stderr
    out: dict = {"stderr": done.stderr}
    for line in psql_out.read_text().splitlines():
        key, _, value = line.partition("=")
        out[key] = value
    out["offer"] = json.loads(out.get("offer") or "{}")
    return out


@needs_git
def test_the_check_records_the_newest_preview_on_an_integration_branch(world):
    """preview/0.90.0-9 is newer but on another branch: skipped, never offered."""
    got = _record_preview(world, "poc")
    offer = got["offer"]
    assert offer, got["stderr"]
    assert offer["tag"] == "preview/0.90.0-2" and offer["commit"] == world["p2"]
    assert offer["version"] == "0.90.0" and offer["number"] == 2
    assert "New: Use preview." in offer["notes"] and "0.89.0" not in offer["notes"]
    assert got["rt"] == ""


@needs_git
@pytest.mark.parametrize("stage", ["production", ""])
def test_the_check_offers_nothing_on_the_production_stage(world, stage):
    assert _record_preview(world, stage)["offer"] == {}


@needs_git
def test_the_check_records_the_preview_that_runs(world):
    assert _update(world, "--preview-tag", "preview/0.90.0-1").returncode == 0
    got = _record_preview(world, "poc", branch="preview")
    assert got["rt"] == "preview/0.90.0-1"


def test_the_agent_tracks_main_while_a_preview_runs():
    """The release check, Install now's branch rule, the test-box soak and
    the update's arguments all follow main on a preview (D198)."""
    assert 'TRACK="$(update_track "$BRANCH" "$(env_value ALLOW_BRANCH)")"' in AGENT
    assert 'g fetch --tags origin "$TRACK"' in AGENT  # not --quiet (0.118 EXP-001)
    assert 'branch_allowed "$TRACK"' in AGENT
    assert 'UPDATE_ARGS=(--ref "${TRACK:-$BRANCH}")' in AGENT
    assert 'UPDATE_ARGS=(--release-commit "$INSTALL_COMMIT")' in AGENT
    assert 'elif [ "$STATE" = "requested" ] && [ "$TRACK" = "main" ]' in AGENT
    # On a preview the release is offered even when it is an ancestor.
    assert '[ "$BRANCH" != "$TRACK" ] && [ "${behind:-0}" -eq 0 ]' in AGENT
    assert "  record_preview\n}" in AGENT
    # A release commit that also carries a preview tag is named by its release.
    assert "describe --tags --exact-match --match 'v*' HEAD" in AGENT


def _behind(world: dict, branch: str, track: str) -> subprocess.CompletedProcess:
    body = AGENT[AGENT.index('  behind="$(g rev-list --count') :]
    body = body[: body.index("  changes=")]
    script = f"""
set -euo pipefail
source "{ROOT}/infra/poc/lib.sh"
g() {{ git -C "{world["app"]}" "$@"; }}
BRANCH={branch}; TRACK={track}; RUN_BASE=HEAD; TARGET=v0.89.0
{body}
echo "$behind"
"""
    return subprocess.run(  # noqa: S603  # nosec B603
        [BASH, "-c", script], capture_output=True, text=True, check=False, timeout=3 * 3600
    )


def _strand_on_a_deleted_branch(world: dict) -> None:
    """The server as 0.91.2 found it: on a local pre-release branch whose
    GitHub copy was deleted after it merged."""
    app = world["app"]
    _git(app, "fetch", "-q", "origin", "claude/integ-0900")
    _git(app, "checkout", "-q", "-b", "claude/integ-0890", world["p2"])
    _git(world["origin"], "branch", "-D", "claude/integ-0900")
    world["running"].write_text(world["p2"][:12] + "\n")


@needs_git
def test_a_server_left_on_a_deleted_pre_release_branch_goes_back_to_the_release(world):
    """0.91.2: the plain update (Install now, which the agent now offers on
    such a branch) switches to main and installs the newest release."""
    _strand_on_a_deleted_branch(world)
    done = _update(world)
    assert done.returncode == 0, done.stdout + done.stderr
    assert _reason(done) == "installed"
    assert _head(world) == ("main", world["release"])
    assert world["release"].startswith(_running(world))


@needs_git
def test_the_release_check_offers_the_release_on_a_stranded_branch(world):
    """The release is an ancestor of the pre-release branch, yet offered,
    so Install now is there to go back (0.91.2)."""
    _strand_on_a_deleted_branch(world)
    done = _behind(world, "claude/integ-0890", "main")
    assert done.stdout.strip() == "1", done.stderr
    # On main itself at the release: nothing to offer.
    _git(world["app"], "checkout", "-q", "main")
    assert _behind(world, "main", "main").stdout.strip() == "0"


def test_a_failed_release_check_says_why_and_a_working_one_clears_it():
    """0.91.2: a fetch that fails (a branch deleted on GitHub, GitHub down)
    is recorded for System status instead of freezing "Last checked"."""
    check = AGENT[AGENT.index("check() {") :]
    check = check[: check.index("\n}\n")]
    fail = check.index('if ! fetch_out="$(g fetch --tags origin "$TRACK" 2>&1)"; then')
    assert check.index('record_check_error "Could not fetch', fail) < check.index("return 0", fail)
    assert check.index('record_check_error ""') < check.index("TARGET=")
    assert "UPDATE core_updatestatus SET check_error = :'err' WHERE id = 1;" in AGENT


@needs_git
def test_the_release_check_counts_the_release_as_an_update_on_a_preview(world):
    """The behind count the agent records while a preview runs: the release
    is an ancestor (0 commits), yet offered, so Back to the release works."""
    assert _update(world, "--preview-tag", "preview/0.90.0-2").returncode == 0
    done = _behind(world, "preview", "main")
    assert done.stdout.strip() == "1", done.stderr


# --- The server-task allowlist (host-tasks.sh) ------------------------------------------------

HARNESS = r"""
set -euo pipefail
APP_DIR="$1"
COMPOSE=(docker compose -f docker-compose.yml)
HOST_TASK_LOG="$APP_DIR/tasks.log"
source "$2"
source "$3"
psql_run() {
  local sql
  sql="$(cat)"
  { printf 'ARGS:'; printf ' [%s]' "$@"; printf '\nSQL: %s\n' "$sql"; } >>"$APP_DIR/psql.log"
  case "$sql" in
    *"RETURNING id, kind"*) printf '%s\n' "$CLAIM" ;;
    *"SELECT preview_tag, preview_commit FROM core_hosttask"*)
      printf '%s|%s\n' "${PTAG:-}" "${PCOMMIT:-}" ;;
    *"FROM core_hosttaskdecision"*) printf '%s\n' "${APPROVED:-1}" ;;
  esac
  return 0
}
process_host_task
"""


@pytest.fixture
def vm(tmp_path):
    log = tmp_path / "ran.log"
    _script(
        tmp_path / "infra" / "poc" / "update-portal.sh",
        f'echo "update-portal.sh $*" >> "{log}"\n'
        'echo "==> Fetching the preview"\necho "Done: the portal is running abc1234, preview x."\n'
        'echo "REASON: installed"\n',
    )
    bin_dir = tmp_path / "bin"
    _script(bin_dir / "docker", "exit 0\n")
    _script(bin_dir / "systemctl", "exit 3\n")
    _script(bin_dir / "pgrep", "exit 1\n")
    return tmp_path


def _task(vm: Path, stage: str, tag: str, commit: str, approved: str = "1") -> tuple[str, str]:
    (vm / ".env").write_text(f"DEPLOYMENT_STAGE={stage}\n")
    env = {
        "APPROVED": approved,
        "PATH": f"{vm}/bin:/usr/bin:/bin",
        "CLAIM": "7|install_preview",
        "PTAG": tag,
        "PCOMMIT": commit,
        "HOA_TASK_WORK_ROOT": str(vm / "task-work"),
        "HOA_REBOOT_MARKER": str(vm / "reboot-pending"),
        "HOA_AGENT_KEY": str(vm / "agent-key.pem"),
    }
    done = subprocess.run(  # noqa: S603  # nosec B603
        [BASH, "-c", HARNESS, "agent", str(vm), str(POC / "lib.sh"), str(POC / "host-tasks.sh")],
        capture_output=True,
        text=True,
        env=env,
        timeout=3 * 3600,
        check=False,
    )
    assert done.returncode == 0, done.stderr
    ran = (vm / "ran.log").read_text() if (vm / "ran.log").exists() else ""
    return ran, (vm / "psql.log").read_text()


def test_the_task_passes_a_checked_tag_and_commit(vm):
    commit = "e" * 40
    ran, psql = _task(vm, "poc", "preview/0.90.0-2", commit)
    assert (
        ran.strip() == f"update-portal.sh --preview-tag preview/0.90.0-2 --preview-commit {commit}"
    )
    assert "[state=succeeded]" in psql
    assert "[summary=Done: the portal is running abc1234, preview x.]" in psql
    # The release check runs again next minute.
    assert "SET check_requested_at = now()" in psql


@pytest.mark.parametrize(
    "stage,tag,commit",
    [
        ("production", "preview/0.90.0-2", "e" * 40),
        ("", "preview/0.90.0-2", "e" * 40),
        ("poc", "claude/integ-0900", "e" * 40),
        ("poc", "preview/0.90.0-2 --ref main", "e" * 40),
        ("poc", "preview/0.90.0-2", "HEAD"),
        ("poc", "", ""),
    ],
)
def test_the_task_refuses_production_and_anything_else(vm, stage, tag, commit):
    ran, psql = _task(vm, stage, tag, commit)
    assert ran == ""
    assert "[state=refused]" in psql


def test_the_kind_maps_to_the_update_script_only():
    body = TASKS[TASKS.index("    install_preview)") :]
    body = body[: body.index(";;")]
    assert 'TASK_CMD=(bash "$APP_DIR/infra/poc/update-portal.sh")' in body
    assert "TASK_NEEDS_PREVIEW=1" in body and "TASK_IDLE=1" in body
    assert "TASK_NEEDS_APPROVAL=1" in body  # Aikido #22


def test_the_task_needs_its_approval_decision(vm):
    """Aikido #22: the agent itself checks the approval, as for other tasks."""
    ran, psql = _task(vm, "poc", "preview/0.90.0-2", "e" * 40, approved="0")
    assert ran == ""
    assert "[state=refused]" in psql


def test_the_release_notes_helper_reads_the_unreleased_section(tmp_path):
    repo = tmp_path / "r"
    repo.mkdir()
    _git(repo, "init", "-q", "-b", "main")
    sha = _commit(repo, {"CHANGELOG.md": DRAFT}, "draft")
    done = subprocess.run(  # noqa: S603  # nosec B603
        [
            os.environ.get("PYTHON", shutil.which("python3") or "python3"),
            str(POC / "release_notes.py"),
            "--repo",
            str(repo),
            "--preview-tag",
            "preview/0.90.0-3",
            "--commit",
            sha,
        ],
        capture_output=True,
        text=True,
        check=False,
        env=script_env({"PATH": "/usr/bin:/bin", "GIT_CONFIG_GLOBAL": "/dev/null"}),
    )
    assert done.returncode == 0, done.stderr
    got = json.loads(done.stdout)
    assert got == {
        "tag": "preview/0.90.0-3",
        "short": False,
        "version": "0.90.0",
        "number": 3,
        "commit": sha,
        "notes": "- New: Use preview.\n- Action needed: take a backup.",
    }
    bad = subprocess.run(  # noqa: S603  # nosec B603
        [
            shutil.which("python3") or "python3",
            str(POC / "release_notes.py"),
            "--repo",
            str(repo),
            "--preview-tag",
            "claude/integ-0900",
            "--commit",
            sha,
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert bad.returncode == 2 and bad.stdout == ""


# --- 0.91.2: a failed update is cleared once the newest release runs -------------------------

CLEAR = AGENT[AGENT.index("clear_failed_when_current() {") :]
CLEAR = CLEAR[: CLEAR.index("\n}\n") + 3]


def _clear(
    head: str,
    target: str,
    run_base: str,
    current: bool,
    target_ref: str = "v0.91.2",
    state: str = "failed",
    down: str = "",
) -> str:
    script = f"""
set -euo pipefail
psql_run() {{
  case "${{2:-}}" in SELECT*) echo " {state}"; return ;; esac
  {{ printf 'ARGS:'; printf ' [%s]' "$@"; printf '\\nSQL: '; cat; }} >&3
}}
portal_services_down() {{ echo "{down}"; }}
running_is_current() {{ {"return 0" if current else "return 1"}; }}
running_label() {{ echo "v0.91.2 (e0841d9fc00e)"; }}
g() {{ case "$2" in HEAD^{{commit}}) echo {head} ;; *) echo {target} ;; esac; }}
RUN_BASE={run_base}; TARGET={target_ref}
{CLEAR}
clear_failed_when_current 3>&1
"""
    done = subprocess.run(  # noqa: S603  # nosec B603
        [BASH, "-c", script], capture_output=True, text=True, check=False, timeout=60
    )
    assert done.returncode == 0, done.stderr
    return done.stdout


def test_a_failed_update_clears_once_the_newest_release_runs():
    """The owner's VM, 0.91.2: updated by hand to the newest release, the card
    still said the last update failed. Now it records the release running,
    as succeeded, only over a failed state; a failure already emailed is not
    emailed again, one not yet emailed sends the result."""
    out = _clear("a" * 40, "a" * 40, "HEAD", current=True)
    assert "[message=Running v0.91.2 (e0841d9fc00e), the newest release.]" in out
    assert "SET state = 'succeeded'" in out
    assert "CASE WHEN result_notified_at >= state_changed_at THEN now()" in out
    assert "WHERE id = 1 AND state = 'failed';" in out
    # Nothing to clear, or a service of the release that does not run.
    assert _clear("a" * 40, "a" * 40, "HEAD", current=True, state="succeeded") == ""
    assert _clear("a" * 40, "a" * 40, "HEAD", current=True, down="worker") == ""


@pytest.mark.parametrize(
    ("head", "target", "run_base", "current", "target_ref"),
    [
        # A commit ahead of the release (diverged, or newer than release):
        # the failure stays (security review 0.91.2 SEC-001).
        ("b" * 40, "a" * 40, "HEAD", True, "v0.91.2"),
        ("a" * 40, "a" * 40, "HEAD", False, "v0.91.2"),  # web does not serve it
        ("a" * 40, "a" * 40, "abc1234", True, "v0.91.2"),  # web runs an older commit
        ("a" * 40, "a" * 40, "HEAD", True, "HEAD"),  # no release on main yet
    ],
)
def test_a_failed_update_stays_unless_the_release_itself_runs(
    head, target, run_base, current, target_ref
):
    assert _clear(head, target, run_base, current, target_ref) == ""


def test_the_check_clears_a_failure_after_recording_what_runs():
    check = AGENT[AGENT.index("check() {") :]
    check = check[: check.index("\n}\n")]
    assert check.index("checked_at = now()") < check.index("  clear_failed_when_current\n")


def _commit_app(app: Path, text: str, message: str) -> str:
    """A commit of app.py only (the scripts under test stay untracked)."""
    (app / "app.py").write_text(text)
    _git(app, "add", "app.py")
    _git(app, "commit", "-q", "-m", message)
    return _git(app, "rev-parse", "HEAD")


@needs_git
def test_install_from_another_branch_puts_on_exactly_the_release_then_the_next_one(world):
    """Owner 0.91.2 (D206): from another branch, Install puts on exactly the
    release it showed, even when local main was left ahead of it by an earlier
    deploy of main's tip; once a newer release is tagged, the plain update
    brings the server up to date (review EXP-001)."""
    app = world["app"]
    newer = _commit_app(app, "v = 4\n", "merged after the release")
    _git(app, "push", "-q", "origin", "main")
    _strand_on_a_deleted_branch(world)
    done = _update(world)
    assert done.returncode == 0, done.stdout + done.stderr
    assert _reason(done) == "installed"
    assert _head(world) == ("main", world["release"])
    assert world["release"].startswith(_running(world))
    # The next release is tagged on GitHub: the same plain update installs it.
    _git(app, "tag", "v0.89.1", newer)
    _git(app, "push", "-q", "origin", "v0.89.1")
    done = _update(world)
    assert done.returncode == 0, done.stdout + done.stderr
    assert _head(world) == ("main", newer)
    assert newer.startswith(_running(world))


@needs_git
def test_a_server_commit_on_main_is_never_moved_back(world):
    """A commit only the server has stays, and the update stops as diverged."""
    app = world["app"]
    local = _commit_app(app, "v = 5\n", "made on the server")
    _strand_on_a_deleted_branch(world)
    done = _update(world)
    assert _reason(done) == "diverged", done.stdout + done.stderr
    assert _git(app, "rev-parse", "main") == local
