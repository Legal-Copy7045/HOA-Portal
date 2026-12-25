"""The test box keeps its own Keys and connections across a refresh (D132):
exported and sealed for transfer within the box before the database is
emptied, the production copy loaded (its credentials removed by the masker),
then restored under the test box's own CREDENTIALS_KEK."""

from __future__ import annotations

import io
import json
import logging
import sys
from types import SimpleNamespace

import pytest
from django.core.management import call_command
from django.core.management.base import CommandError
from django.db import connection

from audit.models import AuditEvent
from core import credentials
from core import testcopy_credentials as transfer
from core.models import CredentialChange, CredentialDecision, CredentialValue

pytestmark = pytest.mark.django_db

BOX_STRIPE = "rk_test_" + "TESTBOXSTRIPEKEY0123456789"
BOX_AI = "TESTONLY-box-gemini-key-98765"
PROD_STRIPE = "rk_live_" + "PRODUCTIONSTRIPE0123456789"
PROD_AI = "TESTONLY-production-gemini-key-11111"
BOX_PIN = "acct_TESTBOXPIN1"
PROD_PIN = "acct_PRODPIN9"
SECRETS = (BOX_STRIPE, BOX_AI, PROD_STRIPE, PROD_AI)


@pytest.fixture
def test_box(settings):
    settings.ENVIRONMENT = "test"
    settings.CREDENTIALS_KEK = "test-box-own-credentials-kek-not-a-secret-0001"
    credentials.forget()
    yield settings
    credentials.forget()


def _save(service: str, values: dict, *, account_ref: str = "", shown: dict | None = None):
    """What a saved, in-effect change looks like (no board needed here)."""
    change = CredentialChange.objects.create(
        service=service, approvals_needed=0, account_ref=account_ref, test_ok=True
    )
    for name, value in values.items():
        CredentialValue.objects.create(
            change=change,
            name=name,
            ciphertext=credentials.seal(value, name, change.pk),
            last4=value[-4:],
            shown=(shown or {}).get(name, ""),
            key_id=credentials.key_id(),
        )
    credentials.forget()
    return change


def _wipe_credentials():
    """What the masker does to the copy: the three tables emptied."""
    with connection.cursor() as cursor:
        cursor.execute("SET CONSTRAINTS ALL IMMEDIATE")
        for model in (CredentialDecision, CredentialValue, CredentialChange):
            table = model._meta.db_table
            cursor.execute(
                "SELECT tgname FROM pg_trigger WHERE tgrelid = %s::regclass AND NOT tgisinternal",
                [table],
            )
            names = [r[0] for r in cursor.fetchall()]
            for n in names:
                cursor.execute(f'ALTER TABLE "{table}" DISABLE TRIGGER "{n}"')
            cursor.execute(f'DELETE FROM "{table}"')  # nosec B608
            for n in names:
                cursor.execute(f'ALTER TABLE "{table}" ENABLE TRIGGER "{n}"')
    credentials.forget()


def _box_keys():
    _save("stripe", {"STRIPE_SECRET_KEY": BOX_STRIPE}, account_ref=BOX_PIN)
    _save(
        "ai",
        {"GEMINI_API_KEY": BOX_AI, "GEMINI_MODEL": "gemini-box-model"},
        shown={"GEMINI_MODEL": "gemini-box-model"},
    )


def _run_command(monkeypatch, *args, stdin: bytes = b""):
    out, err = io.BytesIO(), io.StringIO()
    text = io.StringIO()
    monkeypatch.setattr(
        sys, "stdout", SimpleNamespace(buffer=out, write=text.write, flush=lambda: None)
    )
    monkeypatch.setattr(sys, "stdin", SimpleNamespace(buffer=io.BytesIO(stdin)))
    call_command("testcopy_credentials", *args, stderr=err, stdout=text)
    return out.getvalue(), text.getvalue() + err.getvalue()


