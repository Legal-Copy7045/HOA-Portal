"""Keys and connections additions (D136): off-site backups, the R2 file
store, Twilio, push keys made in the portal, and Allow live payments."""

from __future__ import annotations

import time
from unittest import mock

import pytest
from allauth.mfa.models import Authenticator
from django.urls import reverse

from community.models import Role
from community.tests.factories import make_member
from core import browser_ops, credential_checks, credentials, offsite
from core.credential_checks import TestResult as Result
from core.models import CredentialChange, CredentialValue

pytestmark = pytest.mark.django_db

CHECK = {"check": "keys-confirmed"}
SECRET = "TESTONLY-bucket-secret-0000000000"  # nosec B105 - fictional
TWILIO_TOKEN = "TESTONLYtwiliotoken000000000000000"  # nosec B105 - fictional


def _with_mfa(user):
    Authenticator.objects.get_or_create(
        user=user, type=Authenticator.Type.TOTP, defaults={"data": {}}
    )
    return user


def _mfa(client, user):
    client.force_login(user)
    session = client.session
    session["account_authentication_methods"] = [
        {"method": "mfa", "type": "totp", "at": time.time()}
    ]
    session.save()


@pytest.fixture
def admin():
    return _with_mfa(make_member(roles=[Role.SYSADMIN], board=True))


@pytest.fixture
def fake_tests(monkeypatch):
    fakes = {
        k: (lambda: Result(True, "ok", "Fake provider accepted it."))
        for k in credential_checks.TESTERS
    }
    monkeypatch.setattr(credential_checks, "TESTERS", fakes)
    return fakes


def test_offsite_backup_keys_are_read_from_the_portal(admin, settings, fake_tests):
    settings.BACKUP_S3_BUCKET = ""
    assert not offsite.configured()
    credentials.save(
        admin,
        "offsite_backup",
        {
            "BACKUP_S3_ENDPOINT_URL": "https://example.r2.cloudflarestorage.com",
            "BACKUP_S3_BUCKET": "oak-creek-backups",
            "BACKUP_S3_ACCESS_KEY_ID": "TESTONLYkeyid",
            "BACKUP_S3_SECRET_ACCESS_KEY": SECRET,
        },
    )
    credentials.forget()
    assert offsite.configured() and offsite.bucket() == "oak-creek-backups"
    with mock.patch("boto3.client") as client:
        offsite._client()
    assert client.call_args.kwargs["aws_secret_access_key"] == SECRET
    # Stored encrypted only.
    assert not CredentialValue.objects.filter(shown__contains=SECRET).exists()


@pytest.mark.parametrize(
    "url",
    [
        "http://example.org",
        "https://10.0.0.5",
        "https://localhost",
        "https://example.org/path",
        "https://user@example.org",
        "https://example.org:8443",
        "https://minio.internal",
    ],
)
def test_offsite_endpoint_must_be_a_public_https_host(url):
    problems = credential_checks.validate(
        "offsite_backup", {"BACKUP_S3_ENDPOINT_URL": url}, merged={}
    )
    assert any("endpoint" in p for p in problems), url


def test_the_backup_and_files_buckets_must_differ(admin, fake_tests):
    credentials.save(
        admin,
        "file_store_r2",
        {
            "R2_ACCOUNT_ID": "0" * 32,
            "R2_FILES_BUCKET": "same-bucket",
            "R2_ACCESS_KEY_ID": "TESTONLYkeyid",
            "R2_SECRET_ACCESS_KEY": SECRET,
        },
    )
    credentials.forget()
    problems = credential_checks.validate(
        "offsite_backup",
        {"BACKUP_S3_BUCKET": "same-bucket"},
        merged={"BACKUP_S3_BUCKET": "same-bucket"},
    )
    assert any("different bucket" in p for p in problems)


def test_bucket_round_trip_and_lock_state():
    client = mock.Mock()
    client.get_object.return_value = {"Body": mock.Mock(read=lambda: credential_checks.PROBE_BODY)}
    client.get_object_lock_configuration.return_value = {
        "ObjectLockConfiguration": {
            "ObjectLockEnabled": "Enabled",
            "Rule": {"DefaultRetention": {"Mode": "COMPLIANCE", "Days": 90}},
        }
    }
    assert credential_checks._bucket_round_trip(client, "b") is None
    key = client.put_object.call_args.kwargs["Key"]
    assert key.startswith("connection-test/") and not key.startswith("backups/")
    client.delete_object.assert_called_once()
    assert credential_checks.lock_state(client, "b") == "on: compliance, 90 days"


