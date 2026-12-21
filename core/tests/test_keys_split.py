"""D-KEYS (review EXP-002, 0.44.0): the web container holds fewer keys than
the worker. The root key CREDENTIALS_KEK is the worker's alone; web seals to
its public key and keeps, under its own narrower CREDENTIALS_WEB_KEK, a copy
of only the values it needs while answering a request. A worker-only secret
never has a copy web can open; its key test runs as a worker job; values
saved before the split get their web copy from the worker's re-wrap.

Every test runs as the worker would (the test settings hold every key) and
becomes "web" inside ``as_web``: the root key cleared, the public key set as
start-portal.sh writes it."""

from __future__ import annotations

import contextlib
import os
import time
from unittest import mock

import pytest
from django.core.management import call_command
from django.urls import reverse

from community.models import Role
from community.tests.factories import make_member
from core import credential_checks, credentials, kek_rotation, recovery_kit
from core.credential_checks import TestResult
from core.models import CredentialChange, CredentialReseal, CredentialValue

pytestmark = pytest.mark.django_db

ROOT = "test-only-credentials-kek-not-a-secret-0123"
IMAP_PASSWORD = "TESTONLY-imap-password-0001"  # nosec B105 - fictional
GEMINI = "TESTONLY-gemini-key-000000000000"  # nosec B105 - fictional
NEW_ROOT = "TESTONLY-new-credentials-kek-00000000000000000"
NEW_WEB = "TESTONLY-new-credentials-web-kek-0000000000000"
PASSED = TestResult(True, "ok", "Fake provider accepted it.")
BOUNCE = {
    "BOUNCE_IMAP_HOST": "imap.example.org",
    "BOUNCE_IMAP_USER": "bounces",
    "BOUNCE_IMAP_PASSWORD": IMAP_PASSWORD,
}


@contextlib.contextmanager
def as_web(settings, root: str = ROOT):
    """This process as the web container: no root key, its public key and id."""
    public = credentials.derived_public_key(root)
    before = (settings.CREDENTIALS_KEK, settings.CREDENTIALS_PUBLIC_KEY)
    settings.CREDENTIALS_KEK = ""
    settings.CREDENTIALS_PUBLIC_KEY = public
    settings.CREDENTIALS_KEK_ID = recovery_kit.key_id(root)
    credentials.forget()
    try:
        yield
    finally:
        settings.CREDENTIALS_KEK, settings.CREDENTIALS_PUBLIC_KEY = before
        credentials.forget()


@pytest.fixture
def admin():
    return make_member(roles=[Role.SYSADMIN])


@pytest.fixture
def saved(admin):
    """A worker-only secret (the bounce mailbox password) and a web one (Gemini)."""
    credentials.save(admin, "bounce", BOUNCE)
    credentials.save(admin, "ai", {"GEMINI_API_KEY": GEMINI})
    credentials.forget()
    return admin


def _value(name: str) -> CredentialValue:
    return CredentialValue.objects.filter(name=name, cleared=False).latest("id")


def _copies(v: CredentialValue) -> list[bytes]:
    return [bytes(v.ciphertext)] + [bytes(r.ciphertext) for r in v.reseals.all()]


# --- The crypto boundary -----------------------------------------------------------------


def test_web_cannot_open_a_worker_only_value(saved, settings):
    v = _value("BOUNCE_IMAP_PASSWORD")
    # No web copy was ever made of it.
    assert not v.reseals.exists()
    assert bytes(v.ciphertext).startswith(credentials.PUBLIC_FORMAT)
    with as_web(settings):
        assert credentials.get("BOUNCE_IMAP_PASSWORD") == ""
        assert credentials.is_set("BOUNCE_IMAP_PASSWORD")
        cur = credentials.state().values["BOUNCE_IMAP_PASSWORD"]
        assert cur.worker_only and not cur.unreadable
        with pytest.raises(credentials.Unreadable):
            credentials.open_value(v)
        for blob in _copies(v):
            with pytest.raises(credentials.Unreadable):
                credentials.unseal(blob, v.name, v.change_id)
        # Its settings that are not secrets stay readable in web.
        assert credentials.get("BOUNCE_IMAP_HOST") == "imap.example.org"
    # The worker opens it.
    assert credentials.get("BOUNCE_IMAP_PASSWORD") == IMAP_PASSWORD


