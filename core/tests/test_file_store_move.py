"""Moving files to Cloudflare R2 (D136): every file copied, checked by count
and SHA-256 before the switch, a mismatch refused, back until the local
copies are removed, progress on the task's row."""

from __future__ import annotations

from unittest import mock

import pytest
from django.core.files.base import ContentFile
from django.core.files.storage import InMemoryStorage

from community.models import Role
from community.tests.factories import make_member
from core import file_store
from core.models import FileStoreSwitch, HostTask

pytestmark = pytest.mark.django_db


@pytest.fixture
def stores(monkeypatch):
    local, r2 = InMemoryStorage(), InMemoryStorage()
    for i in range(30):
        local.save(f"documents/{i:02d}/file-{i}.pdf", ContentFile(f"fictional {i}".encode()))
    monkeypatch.setattr(file_store, "local_storage", lambda: local)
    monkeypatch.setattr(file_store, "r2_storage", lambda: r2)
    monkeypatch.setattr(file_store, "r2_configured", lambda: True)
    return local, r2


def test_move_to_r2_copies_checks_and_switches(stores):
    local, r2 = stores
    task = HostTask.objects.create(
        kind="files_to_r2", requested_by=make_member(roles=[Role.SYSADMIN])
    )
    counts = file_store.move("r2", task_id=task.pk)
    assert counts == {"total": 30, "copied": 30, "kept": 0, "unknown": 0}
    assert file_store.keys(r2) == file_store.keys(local)
    assert file_store.current_target() == "r2" and FileStoreSwitch.objects.get().files == 30
    task.refresh_from_db()
    assert task.progress == "30 of 30 files copied and checked"
    # The local copies are kept.
    assert len(file_store.keys(local)) == 30


def test_a_note_that_fails_after_the_switch_never_fails_the_move(stores, monkeypatch):
    """The files have moved: reported as failed, the move would be run again (#558)."""
    from django.db import OperationalError

    real = file_store._progress

    def progress(task_id, text):
        if FileStoreSwitch.objects.exists():
            raise OperationalError("gone away")
        real(task_id, text)

    monkeypatch.setattr(file_store, "_progress", progress)
    assert file_store.move("r2")["copied"] == 30
    assert file_store.current_target() == "r2"


def test_a_file_that_differs_stops_the_switch(stores, monkeypatch):
    _, r2 = stores
    real_save = r2.save

    def corrupt(name, content, *a, **kw):
        if name.endswith("file-7.pdf"):
            content = ContentFile(b"changed on the way")
        return real_save(name, content, *a, **kw)

    monkeypatch.setattr(r2, "save", corrupt)
    with pytest.raises(file_store.MoveError, match="differ"):
        file_store.move("r2")
    assert not FileStoreSwitch.objects.exists()
    assert file_store.current_target() == "local"


def test_a_missing_file_stops_the_switch(stores, monkeypatch):
    _, r2 = stores
    monkeypatch.setattr(r2, "exists", lambda name: False)
    monkeypatch.setattr(r2, "save", lambda name, content, *a, **kw: name)
    with pytest.raises(file_store.MoveError, match="missing"):
        file_store.move("r2")
    assert not FileStoreSwitch.objects.exists()


def test_back_and_then_remove_the_local_copies(stores):
    local, r2 = stores
    file_store.move("r2")
    r2.save("documents/new/after-move.pdf", ContentFile(b"added in R2"))
    file_store.move("local")
    assert "documents/new/after-move.pdf" in file_store.keys(local)
    assert file_store.current_target() == "local"
    file_store.move("r2")
    assert file_store.move_problem("remove_local") == ""
    counts = file_store.move("remove_local")
    assert counts["removed"] == 31 and file_store.keys(local) == []
    assert file_store.current_target() == "r2_only"
    assert "cannot move back" in file_store.move_problem("local")


def test_moves_are_refused_in_the_wrong_state(stores, monkeypatch):
    assert "Only after a move" in file_store.move_problem("remove_local")
    assert "already on the server" in file_store.move_problem("local")
    monkeypatch.setattr(file_store, "r2_configured", lambda: False)
    assert "Keys and connections" in file_store.move_problem("r2")


