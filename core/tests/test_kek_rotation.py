"""Rotating CREDENTIALS_KEK (D136): every saved key sealed again under the
new key in one transaction, checked before and after, nothing changed when
anything fails, the old key gone afterwards."""

from __future__ import annotations

import os
from unittest import mock

import pytest
from django.core.management import CommandError, call_command

from community.models import Role
from community.tests.factories import make_member
from core import credentials, kek_rotation
from core.credential_checks import TestResult
from core.models import CredentialReseal, CredentialValue

pytestmark = pytest.mark.django_db

OLD = "test-only-credentials-kek-not-a-secret-0123"
NEW = "TESTONLY-new-credentials-kek-00000000000000000"
GEMINI = "TESTONLY-gemini-key-000000000000"  # nosec B105 - fictional
PASSED = TestResult(True, "ok", "Fake provider accepted it.")


def _root_copies(kek: str) -> int:
    """Copies under a root key (the web copies of D-KEYS are not counted)."""
    return CredentialReseal.objects.filter(key_id=credentials.key_id(kek)).count()


def _save_gemini(admin, value):
    return credentials.save(admin, "ai", {"GEMINI_API_KEY": value})


@pytest.fixture
def saved(settings):
    settings.CREDENTIALS_KEK = OLD
    admin = make_member(roles=[Role.SYSADMIN])
    credentials.save(admin, "ai", {"GEMINI_API_KEY": GEMINI})
    credentials.save(admin, "ai_model", {"GEMINI_MODEL": "gemini-test"}, test=PASSED)
    credentials.make_vendor_key(admin)
    credentials.forget()
    return admin


def test_check_counts_every_value(saved):
    report = kek_rotation.check()
    assert report.total == CredentialValue.objects.filter(cleared=False).count()
    assert report.opened == report.total and not report.unreadable_needed


def test_reseal_then_the_new_key_opens_everything(saved, settings):
    vendor = credentials.get("VENDOR_DOCUMENT_KEY")
    report = kek_rotation.reseal(NEW)
    assert report.resealed == report.total
    assert _root_copies(NEW) == report.total
    # The value rows are append-only and unchanged.
    assert not CredentialValue.objects.filter(key_id=credentials.key_id(NEW)).exists()
    settings.CREDENTIALS_KEK = NEW  # the agent's .env change and restart
    credentials.forget()
    assert credentials.get("GEMINI_API_KEY") == GEMINI
    assert credentials.get("VENDOR_DOCUMENT_KEY") == vendor
    assert kek_rotation.verify().opened == report.total
    # The old key is gone: nothing more is needed from it.
    settings.CREDENTIALS_KEK = NEW
    assert kek_rotation.check().unreadable_needed == []


def test_new_saves_after_the_rotation_use_the_new_key(saved, settings):
    kek_rotation.reseal(NEW)
    settings.CREDENTIALS_KEK = NEW
    credentials.forget()
    kek_rotation.verify()
    credentials.save(saved, "ai_model", {"GEMINI_MODEL": "gemini-test-2"}, test=PASSED)
    credentials.forget()
    assert credentials.get("GEMINI_MODEL") == "gemini-test-2"
    assert credentials.get("GEMINI_API_KEY") == GEMINI


def test_a_failure_half_way_changes_nothing(saved, settings):
    total = kek_rotation.check().total
    assert total >= 3
    with pytest.raises(kek_rotation.RotationError, match="half-way"):
        kek_rotation.reseal(NEW, fail_after=2)
    assert _root_copies(NEW) == 0
    credentials.forget()
    assert credentials.get("GEMINI_API_KEY") == GEMINI  # still under the old key


def test_refused_when_a_key_in_use_cannot_be_opened(saved, settings):
    settings.CREDENTIALS_KEK = "TESTONLY-some-other-kek-0000000000000000"
    credentials.forget()
    with pytest.raises(kek_rotation.RotationError, match="cannot be opened"):
        kek_rotation.reseal(NEW)
    assert _root_copies(NEW) == 0


