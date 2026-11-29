"""Moving files to Cloudflare R2 (D136): every file copied, checked by count
and SHA-256 before the switch, a mismatch refused, back until the local
copies are removed, progress on the task's row."""

from __future__ import annotations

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
    assert counts == {"total": 30, "copied": 30, "kept": 0}
    assert file_store.keys(r2) == file_store.keys(local)
    assert file_store.current_target() == "r2" and FileStoreSwitch.objects.get().files == 30
    task.refresh_from_db()
    assert task.progress == "30 of 30 files copied and checked"
    # The local copies are kept.
    assert len(file_store.keys(local)) == 30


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