def test_portal_storage_follows_the_switch(settings, monkeypatch):
    seen = {}

    def fake_init(self, **options):
        seen.update(options)

    monkeypatch.setattr(file_store.S3Storage, "__init__", fake_init)
    monkeypatch.setattr(
        file_store,
        "r2_options",
        lambda: {"endpoint_url": "https://r2.example.invalid", "bucket_name": "files"},
    )
    file_store.PortalStorage(endpoint_url="http://seaweedfs:8333", bucket_name="hoa-private")
    assert seen["endpoint_url"] == "http://seaweedfs:8333"
    file_store.record("r2", 1)
    file_store.PortalStorage(endpoint_url="http://seaweedfs:8333", bucket_name="hoa-private")
    assert seen["endpoint_url"] == "https://r2.example.invalid"
    # The restore drill's copy never follows the switch in its restored data.
    settings.FILE_STORE_FORCE_LOCAL = True
    file_store.PortalStorage(endpoint_url="http://seaweedfs:8333", bucket_name="hoa-private")
    assert seen["endpoint_url"] == "http://seaweedfs:8333"


def test_the_page_shows_progress(client):
    import time

    from django.urls import reverse

    admin = make_member(roles=[Role.SYSADMIN])
    client.force_login(admin)
    session = client.session
    session["account_authentication_methods"] = [
        {"method": "mfa", "type": "totp", "at": time.time()}
    ]
    session.save()
    HostTask.objects.create(
        kind="files_to_r2", requested_by=admin, state="running", progress="25 of 30 files copied"
    )
    page = client.get(reverse("file_store")).content.decode()
    assert "25 of 30 files copied" in page


# --- Files saved, deleted or read around the switch (CodeRabbit sweep, uploads-pdf) ------------


def _while_checking(monkeypatch, action):
    """Run ``action`` once, after everything was copied and before the last pass."""
    real, done = file_store.copy_all, []

    def copy_all(*args, **kwargs):
        counts = real(*args, **kwargs)
        if not done:
            done.append(True)
            action()
        return counts

    monkeypatch.setattr(file_store, "copy_all", copy_all)


def test_a_file_saved_or_deleted_during_the_move_is_carried_over(stores, monkeypatch):
    local, r2 = stores

    def meanwhile():
        local.save("documents/late/late.pdf", ContentFile(b"uploaded meanwhile"))
        local.delete("documents/03/file-3.pdf")

    _while_checking(monkeypatch, meanwhile)
    counts = file_store.move("r2")
    assert counts == {"total": 30, "copied": 31, "kept": 0, "unknown": 0}
    assert file_store.keys(r2) == file_store.keys(local)
    assert r2.open("documents/late/late.pdf").read() == b"uploaded meanwhile"
    assert not r2.exists("documents/03/file-3.pdf")
    assert FileStoreSwitch.objects.get().files == 30


def test_the_move_back_carries_late_files_too(stores, monkeypatch):
    local, r2 = stores
    file_store.move("r2")
    _while_checking(monkeypatch, lambda: r2.save("documents/late/late.pdf", ContentFile(b"in R2")))
    file_store.move("local")
    assert local.exists("documents/late/late.pdf")


def test_a_file_deleted_while_it_is_copied_does_not_stop_the_move(stores, monkeypatch):
    local, r2 = stores
    real, done = file_store._digest, []

    def digest(storage, key):
        if storage is local and key.endswith("file-5.pdf") and not done:
            done.append(True)
            local.delete(key)
        return real(storage, key)

    monkeypatch.setattr(file_store, "_digest", digest)
    assert file_store.move("r2")["total"] == 29 and not r2.exists("documents/05/file-5.pdf")


def test_uploads_wait_for_the_last_pass(stores, monkeypatch):
    """The switch is recorded under the lock every upload shares."""
    from django.db import connection
    from django.test.utils import CaptureQueriesContext

    with CaptureQueriesContext(
        connection,
    ) as queries:
        file_store.move("r2")
        with file_store.uploading():
            pass
    sql = [q["sql"] for q in queries]
    held = next(i for i, q in enumerate(sql) if "pg_advisory_xact_lock(" in q)
    switched = next(i for i, q in enumerate(sql) if 'INSERT INTO "core_filestoreswitch"' in q)
    shared = next(i for i, q in enumerate(sql) if "lock_shared(" in q)
    assert held < switched
    numbers = [q.split("lock")[1].split("(")[1] for q in (sql[held], sql[shared])]
    assert numbers[0] == numbers[1]  # the same lock


