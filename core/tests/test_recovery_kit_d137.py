"""D137 part A: the recovery kit carries read-only access to the off-site
backup bucket. The sysadmin saves the read-only key on Keys and connections
(D93 rules); its test proves it lists and reads and cannot write, and a key
that can write is refused outright (no "save anyway")."""

from __future__ import annotations

import importlib.util
import json
import logging
import sys
import time
from io import StringIO
from pathlib import Path
from unittest import mock

import pytest
from allauth.mfa.models import Authenticator
from django.core import mail
from django.core.management import call_command
from django.urls import reverse
from django.utils import timezone

from audit.models import AuditEvent
from community.models import Role
from community.tests.factories import LotFactory, make_member
from core import credential_checks, credentials, offsite
from core import recovery_kit as kits
from core.credential_checks import TestResult as Result
from core.models import CredentialChange, CredentialValue, HostTask
from core.tests.ops_pages import ops_page

pytestmark = pytest.mark.django_db

CHECK = {"check": "keys-confirmed"}
# Fictional, split so no file holds a key-shaped string.
READ_ID = "TESTONLY" + "readkeyid01"
READ_SECRET = "TESTONLY" + "-read-secret-" + "0" * 20  # nosec B105 - fictional
WRITE_ID = "TESTONLY" + "writekeyid1"
WRITE_SECRET = "TESTONLY" + "-write-secret-" + "0" * 20  # nosec B105 - fictional
BKEY = "TESTONLYbackupkey" * 4
KEK = "TESTONLYkek" * 4
PASSPHRASE = "correct horse battery staple again"  # nosec B105 - fictional


def _load_server_secrets():
    spec = importlib.util.spec_from_file_location(
        "server_secrets", Path("infra/poc/server_secrets.py")
    )
    module = importlib.util.module_from_spec(spec)
    sys.modules["server_secrets"] = module
    spec.loader.exec_module(module)
    return module


ss = _load_server_secrets()


def _with_mfa(user):
    Authenticator.objects.get_or_create(
        user=user, type=Authenticator.Type.TOTP, defaults={"data": {}}
    )
    return user


def _mfa(client, user):
    client.force_login(user)
    session = client.session
    session["account_authentication_methods"] = [
        {"method": "mfa", "type": "totp", "at": time.time(), "reauthenticated": True}
    ]
    session.save()


@pytest.fixture
def admin():
    return _with_mfa(make_member(roles=[Role.SYSADMIN], board=True))


@pytest.fixture
def bucket(admin, monkeypatch):
    """The off-site bucket saved (its write key), with fake tests."""
    monkeypatch.setattr(
        credential_checks,
        "TESTERS",
        {**credential_checks.TESTERS, "offsite_backup": lambda: Result(True, "ok", "Fake.")},
    )
    credentials.save(
        admin,
        "offsite_backup",
        {
            "BACKUP_S3_ENDPOINT_URL": "https://example.r2.cloudflarestorage.com",
            "BACKUP_S3_BUCKET": "oak-creek-backups",
            "BACKUP_S3_ACCESS_KEY_ID": WRITE_ID,
            "BACKUP_S3_SECRET_ACCESS_KEY": WRITE_SECRET,
        },
    )
    credentials.forget()
    mail.outbox.clear()


class FakeS3:
    """An S3 client whose refusals are chosen per call."""

    def __init__(self, *, can_put=False, can_delete=False, can_list=True, can_read=True, keys=1):
        self.can_put, self.can_delete = can_put, can_delete
        self.can_list, self.can_read, self.keys = can_list, can_read, keys
        self.calls = []

    @staticmethod
    def _err(code):
        exc = Exception(code)
        exc.response = {"Error": {"Code": code}}
        return exc

    def list_objects_v2(self, **kw):
        self.calls.append(("list", kw))
        if not self.can_list:
            raise self._err("AccessDenied")
        return {
            "Contents": [
                {"Key": f"backups/2026-11-0{i}T0230Z-db.dump.enc"} for i in range(1, self.keys + 1)
            ]
        }

    def get_object(self, **kw):
        self.calls.append(("get", kw))
        if not self.can_read:
            raise self._err("AccessDenied")
        if not self.keys:
            raise self._err("NoSuchKey")
        return {"Body": mock.Mock(read=lambda: b"x")}

    def put_object(self, **kw):
        self.calls.append(("put", kw))
        if not self.can_put:
            raise self._err("AccessDenied")
        return {}

    def delete_object(self, **kw):
        self.calls.append(("delete", kw))
        if not self.can_delete:
            raise self._err("AccessDenied")
        return {}


