"""0.80.0: an update that does not install says why.

The owner pressed Install for v0.78.0 and, after 4 seconds, read "Not
installed: after the update the portal is still running v0.77.0". The cause:
update-portal.sh's "only documentation changed" check was
``! git diff --name-only | grep -qvE ...`` under ``set -o pipefail``. grep -q
stops at the first code file; git, still writing a long list, then dies of
SIGPIPE, the pipeline fails, and ``!`` turned that failure into "only
documentation changed", so the update moved the code and exited 0 without a
rebuild. These tests run lib.sh's helpers and update-portal.sh's decision
blocks against real git repositories with stand-ins for docker, and the
agent's result block with a stand-in update script."""

from __future__ import annotations

import shutil
import subprocess  # nosec B404 - runs the repository's own script text
from pathlib import Path

import pytest

POC = Path("infra/poc")
BASH = shutil.which("bash") or "/bin/bash"
GIT = shutil.which("git")
AGENT = (POC / "portal-agent.sh").read_text()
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


def _bash(script: str, env: dict | None = None) -> subprocess.CompletedProcess:
    return subprocess.run(  # noqa: S603  # nosec B603
        [BASH, "-c", script],
        capture_output=True,
        text=True,
        timeout=3 * 3600,
        check=False,
        env={"PATH": "/usr/bin:/bin", "UPDATE_POLL_SECONDS": "0", **(env or {})},
    )


@pytest.fixture
def big_release(tmp_path) -> dict[str, str]:
    """old -> new where new changes VERSION and 3000 code files: a file list
    far longer than a pipe buffer, the shape that raced."""
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-q", "-b", "main")
    (repo / "VERSION").write_text("0.77.0\n")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "old")
    old = _git(repo, "rev-parse", "HEAD")
    (repo / "VERSION").write_text("0.78.0\n")
    pkg = repo / "app"
    pkg.mkdir()
    for i in range(3000):
        (pkg / f"module_with_a_long_descriptive_name_{i:05d}.py").write_text(f"{i}\n")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "new")
    new = _git(repo, "rev-parse", "HEAD")
    (repo / "docs").mkdir()
    (repo / "docs" / "notes.md").write_text("notes\n")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "docs")
    docs = _git(repo, "rev-parse", "HEAD")
    return {"path": str(repo), "old": old, "new": new, "docs": docs}


def _lib(repo: dict[str, str], snippet: str, running: str = "") -> subprocess.CompletedProcess:
    return _bash(
        f"""
set -euo pipefail
source infra/poc/lib.sh
fake_compose() {{ [ -n "$RUNNING" ] && printf '%s\\n' "$RUNNING"; }}
COMPOSE=(fake_compose)
g() {{ git -C {repo["path"]} "$@"; }}
{snippet}
""",
        {"RUNNING": running},
    )


@needs_git
def test_a_long_code_change_is_never_documentation_only(big_release):
    """The race: many runs, never once "documentation only" (before the fix a
    list this long made it so in a large share of runs)."""
    loop = f"""
n=0
for _ in $(seq 1 40); do
  if docs_only_between {big_release["old"]} {big_release["new"]}; then n=$((n+1)); fi
  if running_is_current {big_release["new"]}; then n=$((n+1)); fi
done
echo "$n"
"""
    done = _lib(big_release, loop, running=big_release["old"][:8])
    assert done.returncode == 0, done.stderr
    assert done.stdout.strip() == "0"


@needs_git
def test_documentation_only_still_recognised(big_release):
    ok = _lib(big_release, f"docs_only_between {big_release['new']} {big_release['docs']}")
    assert ok.returncode == 0, ok.stderr
    same = _lib(big_release, f"docs_only_between {big_release['new']} {big_release['new']}")
    assert same.returncode == 0
    current = _lib(
        big_release, f"running_is_current {big_release['docs']}", running=big_release["new"][:8]
    )
    assert current.returncode == 0


@needs_git
def test_a_failing_git_is_not_documentation_only(big_release):
    """Before: a git that failed read as "only documentation changed"."""
    done = _lib(big_release, "docs_only_between deadbeef0000 cafebabe0000")
    assert done.returncode == 1


