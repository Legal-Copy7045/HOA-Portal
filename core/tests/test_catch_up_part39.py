"""Catch-up after 0.179.7 (#606): server scripts on a half-restored database. Fictional
data only."""

from __future__ import annotations

import threading

import pytest

from core.tests.test_server_scripts_fail_safe import _app, _bash, _program, _run, _text, needs_bash


@needs_bash
@pytest.mark.parametrize("had", ["", "test-old-value"])
def test_backup_keys_typed_on_a_half_restored_database_are_kept(tmp_path, had):
    """Point 7: the way back may need those very keys, and they were taken out again."""
    marker = tmp_path / "restore-unfinished"
    marker.write_text("2026-12-24T0100Z\n")
    poc = _app(
        tmp_path,
        "setup-offsite-backups.sh",
        env=f"S3_BUCKET=files\nBACKUP_S3_SECRET_ACCESS_KEY={had}\n",
    )
    _program(tmp_path / "bin", "docker", "exit 1")
    (poc / "start-portal.sh").write_text("touch started\n")
    done = _run(
        poc / "setup-offsite-backups.sh",
        stdin=f"{'a' * 32}\nlakeview-copies\ntest-new-id\ntest-new-value\n",
        PATH=f"{tmp_path}/bin:/usr/bin:/bin",
        HOA_RESTORE_MARKER=str(marker),
    )
    assert done.returncode == 0, done.stderr
    assert "BACKUP_S3_BUCKET=lakeview-copies" in (tmp_path / ".env").read_text()
    assert "half restored" in done.stderr and "--offsite" in done.stderr
    assert not (tmp_path / "started").exists()
    # Earlier keys stay beside them: the new ones were not checked.
    kept = [p.read_text() for p in tmp_path.glob(".env.kept-*")]
    assert len(kept) == bool(had) and all(had in text for text in kept)


@needs_bash
def test_the_agent_starts_no_server_task_from_a_half_restored_database(tmp_path):
    """Point 6: an old request in the backup would run."""
    agent = _text("portal-agent.sh")
    block = agent[agent.index('if [ "$UPDATED" -eq 0 ] && ! half_restored') :]
    block = block[: block.index("\nfi") + 3]
    marker = tmp_path / "restore-unfinished"
    script = f"UPDATED=0; process_host_task() {{ echo ran; }}\n{block}"
    assert _bash(script, HOA_RESTORE_MARKER=str(marker)).stdout == "ran\n"
    marker.write_text("x\n")
    assert _bash(script, HOA_RESTORE_MARKER=str(marker)).stdout == ""


@needs_bash
def test_a_copy_that_could_not_be_renamed_survives_the_clean_up(tmp_path):
    """#609 point 1: the message said it was kept, and the script's exit deleted it."""
    env, copy = tmp_path / ".env", tmp_path / ".env.before-usps"
    env.write_text("USPS_USER=new\n")
    copy.write_text("USPS_USER=old\n")
    done = _bash(
        "env_restore_keys() { return 1; }; mv() { return 1; }\n"
        f"env_undo {env} {copy} 'USPS settings' USPS_USER || true; env_discard_backup {copy}"
    )
    assert f"in {copy}." in done.stderr and copy.read_text() == "USPS_USER=old\n"


def test_the_scan_reader_in_its_container_serves_only_the_worker(tmp_path, monkeypatch, caplog):
    """#615 point 1: a program inside could hold a request open and put the clean-up off."""
    from core import pdf_reader

    monkeypatch.setattr(pdf_reader, "clear_leftovers", lambda: 0)
    monkeypatch.setattr(pdf_reader, "make_picture", lambda folder, **k: f"{folder}/in.pdf")
    server = pdf_reader._Server(str(tmp_path / "r.s"), alone=True)
    thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.05})
    thread.start()
    try:
        address = str(tmp_path / "r.s")
        assert pdf_reader.ping(address)  # the health check, from inside
        with pytest.raises(pdf_reader.ReaderError, match="refused"):
            pdf_reader.draw_page(b"\x89PNG", 1, address=address)
        assert "from inside the container" in caplog.text
        # The worker's own number is 0 in here: it is in another container.
        monkeypatch.setattr(pdf_reader.struct, "unpack", lambda *a: (0, 0, 0))
        assert pdf_reader.draw_page(b"\x89PNG", 1, address=address) == b"\x89PNG"
    finally:
        server.shutdown()
        server.server_close()
        thread.join()
