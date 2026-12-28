"""A long file goes to and from the bucket a part at a time: boto3's own way held ten
parts, and the server stopped the upload of 177 MB at the worker's memory limit (12-28)."""

import io
import time

import boto3
import pytest

from core import offsite, testcopy

MB = 1024 * 1024
PARTS = 24
STAMP = "2026-12-28T0821Z"


class Pipe(io.RawIOBase):
    """Standard input as the backup script gives it: it can't be rewound."""

    def __init__(self, size):
        self.left, self.given = size, 0

    def readable(self):
        return True

    def seekable(self):
        return False

    def read(self, n=-1):
        n = self.left if n is None or n < 0 else min(n, self.left)
        self.left -= n
        self.given += n
        return bytes(n)


@pytest.fixture
def client(settings, monkeypatch):
    settings.BACKUP_S3_BUCKET = "oak-creek-backups"
    real = boto3.client(
        "s3",
        endpoint_url="http://127.0.0.1:9",
        region_name="auto",
        aws_access_key_id="example",
        aws_secret_access_key="example",  # nosec B106
    )
    monkeypatch.setattr(offsite, "_make_client", lambda read_only: real)
    monkeypatch.setattr(offsite, "configured", lambda: True)
    monkeypatch.setattr(testcopy, "list_copies", list)
    return real


@pytest.mark.parametrize("send", ["backup", "test copy"])
def test_an_upload_reads_no_further_ahead_than_two_parts(client, monkeypatch, send):
    pipe, sent, ahead = Pipe(PARTS * 8 * MB), [], []

    def upload_part(Body, **kwargs):
        time.sleep(0.02)  # a line slower than the disk
        ahead.append(pipe.given - sum(sent))
        sent.append(len(Body.read()))
        return {"ETag": "x"}

    monkeypatch.setattr(client, "create_multipart_upload", lambda **kw: {"UploadId": "u"})
    monkeypatch.setattr(client, "upload_part", upload_part)
    monkeypatch.setattr(client, "complete_multipart_upload", lambda **kw: {})
    monkeypatch.setattr(client, "head_object", lambda **kw: {"ContentLength": sum(sent)})
    if send == "backup":
        assert offsite.push(f"{STAMP}-files.tar.enc", pipe) == PARTS * 8 * MB
    else:
        testcopy.push_copy(STAMP, pipe)
    assert sum(sent) == PARTS * 8 * MB
    assert max(ahead) <= 2 * 8 * MB


@pytest.mark.parametrize("get", ["backup", "test copy"])
def test_a_download_asks_for_one_part_at_a_time(client, monkeypatch, get):
    size, running, most = 6 * 8 * MB, [], []

    def get_object(Range="bytes=0-", **kwargs):
        running.append(1)
        most.append(len(running))
        time.sleep(0.02)
        first, _, last = Range.removeprefix("bytes=").partition("-")
        body = bytes(int(last or size - 1) - int(first) + 1)
        running.pop()
        return {"Body": io.BytesIO(body), "ContentLength": len(body), "ETag": "x"}

    monkeypatch.setattr(client, "head_object", lambda **kw: {"ContentLength": size, "ETag": "x"})
    monkeypatch.setattr(client, "get_object", get_object)
    out = io.BytesIO()
    if get == "backup":
        offsite.fetch(f"{STAMP}-files.tar.enc", out)
    else:
        testcopy.fetch_copy(f"{STAMP}.hoacopy", out)
    assert out.getbuffer().nbytes == size and max(most) == 1
