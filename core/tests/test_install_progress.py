"""b083: the install, start and update scripts say what they are doing during
long waits. phase_run (lib.sh) prints a start line, a heartbeat every
HEARTBEAT_SECONDS and the time taken, and keeps the command's exit status."""

from __future__ import annotations

import os
import re
import shutil
import signal
import subprocess  # nosec B404 - runs the repository's own script text
import time
from pathlib import Path

import pytest

POC = Path("infra/poc")
BASH = shutil.which("bash") or "/bin/bash"


@pytest.fixture(autouse=True)
def _signals_not_ignored():
    """bash can neither trap nor reset a signal that was ignored when it started,
    and a process started in the background from a non-interactive shell starts
    with SIGINT ignored, its children too (0.89.0: a gate run started that way
    failed the Ctrl-C and trap tests with ``trap -- '' SIGINT``). These tests are
    about phase_run's own traps, so the bash they start gets the default
    handling, as at a terminal; the test process's own setting comes back after."""
    ignored = [s for s in (signal.SIGINT, signal.SIGTERM) if signal.getsignal(s) == signal.SIG_IGN]
    for sig in ignored:
        signal.signal(sig, signal.SIG_DFL)
    yield
    for sig in ignored:
        signal.signal(sig, signal.SIG_IGN)


def _run(snippet: str, **env: str) -> subprocess.CompletedProcess:
    script = f"set -uo pipefail\nsource infra/poc/lib.sh\n{snippet}\n"
    return subprocess.run(  # noqa: S603  # nosec B603
        [BASH, "-c", script],
        capture_output=True,
        text=True,
        env={"PATH": "/usr/bin:/bin", **env},
        timeout=60,
        check=False,
    )


def test_heartbeat_every_interval_and_finish_line():
    done = _run(
        'pending() { echo "the database set-up"; }\n'
        'phase_run "setting up the database" '
        '"Setting up the database (usually 2-5 minutes)..." pending sleep 3\n'
        "echo rc=$?",
        HEARTBEAT_SECONDS="1",
        HEARTBEAT_TICK="0.2",
    )
    lines = done.stdout.splitlines()
    assert lines[0] == "Setting up the database (usually 2-5 minutes)..."
    beats = [ln for ln in lines if ln.startswith("Still working: setting up the database (")]
    assert len(beats) >= 2
    assert "still waiting for the database set-up" in beats[0]
    assert re.search(r"Finished: setting up the database \(took \d+ s\)", done.stdout)
    assert lines[-1] == "rc=0"


# phase_run polls the command every HEARTBEAT_TICK and counts whole seconds
# ($SECONDS), so the time a quick command "took" depends on the machine's
# speed and load (0.89.0: 2 s on a busy GitHub runner). What these tests own
# is the threshold: a command that ends before HEARTBEAT_SECONDS gets no
# heartbeat line, and the time is reported in whole seconds below it.
QUICK_LIMIT = 30


def _took(done: subprocess.CompletedProcess, pattern: str) -> int:
    found = re.search(pattern, done.stdout)
    assert found, done.stdout
    return int(found.group(1))


def test_no_heartbeat_for_a_quick_command():
    done = _run(
        'phase_run "x" "Starting..." "" true',
        HEARTBEAT_SECONDS=str(QUICK_LIMIT),
        HEARTBEAT_TICK="0.1",
    )
    assert "Still working" not in done.stdout
    assert done.stdout.splitlines()[0] == "Starting..."
    assert _took(done, r"Finished: x \(took (\d+) s\)") < QUICK_LIMIT


def test_exit_status_is_kept_and_failure_is_reported():
    done = _run(
        'phase_run "x" "Starting..." "" bash -c "exit 7"\necho rc=$?',
        HEARTBEAT_SECONDS=str(QUICK_LIMIT),
        HEARTBEAT_TICK="0.1",
    )
    assert done.stdout.splitlines()[-1] == "rc=7"
    assert _took(done, r"Stopped: x \(after (\d+) s; see the messages above\)") < QUICK_LIMIT
    assert "Finished" not in done.stdout


def test_command_output_passes_through():
    done = _run('phase_run "x" "Go..." "" echo from-the-command')
    assert "from-the-command" in done.stdout


def test_format_elapsed():
    done = _run("format_elapsed 5; format_elapsed 120; format_elapsed 125")
    assert done.stdout.split("\n")[:3] == ["5 s", "2 min", "2 min 5 s"]


