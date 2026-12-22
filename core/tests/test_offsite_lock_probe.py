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


def test_a_network_failure_on_the_delete_is_an_error_not_a_lock(bucket):
    bucket(FakeBucket(EndpointConnectionError(endpoint_url="https://r2.example.test")))
    with pytest.raises(offsite.OffsiteError, match="another reason"):
        offsite.lock_probe()
