"""Catch-up part 41: a restore that stops at a bad moment, and the development clean-up.
Scripts run with stand-ins for the system commands; nothing here touches the machine."""

from __future__ import annotations

import subprocess  # nosec B404

import pytest

from core.tests.test_dev_cleanup import dev_cleanup
from core.tests.test_server_scripts_fail_safe import (
    BASH,
    POC,
    _bash,
    _text,
    needs_bash,
    script_env,
)

SAFETY = "2026-12-24T0100Z"


def _finish() -> str:
    text = _text("restore-portal.sh")
    return text[text.index("finish() {") : text.index("trap finish EXIT")]


@needs_bash
def test_a_restore_stopped_before_the_portal_was_leaves_no_marker(tmp_path):
    """#606: a stop signal between the marker and the stop left a whole database marked."""
    text = _text("restore-portal.sh")
    main = text[text.index('echo "==> Stopping the portal"') : text.index("STOPPED=1\n")]
    assert "STOPPED=0\nMARKED=0" in text
    script = f"""set -euo pipefail
source {POC}/lib.sh
STOPPED=0 MARKED=0 AGAIN=0 SAFETY={SAFETY} BACKUP_ROOT={tmp_path} COMPOSE=(true)
remove_work() {{ :; }}
load_backup() {{ echo loaded; }}
{_finish()}
trap finish EXIT
trap 'exit 143' TERM INT
{main}
[ -e "$RESTORE_MARKER" ] && echo marked
kill -TERM $$
sleep 5"""
    marker = tmp_path / "restore-unfinished"
    done = subprocess.run(  # noqa: S603  # nosec B603
        [BASH, "-c", script],
        capture_output=True,
        text=True,
        env=script_env({"PATH": "/usr/bin:/bin", "HOA_RESTORE_MARKER": str(marker)}),
        check=False,
    )
    assert done.returncode == 143 and "marked" in done.stdout, done.stderr
    assert "loaded" not in done.stdout and not marker.exists()


@needs_bash
def test_the_marker_comes_back_without_new_space_when_the_portal_does_not_start(tmp_path):
    """#622: with a full disk it could not be written again."""
    marker = tmp_path / "restore-unfinished"
    env = {"HOA_RESTORE_MARKER": str(marker)}
    text = _text("restore-portal.sh")
    aside = text[text.index('mv -f "$RESTORE_MARKER" "$RESTORE_MARKER.loaded"') :].split("\n")[0]
    marker.write_text(f"{SAFETY}\n")
    assert _bash(aside, **env).returncode == 0 and not marker.exists()
    (tmp_path / "restore-unfinished.new").mkdir()  # no new marker can be written
    done = _bash(
        f"""STOPPED=1 MARKED=1 SAFETY={SAFETY} BACKUP_ROOT={tmp_path} COMPOSE=(true)
remove_work() {{ :; }}
load_backup() {{ return 1; }}
{_finish()}
finish""",
        **env,
    )
    assert "NOT put back" in done.stdout and "could not be written" not in done.stdout
    assert marker.read_text() == f"{SAFETY}\n"
    assert not (tmp_path / "restore-unfinished.loaded").exists()


def test_the_clean_up_never_leaves_the_server_the_environment_names(monkeypatch):
    """#622: without PGHOST the address could mean another server on this machine."""
    ran = []
    monkeypatch.setattr(dev_cleanup, "_run", lambda cmd, **kw: ran.append(cmd) or "")
    for name in ("PGHOST", "PGHOSTADDR", "PGSERVICE", "PGSERVICEFILE"):
        monkeypatch.delenv(name, raising=False)
    dev_cleanup._psql("postgres:///postgres", "select 1")
    monkeypatch.setenv("PGHOST", "/run/other-server")
    dev_cleanup._psql("postgres://localhost/postgres", "select 1")
    assert len(ran) == 2
    with pytest.raises(SystemExit, match="name the database server"):
        dev_cleanup._psql("postgres:///postgres", "select 1")
    assert len(ran) == 2


@needs_bash
@pytest.mark.parametrize("waiting", [True, False])
def test_a_second_restart_never_takes_the_first_ones_marker(tmp_path, waiting):
    """#595: they shared one marker, so the first one's timeout was told on the second."""
    marker = tmp_path / "marker"
    marker.write_text("21 1700000000\n")
    folder = tmp_path / "bin"
    folder.mkdir()
    unit = "hoa-reboot-21.service" if waiting else "none"
    for name, body in {
        "id": "echo 0",
        "pgrep": "exit 1",
        "systemctl": f'[ "$3" = {unit} ]',
        "systemd-run": f'echo asked >"{tmp_path}/asked"',
    }.items():
        (folder / name).write_text(f"#!/bin/bash\n{body}\n")
        (folder / name).chmod(0o755)
    done = subprocess.run(  # noqa: S603  # nosec B603
        [BASH, str(POC / "reboot-server.sh"), "22"],
        capture_output=True,
        text=True,
        env=script_env({"PATH": f"{folder}:/usr/bin:/bin", "HOA_REBOOT_MARKER": str(marker)}),
        check=False,
    )
    assert (tmp_path / "asked").exists() is not waiting
    if waiting:
        assert done.returncode == 3 and "asked for earlier" in done.stderr
        assert marker.read_text() == "21 1700000000\n"
    else:
        assert done.returncode == 0 and marker.read_text().startswith("22 "), done.stderr