def test_refuses_the_same_or_a_short_key(saved):
    with pytest.raises(kek_rotation.RotationError):
        kek_rotation.reseal(OLD)
    with pytest.raises(kek_rotation.RotationError):
        kek_rotation.reseal("short")


def test_the_command_takes_the_key_from_the_environment_only(saved, settings, capsys):
    os.environ["NEW_CREDENTIALS_KEK"] = NEW
    try:
        call_command("rotate_credentials_kek", "--reseal")
    finally:
        os.environ.pop("NEW_CREDENTIALS_KEK", None)
    out = capsys.readouterr().out
    assert "sealed again" in out and NEW not in out and GEMINI not in out
    assert "NEW_CREDENTIALS_KEK" not in os.environ
    settings.CREDENTIALS_KEK = NEW
    call_command("rotate_credentials_kek", "--verify")
    settings.CREDENTIALS_KEK = "TESTONLY-some-other-kek-0000000000000000"
    credentials.forget()
    with pytest.raises(CommandError, match="Refusing"):
        call_command("rotate_credentials_kek", "--verify")


def test_reseal_is_idempotent(saved):
    first = kek_rotation.reseal(NEW)
    again = kek_rotation.reseal(NEW)
    assert again.resealed == 0 and _root_copies(NEW) == first.resealed


def test_a_replaced_unreadable_key_never_stops_the_rotation(saved, settings):
    """CodeRabbit sweep (signin-security F022): "enter it again" is enough."""
    old = CredentialValue.objects.filter(name="GEMINI_API_KEY").latest("pk")
    real = credentials.open_value

    def lost(v, *args, **kwargs):
        if v.pk == old.pk:
            raise credentials.Unreadable()
        return real(v, *args, **kwargs)

    with mock.patch.object(credentials, "open_value", lost):
        with pytest.raises(kek_rotation.RotationError, match="cannot be opened"):
            kek_rotation.reseal(NEW)
        _save_gemini(saved, GEMINI + "2")
        credentials.forget()
        report = kek_rotation.reseal(NEW)
        assert report.unreadable_old == 1 and not report.unreadable_needed


def test_no_key_is_saved_while_the_server_replaces_its_own(saved, settings):
    """CodeRabbit sweep (signin-security F002)."""
    kek_rotation.reseal(NEW)
    with pytest.raises(credentials.CredentialError, match="Nothing was saved"):
        _save_gemini(saved, GEMINI + "3")
    settings.CREDENTIALS_KEK = NEW
    credentials.forget()
    kek_rotation.verify()
    assert _save_gemini(saved, GEMINI + "3").pk


def test_a_failed_rotation_lets_keys_be_saved_again(saved):
    with pytest.raises(kek_rotation.RotationError):
        kek_rotation.reseal(NEW, fail_after=1)
    assert not credentials.rotating()


def test_kept_messages_stop_the_rotation(saved, monkeypatch):
    """CodeRabbit sweep (signin-security F023): they are sealed with the same keys."""
    monkeypatch.setattr(kek_rotation, "held_messages", lambda: 2)
    with pytest.raises(kek_rotation.RotationError, match="message hold"):
        kek_rotation.reseal(NEW)
    with pytest.raises(CommandError, match="message hold"):
        call_command("rotate_credentials_kek", "--check")
    assert _root_copies(NEW) == 0


def test_a_message_held_during_the_rotation_fails_the_check(saved, monkeypatch):
    """Sealed with the key being retired after the count: the script puts the old keys
    back instead of losing it."""
    monkeypatch.setattr(kek_rotation, "_unopenable_held", lambda: 1)
    with pytest.raises(kek_rotation.RotationError, match="held while the key was being replaced"):
        kek_rotation.verify()


def test_keys_can_be_saved_again_once_a_rotation_is_given_up(saved):
    """#522: after the old key was put back, saving a key was refused for 15 minutes."""
    kek_rotation.reseal(NEW)
    with pytest.raises(credentials.CredentialError):
        _save_gemini(saved, "TESTONLY-gemini-key-111111111111")
    call_command("rotate_credentials_kek", "--given-up")
    _save_gemini(saved, "TESTONLY-gemini-key-111111111111")