def test_web_opens_its_own_copy_but_never_the_workers(saved, settings):
    v = _value("GEMINI_API_KEY")
    web_copy = v.reseals.get(key_id=credentials.web_key_id())
    assert bytes(web_copy.ciphertext).startswith(credentials.WEB_FORMAT)
    with as_web(settings):
        assert credentials.get("GEMINI_API_KEY") == GEMINI
        with pytest.raises(credentials.Unreadable):
            credentials.unseal(v.ciphertext, v.name, v.change_id)  # sealed to the worker


def test_a_web_copy_of_a_worker_only_name_is_never_opened(saved, settings):
    """Even a web-key copy planted in the database for a worker-only name."""
    import os as _os

    from cryptography.hazmat.primitives.ciphers.aead import AESGCM

    v = _value("BOUNCE_IMAP_PASSWORD")
    nonce = _os.urandom(credentials.NONCE_BYTES)
    planted = (
        credentials.WEB_FORMAT
        + nonce
        + AESGCM(credentials._web_key()).encrypt(
            nonce, IMAP_PASSWORD.encode(), credentials._aad(v.name, v.change_id)
        )
    )
    CredentialReseal.objects.create(value=v, key_id=credentials.web_key_id(), ciphertext=planted)
    with pytest.raises(credentials.CredentialError):
        credentials.seal_web(IMAP_PASSWORD, v.name, v.change_id)
    with as_web(settings):
        with pytest.raises(credentials.Unreadable):
            credentials.unseal(planted, v.name, v.change_id)
        assert credentials.get("BOUNCE_IMAP_PASSWORD") == ""


def test_a_sealed_value_cannot_be_moved_to_another_setting(saved):
    v = _value("BOUNCE_IMAP_PASSWORD")
    with pytest.raises(credentials.Unreadable):
        credentials.unseal(v.ciphertext, "EMAIL_HOST_PASSWORD", v.change_id)
    with pytest.raises(credentials.Unreadable):
        credentials.unseal(v.ciphertext, v.name, v.change_id + 1)


# --- Saving from web ---------------------------------------------------------------------


def test_saving_from_web_works_and_only_the_worker_opens_the_secret(admin, settings):
    with as_web(settings):
        assert credentials.can_save()
        credentials.save(admin, "bounce", BOUNCE)
        credentials.save(admin, "ai", {"GEMINI_API_KEY": GEMINI})
        credentials.forget()
        assert credentials.get("BOUNCE_IMAP_PASSWORD") == ""
        assert credentials.get("GEMINI_API_KEY") == GEMINI
    v = _value("BOUNCE_IMAP_PASSWORD")
    assert v.key_id == credentials.public_key_id() and not v.reseals.exists()
    assert credentials.get("BOUNCE_IMAP_PASSWORD") == IMAP_PASSWORD
    assert credentials.get("GEMINI_API_KEY") == GEMINI


def test_web_without_its_keys_saves_nothing(admin, settings):
    with as_web(settings):
        settings.CREDENTIALS_PUBLIC_KEY = ""
        assert not credentials.can_save()
        with pytest.raises(credentials.CredentialError, match="CREDENTIALS_PUBLIC_KEY"):
            credentials.save(admin, "bounce", BOUNCE)
        settings.CREDENTIALS_PUBLIC_KEY = credentials.derived_public_key(ROOT)
        settings.CREDENTIALS_WEB_KEK = ""
        with pytest.raises(credentials.CredentialError, match="CREDENTIALS_WEB_KEK"):
            credentials.save(admin, "bounce", BOUNCE)
    assert not CredentialChange.objects.exists()


def test_the_consumers_in_web_ask_whether_a_secret_is_set(saved, settings, admin):
    from comms import bounces, push, usps_iv
    from core import offsite

    credentials.save(
        admin,
        "usps",
        {
            "USPS_IV_ENVIRONMENT": "cat",
            "USPS_IV_USERNAME": "bcg-user",
            "USPS_IV_PASSWORD": "TESTONLY-usps",  # nosec B105 - fictional
        },
    )
    credentials.make_push_keys(admin)
    credentials.save(
        admin,
        "offsite_backup",
        {
            "BACKUP_S3_ENDPOINT_URL": "https://s3.example.org",
            "BACKUP_S3_BUCKET": "oak-creek-test-backups",
            "BACKUP_S3_ACCESS_KEY_ID": "TESTONLYWRITEKEYID",
            "BACKUP_S3_SECRET_ACCESS_KEY": "TESTONLY-write-secret",  # nosec B105
        },
        test=PASSED,
    )
    credentials.save(
        admin,
        "offsite_readonly",
        {
            "BACKUP_S3_READ_ACCESS_KEY_ID": "TESTONLYREADKEYID",
            "BACKUP_S3_READ_SECRET_ACCESS_KEY": "TESTONLY-read-secret",  # nosec B105
        },
        test=PASSED,
    )
    with as_web(settings), mock.patch("core.environment.push_allowed", return_value=True):
        cfg = bounces.config()
        assert cfg.configured and not cfg.password
        assert usps_iv.config().configured
        assert push.configured()
        assert offsite.read_only_configured()
        for name in (
            "USPS_IV_PASSWORD",
            "BOUNCE_IMAP_PASSWORD",
            "VAPID_PRIVATE_KEY",
            "BACKUP_S3_SECRET_ACCESS_KEY",
            "BACKUP_S3_READ_SECRET_ACCESS_KEY",
        ):
            assert name in credentials.WORKER_ONLY
            assert credentials.get(name) == "" and credentials.is_set(name), name
        # Web cannot tell "no push keys" from "push keys it cannot open".
        with pytest.raises(credentials.CredentialError, match="already set"):
            credentials.make_push_keys(admin)