# --- The read-only test ----------------------------------------------------------------


def test_a_read_only_key_passes():
    client = FakeS3()
    assert credential_checks.read_only_problem(client, "b") is None
    kinds = [c[0] for c in client.calls]
    assert kinds == ["list", "get", "put", "put", "delete", "delete"]
    # The storing write probe is outside backups/, never under the lock; the
    # one under backups/ can't store anything (0.118 Aikido PR comment).
    puts = [kw for k, kw in client.calls if k == "put"]
    assert puts[0]["Key"].startswith("connection-test/") and "ContentMD5" not in puts[0]
    assert puts[1]["Key"].startswith("backups/") and puts[1]["IfMatch"]


def test_an_empty_bucket_still_proves_read_access():
    assert credential_checks.read_only_problem(FakeS3(keys=0), "b") is None


def test_a_key_that_can_write_is_refused_and_its_probe_removed():
    client = FakeS3(can_put=True, can_delete=True)
    result = credential_checks.read_only_problem(client, "b")
    assert result.code == "can_write" and "refused" in result.words
    put = next(kw for k, kw in client.calls if k == "put")
    assert ("delete", {"Bucket": "b", "Key": put["Key"]}) in client.calls


class PrefixScoped(FakeS3):
    """A key whose policy allows changes under backups/ only (Aikido #19)."""

    def delete_object(self, **kw):
        self.calls.append(("delete", kw))
        if kw["Key"].startswith("backups/"):
            return {}
        raise self._err("AccessDenied")


def test_a_key_that_can_delete_under_backups_only_is_refused():
    client = PrefixScoped()
    result = credential_checks.read_only_problem(client, "b")
    assert result.code == "can_write"
    assert any(k == "delete" and kw["Key"].startswith("backups/") for k, kw in client.calls)


class PrefixScopedWrite(FakeS3):
    """A key allowed to write under backups/ only (0.118 Aikido PR comment):
    the never-stores probe there is refused by its checks, not its rights."""

    def put_object(self, **kw):
        self.calls.append(("put", kw))
        if kw["Key"].startswith("backups/"):
            raise self._err("BadDigest")
        raise self._err("AccessDenied")


def test_a_key_that_can_write_under_backups_only_is_refused_and_stores_nothing():
    client = PrefixScopedWrite()
    result = credential_checks.read_only_problem(client, "b")
    assert result.code == "can_write"
    put = next(kw for k, kw in client.calls if k == "put" and kw["Key"].startswith("backups/"))
    assert put["ContentMD5"] and put["IfMatch"]


def test_a_key_that_can_delete_is_refused():
    result = credential_checks.read_only_problem(FakeS3(can_delete=True), "b")
    assert result.code == "can_write"


@pytest.mark.parametrize(
    ("kw", "code"), [({"can_list": False}, "list"), ({"can_read": False}, "read")]
)
def test_a_key_that_cannot_list_or_read_fails(kw, code):
    assert credential_checks.read_only_problem(FakeS3(**kw), "b").code == code


def test_an_unclear_write_answer_is_not_taken_as_read_only():
    client = FakeS3()

    def put(**kw):
        raise FakeS3._err("SlowDown")

    client.put_object = put
    assert credential_checks.read_only_problem(client, "b").code == "write_check"


def test_the_test_needs_the_bucket_and_a_different_key(admin, bucket):
    assert (
        credential_checks.run(
            "offsite_readonly",
            {
                "BACKUP_S3_READ_ACCESS_KEY_ID": WRITE_ID,
                "BACKUP_S3_READ_SECRET_ACCESS_KEY": READ_SECRET,
            },
        ).code
        == "same_key"
    )