def test_turn_on_object_lock_is_audited(client, admin, fake_tests, monkeypatch):
    from audit.models import AuditEvent

    monkeypatch.setattr(offsite, "turn_on_lock", lambda days=90: "on: compliance, 90 days")
    credentials.save(
        admin,
        "offsite_backup",
        {
            "BACKUP_S3_ENDPOINT_URL": "https://example.r2.cloudflarestorage.com",
            "BACKUP_S3_BUCKET": "oak-creek-backups",
            "BACKUP_S3_ACCESS_KEY_ID": "TESTONLYkeyid",
            "BACKUP_S3_SECRET_ACCESS_KEY": SECRET,
        },
    )
    _mfa(client, admin)
    url = reverse("keys_service", args=["offsite_backup"])
    assert "Turn on object lock" in client.get(url).content.decode()
    client.post(url, {**CHECK, "action": "lock", "confirm": "on"})
    assert AuditEvent.objects.get(action="system.offsite_lock_set").metadata == {"ok": True}


def test_sms_test_number_is_used_for_the_test_and_never_saved(admin, monkeypatch):
    sent = {}

    class FakeTwilio:
        def __init__(self):
            self.available = bool(credentials.get("SMS_ACCOUNT_SID"))

        def send(self, to, body):
            sent["to"] = to
            from comms.sms import SendResult

            return SendResult(ok=True)

        def check_account(self):
            return True

    from comms import sms

    monkeypatch.setattr(sms, "TwilioProvider", FakeTwilio)
    values = {
        "SMS_ACCOUNT_SID": "AC" + "0" * 32,
        "SMS_AUTH_TOKEN": TWILIO_TOKEN,
        "SMS_FROM": "+15555550100",
        "SMS_TEST_TO": "+15555550199",
    }
    result = credential_checks.run("sms", values)
    assert result.ok and sent["to"] == "+15555550199"
    credentials.save(admin, "sms", values, test=result)
    names = set(CredentialValue.objects.values_list("name", flat=True))
    assert "SMS_TEST_TO" not in names and {"SMS_AUTH_TOKEN", "SMS_PROVIDER"} <= names
    credentials.forget()
    assert sms.provider().__class__ is FakeTwilio


def test_sms_shapes_are_checked():
    problems = credential_checks.validate(
        "sms", {"SMS_ACCOUNT_SID": "XY1", "SMS_FROM": "555", "SMS_TEST_TO": "call me"}, merged={}
    )
    assert len(problems) == 3


def test_push_keys_are_made_in_the_portal_and_rotation_signs_devices_off(client, admin):
    from comms import push
    from comms.models import PushSubscription

    _mfa(client, admin)
    url = reverse("keys_service", args=["push"])
    assert "Generate push keys" in client.get(url).content.decode()
    client.post(url, {**CHECK, "action": "make", "confirm": "on"})
    credentials.forget()
    public = push.public_key()
    assert push.configured() and public
    private = credentials.get("VAPID_PRIVATE_KEY")
    assert private not in client.get(url).content.decode()
    assert public in client.get(url).content.decode()
    PushSubscription.objects.create(
        user=admin, endpoint="https://push.example.invalid/x", p256dh="x", auth="y"
    )
    page = client.get(url).content.decode()
    assert "every device must turn push on again" in page.lower() or "turn push on again" in page
    client.post(url, {**CHECK, "action": "rotate", "confirm": "on"})
    credentials.forget()
    assert push.public_key() != public and not PushSubscription.objects.unscoped("test").exists()


# --- Allow live payments -------------------------------------------------------------