# --- The key test runs in the worker -----------------------------------------------------


def _mfa(client, user):
    client.force_login(user)
    session = client.session
    session["account_authentication_methods"] = [
        {"method": "mfa", "type": "totp", "at": time.time(), "reauthenticated": True}
    ]
    session.save()


def _post(client, action, **extra):
    data = {
        "check": "keys-confirmed",
        "action": action,
        "BOUNCE_IMAP_HOST": "imap.example.org",
        "BOUNCE_IMAP_PORT": "993",
        "BOUNCE_IMAP_USER": "bounces",
        "BOUNCE_IMAP_FOLDER": "Bounces",
        "confirm": "on",
        **extra,
    }
    return client.post(reverse("keys_service", args=["bounce"]), data, follow=True)


def test_the_key_test_of_a_worker_only_secret_runs_in_the_worker(
    saved, settings, client, django_capture_on_commit_callbacks, monkeypatch
):
    seen = []

    def fake_bounce_test():
        seen.append(credentials.get("BOUNCE_IMAP_PASSWORD"))
        return TestResult(True, "ok", "Fake mailbox accepted it.")

    monkeypatch.setitem(credential_checks.TESTERS, "bounce", fake_bounce_test)
    _mfa(client, saved)
    with as_web(settings):
        assert credential_checks.needs_worker("bounce", {}) == ["BOUNCE_IMAP_PASSWORD"]
        # Saving before the worker tested these settings is refused.
        page = _post(client, "save").content.decode()
        assert "Nothing was saved" in page
        assert not CredentialChange.objects.filter(
            service="bounce", requested_at__gt=_value("BOUNCE_IMAP_HOST").change.requested_at
        ).exists()
        with (
            mock.patch("core.tasks.test_saved_credentials.defer") as defer,
            django_capture_on_commit_callbacks(execute=True),
        ):
            page = _post(client, "test").content.decode()
        assert seen == []  # web did not run it
        assert "background worker" in page and 'data-testid="worker-test"' in page
        kwargs = defer.call_args.kwargs
        assert kwargs["service_key"] == "bounce" and kwargs["actor_id"] == saved.pk
        # The job's arguments never carry a secret.
        assert "BOUNCE_IMAP_PASSWORD" not in kwargs["values"]
        assert IMAP_PASSWORD not in repr(kwargs)
    # The worker runs the job: it opens the saved password.
    credentials.forget()
    from core.tasks import test_saved_credentials

    assert test_saved_credentials(**kwargs) is True
    assert seen == [IMAP_PASSWORD]
    with as_web(settings):
        page = _post(client, "save").content.decode()
        assert "Nothing was saved" not in page
        assert credentials.get("BOUNCE_IMAP_FOLDER") == "Bounces"
        # Other settings than the ones the worker tested: refused again.
        page = _post(client, "save", BOUNCE_IMAP_FOLDER="Elsewhere").content.decode()
        assert "Nothing was saved" in page
    credentials.forget()
    assert credentials.get("BOUNCE_IMAP_PASSWORD") == IMAP_PASSWORD  # kept, not retyped


def test_a_saved_worker_only_secret_is_never_sent_to_a_new_host(saved, settings):
    """CodeRabbit sweep (signin-security): web can't read a worker-only
    password, but it still knows one is saved, so moving the mailbox to
    another host asks for it again before any test or save."""
    with as_web(settings):
        moved = {"BOUNCE_IMAP_HOST": "imap.elsewhere.example.net"}
        retype = credentials.secrets_to_retype("bounce", moved)
        assert retype == [credentials.FIELDS["BOUNCE_IMAP_PASSWORD"].label]
        assert (
            credentials.secrets_to_retype("bounce", {"BOUNCE_IMAP_HOST": "imap.example.org"}) == []
        )
        assert credentials.secrets_to_retype("bounce", {**moved, "BOUNCE_IMAP_PASSWORD": "x"}) == []  # nosec B105 - test value