def test_the_test_without_a_bucket(admin, settings):
    settings.BACKUP_S3_BUCKET = ""
    result = credential_checks.run(
        "offsite_readonly",
        {"BACKUP_S3_READ_ACCESS_KEY_ID": READ_ID, "BACKUP_S3_READ_SECRET_ACCESS_KEY": READ_SECRET},
    )
    assert result.code == "no_bucket"


# --- Saving it (D93 rules) ---------------------------------------------------------------


def _post(client, values, *, action="save", anyway=False):
    data = {**CHECK, "action": action, "confirm": "on", **values}
    if anyway:
        data["save_anyway"] = "on"
    return client.post(reverse("keys_service", args=["offsite_readonly"]), data)


VALUES = {"BACKUP_S3_READ_ACCESS_KEY_ID": READ_ID, "BACKUP_S3_READ_SECRET_ACCESS_KEY": READ_SECRET}


def test_a_writing_key_is_refused_even_with_save_anyway(client, admin, bucket, caplog):
    _mfa(client, admin)
    caplog.set_level(logging.DEBUG)
    with mock.patch.object(
        credential_checks, "offsite_read_client", return_value=FakeS3(can_put=True)
    ):
        response = _post(client, VALUES, anyway=True)
    page = response.content.decode()
    assert "can write to the backup bucket" in page and "refused" in page
    assert 'name="save_anyway"' not in page
    assert not CredentialChange.objects.filter(service="offsite_readonly").exists()
    refused = AuditEvent.objects.get(action="system.credential_refused")
    assert refused.metadata == {"service": "offsite_readonly", "reason": "can_write"}
    assert READ_SECRET not in caplog.text and READ_SECRET not in json.dumps(
        list(AuditEvent.objects.values_list("metadata", flat=True))
    )


def test_the_service_refuses_a_failed_or_missing_test(admin, bucket):
    with pytest.raises(credentials.CredentialError):
        credentials.save(admin, "offsite_readonly", VALUES)
    with pytest.raises(credentials.CredentialError, match="can write"):
        credentials.save(
            admin,
            "offsite_readonly",
            VALUES,
            test=Result(False, "can_write", credential_checks.CAN_WRITE_WORDS),
            saved_anyway=True,
        )
    assert not CredentialChange.objects.filter(service="offsite_readonly").exists()


def test_a_read_only_key_is_saved_encrypted_audited_and_the_board_told(
    client, admin, bucket, caplog, django_capture_on_commit_callbacks
):
    other = _with_mfa(make_member(board=True, lots=[LotFactory()]))
    _mfa(client, admin)
    caplog.set_level(logging.DEBUG)
    with (
        mock.patch.object(credential_checks, "offsite_read_client", return_value=FakeS3()),
        django_capture_on_commit_callbacks(execute=True),
    ):
        response = _post(client, VALUES)
    assert response.status_code == 302
    change = CredentialChange.objects.get(service="offsite_readonly")
    assert change.approvals_needed == 0 and change.test_ok is True
    assert not CredentialValue.objects.filter(shown__contains=READ_SECRET).exists()
    credentials.forget()
    assert offsite.read_only_configured()
    saved = AuditEvent.objects.get(
        action="system.credential_saved", metadata__service="offsite_readonly"
    )
    assert (
        saved.metadata["names"] == "BACKUP_S3_READ_ACCESS_KEY_ID,BACKUP_S3_READ_SECRET_ACCESS_KEY"
    )
    assert any(other.email in m.to for m in mail.outbox)
    for m in mail.outbox:
        assert READ_SECRET not in m.body
    assert READ_SECRET not in caplog.text


@pytest.mark.parametrize("who", ["owner", "manager", "auditor", "board"])
def test_only_sysadmins_reach_the_read_only_key(client, who):
    roles = {"manager": [Role.MANAGER], "auditor": [Role.AUDITOR]}.get(who, [])
    user = _with_mfa(
        make_member(
            roles=roles, board=who == "board", lots=[LotFactory()] if who == "owner" else []
        )
    )
    _mfa(client, user)
    url = reverse("keys_service", args=["offsite_readonly"])
    assert client.get(url).status_code == 403
    assert _post(client, VALUES).status_code == 403
    assert not CredentialChange.objects.exists()