def test_keys_survive_a_refresh_and_production_credentials_never_load(
    test_box, monkeypatch, caplog
):
    caplog.set_level(logging.DEBUG)
    _box_keys()
    assert credentials.get("STRIPE_SECRET_KEY") == BOX_STRIPE
    # 1. Before the wipe (refresh script step): sealed for transfer, in the box.
    blob, said = _run_command(monkeypatch, "--export")
    assert blob.startswith(transfer.TRANSFER_FORMAT)
    for secret in (BOX_STRIPE, BOX_AI, "gemini-box-model"):
        assert secret.encode() not in blob and secret not in said
    # 2. The production copy is loaded: its credentials were removed by the masker.
    _wipe_credentials()
    assert not CredentialChange.objects.exists() and not credentials.get("STRIPE_SECRET_KEY")
    assert credentials.pin("stripe") == ""
    # 3. Restored after the load.
    _, said = _run_command(monkeypatch, "--restore", stdin=blob)
    assert "2 service(s)" in said and "3 setting(s)" in said
    assert credentials.get("STRIPE_SECRET_KEY") == BOX_STRIPE
    assert credentials.get("GEMINI_API_KEY") == BOX_AI
    assert credentials.get("GEMINI_MODEL") == "gemini-box-model"
    assert credentials.pin("stripe") == BOX_PIN
    # Sealed under this box's own key like any browser save, active at once.
    states = {cs.change.service: cs.state for cs in credentials.snapshot().changes}
    assert states == {"stripe": credentials.ACTIVE, "ai": credentials.ACTIVE}
    row = CredentialValue.objects.get(name="STRIPE_SECRET_KEY")
    assert row.key_id == credentials.key_id() and row.last4 == BOX_STRIPE[-4:]
    assert credentials.unseal(row.ciphertext, row.name, row.change_id) == BOX_STRIPE
    # No secret in logs, audit, command output.
    logged = " ".join(r.getMessage() + repr(getattr(r, "__dict__", "")) for r in caplog.records)
    audit = json.dumps([e.metadata for e in AuditEvent.objects.all()], default=str)
    assert AuditEvent.objects.filter(action="testcopy.credentials_kept").count() == 1
    for secret in SECRETS:
        assert secret not in logged and secret not in audit and secret not in said


def test_production_credentials_in_the_loaded_copy_are_never_kept(test_box, monkeypatch):
    _box_keys()
    blob, _ = _run_command(monkeypatch, "--export")
    _wipe_credentials()
    # A copy that still held production's credentials (the masker failed): refused
    # whole, and nothing of the test box's is mixed in.
    _save("stripe", {"STRIPE_SECRET_KEY": PROD_STRIPE}, account_ref=PROD_PIN)
    with pytest.raises(CommandError, match="still holds Keys and connections"):
        _run_command(monkeypatch, "--restore", stdin=blob)
    assert credentials.get("STRIPE_SECRET_KEY") == PROD_STRIPE  # untouched: not our rows
    assert not CredentialValue.objects.filter(name="GEMINI_API_KEY").exists()
    # After the masker's wipe the box's own keys come back, production's never.
    _wipe_credentials()
    _run_command(monkeypatch, "--restore", stdin=blob)
    assert credentials.get("STRIPE_SECRET_KEY") == BOX_STRIPE
    assert credentials.pin("stripe") == BOX_PIN
    for value in CredentialValue.objects.all():
        text = credentials.unseal(value.ciphertext, value.name, value.change_id)
        assert PROD_STRIPE not in text and PROD_AI not in text


def test_a_box_with_no_keys_round_trips_to_nothing(test_box, monkeypatch):
    blob, _ = _run_command(monkeypatch, "--export")
    _wipe_credentials()
    _, said = _run_command(monkeypatch, "--restore", stdin=blob)
    assert "0 setting(s)" in said and not CredentialChange.objects.exists()


def test_another_key_or_a_changed_file_restores_nothing(test_box, monkeypatch):
    _box_keys()
    blob, _ = _run_command(monkeypatch, "--export")
    _wipe_credentials()
    tampered = blob[:-1] + bytes([blob[-1] ^ 1])
    with pytest.raises(CommandError, match="not readable"):
        _run_command(monkeypatch, "--restore", stdin=tampered)
    test_box.CREDENTIALS_KEK = "a-different-key-encryption-key-0000000002"
    with pytest.raises(CommandError, match="not readable"):
        _run_command(monkeypatch, "--restore", stdin=blob)
    assert not CredentialChange.objects.exists()


def test_only_the_test_box_exports_or_restores(settings, monkeypatch):
    assert settings.ENVIRONMENT == "production"
    for args in (("--export",), ("--restore",)):
        with pytest.raises(CommandError, match="only the test box"):
            _run_command(monkeypatch, *args, stdin=b"x")


def test_the_refresh_script_sets_keys_aside_before_the_wipe_and_restores_before_finish():
    from core.tests.test_testcopy_agent import REFRESH

    export = REFRESH.index("testcopy_credentials --export")
    assert export < REFRESH.rindex("/empty-database.sql")
    assert REFRESH.rindex("testcopy_credentials --restore") < REFRESH.index(
        "testcopy_finish --stamp"
    )
    assert REFRESH.index("pg_restore -h") < REFRESH.rindex("testcopy_credentials --restore")
    assert 'keys.sealed"' in REFRESH and "shred -u" in REFRESH
