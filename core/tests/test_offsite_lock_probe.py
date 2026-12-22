"""The off-site lock probe counts only a refusal that names a lock
(CodeRabbit sweep, core): a network failure on the delete proves nothing."""

from __future__ import annotations

import pytest
from botocore.exceptions import ClientError, EndpointConnectionError

from core import offsite


class FakeBucket:
    def __init__(self, delete_error=None):
        self.delete_error = delete_error
        self.objects = set()

    def put_object(self, Bucket, Key, Body):
        self.objects.add(Key)

    def delete_object(self, Bucket, Key):
        if self.delete_error is not None:
            raise self.delete_error
        self.objects.discard(Key)

    def head_object(self, Bucket, Key):
        if Key not in self.objects:
            raise ClientError({"Error": {"Code": "404"}}, "HeadObject")
        return {}


@pytest.fixture
def bucket(monkeypatch):
    def use(fake):
        monkeypatch.setattr(offsite, "_client", lambda read_only=False: fake)
        monkeypatch.setattr(offsite, "bucket", lambda: "test-bucket")
        return fake

    return use


def test_a_lock_refusal_is_locked(bucket):
    bucket(FakeBucket(ClientError({"Error": {"Code": "ObjectLockedByBucketPolicy"}}, "Delete")))
    assert offsite.lock_probe() is True


def test_a_delete_that_works_is_not_locked(bucket):
    bucket(FakeBucket())
    assert offsite.lock_probe() is False


def _denied(code="AccessDenied"):
    return ClientError({"Error": {"Code": code}}, "Delete")


def test_a_key_that_may_not_delete_proves_no_lock(bucket):
    """Release 0.158 review (#457 EXP-002): a plain refusal of every delete
    says nothing about a lock."""
    bucket(FakeBucket(_denied()))
    with pytest.raises(offsite.OffsiteError, match="may not delete anything"):
        offsite.lock_probe()


def test_a_plain_refusal_only_under_backups_is_a_lock(bucket):
    class Locked(FakeBucket):
        def delete_object(self, Bucket, Key):
            if Key.startswith(offsite.PREFIX):
                raise _denied()
            self.objects.discard(Key)

    fake = bucket(Locked())
    assert offsite.lock_probe() is True
    assert all(key.startswith(offsite.PREFIX) for key in fake.objects)  # the second probe is gone


@pytest.mark.parametrize(("days", "locked"), [(None, False), (90, True)])
def test_object_lock_counts_only_with_a_number_of_days(bucket, days, locked):
    """Stand-in SIR-3003, SIR-3502: without a default retention nothing is kept."""
    fake = bucket(FakeBucket(_denied()))
    rule = {"Rule": {"DefaultRetention": {"Mode": "COMPLIANCE", "Days": days}}} if days else {}
    fake.get_object_lock_configuration = lambda Bucket: {
        "ObjectLockConfiguration": {"ObjectLockEnabled": "Enabled", **rule}
    }
    if locked:
        assert offsite.lock_probe() is True
    else:
        with pytest.raises(offsite.OffsiteError, match="may not delete anything"):
            offsite.lock_probe()


def test_a_key_for_the_backups_folder_only_is_told_apart(bucket):
    """Stand-in SIR-3507: refused outside backups/, it says nothing about deleting."""

    class OneFolder(FakeBucket):
        def put_object(self, Bucket, Key, Body):
            if not Key.startswith(offsite.PREFIX):
                raise _denied()
            self.objects.add(Key)

    bucket(OneFolder(_denied()))
    with pytest.raises(offsite.OffsiteError, match="only reaches the backups folder"):
        offsite.lock_probe()

    class Slow(OneFolder):
        def put_object(self, Bucket, Key, Body):
            if not Key.startswith(offsite.PREFIX):
                raise ClientError({"Error": {"Code": "SlowDown"}}, "Put")
            self.objects.add(Key)

    bucket(Slow(_denied()))
    with pytest.raises(offsite.OffsiteError, match="Could not test the lock: SlowDown"):
        offsite.lock_probe()


def test_a_network_failure_on_the_delete_is_an_error_not_a_lock(bucket):
    bucket(FakeBucket(EndpointConnectionError(endpoint_url="https://r2.example.test")))
    with pytest.raises(offsite.OffsiteError, match="another reason"):
        offsite.lock_probe()
