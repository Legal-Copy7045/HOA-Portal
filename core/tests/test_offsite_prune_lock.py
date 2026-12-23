"""Pruning off-site backups leaves locked objects alone (D118, D136): a bucket
lock refusal, in any provider's wording, is counted as locked, never a failure."""

from __future__ import annotations

import pytest

from core import offsite


class _Refusal(Exception):
    def __init__(self, code):
        super().__init__(code)
        self.response = {"Error": {"Code": code}}


class _Client:
    def __init__(self, code):
        self.code = code
        self.deleted = []

    def delete_object(self, Bucket, Key):
        if self.code:
            raise _Refusal(self.code)
        self.deleted.append(Key)

    def get_paginator(self, name):
        raise _Refusal("NotImplemented")  # a store without versions

    def head_object(self, Bucket, Key):
        return {}


@pytest.mark.parametrize(
    "code", ["ObjectLockedByBucketPolicy", "ObjectLocked", "AccessDenied", "403"]
)
def test_a_lock_refusal_is_counted_as_locked_not_a_failure(monkeypatch, code):
    monkeypatch.setattr(offsite, "_client", lambda: _Client(code))
    monkeypatch.setattr(offsite, "bucket", lambda: "backups")
    assert offsite.remove_backup("2026-11-01T0230Z") == (0, 1)


def test_other_errors_still_fail(monkeypatch):
    monkeypatch.setattr(offsite, "_client", lambda: _Client("NoSuchBucket"))
    monkeypatch.setattr(offsite, "bucket", lambda: "backups")
    with pytest.raises(offsite.OffsiteError, match="NoSuchBucket"):
        offsite.remove_backup("2026-11-01T0230Z")


def test_an_unlocked_backup_is_removed(monkeypatch):
    client = _Client("")
    monkeypatch.setattr(offsite, "_client", lambda: client)
    monkeypatch.setattr(offsite, "bucket", lambda: "backups")
    assert offsite.remove_backup("2026-11-01T0230Z") == (1, 0)
    assert client.deleted and all(k.startswith(offsite.PREFIX) for k in client.deleted)


class _Versioned:
    """An S3 bucket with Object Lock: each name has versions behind it."""

    def __init__(self, locked=(), can_list=True):
        self.locked, self.can_list = locked, can_list
        self.deleted = []

    def get_paginator(self, name):
        assert name == "list_object_versions"
        return self

    def paginate(self, Bucket, Prefix):
        if not self.can_list:
            raise _Refusal("AccessDenied")
        return [{"Versions": [{"Key": Prefix, "VersionId": "v1"}]}]

    def head_object(self, Bucket, Key):
        return {"VersionId": "v1"}  # the object says which version it is

    def delete_object(self, Bucket, Key, VersionId=None):
        if VersionId is None:
            return {"DeleteMarker": True, "VersionId": "m1"}
        if Key.endswith(self.locked):
            raise _Refusal("AccessDenied")
        self.deleted.append((Key, VersionId))
        return {}


@pytest.mark.parametrize(
    ("client", "expected"),
    [
        (_Versioned(locked=("none of them",)), (1, 0)),
        (_Versioned(locked=("db.dump.enc",)), (0, 1)),
        # May not list versions: never just hidden, which would drop it off the list.
        (_Versioned(can_list=False), (1, 0)),
        (_Versioned(locked=("db.dump.enc",), can_list=False), (0, 1)),
    ],
)
def test_a_bucket_with_versions_loses_the_stored_versions(monkeypatch, client, expected):
    monkeypatch.setattr(offsite, "_client", lambda: client)
    monkeypatch.setattr(offsite, "bucket", lambda: "backups")
    assert offsite.remove_backup("2026-11-01T0230Z") == expected