def test_one_sysadmin_turns_live_payments_on_and_the_board_is_told(
    client, admin, settings, fake_tests, django_capture_on_commit_callbacks
):
    """D135 (the owner's rule): switching live payments on is one sysadmin's,
    with the page's fresh second factor, and the board is told; no second
    board member, even while one could approve."""
    from django.core import mail

    from community.tests.factories import LotFactory
    from payments.providers import live_allowed

    settings.DEPLOYMENT_STAGE = "production"
    settings.PAYMENTS_LIVE_ALLOWED = False
    settings.PAYMENTS_LIVE_ALLOWED_ENV = ""
    other = _with_mfa(make_member(board=True))  # another board member who could approve
    url = reverse("keys_service", args=["payments_live"])
    data = {**CHECK, "action": "save", "PAYMENTS_LIVE_ALLOWED": "true", "confirm": "on"}
    # Owners, the manager and the auditor cannot, even with a fresh second factor.
    for user in (
        make_member(lots=[LotFactory()]),
        make_member(roles=[Role.MANAGER]),
        make_member(roles=[Role.AUDITOR]),
    ):
        _mfa(client, user)
        assert client.get(url).status_code == 403
        assert client.post(url, data).status_code == 403
        with pytest.raises(Exception, match=r"system\.manage_keys"):
            credentials.save(user, "payments_live", {"PAYMENTS_LIVE_ALLOWED": "true"})
    assert not CredentialChange.objects.filter(service="payments_live").exists()
    credentials.forget()
    assert live_allowed() is False
    # Without a fresh second factor the page asks for one and nothing is saved.
    client.force_login(admin)
    client.post(url, data)
    assert not CredentialChange.objects.filter(service="payments_live").exists()
    mail.outbox.clear()
    _mfa(client, admin)
    with django_capture_on_commit_callbacks(execute=True):
        client.post(url, data)
    change = CredentialChange.objects.get(service="payments_live")
    assert change.approvals_needed == 0 and change.wait_hours == 0
    credentials.forget()
    assert live_allowed() is True
    told = [m for m in mail.outbox if "Live payments switched on: Allow live payments" in m.subject]
    assert told, [m.subject for m in mail.outbox]
    assert any(other.email in (m.to + m.bcc) for m in told)


def test_live_payments_are_refused_in_setup_mode_and_off_production(settings):
    """Real setup mode (SetupModeEvent), never a patched reader (BUG-001)."""
    from core import setup_mode
    from payments.providers import live_allowed

    settings.DEPLOYMENT_STAGE = "poc"
    problems = credential_checks.validate(
        "payments_live", {"PAYMENTS_LIVE_ALLOWED": "true"}, merged={}
    )
    assert any("production" in p for p in problems)
    assert not any("setup mode" in p for p in problems)
    settings.DEPLOYMENT_STAGE = "production"
    settings.PAYMENTS_LIVE_ALLOWED_ENV = "true"
    assert live_allowed() is False  # the .env can only hold payments back (D-LIVE-KEY-EARLY)
    assert setup_mode.start() is not None and setup_mode.on()
    assert browser_ops.setup_mode() is True
    problems = credential_checks.validate(
        "payments_live", {"PAYMENTS_LIVE_ALLOWED": "true"}, merged={}
    )
    assert any("setup mode" in p for p in problems)
    assert live_allowed() is False  # setup mode wins over everything, the .env too


def test_saving_allow_live_payments_is_refused_in_setup_mode(client, admin, settings, fake_tests):
    """The page refuses the payments_live save while setup mode is on, even for
    a sysadmin board member with a fresh second factor (EXP-001)."""
    from core import setup_mode

    settings.DEPLOYMENT_STAGE = "production"
    settings.PAYMENTS_LIVE_ALLOWED = False
    settings.PAYMENTS_LIVE_ALLOWED_ENV = ""
    setup_mode.start()
    _mfa(client, admin)
    data = {**CHECK, "action": "save", "PAYMENTS_LIVE_ALLOWED": "true", "confirm": "on"}
    response = client.post(reverse("keys_service", args=["payments_live"]), data, follow=True)
    assert "setup mode" in response.content.decode()
    assert not CredentialChange.objects.filter(service="payments_live").exists()
    with pytest.raises(credentials.CredentialError, match="setup mode"):
        credentials.save(admin, "payments_live", {"PAYMENTS_LIVE_ALLOWED": "true"})
    assert not CredentialChange.objects.filter(service="payments_live").exists()


def test_the_env_setting_is_a_hard_override_only_when_set(settings, monkeypatch):
    from payments.providers import live_allowed

    monkeypatch.setattr(credentials, "source", lambda name: "portal")
    monkeypatch.setattr(credentials, "get", lambda name: "true")
    settings.PAYMENTS_LIVE_ALLOWED_ENV = "false"
    assert live_allowed() is False
    settings.PAYMENTS_LIVE_ALLOWED_ENV = ""
    assert live_allowed() is True


def test_new_services_are_on_the_setup_wizard():
    from community import setup

    for key in ("offsite_backup", "file_store_r2", "sms", "push", "payments_live"):
        assert key in setup.KEY_SERVICES["server"]


