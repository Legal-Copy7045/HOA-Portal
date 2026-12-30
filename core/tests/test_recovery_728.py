"""What the recovery check of 2026-12-25 found (#728, #729): the server's own scripts, run
here with a fake docker."""

import shutil
import subprocess  # nosec B404 - runs the repository's own scripts
import time
from pathlib import Path
from unittest import mock

import pytest

from core import record_chain
from core.tests.script_env import loader_env

POC = Path("infra/poc").resolve()
HOUR = 3600


def _bash(script: str, bin_dir: Path, **env):
    bash = shutil.which("bash")
    if bash is None:
        pytest.skip("bash not installed")
    return subprocess.run(  # noqa: S603  # nosec B603
        [bash, "-c", script],
        capture_output=True,
        text=True,
        env={**loader_env(), "PATH": f"{bin_dir}:/usr/bin:/bin", **env},
        timeout=3 * HOUR,
    )


def _program(folder: Path, name: str, text: str) -> None:
    folder.mkdir(exist_ok=True)
    path = folder / name
    path.write_text("#!/usr/bin/env bash\n" + text)
    path.chmod(0o755)


# --- a backup with web or the worker stopped --------------------------------------------


@pytest.mark.parametrize("up", [True, False])
def test_a_backup_uses_a_container_of_its_own_when_web_is_stopped(tmp_path, up):
    text = (POC / "backup.sh").read_text()
    part = text[text.index("service_command() {") : text.index("\nINSTALL=0\n")]
    _program(tmp_path / "bin", "docker", 'echo "$*" >>"$CALLS"\n' + ("echo abc123\n" if up else ""))
    done = _bash(
        f"set -euo pipefail\nCOMPOSE=(docker)\n{part}\nservice_command web",
        tmp_path / "bin",
        CALLS=str(tmp_path / "calls"),
    )
    assert "ps -q --status running web" in (tmp_path / "calls").read_text()
    assert done.stdout.strip() == ("exec -T web" if up else "run --rm -T --no-deps web")


def test_every_portal_step_of_a_backup_goes_through_that_choice():
    text = (POC / "backup.sh").read_text()
    assert '"${COMPOSE[@]}" exec -T web' not in text
    assert '"${COMPOSE[@]}" exec -T worker' not in text
    assert text.count('"${COMPOSE[@]}" "${WEB[@]}" ') >= 4
    # A restore's safety backup and its download work the same way.
    restore = (POC / "restore-portal.sh").read_text()
    assert '[ "$AGAIN" -eq 1 ] || [ -n "$(services_not_ready worker)" ]' in restore


@pytest.mark.parametrize("whole", [True, False])
def test_only_an_unfinished_backup_removes_its_folder(tmp_path, whole):
    text = (POC / "backup.sh").read_text()
    part = text[text.index('MADE="$DEST"\n') : text.index("read -ra WEB")]
    dest, other = tmp_path / "2026-12-25T0230Z", tmp_path / "2026-12-24T0230Z"
    for folder in (dest, other):
        folder.mkdir()
        (folder / "db.dump.enc").write_text("x")
    if whole:
        (dest / "HMAC-SHA256").write_text("x")
    done = _bash(f"set -euo pipefail\nDEST={dest}\n{part}\nfalse", tmp_path)
    assert done.returncode == 1  # still a failed backup
    assert dest.exists() is whole and other.exists()


def test_the_restore_drill_skips_a_backup_that_was_cut_off(tmp_path):
    text = (POC / "restore-drill.sh").read_text()
    start = text.index('if [ -z "$SRC" ]; then')
    part = text[start : text.index('SRC="${SRC%/}"')]
    script = f'set -euo pipefail\nSRC=""\nBACKUP_ROOT={tmp_path}\n{part}\necho "$SRC"'
    assert _bash(script, tmp_path).stdout.strip() == ""
    (tmp_path / "2026-12-25T0230Z").mkdir()
    assert _bash(script, tmp_path).stdout.strip() == f"{tmp_path}/2026-12-25T0230Z/"
    (tmp_path / "2026-12-24T0230Z").mkdir()
    (tmp_path / "2026-12-24T0230Z" / "HMAC-SHA256").write_text("x")
    assert _bash(script, tmp_path).stdout.strip() == f"{tmp_path}/2026-12-24T0230Z"


# --- the first start on a new server ----------------------------------------------------