@needs_git
def test_a_code_file_moved_into_docs_is_not_documentation_only(tmp_path):
    """0.80.0 R-4: a rename lists only its new path unless renames are off."""
    repo = tmp_path / "r"
    repo.mkdir()
    _git(repo, "init", "-q", "-b", "main")
    (repo / "core").mkdir()
    (repo / "core" / "a.py").write_text("x = 1\n" * 50)
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "one")
    old = _git(repo, "rev-parse", "HEAD")
    (repo / "docs").mkdir()
    _git(repo, "mv", "core/a.py", "docs/a.py")
    _git(repo, "commit", "-q", "-m", "two")
    new = _git(repo, "rev-parse", "HEAD")
    done = _lib({"path": str(repo)}, f"docs_only_between {old} {new}")
    assert done.returncode == 1


@needs_git
@pytest.mark.parametrize("manual", ["board", "finance", "arc", "manager", "operations"])
def test_a_manual_the_help_assistant_quotes_is_rebuilt(tmp_path, manual):
    """It is in the image (D-ASSISTANT-MANUALS); every other page of docs is not."""
    repo = tmp_path / "r"
    (repo / "docs" / "manual").mkdir(parents=True)
    _git(repo, "init", "-q", "-b", "main")
    page = repo / "docs" / "manual" / f"{manual}.md"
    shas = []
    for text in ("one\n", "two\n"):
        page.write_text(text)
        _git(repo, "add", "-A")
        _git(repo, "commit", "-q", "-m", "x")
        shas.append(_git(repo, "rev-parse", "HEAD"))
    done = _lib({"path": str(repo)}, f"docs_only_between {shas[0]} {shas[1]}")
    assert done.returncode == (0 if manual == "operations" else 1)


def test_no_pipe_into_grep_q_decides_a_rebuild():
    """The pattern that raced is gone from the update path."""
    for text in (UPDATE, (POC / "lib.sh").read_text()):
        assert '--name-only "$OLD" "$NEW" | grep -q' not in text
        assert '--name-only "$full" "$want" | grep -q' not in text
    assert 'docs_only_between "$OLD" "$NEW"' in UPDATE


# --- update-portal.sh: every early exit names its reason ----------------------------------


@pytest.mark.parametrize(
    ("code", "reason"),
    [
        (9, "checkout-broken"),
        (9, "folder-name"),
        (6, "local-edits"),
        (5, "github-unreachable"),
        (19, "key-refused"),
        (19, "github-identity"),
        (8, "no-release"),
        (4, "newer-than-release"),
        (4, "unfinished-newer"),
        (7, "diverged"),
    ],
)
def test_each_early_stop_has_its_code_and_reason(code, reason):
    assert f"stop {code} {reason} " in UPDATE


def test_every_finished_path_prints_a_reason():
    for reason in ("already-current", "docs-only", "not-running-new", "installed"):
        assert f'echo "REASON: {reason}"' in UPDATE
    assert UPDATE.index('echo "REASON: not-running-new"') < UPDATE.index("exit 3")


def test_stop_prints_the_reason_and_exits_with_its_code():
    stop = UPDATE[UPDATE.index("stop() {") :].split("\n", 1)[0]
    done = _bash(f"{stop}\nstop 6 local-edits 'There are local edits.'")
    assert done.returncode == 6
    assert done.stdout.strip() == "REASON: local-edits"
    assert "There are local edits." in done.stderr


def _ahead_block() -> str:
    start = UPDATE.index("AHEAD=0")
    end = UPDATE.index("echo\nSTART=$(date +%s)")
    return UPDATE[start:end]