def test_a_typed_secret_is_tested_in_web_as_before(saved, settings, client, monkeypatch):
    seen = []

    def fake_bounce_test():
        seen.append(credentials.get("BOUNCE_IMAP_PASSWORD"))
        return TestResult(True, "ok", "Fake mailbox accepted it.")

    monkeypatch.setitem(credential_checks.TESTERS, "bounce", fake_bounce_test)
    _mfa(client, saved)
    typed = "TESTONLY-imap-password-0002"  # nosec B105 - fictional
    with as_web(settings), mock.patch("core.tasks.test_saved_credentials.defer") as defer:
        assert credential_checks.needs_worker("bounce", {"BOUNCE_IMAP_PASSWORD": typed}) == []
        _post(client, "save", BOUNCE_IMAP_PASSWORD=typed)
        assert not defer.called
    assert seen == [typed]
    credentials.forget()
    assert credentials.get("BOUNCE_IMAP_PASSWORD") == typed


def test_the_worker_needs_no_worker_job(saved):
    assert credential_checks.needs_worker("bounce", {}) == []


def test_object_lock_is_turned_on_by_the_worker(
    settings, client, admin, monkeypatch, django_capture_on_commit_callbacks
):
    from core import offsite

    credentials.save(
        admin,
        "offsite_backup",
        {
            "BACKUP_S3_ENDPOINT_URL": "https://s3.example.org",
            "BACKUP_S3_BUCKET": "oak-creek-test-backups",
            "BACKUP_S3_ACCESS_KEY_ID": "TESTONLYWRITEKEYID",
            "BACKUP_S3_SECRET_ACCESS_KEY": "TESTONLY-write-secret",  # nosec B105
        },
        test=PASSED,
    )
    _mfa(client, admin)
    turned = mock.Mock(return_value="on: compliance, 90 days")
    monkeypatch.setattr(offsite, "turn_on_lock", turned)
    with (
        as_web(settings),
        mock.patch("core.tasks.offsite_lock_on.defer") as defer,
        django_capture_on_commit_callbacks(execute=True),
    ):
        client.post(
            reverse("keys_service", args=["offsite_backup"]),
            {"check": "keys-confirmed", "action": "lock", "confirm": "on"},
        )
    assert not turned.called and defer.called
    from core.tasks import offsite_lock_on

    assert offsite_lock_on(actor_id=admin.pk) is True
    with as_web(settings):
        page = client.get(reverse("keys_service", args=["offsite_backup"])).content.decode()
    assert 'data-testid="lock-result"' in page and "compliance, 90 days" in page


# --- Values saved before the split: the worker's re-wrap ---------------------------------


def _legacy(admin, service, values):
    """A change saved the pre-D-KEYS way: each value under the root key alone."""
    change = CredentialChange.objects.create(service=service, requested_by=admin)
    for name, value in values.items():
        CredentialValue.objects.create(
            change=change,
            name=name,
            ciphertext=credentials.seal(value, name, change.pk),
            key_id=credentials.key_id(),
        )
    credentials.forget()
    return change


def test_rewrap_gives_old_values_their_web_copy_and_worker_only_ones_none(admin, settings):
    _legacy(admin, "ai", {"GEMINI_API_KEY": GEMINI})
    _legacy(admin, "bounce", BOUNCE)
    with as_web(settings):
        assert credentials.get("GEMINI_API_KEY") == ""  # not readable in web yet
        assert credentials.state().values["GEMINI_API_KEY"].unreadable
        with pytest.raises(kek_rotation.RotationError):
            kek_rotation.rewrap()  # web cannot: it has no root key
    report = kek_rotation.rewrap()
    assert report.wrapped == 3  # Gemini, the IMAP host and user
    assert report.worker_only == 1 and report.unreadable == 0
    assert report.public_key_ok is False  # no CREDENTIALS_PUBLIC_KEY in the test settings
    again = kek_rotation.rewrap()
    assert again.wrapped == 0 and again.already == 3
    assert not _value("BOUNCE_IMAP_PASSWORD").reseals.exists()
    with as_web(settings):
        assert credentials.get("GEMINI_API_KEY") == GEMINI
        assert credentials.get("BOUNCE_IMAP_HOST") == "imap.example.org"
        assert credentials.get("BOUNCE_IMAP_PASSWORD") == ""
        assert credentials.is_set("BOUNCE_IMAP_PASSWORD")
    # The worker still opens the old values under the root key.
    assert credentials.get("BOUNCE_IMAP_PASSWORD") == IMAP_PASSWORD