@pytest.mark.django_db
def test_a_safety_backup_is_kept_off_site(monkeypatch):
    """``backup.sh`` sends the KEEP mark with a backup taken before a restore;
    the retention counts then never remove its off-site copy."""
    from django.core.management import call_command

    names = [f"2026-0{m}-01T0230Z" for m in range(1, 7)]
    contents = [
        {"Key": f"{offsite.PREFIX}{stamp}-{name}"}
        for stamp in names
        for name in offsite.BACKUP_FILES
    ] + [{"Key": f"{offsite.PREFIX}{names[0]}-KEEP"}]

    class Client:
        def get_paginator(self, name):
            return self

        def paginate(self, **kw):
            return [{"Contents": contents}]

    monkeypatch.setattr(offsite, "_reader", lambda read_only=False: Client())
    monkeypatch.setattr(offsite, "bucket", lambda: "backups")
    monkeypatch.setattr(offsite, "configured", lambda: True)
    assert offsite.stamps_and_kept() == (names, frozenset({names[0]}))

    seen = {}
    monkeypatch.setattr(
        "core.backup_schedule.plan_for",
        lambda where, stamps, kept=frozenset(): seen.update(where=where, kept=kept) or [],
    )
    call_command("prune_offsite_backups")
    assert seen == {"where": "offsite", "kept": frozenset({names[0]})}


def test_a_file_the_backup_never_had_is_no_refusal(monkeypatch):
    client = _Versioned(locked=("none of them",))
    listed = client.paginate
    client.paginate = lambda Bucket, Prefix: (
        [{}] if Prefix.endswith("MANIFEST.json") else listed(Bucket, Prefix)
    )
    monkeypatch.setattr(offsite, "_client", lambda: client)
    monkeypatch.setattr(offsite, "bucket", lambda: "backups")
    assert offsite.remove_backup("2026-11-01T0230Z") == (1, 0)
    assert not any(key.endswith("MANIFEST.json") for key, _ in client.deleted)


def test_a_file_from_before_versions_is_deleted_for_good(monkeypatch):
    client = _Versioned(locked=("none of them",))
    client.paginate = lambda Bucket, Prefix: [{"Versions": [{"Key": Prefix, "VersionId": "null"}]}]
    monkeypatch.setattr(offsite, "_client", lambda: client)
    monkeypatch.setattr(offsite, "bucket", lambda: "backups")
    assert offsite.remove_backup("2026-11-01T0230Z") == (1, 0)
    assert {version for _, version in client.deleted} == {"null"}


def test_a_list_that_timed_out_hides_nothing(monkeypatch):
    client = _Versioned(locked=("none of them",))

    def slow(Bucket, Prefix):
        raise _Refusal("RequestTimeout")

    client.paginate = slow
    client.delete_object = lambda **kw: pytest.fail("nothing may be deleted by name")
    monkeypatch.setattr(offsite, "_client", lambda: client)
    monkeypatch.setattr(offsite, "bucket", lambda: "backups")
    with pytest.raises(offsite.OffsiteError, match="RequestTimeout"):
        offsite.remove_backup("2026-11-01T0230Z")


def test_a_safety_backup_marked_only_on_the_server_is_kept_too(monkeypatch):
    from types import SimpleNamespace

    from django.core.management import call_command

    old = "2026-01-01T0230Z"
    monkeypatch.setattr(offsite, "configured", lambda: True)
    monkeypatch.setattr(offsite, "stamps_and_kept", lambda: ([old], frozenset()))
    monkeypatch.setattr(
        "core.backup_points.inventory",
        lambda: {"local": [SimpleNamespace(stamp=old, kept=True)], "offsite": []},
    )
    seen = {}
    monkeypatch.setattr(
        "core.backup_schedule.plan_for",
        lambda where, stamps, kept=frozenset(): seen.update(kept=set(kept)) or [],
    )
    call_command("prune_offsite_backups")
    assert seen == {"kept": {old}}


def test_the_page_and_the_list_know_every_safety_backup(db):
    """0.174 review: one older than the sixty listed lost its mark, and the schedule page
    announced removing the off-site copy the clean-up keeps."""
    from core import backup_points, backup_schedule
    from core.models import UpdateStatus

    old = "2025-01-01T0230Z"
    newer = [f"2026-{m:02d}-{d:02d}T0230Z" for m in (1, 2, 3) for d in range(1, 26)]
    rows = [{"stamp": s, "size_kb": 1, "version": ""} for s in [old, *newer]]
    status = UpdateStatus.get()
    status.backup_points = {
        "local": [{**r, "kept": r["stamp"] == old} for r in rows],
        "offsite": rows[:1] + rows[-40:],
    }
    status.save()
    assert [p.stamp for p in backup_points.inventory()["local"] if p.kept] == [old]
    planned = backup_schedule.will_keep()["offsite"]
    assert old in planned["keep"] and old not in planned["remove"]
