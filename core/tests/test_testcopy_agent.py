"""The test box's server tasks on the VM (D132): fixed scripts with no
arguments, and the guards the scripts themselves keep."""

from __future__ import annotations

import re
import subprocess  # nosec B404 - runs the repository's own scripts

import pytest

from core.tests.test_host_tasks_agent import BASH, POC, TASKS, _finish, _run, _script, needs_bash

SEND = (POC / "send-test-copy.sh").read_text()
REFRESH = (POC / "refresh-test-copy.sh").read_text()
AGENT = (POC / "portal-agent.sh").read_text()


@pytest.fixture
def tvm(tmp_path):
    """A fake VM with the two scripts and a fake docker."""
    poc = tmp_path / "infra" / "poc"
    poc.mkdir(parents=True)
    log = tmp_path / "ran.log"
    for script in ("send-test-copy.sh", "refresh-test-copy.sh"):
        _script(poc / script, f'echo "{script} $*" >> "{log}"\necho "Done: masked copy."\n')
    (tmp_path / "bin").mkdir()
    _script(tmp_path / "bin" / "docker", "exit 0\n")
    return tmp_path


@needs_bash
def test_the_refresh_runs_its_fixed_script_without_arguments(tvm):
    # send_test_copy needs a board member's approval on record (D136): its
    # run is in core/tests/test_browser_ops_agent.py.
    result, psql = _run(tvm, "7|refresh_test_copy")
    assert result.returncode == 0, result.stderr
    assert (tvm / "ran.log").read_text() == "refresh-test-copy.sh \n"
    assert "[state=succeeded]" in _finish(psql)


def test_the_case_entries_are_fixed_commands():
    for kind, script, approval in (
        ("send_test_copy", "send-test-copy.sh", True),
        ("refresh_test_copy", "refresh-test-copy.sh", False),
    ):
        entry = re.search(rf"^\s*{kind}\)\n(.*?);;", TASKS, re.M | re.S).group(1)
        assert f'TASK_CMD=(bash "$APP_DIR/infra/poc/{script}")' in entry
        assert ("TASK_NEEDS_APPROVAL=1" in entry) is approval


def test_send_script_masks_a_copy_and_never_the_live_database():
    assert "takes no arguments" in SEND and 'ENVIRONMENT_NAME:-production}" = production' in SEND
    assert 'backup_mac.py" verify' in SEND  # the backup is checked first
    assert 'COPY_DB="hoa_maskcopy_' in SEND and '"$COPY_DB" != "$LIVE_DB"' in SEND
    # Masked before anything is dumped, and the dump goes straight to the sealer.
    mask = SEND.index("mask_copy --copy-db")
    dump = SEND.index("pg_dump -h 127.0.0.1")
    assert mask < dump
    assert re.search(r"\ndump_masked \| [^\n]*testcopy_seal", SEND)
    assert "trap finish EXIT" in SEND and "DROP DATABASE IF EXISTS" in SEND
    assert ">" not in SEND[dump : SEND.index("testcopy_seal --stamp")].replace("2>", "")


def test_refresh_script_runs_only_on_the_test_box_and_cleans_up():
    assert '"$(env_value ENVIRONMENT)" = test' in REFRESH
    assert "testcopy_fetch --stamp" in REFRESH and "empty-database.sql" in REFRESH
    assert REFRESH.index('testcopy_fetch --stamp "') < REFRESH.rindex("/empty-database.sql")
    assert "testcopy_finish --stamp" in REFRESH and "apply_db_grants" in REFRESH
    assert "shred -u" in REFRESH and "trap finish EXIT" in REFRESH


@needs_bash
@pytest.mark.parametrize("script", ["send-test-copy.sh", "refresh-test-copy.sh"])
def test_scripts_parse_and_refuse_arguments(script):
    subprocess.run([BASH, "-n", str(POC / script)], check=True)  # noqa: S603  # nosec B603
    text = (POC / script).read_text()
    assert '[ "$#" -eq 0 ]' in text


def test_the_agent_checks_the_soak_rule_before_installing():
    check = AGENT.index("release_soak_check")
    assert check < AGENT.index('bash "$APP_DIR/infra/poc/update-portal.sh"')
    assert "MASKCOPY-HOOK" in AGENT


def test_a_refresh_keeps_the_test_boxs_automatic_installs_on():
    """D-AUTOINSTALL (owner 2026-12-11: "I don't want it to turn off"): the
    box's own switch and last tried release are read before the database is
    emptied and put back after the copy is loaded and migrated; only t/f and
    hex are kept, and the value goes in as a psql variable."""
    read = REFRESH.index("SELECT auto_install FROM core_updatestatus")
    empty = REFRESH.rindex('<"$APP_DIR/infra/poc/empty-database.sql"')
    grants = REFRESH.rindex("migrate manage apply_db_grants")
    put = REFRESH.index("UPDATE core_updatestatus SET auto_install = true")
    assert read < empty < grants < put
    assert "tr -cd 'tf'" in REFRESH and "tr -cd '0-9a-f'" in REFRESH
    assert "auto_install_commit = :'commit'" in REFRESH
    assert 'if [ "$AUTO_ON" = t ]; then' in REFRESH