def _ahead(
    *,
    running_current: bool,
    force: int = 0,
    ahead: bool = True,
    on_main: bool = True,
    down: str = "",
    pinned: str = "",
    taken_back: str = "",
) -> subprocess.CompletedProcess:
    """The decision from "is the checkout newer than the release" to the
    rebuild, with stand-ins: HEAD is ahead of the target (or not)."""
    script = f"""
set -euo pipefail
stop() {{ echo "$3" >&2; echo "REASON: $2"; exit "$1"; }}
DOCS_ONLY_RE='^(docs/)'
REF=""; RELEASE_COMMIT="{pinned}"
FORCE={force}; OLD=abc1234; TARGET=v0.78.0; LABEL="release v0.78.0"; WANT=main
running_is_current() {{ {"return 0" if running_current else "return 1"}; }}
running_label() {{ echo "v0.77.0 (189dae11)"; }}
portal_services_down() {{ printf '%s' "{down}"; }}
docs_only_between() {{ return 1; }}
release_taken_back() {{ printf '%s' "{taken_back}"; [ -n "{taken_back}" ]; }}
g() {{
  case "$1" in
    rev-parse) case "$*" in *--short*) echo abc1234 ;; *HEAD*) echo aaaa ;; *) echo bbbb ;; esac ;;
    merge-base)
      case "$*" in
        *"$TARGET HEAD"*) {"return 0" if ahead else "return 1"} ;;
        *"HEAD origin/main"*) {"return 0" if on_main else "return 1"} ;;
        *) return 1 ;;
      esac ;;
    merge) echo MERGED ;;
    *) : ;;
  esac
}}
{_ahead_block()}
echo REBUILD
"""
    return _bash(script)


@pytest.mark.parametrize(
    ("running", "down", "reason"),
    [
        (True, "", "newer-than-release"),
        (False, "", "unfinished-newer"),
        (True, "worker", "unfinished-newer"),
    ],
)
def test_a_pinned_install_never_rebuilds_a_newer_checkout_and_says_why(running, down, reason):
    """Catch-up #524: also with --force."""
    for force in (0, 1):
        done = _ahead(running_current=running, down=down, force=force, pinned="a" * 40)
        assert done.returncode == 4, done.stderr
        assert f"REASON: {reason}" in done.stdout and "REBUILD" not in done.stdout


def test_a_checkout_newer_than_the_release_and_running_is_left_alone():
    done = _ahead(running_current=True)
    assert done.returncode == 4
    assert "REASON: newer-than-release" in done.stdout and "REBUILD" not in done.stdout


def test_a_running_release_that_was_taken_back_is_named(tmp_path):
    """#606 point 8: it was called deployed on purpose, and the hint was --ref main."""
    done = _ahead(running_current=True, taken_back="v0.78.1")
    assert done.returncode == 15 and "REASON: release-gone" in done.stdout
    assert "The portal runs v0.78.1, a release that was taken back" in done.stderr
    assert "on purpose" not in done.stdout + done.stderr and "REBUILD" not in done.stdout


def test_a_checkout_newer_than_the_release_with_a_service_down_is_rebuilt():
    done = _ahead(running_current=True, down="the background worker")
    assert done.returncode == 0, done.stderr
    assert "not every service is running (the background worker)" in done.stdout
    assert done.stdout.strip().endswith("REBUILD")


def test_a_checkout_newer_than_the_release_but_not_running_is_rebuilt():
    """Before 0.80.0 this exited 0 without a rebuild, leaving web on the old
    version; now it finishes that earlier deploy."""
    done = _ahead(running_current=False)
    assert done.returncode == 0, done.stderr
    assert "finishing that deploy" in done.stdout
    assert "MERGED" not in done.stdout  # never moved backwards or merged
    assert done.stdout.strip().endswith("REBUILD")


def test_force_rebuilds_a_checkout_newer_than_the_release():
    assert _ahead(running_current=True, force=1).stdout.strip().endswith("REBUILD")


def test_a_commit_made_on_the_server_is_never_built_by_a_release_install():
    """0.80.0 R-1: ahead of the release but not on GitHub's main (a commit
    made on the server) stops as diverged, with --force too."""
    for force in (0, 1):
        done = _ahead(running_current=False, on_main=False, force=force)
        assert done.returncode == 7, done.stdout
        assert "REASON: diverged" in done.stdout and "REBUILD" not in done.stdout


def test_a_diverged_checkout_stops_with_its_reason():
    done = _ahead(running_current=False, ahead=False)
    assert done.returncode == 7
    assert "REASON: diverged" in done.stdout