@pytest.mark.parametrize(("polls", "code"), [(3, 0), (99999, 1)])
def test_the_start_waits_while_the_database_is_set_up(tmp_path, polls, code):
    count = tmp_path / "count"
    _program(
        tmp_path / "bin",
        "docker",
        f'echo x >>"{count}"\n[ "$(wc -l <"{count}")" -gt {polls} ] || echo abc123\n',
    )
    done = _bash(
        f'source "{POC}/lib.sh"\nCOMPOSE=(docker)\ndatabase_setup_running && echo busy\n'
        # Time enough on a busy machine; the endless one gives up after a second.
        f"wait_database_setup {60 if code == 0 else 1}",
        tmp_path / "bin",
        SERVICE_POLL_SECONDS="0.1",
    )
    assert done.returncode == code and "busy" in done.stdout


def test_the_start_is_tried_again_only_after_a_set_up_that_took_long():
    text = (POC / "start-portal.sh").read_text()
    wait = text.index('if [ "$UP_OK" -eq 0 ] && database_setup_running; then')
    assert text.count("up -d --remove-orphans --wait --wait-timeout 300") == 2
    assert wait < text.index("wait_database_setup") < text.index("Checking the tunnel connects")


# --- a start that was cut off -----------------------------------------------------------


def _left(tmp_path, *, state="created", age=700, migrating=False, busy=False, half=False):
    # By the shell's own clock: the tests' clock is put back in the last half hour of a day.
    made = f"$(date -u -d '-{age} seconds' +%Y-%m-%dT%H:%M:%S.123456789Z)"
    _program(
        tmp_path / "bin",
        "docker",
        'case "$*" in\n'
        f'  *"--status running migrate"*) {"echo feed01" if migrating else ":"} ;;\n'
        f'  *"--status created web"*) {"echo abc123" if state == "created" else ":"} ;;\n'
        f'  inspect*) echo "{made}" ;;\nesac\n',
    )
    _program(tmp_path / "bin", "pgrep", f"exit {0 if busy else 1}\n")
    marker = tmp_path / "restore-unfinished"
    if half:
        marker.write_text("2026-12-25T0230Z\n")
    done = _bash(
        f'set -euo pipefail\nsource "{POC}/lib.sh"\nRESTORE_MARKER="{marker}"\n'
        'COMPOSE=(docker)\n[ -n "$(left_unstarted)" ] && echo START || echo LEAVE',
        tmp_path / "bin",
        LEFT_UNSTARTED_FILE=str(tmp_path / "tried"),
    )
    assert done.returncode == 0, done.stderr
    return done.stdout.strip()


@pytest.mark.parametrize(
    "case",
    [
        {"state": "exited"},  # a person stopped it
        {"age": 60},  # a start may still be under way
        {"migrating": True},
        {"busy": True},  # start-portal.sh by hand
        {"half": True},  # an unfinished restore must be put back first
    ],
    ids=["stopped", "just-made", "migrating", "script-running", "half-restored"],
)
def test_the_server_leaves_a_stopped_portal_alone_when(tmp_path, case):
    assert _left(tmp_path, **case) == "LEAVE"
    assert not (tmp_path / "tried").exists()


def test_the_server_starts_a_portal_cut_off_before_its_start_three_times_at_most(tmp_path):
    tried = tmp_path / "tried"
    for number in (1, 2, 3):
        assert _left(tmp_path) == "START"
        container, count, at = tried.read_text().split()
        assert (container, count) == ("abc123", str(number))
        assert _left(tmp_path) == "LEAVE"  # ten minutes apart
        tried.write_text(f"{container} {count} {int(at) - 700}\n")
    assert _left(tmp_path) == "LEAVE"
    tried.write_text(f"other99 3 {int(time.time())}\n")  # another container, a new count
    assert _left(tmp_path) == "START"


def test_the_agent_starts_it_and_says_so():
    text = (POC / "portal-agent.sh").read_text()
    part = text[text.index('[ -n "$(left_unstarted)" ]') : text.index("# Server tasks (D36). Not")]
    assert 'bash "$APP_DIR/infra/poc/start-portal.sh"' in part
    assert "INSERT INTO core_opsevent" in part and "UPDATED=1" in part
    # The words this replaces are the ones written above when an update left no result.
    assert text.count("The last update did not record its result") == 2


# --- words ------------------------------------------------------------------------------