def test_the_rewrap_command_prints_counts_only(admin, capsys, settings):
    _legacy(admin, "ai", {"GEMINI_API_KEY": GEMINI})
    settings.CREDENTIALS_PUBLIC_KEY = credentials.derived_public_key(ROOT)
    call_command("rewrap_credentials")
    out = capsys.readouterr().out
    assert "1 given a web copy" in out and "public key matches" in out
    assert GEMINI not in out and ROOT not in out
    with as_web(settings):
        call_command("rewrap_credentials")  # web: says so, never fails the start
    assert "Skipped" in capsys.readouterr().out


def test_a_new_web_key_gets_its_copies_from_the_worker(saved, settings):
    settings.CREDENTIALS_WEB_KEK = NEW_WEB
    credentials.forget()
    with as_web(settings):
        assert credentials.get("GEMINI_API_KEY") == ""
    assert kek_rotation.rewrap().wrapped >= 1
    with as_web(settings):
        assert credentials.get("GEMINI_API_KEY") == GEMINI


def test_a_rotation_replaces_both_keys(saved, settings):
    report = kek_rotation.reseal(NEW_ROOT, new_web_kek=NEW_WEB)
    assert report.resealed == report.total
    settings.CREDENTIALS_KEK, settings.CREDENTIALS_WEB_KEK = NEW_ROOT, NEW_WEB
    credentials.forget()
    assert kek_rotation.verify().opened == report.total
    assert credentials.get("BOUNCE_IMAP_PASSWORD") == IMAP_PASSWORD
    with as_web(settings, root=NEW_ROOT):
        assert credentials.get("GEMINI_API_KEY") == GEMINI
        assert credentials.get("BOUNCE_IMAP_PASSWORD") == ""
    with pytest.raises(kek_rotation.RotationError, match="own"):
        kek_rotation.reseal("TESTONLY-third-credentials-kek-000000000000", new_web_kek=NEW_WEB)


def test_the_root_key_check_ignores_the_web_copies(saved, settings):
    """A rotation's check must prove the root key opens every value: a web
    copy is no recovery path (it is lost with web's key)."""
    settings.CREDENTIALS_KEK = "TESTONLY-some-other-kek-0000000000000000"
    credentials.forget()
    report = kek_rotation.check()
    assert report.unreadable_needed  # a web copy is no recovery path for the root key


# --- The server's view: the public key, the page, the wizard -----------------------------


def test_the_public_key_command_prints_no_secret(capsys, settings):
    call_command("credentials_public_key")
    out = capsys.readouterr().out
    assert f"CREDENTIALS_PUBLIC_KEY={credentials.derived_public_key(ROOT)}" in out
    assert f"CREDENTIALS_KEK_ID={recovery_kit.key_id(ROOT)}" in out
    assert ROOT not in out
    os.environ["NEW_CREDENTIALS_KEK"] = NEW_ROOT
    try:
        call_command("credentials_public_key", "--new")
    finally:
        os.environ.pop("NEW_CREDENTIALS_KEK", None)
    out = capsys.readouterr().out
    assert credentials.derived_public_key(NEW_ROOT) in out and NEW_ROOT not in out


def test_the_recovery_kit_still_knows_the_root_key_id_in_web(settings):
    with as_web(settings):
        assert recovery_kit.current_ids()["kek"] == recovery_kit.key_id(ROOT)


def test_split_status_and_the_page(settings, client, admin):
    assert credentials.split_status()["state"] == "off"  # this process holds the root key
    with as_web(settings):
        assert credentials.split_status()["state"] == "on"
        _mfa(client, admin)
        page = client.get(reverse("keys_connections")).content.decode()
        assert "CREDENTIALS_WEB_KEK" in page and "Nothing can be saved" not in page
        settings.CREDENTIALS_PUBLIC_KEY = ""
        assert credentials.split_status()["state"] == "not_set_up"
        page = client.get(reverse("keys_connections")).content.decode()
        assert "Nothing can be saved" in page


def test_the_setup_wizard_shows_the_split(settings, client):
    from community.tests.factories import LotFactory

    board = make_member(board=True, lots=[LotFactory(street_address="1 Alpha Way")])
    client.force_login(board)
    with as_web(settings):
        page = client.get(reverse("setup_step", args=["server"])).content.decode()
    assert 'data-testid="setup-keys-split"' in page and "Split" in page
