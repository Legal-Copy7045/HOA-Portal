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