def test_the_page_needs_a_fresh_second_factor(client, admin):
    client.force_login(admin)
    response = client.get(reverse("keys_service", args=["offsite_readonly"]))
    assert response.status_code == 302


# --- Reads use the read-only key ---------------------------------------------------------


def _save_read_key(admin):
    credentials.save(admin, "offsite_readonly", VALUES, test=Result(True, "ok", "Fake."))
    credentials.forget()


def test_listing_and_downloads_prefer_the_read_only_key(admin, bucket):
    with mock.patch("boto3.client") as client:
        offsite._reader()
    assert client.call_args.kwargs["aws_access_key_id"] == WRITE_ID
    with pytest.raises(offsite.OffsiteError, match="read-only"):
        offsite._reader(read_only=True)
    _save_read_key(admin)
    with mock.patch("boto3.client") as client:
        offsite._reader(read_only=True)
    assert client.call_args.kwargs["aws_secret_access_key"] == READ_SECRET
    with mock.patch("boto3.client") as client:
        offsite._client()  # uploads keep the write key
    assert client.call_args.kwargs["aws_access_key_id"] == WRITE_ID


def test_a_new_server_reads_the_bucket_from_the_kits_env_copy(settings):
    settings.BACKUP_S3_BUCKET = ""
    settings.BACKUP_S3_READ_BUCKET = "oak-creek-backups"
    settings.BACKUP_S3_READ_ENDPOINT_URL = "https://example.r2.cloudflarestorage.com"
    settings.BACKUP_S3_READ_ACCESS_KEY_ID = READ_ID
    settings.BACKUP_S3_READ_SECRET_ACCESS_KEY = READ_SECRET
    credentials.forget()
    assert offsite.bucket() == "oak-creek-backups" and offsite.read_only_configured()
    assert offsite.endpoint() == "https://example.r2.cloudflarestorage.com"


# --- The kit carries it ------------------------------------------------------------------


def test_recovery_read_key_prints_the_read_only_access_and_audits_names_only(admin, bucket):
    out = StringIO()
    call_command("recovery_read_key", stdout=out)
    assert json.loads(out.getvalue()) == {}
    _save_read_key(admin)
    out = StringIO()
    call_command("recovery_read_key", stdout=out)
    got = json.loads(out.getvalue())
    assert got["access_key_id"] == READ_ID and got["secret_access_key"] == READ_SECRET
    assert got["bucket"] == "oak-creek-backups"
    assert WRITE_SECRET not in out.getvalue() and WRITE_ID not in out.getvalue()
    events = AuditEvent.objects.filter(action="system.recovery_read_key_handed")
    assert [e.metadata for e in events.order_by("id")] == [{"included": False}, {"included": True}]


RAW = {
    "bucket": "oak-creek-backups",
    "endpoint": "https://example.r2.cloudflarestorage.com",
    "region": "auto",
    "access_key_id": READ_ID,
    "secret_access_key": READ_SECRET,
}


def test_the_kit_carries_the_read_only_access_encrypted():
    read = ss.read_access(RAW)
    note = ss.kit_note(
        {"made": "2026-11-29T10:00Z"}, "TESTONLYbackupkey" * 4, "TESTONLYkek" * 4, read
    )
    armored = ss.encrypt_kit(note, PASSPHRASE, "2026-11-29T10:00Z")
    assert READ_SECRET not in armored and "oak-creek-backups" not in armored
    opened = ss.decrypt_kit(armored, PASSPHRASE)
    assert "backups with is not in this kit, on purpose" in opened
    assert ss.kit_secrets(opened) == {
        "BACKUP_ENCRYPTION_KEY": "TESTONLYbackupkey" * 4,
        "CREDENTIALS_KEK": "TESTONLYkek" * 4,
        "BACKUP_S3_READ_BUCKET": "oak-creek-backups",
        "BACKUP_S3_READ_ENDPOINT_URL": "https://example.r2.cloudflarestorage.com",
        "BACKUP_S3_READ_REGION": "auto",
        "BACKUP_S3_READ_ACCESS_KEY_ID": READ_ID,
        "BACKUP_S3_READ_SECRET_ACCESS_KEY": READ_SECRET,
    }