def test_on_the_test_box_the_bucket_key_must_not_reach_backups(settings):
    # EXP-003 (0.55.0 full check): the test box's key is limited to test-copies/.

    settings.ENVIRONMENT = "test"
    wide = mock.Mock()
    result = credential_checks.test_box_reach_problem(wide, "b")
    assert result is not None and "test-copies/" in result.words
    assert wide.list_objects_v2.call_args.kwargs["Prefix"] == offsite.PREFIX
    narrow = _narrow_key()
    assert credential_checks.test_box_reach_problem(narrow, "b") is None
    # The connection test's probe stays inside test-copies/ there.
    client = mock.Mock()
    client.get_object.return_value = {"Body": mock.Mock(read=lambda: credential_checks.PROBE_BODY)}
    assert credential_checks._bucket_round_trip(client, "b") is None
    assert client.put_object.call_args.kwargs["Key"].startswith("test-copies/connection-test/")
    settings.ENVIRONMENT = "production"
    assert credential_checks.test_box_reach_problem(wide, "b") is None


# --- EXP-002 (0.56.0 review): the test box's key may not read or write backups/ either --


def _denied(op):
    from botocore.exceptions import ClientError

    return ClientError({"Error": {"Code": "AccessDenied"}}, op)


def _narrow_key():
    """A key limited to test-copies/: every call on backups/ is refused."""
    key = mock.Mock()
    key.list_objects_v2.side_effect = _denied("ListObjectsV2")
    key.head_object.side_effect = _denied("HeadObject")
    key.get_object.side_effect = _denied("GetObject")
    key.put_object.side_effect = _denied("PutObject")
    return key


def _err(code, op):
    from botocore.exceptions import ClientError

    return ClientError({"Error": {"Code": code}}, op)


@pytest.mark.parametrize(
    ("method", "answer"),
    [
        ("head_object", _err("404", "HeadObject")),  # may read: told the name is missing
        ("head_object", None),  # may read: the file is there
        ("get_object", _err("NoSuchKey", "GetObject")),
        ("put_object", _err("BadDigest", "PutObject")),  # may write: only the digest failed
        ("put_object", _err("PreconditionFailed", "PutObject")),
        ("put_object", None),  # may write, and it was stored
    ],
)
def test_on_the_test_box_a_key_that_reads_or_writes_backups_is_refused(settings, method, answer):
    settings.ENVIRONMENT = "test"
    key = _narrow_key()
    getattr(key, method).side_effect = answer
    if answer is None:
        getattr(key, method).return_value = {"Body": mock.Mock(read=lambda: b"x")}
    result = credential_checks.test_box_reach_problem(key, "b")
    assert result is not None and "test-copies/" in result.words


def test_the_reach_probes_use_backup_shaped_names_and_leave_nothing_behind(settings):
    settings.ENVIRONMENT = "test"
    key = _narrow_key()
    assert credential_checks.test_box_reach_problem(key, "b") is None
    read_name = key.head_object.call_args.kwargs["Key"]
    assert read_name == key.get_object.call_args.kwargs["Key"]
    assert read_name.startswith(offsite.PREFIX) and offsite.STAMP_RE.match(
        read_name[len(offsite.PREFIX) :]
    )
    put = key.put_object.call_args.kwargs
    assert put["Key"].startswith(offsite.PREFIX)
    # A write that cannot succeed even where it is allowed: nothing is stored.
    assert put["ContentMD5"] and put["IfMatch"]
    import base64
    import hashlib

    assert (
        base64.b64decode(put["ContentMD5"])
        != hashlib.md5(put["Body"], usedforsecurity=False).digest()
    )
    key.delete_object.assert_not_called()
    # Should a provider store it anyway, it is deleted again at once.
    stored = _narrow_key()
    stored.put_object.side_effect = None
    assert credential_checks.test_box_reach_problem(stored, "b") is not None
    assert stored.delete_object.call_args.kwargs["Key"] == stored.put_object.call_args.kwargs["Key"]


def test_an_unclear_answer_is_not_a_pass(settings):
    settings.ENVIRONMENT = "test"
    key = _narrow_key()
    key.put_object.side_effect = _err("SlowDown", "PutObject")
    result = credential_checks.test_box_reach_problem(key, "b")
    assert result is not None and "SlowDown" in result.words