# --- The agent's message ----------------------------------------------------------------------


def _message(rc: int, reason: str) -> str:
    done = _bash(
        "source infra/poc/lib.sh\n"
        f"update_reason_message {rc} '{reason}' 'v0.77.0 (189dae11)' 'v0.78.0 (f6d9490c)'"
    )
    assert done.returncode == 0, done.stderr
    return done.stdout.strip()


@pytest.mark.parametrize(
    ("rc", "reason", "words"),
    [
        (0, "docs-only", "found nothing to rebuild"),
        (0, "already-current", "found nothing to rebuild"),
        (3, "not-running-new", "built and started but did not answer in time"),
        (4, "newer-than-release", "a test version newer than this release"),
        (4, "unfinished-newer", "that update did not finish"),
        (5, "github-unreachable", "could not reach GitHub"),
        (19, "key-refused", "no longer accepts this server's key"),
        (19, "github-identity", "could not prove that it is GitHub"),
        (6, "local-edits", "has local changes"),
        (7, "diverged", "has changes this release does not have"),
        (8, "no-release", "no release to install"),
        (9, "checkout-broken", "not on a branch"),
        (9, "folder-name", "should rename the folder"),
        (13, "tag-moved", "points at different code"),
        (1, "", "stopped before it finished"),
        # 0.80.0 R-5: a step that failed with code 3 and gave no reason.
        (3, "", "stopped before it finished"),
        # A reason only counts with its own code.
        (1, "local-edits", "stopped before it finished"),
        (137, "installed", "stopped before it finished"),
    ],
)
def test_each_outcome_reads_in_plain_words(rc, reason, words):
    text = _message(rc, reason)
    assert text.startswith("Not installed:")
    assert words in text
    # D117: no script, path or command.
    for bad in (".sh", "/var/", "sudo", "git ", "docker", "--"):
        assert bad not in text, bad


def test_still_running_messages_name_both_versions():
    for rc, reason in ((0, "docs-only"), (3, "not-running-new")):
        text = _message(rc, reason)
        assert "still running v0.77.0 (189dae11), not v0.78.0 (f6d9490c)" in text
        assert "Show the last update log" in text


def _agent_block() -> str:
    start = AGENT.index("  UPDATE_ARGS=()")
    end = AGENT.index('  psql_run -v result="$RESULT"')
    return AGENT[start:end]


def _agent(tmp_path, update_body: str, *, running_ok: bool) -> dict:
    app = tmp_path / "app"
    (app / "infra/poc").mkdir(parents=True)
    (app / "infra/poc/update-portal.sh").write_text(update_body)
    (app / "VERSION").write_text("0.78.0\n")
    log = tmp_path / "update.log"
    # An earlier run's reason must not be read as this run's.
    log.write_text("=== earlier\nREASON: local-edits\n")
    script = f"""
set -euo pipefail
source infra/poc/lib.sh
APP_DIR={app}
LOG={log}
BRANCH=main
COMPOSE=(true)
check() {{ :; }}
running_is_current() {{ {"return 0" if running_ok else "return 1"}; }}
running_label() {{ echo "v0.77.0 (189dae11)"; }}
g() {{
  case "$1" in
    rev-parse) echo f6d9490c ;;
    describe) echo v0.78.0 ;;
  esac
}}
{_agent_block()}
printf "%s\\n%s\\n" "$RESULT" "$MESSAGE"
"""
    done = _bash(script, {"UPDATE_CONFIRM_SECONDS": "0"})
    assert done.returncode == 0, done.stderr
    result, message = done.stdout.strip().splitlines()
    return {"result": result, "message": message, "log": log.read_text()}


def test_the_agent_reads_this_runs_reason(tmp_path):
    out = _agent(tmp_path, "echo 'REASON: diverged'\nexit 7\n", running_ok=False)
    assert out["result"] == "failed"
    assert "has changes this release does not have" in out["message"]
    assert "exit 7, diverged" in out["log"]


def test_an_old_reason_in_the_log_is_not_this_runs(tmp_path):
    out = _agent(tmp_path, "exit 6\n", running_ok=False)
    assert "stopped before it finished" in out["message"]
    assert "local changes" not in out["message"]


