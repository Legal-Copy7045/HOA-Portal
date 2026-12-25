"""Milestone 4: file-store export and import used by backups and the
restore drill."""

import io
import tarfile

import pytest
from django.core.files.base import ContentFile
from django.core.files.storage import InMemoryStorage
from django.core.management import CommandError, call_command

from core.backups import export_files, import_files


def _store(**files):
    store = InMemoryStorage()
    for name, data in files.items():
        store.save(name.replace("__", "/"), ContentFile(data))
    return store


def test_round_trip_keeps_names_and_contents():
    source = _store(attachments__a__plan_pdf=b"%PDF-1", documents__v1_bin=b"\x00\x01")
    buf = io.BytesIO()
    assert export_files(buf, storage=source) == 2
    target = InMemoryStorage()
    buf.seek(0)
    assert import_files(buf, storage=target) == 2
    with target.open("attachments/a/plan_pdf") as fh:
        assert fh.read() == b"%PDF-1"


def test_existing_files_are_kept_unless_overwrite():
    source = _store(x__f=b"new")
    target = _store(x__f=b"old")
    buf = io.BytesIO()
    export_files(buf, storage=source)
    buf.seek(0)
    assert import_files(buf, storage=target) == 0
    with target.open("x/f") as fh:
        assert fh.read() == b"old"


def test_a_file_stored_while_the_archive_is_read_is_kept():
    """Release 0.158 review (#461): without overwrite nothing is replaced."""

    class Busy(InMemoryStorage):
        asked = 0

        def exists(self, name):
            self.asked += 1
            if self.asked == 2:
                self.save("x/f", ContentFile(b"theirs"))
            return super().exists(name)

    source = _store(x__f=b"archived")
    buf = io.BytesIO()
    export_files(buf, storage=source)
    buf.seek(0)
    target = Busy()
    assert import_files(buf, storage=target) == 0
    with target.open("x/f") as fh:
        assert fh.read() == b"theirs"


def test_unsafe_paths_in_an_archive_are_ignored():
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w") as tar:
        for name in ("../escape", "/abs/path", "ok/file"):
            info = tarfile.TarInfo(name)
            info.size = 1
            tar.addfile(info, io.BytesIO(b"x"))
    buf.seek(0)
    target = InMemoryStorage()
    assert import_files(buf, storage=target) == 1
    assert target.exists("ok/file")


def test_a_cut_off_archive_never_removes_the_file_it_would_replace():
    """CodeRabbit sweep (core): with overwrite, the member is read in full
    before the stored object is deleted."""
    target = InMemoryStorage()
    target.save("docs/a.txt", ContentFile(b"original"))
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w") as tar:
        info = tarfile.TarInfo("docs/a.txt")
        data = b"replacement " * 2000
        info.size = len(data)
        tar.addfile(info, io.BytesIO(data))
    cut = io.BytesIO(buf.getvalue()[: 512 + 1000])  # the header and part of the data
    with pytest.raises(tarfile.TarError):
        import_files(cut, storage=target, overwrite=True)
    assert target.open("docs/a.txt").read() == b"original"


def test_push_backup_needs_a_bucket(settings):
    settings.BACKUP_S3_BUCKET = ""
    with pytest.raises(CommandError, match="Keys and connections"):
        call_command("push_backup", name="db.dump.enc")


def test_push_backup_refuses_odd_names(settings):
    settings.BACKUP_S3_BUCKET = "hoa-backups"
    with pytest.raises(CommandError, match="Bad backup name"):
        call_command("push_backup", name="../etc/passwd")


@pytest.mark.django_db
def test_overwrite_import_is_break_glass_and_imports_are_audited(tmp_path):
    from django.core.management import CommandError, call_command

    from audit.models import AuditEvent

    archive = tmp_path / "files.tar"
    call_command("export_files", out=str(archive))
    assert AuditEvent.objects.filter(action="backup.files_exported").exists()
    with pytest.raises(CommandError):
        call_command("import_files", source=str(archive), overwrite=True)
    call_command("import_files", source=str(archive))
    assert AuditEvent.objects.filter(action="backup.files_imported").exists()


@pytest.mark.django_db
def test_an_export_file_is_the_owners_only_and_a_failed_import_is_audited(tmp_path):
    """CodeRabbit sweep (core): the plain archive is mode 0600; an import
    that stops part way is still recorded."""
    import os
    import stat

    from audit.models import AuditEvent

    archive = tmp_path / "files.tar"
    old = os.umask(0o022)
    try:
        call_command("export_files", out=str(archive))
    finally:
        os.umask(old)
    assert stat.S_IMODE(archive.stat().st_mode) == 0o600
    broken = tmp_path / "broken.tar"
    broken.write_bytes(b"not a tar archive at all" * 40)
    with pytest.raises(tarfile.TarError):
        call_command("import_files", source=str(broken))
    event = AuditEvent.objects.get(action="backup.files_imported")
    assert event.outcome == "failure" and event.metadata["failed"] is True
    assert event.metadata["count"] == 0


@pytest.mark.django_db
def test_a_restore_that_stops_part_way_records_how_many_files_it_stored(tmp_path, monkeypatch):
    """Stand-in SIR-510."""
    from audit.models import AuditEvent
    from core.management.commands import import_files as command

    def stops_after_two(fileobj, *, overwrite, on_file):
        on_file(1)
        on_file(2)
        raise RuntimeError("cut off")

    monkeypatch.setattr(command, "import_files", stops_after_two)
    archive = tmp_path / "a.tar"
    archive.write_bytes(b"")
    with pytest.raises(RuntimeError):
        call_command("import_files", source=str(archive))
    event = AuditEvent.objects.get(action="backup.files_imported")
    assert event.metadata["count"] == 2 and event.outcome == "failure"


def test_backup_scripts_keep_the_password_off_the_command_line():
    from pathlib import Path

    for name in ("backup.sh", "restore-drill.sh"):
        text = Path("infra/poc", name).read_text()
        assert 'PGPASSWORD="$OWNER_PW" "${' in text
        assert '-e PGPASSWORD="' not in text
    assert "HMAC-SHA256" in Path("infra/poc/backup.sh").read_text()
    assert "keyed checksum" in Path("infra/poc/restore-drill.sh").read_text()


def test_scanner_reloads_in_place():
    from pathlib import Path

    assert "ConcurrentDatabaseReload no" in Path("docker/clamav/clamd.conf").read_text()
    assert (
        "docker/clamav/clamd.conf:/etc/clamav/clamd.conf:ro"
        in Path("docker-compose.tunnel.yml").read_text()
    )


def test_r2_switch_keeps_the_local_store_optional():
    from pathlib import Path

    compose = Path("docker-compose.yml").read_text()
    assert 'profiles: ["local-store"]' in compose
    assert "required: false" in compose
    # D136: the move is a server task; the script never sees a key.
    script = Path("infra/poc/file-store-move.sh").read_text()
    assert "manage.py file_store_move" in script and "check_storage" in script
    assert "read -r" not in script


@pytest.mark.django_db
def test_too_large_upload_gets_a_page_people_can_act_on(client, settings):
    settings.DOCUMENT_MAX_BYTES = 10
    response = client.post("/", data=b"x" * 1_200_000, content_type="application/octet-stream")
    assert response.status_code == 413 and b"smaller groups" in response.content