def test_a_database_that_cannot_answer_never_means_the_local_store(monkeypatch):
    from django.db import OperationalError, ProgrammingError

    def down():
        raise OperationalError("no connection")

    monkeypatch.setattr(file_store, "current_target", down)
    with pytest.raises(OperationalError):
        file_store.PortalStorage(endpoint_url="http://seaweedfs:8333", bucket_name="b")

    def before_the_first_migration():
        raise ProgrammingError("no such table")

    monkeypatch.setattr(file_store, "current_target", before_the_first_migration)
    assert file_store.on_r2() is False


@pytest.fixture
def running(stores, monkeypatch):
    """The storage of a web process started before the move, over the test's stores."""
    local, r2 = stores
    for name in ("_save", "_open", "exists", "size", "delete"):
        monkeypatch.setattr(
            file_store.S3Storage,
            name,
            lambda self, *a, _name=name, **kw: getattr(local, _name)(*a, **kw),
        )
    storage = file_store.PortalStorage(endpoint_url="http://seaweedfs:8333", bucket_name="b")
    return storage, local, r2


def test_a_process_not_restarted_yet_follows_the_switch(running):
    storage, local, r2 = running
    before = storage.save("documents/a/before.pdf", ContentFile(b"1"))
    assert local.exists(before)
    file_store.move("r2")
    after = storage.save("documents/a/after.pdf", ContentFile(b"22"))
    assert r2.exists(after) and not local.exists(after)
    assert storage.open(after).read() == b"22"
    assert storage.exists(after) and storage.size(after) == 2


def test_a_deleted_file_leaves_no_copy_in_the_other_store(running):
    storage, local, r2 = running
    storage.delete("documents/01/file-1.pdf")
    file_store.move("r2")
    storage.delete("documents/02/file-2.pdf")
    assert not local.exists("documents/02/file-2.pdf")
    assert not r2.exists("documents/02/file-2.pdf")
    file_store.move("local")
    storage.delete("documents/04/file-4.pdf")
    assert not local.exists("documents/04/file-4.pdf")
    assert not r2.exists("documents/04/file-4.pdf")
    file_store.move("r2")
    assert file_store.move("remove_local")["removed"] == 27  # a deleted file no longer stops it


def _stopped_move(monkeypatch, r2) -> HostTask:
    """A first move that copied everything and stopped before the switch."""
    task = HostTask.objects.create(
        kind="files_to_r2", state="running", requested_by=make_member(roles=[Role.SYSADMIN])
    )
    with monkeypatch.context() as patch:
        patch.setattr(file_store, "verify", mock.Mock(side_effect=file_store.MoveError("stop")))
        with pytest.raises(file_store.MoveError):
            file_store.move("r2", task_id=task.pk)
    assert len(file_store.keys(r2)) == 30 and not FileStoreSwitch.objects.exists()
    return task


def test_a_file_deleted_after_a_stopped_move_leaves_no_copy(running, monkeypatch):
    storage, local, r2 = running
    _stopped_move(monkeypatch, r2)
    storage.delete("documents/01/file-1.pdf")
    assert not local.exists("documents/01/file-1.pdf")
    assert not r2.exists("documents/01/file-1.pdf")
    monkeypatch.setattr(file_store, "r2_configured", lambda: False)  # the keys were removed
    storage.delete("documents/02/file-2.pdf")
    assert not local.exists("documents/02/file-2.pdf") and r2.exists("documents/02/file-2.pdf")


def test_nothing_is_asked_of_r2_before_a_move_was_tried(running, monkeypatch):
    storage, local, _r2 = running
    monkeypatch.setattr(file_store, "r2_storage", mock.Mock(side_effect=AssertionError("asked")))
    storage.delete("documents/01/file-1.pdf")
    assert not local.exists("documents/01/file-1.pdf")


def test_a_move_tells_what_the_bucket_holds_that_the_portal_does_not(stores, monkeypatch, capsys):
    from django.core.management import call_command

    local, r2 = stores
    task = _stopped_move(monkeypatch, r2)
    local.delete("documents/01/file-1.pdf")  # deleted by an older version: its copy stayed
    call_command("file_store_move", to="r2", task=task.pk)
    words = "1 file there that the portal doesn't have, left alone"
    assert words in capsys.readouterr().out
    task.refresh_from_db()
    assert task.progress == f"29 of 29 files copied and checked; {words}"
    assert r2.exists("documents/01/file-1.pdf")  # never deleted unasked
    assert file_store.unknown_words({"unknown": 2}).startswith("; 2 files there")
