"""D-STORE and the worker's hardening (0.65.0, outside review of 0.64.0).

The local file store gives web and worker an object-only key for their one
bucket (no Admin); a separate admin key reaches only the one-shot
create-bucket step, which turns versioning on. A Cloudflare R2 key that can
manage buckets fails its test. The worker (and every app container) runs
read-only, without capabilities or privilege gain, as the unprivileged user,
with /tmp as its only writable place."""

from __future__ import annotations

import json
import os
import subprocess  # nosec B404 - runs the repository's own script with a fake weed
from pathlib import Path

import pytest

from core import credential_checks, credentials
from core.child_env import child_env
from core.tests.test_image_pins import load_compose

ROOT = Path(__file__).resolve().parents[2]
START = ROOT / "docker" / "seaweedfs" / "start.sh"


def _identities(tmp_path, **env) -> dict:
    fake = tmp_path / "bin"
    fake.mkdir()
    (fake / "weed").write_text("#!/bin/sh\nexit 0\n")
    (fake / "weed").chmod(0o755)
    config = tmp_path / "s3.json"
    run_env = {
        "PATH": f"{fake}:{os.environ['PATH']}",
        "S3_BUCKET": "hoa-private",
        "S3_ACCESS_KEY_ID": "TESTONLYappkey",
        "S3_SECRET_ACCESS_KEY": "TESTONLYappsecret",  # nosec B105 - fictional test value
        "S3_CONFIG_FILE": str(config),
        **env,
    }
    subprocess.run(["sh", str(START)], env=child_env(run_env), check=True)  # noqa: S603,S607  # nosec B603 B607
    return {i["name"]: i for i in json.loads(config.read_text())["identities"]}


def test_the_app_key_reads_writes_and_lists_its_bucket_only(tmp_path):
    ids = _identities(
        tmp_path,
        S3_ADMIN_ACCESS_KEY_ID="TESTONLYadminkey",
        S3_ADMIN_SECRET_ACCESS_KEY="TESTONLYadminsecret",  # nosec B106 - fictional test value
    )
    assert ids["hoa-app"]["actions"] == [
        "Read:hoa-private",
        "Write:hoa-private",
        "List:hoa-private",
    ]
    assert not [a for a in ids["hoa-app"]["actions"] if a.startswith("Admin")]
    assert ids["hoa-app"]["credentials"][0]["accessKey"] == "TESTONLYappkey"
    assert ids["hoa-admin"]["actions"] == ["Admin:hoa-private"]
    assert ids["hoa-admin"]["credentials"][0]["accessKey"] == "TESTONLYadminkey"


def test_without_an_admin_key_nobody_gets_admin(tmp_path):
    ids = _identities(tmp_path)
    assert set(ids) == {"hoa-app"}
    assert not [a for a in ids["hoa-app"]["actions"] if a.startswith("Admin")]


def test_only_the_setup_step_and_the_store_get_the_admin_key():
    services = load_compose("docker-compose.yml")["services"]
    for name, spec in services.items():
        env = spec.get("environment") or {}
        has = "S3_ADMIN_SECRET_ACCESS_KEY" in env
        assert has == (name in {"seaweedfs", "create-bucket"}), name
    assert "S3_ADMIN" not in str(load_compose("docker-compose.yml")["x-app-env"])


def test_the_setup_step_turns_versioning_on_with_the_admin_key():
    text = (ROOT / "docker" / "seaweedfs" / "create-bucket.py").read_text()
    assert "put_bucket_versioning" in text and '"Status": "Enabled"' in text
    assert "NoncurrentVersionExpiration" in text
    assert 'os.environ.get("S3_ADMIN_ACCESS_KEY_ID"' in text


def test_server_scripts_make_the_admin_key():
    poc = ROOT / "infra" / "poc"
    assert "S3_ADMIN_SECRET_ACCESS_KEY=$(secret 24)" in (poc / "make-env.sh").read_text()
    start = (poc / "start-portal.sh").read_text()
    assert "env_ensure_secret .env S3_ADMIN_ACCESS_KEY_ID 16" in start
    assert "env_ensure_secret .env S3_ADMIN_SECRET_ACCESS_KEY 24" in start
    # The throwaway copies make their own (never the live store's).
    for script in ("restore-drill.sh", "dr-test.sh"):
        assert "export S3_ADMIN_SECRET_ACCESS_KEY" in (poc / script).read_text(), script


class _R2:
    def __init__(self, can_list_buckets: bool):
        self.can = can_list_buckets
        self.objects = {}

    def list_objects_v2(self, **kw):
        return {}

    def put_object(self, Bucket, Key, Body):
        self.objects[Key] = Body

    def get_object(self, Bucket, Key):
        import io

        return {"Body": io.BytesIO(self.objects[Key])}

    def delete_object(self, Bucket, Key):
        self.objects.pop(Key, None)

    def list_buckets(self):
        if not self.can:
            raise RuntimeError("AccessDenied")
        return {"Buckets": []}


@pytest.mark.parametrize("too_broad", [True, False])
def test_an_r2_key_that_can_manage_buckets_fails_its_test(monkeypatch, too_broad):
    monkeypatch.setattr(credentials, "get", lambda name: "TESTONLY")
    monkeypatch.setattr(credential_checks, "s3_client", lambda *a, **k: _R2(too_broad))
    result = credential_checks._file_store_r2()
    assert result.ok is (not too_broad)
    if too_broad:
        assert result.code == "too_broad" and "Object Read & Write" in result.words


# --- the worker ------------------------------------------------------------------------


def _worker(name: str) -> dict:
    compose = load_compose(name)
    spec = dict(compose["services"]["worker"])
    if name == "docker-compose.yml":
        merged = dict(compose["x-app"])
        merged.update(spec)
        return merged
    return spec


def test_the_worker_is_read_only_unprivileged_and_limited():
    worker = _worker("docker-compose.yml")
    assert worker["read_only"] is True
    assert worker["cap_drop"] == ["ALL"]
    assert "no-new-privileges:true" in worker["security_opt"]
    assert worker["user"] == "10001:10001"
    assert worker["tmpfs"] == ["/tmp:mode=1777,nosuid,nodev"]  # noqa: S108  # nosec B108 - a compose value, not a file
    assert worker["pids_limit"] == 256
    assert "ports" not in worker and "networks" not in worker
    # The image's user is the same unprivileged one.
    dockerfile = (ROOT / "Dockerfile").read_text()
    assert "--uid 10001" in dockerfile and "\nUSER app\n" in dockerfile
    # The production overlay changes none of it and adds only the read-only key folder.
    overlay = _worker("docker-compose.tunnel.yml")
    assert not {
        "read_only",
        "cap_drop",
        "cap_add",
        "security_opt",
        "user",
        "tmpfs",
        "privileged",
    } & set(overlay)
    assert overlay["volumes"] == ["/var/lib/hoa-portal/agent-pub:/run/hoa-agent:ro"]
    assert "networks" not in overlay


def test_web_is_at_least_as_hardened_as_before():
    web = load_compose("docker-compose.yml")["x-app"]
    assert web["read_only"] is True and web["cap_drop"] == ["ALL"]
    assert "no-new-privileges:true" in web["security_opt"]