def test_the_owners_four_second_case_now_says_what_happened(tmp_path):
    """Exit 0 with the old version still running (the shortcut that misfired)."""
    out = _agent(tmp_path, "echo 'REASON: docs-only'\nexit 0\n", running_ok=False)
    assert out["result"] == "failed"
    assert out["message"].startswith(
        "Not installed: after the update the portal is still running v0.77.0 (189dae11), "
        "not v0.78.0 (f6d9490c)."
    )
    assert "found nothing to rebuild" in out["message"]


def test_a_verified_install_still_succeeds(tmp_path):
    out = _agent(tmp_path, "echo 'REASON: installed'\nexit 0\n", running_ok=True)
    assert out == {**out, "result": "succeeded", "message": "Running v0.78.0 (f6d9490c)"}


def test_no_message_or_timeline_names_the_log_file():
    """D117: the portal shows "the update log", never its path."""
    for line in AGENT.splitlines():
        if "MESSAGE=" in line or "TL_TEXT=" in line or "message=" in line:
            assert "/var/log" not in line and "$LOG" not in line, line


# --- A release tag that moved (Aikido #31) ---------------------------------------------------


def test_a_release_tag_seen_at_another_commit_is_refused(tmp_path):
    seen = tmp_path / "release-tags"
    a, b = "a" * 40, "b" * 40

    def known(tag, commit):
        return _bash(f"source infra/poc/lib.sh\ntag_commit_known {tag} {commit} {seen}").returncode

    assert known("v0.118.0", a) == 0  # first seen: remembered
    assert known("v0.118.0", a) == 0  # same commit again
    assert known("v0.119.0", b) == 0  # another release
    assert known("v0.118.0", b) == 1  # moved: refused
    assert seen.read_text().splitlines() == [f"v0.118.0 {a}", f"v0.119.0 {b}"]


def test_the_update_checks_the_tag_before_moving_the_checkout():
    pick = UPDATE.index("pick_release_tag)")
    check = UPDATE.index("tag_commit_known")
    merge = UPDATE.index("merge --ff-only")
    assert pick < check < merge
    assert "stop 13 tag-moved" in UPDATE


@needs_git
def test_a_tag_moved_on_github_is_read_from_the_refused_fetch(tmp_path):
    """0.118 review EXP-001: git keeps the local copy of a moved tag and
    fails the fetch ("would clobber existing tag"); that failure is read as
    the moved tag, not as GitHub being unreachable."""
    origin, clone = tmp_path / "origin", tmp_path / "clone"
    origin.mkdir()
    _git(origin, "init", "-q", "-b", "main")
    (origin / "a.txt").write_text("one\n")
    _git(origin, "add", "a.txt")
    _git(origin, "commit", "-q", "-m", "one")
    _git(origin, "tag", "v0.118.0")
    _git(tmp_path, "clone", "-q", str(origin), str(clone))
    (origin / "a.txt").write_text("two\n")
    _git(origin, "commit", "-q", "-am", "two")
    _git(origin, "tag", "-f", "v0.118.0")
    script = (
        "source infra/poc/lib.sh\n"
        f'out="$(git -C {clone} fetch --tags origin main 2>&1)" && exit 9\n'
        'clobbered_tag "$out"\n'
    )
    done = _bash(script)
    assert done.stdout.strip() == "v0.118.0", done.stderr
    assert _bash('source infra/poc/lib.sh\nclobbered_tag "fatal: unable to access"').stdout == ""


def test_the_update_and_the_agent_read_a_moved_tag_from_the_fetch():
    assert 'clobbered_tag "$FETCH_OUT"' in UPDATE
    # Not --quiet: it hides git's "[rejected] ... would clobber" line.
    fetch = UPDATE.index('FETCH_OUT="$(g fetch --tags')
    moved = UPDATE.index("stop 13 tag-moved", fetch)
    assert moved < UPDATE.index("stop 5 github-unreachable", fetch)
    assert 'clobbered_tag "$fetch_out"' in AGENT
    assert 'fetch_out="$(g fetch --tags' in AGENT