def test_pending_services_named_in_plain_words():
    ps = (
        "postgres|running|healthy|0\\nmigrate|running||0\\nclamav|running|starting|0\\n"
        "web|created||0\\nworker|running||0\\ncreate-bucket|exited||0\\ncloudflared|running|healthy|0"
    )
    done = _run(f"fake() {{ printf '{ps}\\n'; }}\nCOMPOSE=(fake)\npending_services_words")
    assert done.stdout == "the database set-up, the virus scanner (ClamAV), the web site"
    assert "migrate" not in done.stdout and "clamav" not in done.stdout


def test_pending_is_empty_when_all_ready_or_compose_fails():
    done = _run(
        "fake() { printf 'web|running|healthy|0\\n'; }\nCOMPOSE=(fake)\npending_services_words"
    )
    assert done.stdout == ""
    done = _run("fake() { return 1; }\nCOMPOSE=(fake)\npending_services_words")
    assert done.stdout == "" and done.returncode == 0


def test_scripts_use_the_shared_helper_with_the_phase_lines():
    start = (POC / "start-portal.sh").read_text()
    assert start.count("phase_run ") == 4  # build, start; a slow database set-up, start again
    assert "Building the portal image" in start
    assert "sets up the database (usually 5-15 minutes)" in start
    assert "virus signatures (up to 10 minutes)" in start
    assert "pending_services_words" in start
    # the existing lines and the failure path are unchanged
    assert (
        'echo "==> Starting (migrations run first, as the owner role; '
        'unchanged services keep running)"' in start
    )
    assert "Some services are not healthy yet; status below." in start
    install = (POC / "install.sh").read_text()
    assert "heartbeat_line" in install
    assert "CHECK_WAIT" in install and "exit 1" in install
    # one helper, no copies of the loop
    for name in ("install.sh", "start-portal.sh", "update-portal.sh"):
        assert "kill -0" not in (POC / name).read_text()


def test_progress_lines_carry_no_secrets_or_addresses():
    lib = (POC / "lib.sh").read_text()
    block = lib[lib.index("format_elapsed()") : lib.index("# offsite_pick")]
    assert not re.search(r"https?://|token|password", block, re.I)


def test_scripts_parse():
    for name in ("lib.sh", "install.sh", "start-portal.sh", "update-portal.sh"):
        done = subprocess.run(  # noqa: S603  # nosec B603
            [BASH, "-n", str(POC / name)], capture_output=True, text=True, check=False
        )
        assert done.returncode == 0, done.stderr


def _alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    # A finished child not yet reaped by anyone shows as a zombie.
    try:
        stat = Path(f"/proc/{pid}/stat").read_text()
    except (FileNotFoundError, ProcessLookupError):  # it ended just now
        return False
    return not stat.split(") ", 1)[1].startswith("Z")


@pytest.mark.parametrize(("sig", "status"), [("INT", 130), ("TERM", 143)])
def test_ctrl_c_stops_the_running_step_too(tmp_path, sig, status):
    """Release review R-7: Ctrl-C (or a stop signal) during a phase stops
    the backgrounded command as well and exits non-zero, so a re-run never
    overlaps it."""
    pidfile = tmp_path / "child.pid"
    script = (
        "set -uo pipefail\nsource infra/poc/lib.sh\n"
        f'phase_run "x" "Starting..." "" bash -c \'echo $$ > {pidfile}; exec sleep 60\'\n'
        "echo after\n"
    )
    proc = subprocess.Popen(  # noqa: S603  # nosec B603
        [BASH, "-c", script],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        env={"PATH": "/usr/bin:/bin", "HEARTBEAT_TICK": "0.1"},
    )
    try:
        for _ in range(100):
            if pidfile.exists() and pidfile.read_text().strip():
                break
            time.sleep(0.05)
        child = int(pidfile.read_text())
        assert _alive(child)
        proc.send_signal(getattr(signal, f"SIG{sig}"))
        out, _ = proc.communicate(timeout=20)
    finally:
        if proc.poll() is None:
            proc.kill()
    assert proc.returncode == status
    assert "Stopped: interrupted" in out
    assert "after" not in out
    for _ in range(50):
        if not _alive(child):
            break
        time.sleep(0.1)
    assert not _alive(child)


def test_phase_run_restores_the_callers_traps():
    done = _run(
        'trap \'echo caller\' INT\nphase_run "x" "Starting..." "" true\ntrap -p INT\ntrap -p TERM\n'
    )
    assert "trap -- 'echo caller' SIGINT" in done.stdout
    assert "SIGTERM" not in done.stdout