def test_a_clean_up_that_cannot_reach_the_storage_says_so(tmp_path):
    text = (POC / "prune-backups.sh").read_text()
    part = text[text.index("# Set up on Keys and connections") : text.index("backup_inventory")]
    part = part[: part.rindex('"${COMPOSE[@]}"')]
    _program(tmp_path / "bin", "docker", 'echo "ERROR: not checked (x)"\nexit 1\n')
    done = _bash(
        f"set -euo pipefail\ntrap 'echo stopped at line' ERR\nCOMPOSE=(docker)\n"
        f"BACKUP_ROOT={tmp_path}\n{part}",
        tmp_path / "bin",
    )
    assert done.returncode == 1 and "stopped at line" not in done.stdout + done.stderr
    assert done.stdout.count("ERROR: not checked (x)") == 1  # told once, not tried again
    assert "ERROR" not in done.stderr


def test_a_restore_on_a_new_server_names_the_step_that_is_left():
    text = (POC / "restore-portal.sh").read_text()
    assert '[ "$WHERE" = offsite ] && [ "$(env_stage "$APP_DIR/.env")" = poc ]' in text
    assert "Make this the production site" in text and text.rstrip().endswith('$TEST_SYSTEM"')
    guide = Path("docs/disaster-recovery.md").read_text()
    restore = guide[guide.index("**Restore the data.**") : guide.index("**Check it.**")]
    assert "**Make this the production site**" in restore
    assert "**Open mail to the community**" in restore


# --- the records integrity run a restore starts -----------------------------------------


@pytest.mark.django_db
def test_a_new_run_is_no_mismatch_when_the_bucket_cannot_be_read():
    from core import offsite

    record_chain.start_epoch("restore")
    record_chain.seal_all(settle=None)
    with (
        mock.patch.object(offsite, "configured", return_value=True),
        mock.patch.object(
            record_chain,
            "offsite_anchors",
            side_effect=offsite.OffsiteError("SignatureDoesNotMatch"),
        ),
    ):
        result = record_chain.check_new_run("restore")
        assert result.ok and result.offsite == "not compared yet"
        # The nightly check still reports a bucket it can't read.
        assert not record_chain.verify().ok


def test_an_update_goes_on_when_its_backup_is_whole_here():
    text = (POC / "backup.sh").read_text()
    assert "--keep) KEEP_MARK=1; HERE_IS_ENOUGH=1 ;;" in text
    assert "--before-update) HERE_IS_ENOUGH=1 ;;" in text  # never a KEEP mark: those pile up
    assert 'backup.sh" --before-update' in (POC / "update-portal.sh").read_text()


@pytest.mark.parametrize(
    ("down", "backup", "outcome"),
    [
        ("", 0, "Backup before the update: 2027-01-01T0200Z"),
        ("", 1, "STOPPED 18 backup-failed"),
        ("web", 0, "Backup before the update: 2027-01-01T0200Z"),
        ("web", 1, "failed while the web site is not running; going on"),
        ("web_later", 1, "STOPPED 18 backup-failed"),
        ("postgres", 0, "the database is not running, so no backup can be taken first"),
    ],
    ids=["all_up", "failed", "web_down", "web_down_and_failed", "web_down_later", "database_down"],
)
def test_the_backup_before_an_update_runs_with_the_web_site_down(tmp_path, down, backup, outcome):
    """Only a stopped database skips it, and a portal that is down can still be repaired."""
    text = (POC / "update-portal.sh").read_text()
    start = text.index('if [ -z "${PREVIEW:-}" ] && [ "$AHEAD" -eq 0 ] && [ "${HOA_UPDATE_BACKUP')
    block = text[start : text.index('[ -n "${PREVIEW:-}" ] || [ "$AHEAD" -eq 1 ] || g merge')]
    script = tmp_path / "infra/poc/backup.sh"
    script.parent.mkdir(parents=True)
    script.write_text(
        f"touch {tmp_path}/ran; echo 'Backup done: /backups/2027-01-01T0200Z'; exit {backup}\n"
    )
    lib = (POC / "lib.sh").read_text()
    checks = lib[lib.index("backup_can_run() {") : lib.index("# heartbeat_line <short")]
    stubs = f"""set -euo pipefail
APP_DIR={tmp_path}; AHEAD=0; TARGET=new
g() {{ echo core/migrations/0099_x.py; }}
stop() {{ echo "STOPPED $1 $2"; exit "$1"; }}
services_not_ready() {{
  down={down}; if [ "$down" = web_later ] && [ -e {tmp_path}/ran ]; then down=web; fi
  for s in "$@"; do if [ "$s" = "$down" ]; then echo "$s"; fi; done
}}
"""
    done = _bash(stubs + checks + block + "echo WENT ON", tmp_path / "bin")
    assert outcome in done.stdout, done.stdout + done.stderr
    stopped = down in ("", "web_later") and backup
    assert done.returncode == (18 if stopped else 0)
    assert ("WENT ON" in done.stdout) is not bool(stopped)