def test_a_kit_without_read_access_says_so_and_still_opens():
    note = ss.kit_note({"made": "2026-11-29T10:00Z"}, "TESTONLYbackupkey" * 4, "TESTONLYkek" * 4)
    assert "Not in this kit: no read-only key" in note
    assert set(ss.kit_secrets(note)) == {"BACKUP_ENCRYPTION_KEY", "CREDENTIALS_KEK"}


def test_malformed_or_partial_read_access_is_refused():
    assert ss.read_access({**RAW, "endpoint": "http://example.org"}) == {}
    assert ss.read_access({**RAW, "secret_access_key": "x; rm -rf /"}) == {}  # nosec B105 - fictional
    note = ss.kit_note(
        {"made": "2026-11-29T10:00Z"},
        "TESTONLYbackupkey" * 4,
        "TESTONLYkek" * 4,
        ss.read_access(RAW),
    )
    partial = "\n".join(ln for ln in note.splitlines() if not ln.startswith("Off-site region:"))
    with pytest.raises(ss.Refused, match="incomplete"):
        ss.kit_secrets(partial)


def test_kit_make_and_open_through_the_command_line(tmp_path, monkeypatch):
    facts = tmp_path / "facts.json"
    facts.write_text(json.dumps({"made": "2026-11-29T10:00Z"}))
    key = tmp_path / "backup.key"
    key.write_text("TESTONLYbackupkey" * 4 + "\n")
    env = tmp_path / ".env"
    env.write_text("CREDENTIALS_KEK=" + "TESTONLYkek" * 4 + "\n")
    read = tmp_path / "read.json"
    read.write_text(json.dumps(RAW))
    out = tmp_path / "kit.out"
    monkeypatch.setattr("sys.stdin", StringIO(PASSPHRASE + "\n"))
    assert ss.main(["x", "kit-make", str(facts), str(key), str(env), str(out), str(read)]) == 0
    monkeypatch.setattr("sys.stdin", StringIO(PASSPHRASE + "\n"))
    buf = StringIO()
    monkeypatch.setattr("sys.stdout", buf)
    assert ss.main(["x", "kit-open", str(out)]) == 0
    lines = buf.getvalue().splitlines()
    assert f"BACKUP_S3_READ_SECRET_ACCESS_KEY={READ_SECRET}" in lines
    assert not any(WRITE_SECRET in ln for ln in lines)


def test_restore_kit_puts_the_read_only_key_in_place():
    text = Path("infra/poc/server-secrets.sh").read_text()
    restore = text.split("restore_kit() {", 1)[1].split("\n}\n", 1)[0]
    assert "BACKUP_S3_READ_SECRET_ACCESS_KEY=*" in restore
    assert 'env_update "$ENV_FILE" "${read[@]}"' in restore
    assert "recreate_app" in restore
    make = text.split("recovery_kit() {", 1)[1].split("\n}\n", 1)[0]
    assert "manage.py recovery_read_key" in make and 'shred -u "$WORK/read.json"' in make
    # Never the server's write key.
    assert "BACKUP_S3_SECRET_ACCESS_KEY" not in make


# --- System status: out of date after the read-only key changes --------------------------


def test_the_kit_is_out_of_date_after_the_read_only_key_changes(client, admin, bucket):
    HostTask.objects.create(
        kind=HostTask.Kind.RECOVERY_KIT,
        requested_by=admin,
        state=HostTask.State.SUCCEEDED,
        finished_at=timezone.now(),
        downloaded_at=timezone.now(),
    )
    assert kits.status()["state"] == "current"
    _save_read_key(admin)
    st = kits.status()
    assert st["state"] == "stale" and st["key_changed"] == "Off-site backups: read-only key"
    _mfa(client, admin)
    page = ops_page(client, "system_status").content.decode()
    assert "Your recovery kit is out of date" in page
    assert "Off-site backups: read-only key changed since it was saved" in page
