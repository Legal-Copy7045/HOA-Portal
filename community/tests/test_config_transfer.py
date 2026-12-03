"""Configuration export and import (D-CONFIG, owner 2026-12-03): what is in
and out of the file, the passphrase lock (authenticated header, one plain
error), who may, the fresh check, blank installs only (also on POST),
hostile files refused, service keys never in plaintext anywhere, the round
trip, the audit and the board's notice. Fictional data only."""

from __future__ import annotations

import base64
import json
import logging
import time

import pytest
from django.core import mail
from django.db import transaction
from django.test import RequestFactory
from django.urls import reverse

from audit.models import AuditEvent
from community import config_transfer as ct
from community import help as helpdocs
from community import services, welcome_letter
from community.models import Role
from community.tests.factories import LotFactory, make_member
from core import credentials, features, security_level, setup_mode
from ledger import services as ledger

pytestmark = pytest.mark.django_db

PASSPHRASE = "maple willow harbor lantern quiet"  # five words, fictional  # nosec B105 B106 - fictional test value
SMTP2GO_KEY = "api-TESTONLYconfigexport0000111"  # fictional, never a real key
SENDER = "Maple Run Test <portal@example.org>"
FRESH = {"method": "mfa", "type": "totp", "reauthenticated": True}


class _Rollback(Exception):
    pass


def _req(user, *, fresh=True):
    request = RequestFactory().post("/")
    request.user = user
    at = time.time() if fresh else time.time() - 3600
    request.session = {"account_authentication_methods": [{**FRESH, "at": at}]}
    return request


def _fresh_client(client, user):
    client.force_login(user)
    session = client.session
    session["account_authentication_methods"] = [{**FRESH, "at": time.time()}]
    session.save()


@pytest.fixture(autouse=True)
def provider_tests(monkeypatch):
    """Imported keys go through the provider test (SEC-001): mocked, never
    the network. ``calls`` records each test; ``result`` is what it says."""
    from core import credential_checks

    state = {"calls": [], "result": credential_checks.passed("Test passed.")}

    def run(service_key, values):
        state["calls"].append((service_key, sorted(values)))
        return state["result"]

    monkeypatch.setattr(credential_checks, "run", run)
    return state


@pytest.fixture
def officer():
    """The first officer of a fresh install: board seat and sysadmin, no home."""
    user = make_member(board=True, roles=[Role.SYSADMIN])
    setup_mode.start(reason="fresh install")
    return user


def _feature_key() -> str:
    return next(f.key for f in features.FEATURES if f.key not in features.SECURITY_FEATURES)


def _configure(user):
    """A community set up on a test portal, through the services."""
    request = _req(user)
    services.update_profile(
        legal_name="Maple Run Test Homeowners Association",
        fiscal_year_start_month=7,
        short_name="Maple Run",
        time_zone="America/Chicago",
        welcome_message="Welcome to the fictional test community.",
        actor=user,
        request=request,
    )
    services.update_letter_settings(
        actor=user, request=request, letterhead="Maple Run HOA", remit_to="PO Box 1, Testville"
    )
    services.set_rule(
        key="dues.due_day", value="5", citation="Declaration 8.1", actor=user, request=request
    )
    key = _feature_key()
    features.set_feature(key, not features.BY_KEY[key].default, actor=user, request=request)
    security_level.change(level=security_level.HIGH, actor=user, request=request)
    ledger.save_letter_template(
        "first", subject="First notice", body="Please pay {amount}.", certified=False, actor=user
    )
    welcome_letter.save(subject="Welcome", body="Welcome to Maple Run.", actor=user)
    helpdocs.save_text("paying", "Checks go to the PO box.", actor=user)
    credentials.save(
        user,
        "smtp2go",
        {"SMTP2GO_API_KEY": SMTP2GO_KEY, "SMTP2GO_REGION": "us", "DEFAULT_FROM_EMAIL": SENDER},
        request=request,
    )
    credentials.forget()


def _exported(user, *, include_keys=True):
    """Configure, export and read back what was configured, then undo it all
    so this database is blank again (as a new install would be)."""
    out = {}
    try:
        with transaction.atomic():
            _configure(user)
            out["expected"], _ = ct.collect(include_keys=include_keys)
            out["text"], out["left_out"] = ct.export(
                actor=user, passphrase=PASSPHRASE, include_keys=include_keys, request=_req(user)
            )
            raise _Rollback
    except _Rollback:
        pass
    credentials.forget()
    return out


# --- What is in the file -----------------------------------------------------------------


def test_round_trip_into_a_blank_install_gives_the_same_configuration(officer):
    out = _exported(officer)
    assert ct.is_blank(), ct.blank_problems()
    result = ct.import_file(
        actor=officer, raw=out["text"].encode(), passphrase=PASSPHRASE, request=_req(officer)
    )
    credentials.forget()
    after, _ = ct.collect(include_keys=True)
    assert after == out["expected"]
    assert result.rules == 1 and result.keys == ["Email through SMTP2Go"]
    assert credentials.get("SMTP2GO_API_KEY") == SMTP2GO_KEY  # sealed with this server's keys
    assert security_level.current() == security_level.HIGH
    # The wizard continues: a run is open, no step done yet.
    from community import setup

    assert setup.current_run() is not None and not setup.finished(setup.current_run())


def test_the_file_holds_only_ciphertext_and_no_people(officer):
    out = _exported(officer)
    text = out["text"]
    assert SMTP2GO_KEY not in text and "Maple Run" not in text and "dues.due_day" not in text
    assert officer.email not in text
    lines = text.splitlines()
    assert lines[0] == ct.MAGIC
    header = json.loads(lines[1])
    assert header["format"] == ct.FORMAT and header["keys"] is True
    assert set(header) == ct.HEADER_KEYS
    payload = out["expected"]
    assert set(payload) == set(ct.PAYLOAD_KEYS)
    assert "dues.monthly_cents" not in {r["key"] for r in payload["rules"]}
    blob = json.dumps(payload)
    assert officer.email not in blob  # no people


def test_a_board_member_who_is_not_the_sysadmin_never_exports_keys(officer):
    board = make_member(board=True)
    with transaction.atomic():
        _configure(officer)
        with pytest.raises(ct.ConfigTransferError, match="Only the sysadmin"):
            ct.export(actor=board, passphrase=PASSPHRASE, include_keys=True, request=_req(board))
        text, _ = ct.export(
            actor=board, passphrase=PASSPHRASE, include_keys=False, request=_req(board)
        )
        _header, payload = ct.open_file(text.encode(), PASSPHRASE)
        assert payload["keys"] == [] and json.loads(text.splitlines()[1])["keys"] is False
        transaction.set_rollback(True)


def test_only_allowlisted_key_services_travel():
    assert "stripe" not in ct.KEY_SERVICES and "simplefin" not in ct.KEY_SERVICES
    for key in ct.KEY_SERVICES:
        service = credentials.BY_KEY[key]
        assert not service.pinned and not service.generated and not service.must_pass
        assert all(credentials.web_readable(f.name) for f in service.fields)


# --- The plaintext key never leaks -------------------------------------------------------


def test_the_key_is_never_in_the_page_the_log_the_audit_or_the_email(
    client, officer, caplog, django_capture_on_commit_callbacks
):
    caplog.set_level(logging.DEBUG)
    with django_capture_on_commit_callbacks(execute=True), transaction.atomic():
        _configure(officer)
        _fresh_client(client, officer)
        page = client.get(reverse("config_export"))
        assert page.status_code == 200
        assert SMTP2GO_KEY not in page.content.decode()
        response = client.post(
            reverse("config_export"),
            {"passphrase": PASSPHRASE, "again": PASSPHRASE, "include_keys": "on"},
        )
        assert response.status_code == 200
        assert response["Content-Disposition"].startswith("attachment;")
        body = response.content.decode()
        assert SMTP2GO_KEY not in body and PASSPHRASE not in body
        assert body.startswith(ct.MAGIC)
        events = AuditEvent.objects.filter(action__startswith="config.")
        assert SMTP2GO_KEY not in json.dumps(list(events.values_list("metadata", flat=True)))
        transaction.set_rollback(True)
    assert SMTP2GO_KEY not in caplog.text and PASSPHRASE not in caplog.text
    assert all(SMTP2GO_KEY not in m.body for m in mail.outbox)


# --- Who may, and the fresh check --------------------------------------------------------


def test_export_needs_a_board_member_or_the_sysadmin(client, officer):
    owner = make_member(lots=[LotFactory(street_address="1 Alpha Way")])
    arc = make_member(roles=[Role.ARC_REVIEWER])
    for user in (owner, arc):
        _fresh_client(client, user)
        assert client.get(reverse("config_export")).status_code == 403
        assert client.post(reverse("config_export"), {}).status_code == 403
    sysadmin = make_member(roles=[Role.SYSADMIN])
    _fresh_client(client, sysadmin)
    page = client.get(reverse("config_export"))
    assert page.status_code == 200 and b'name="include_keys"' in page.content
    keys_page = client.get(reverse("keys_connections"))
    assert b'data-testid="keys-config-export"' in keys_page.content  # the sysadmin's way in
    board = make_member(board=True)
    _fresh_client(client, board)
    page = client.get(reverse("config_export"))
    assert page.status_code == 200 and b'name="include_keys"' not in page.content


def test_export_and_import_ask_for_a_fresh_check_first(client, officer):
    client.force_login(officer)  # signed in, but no fresh second factor
    response = client.get(reverse("setup_import"))
    assert response.status_code == 302 and "reauthenticate" in response["Location"]
    page = client.get(reverse("config_export"))  # reads, but no form before the check
    assert page.status_code == 200 and b'data-testid="config-export-confirm"' in page.content
    assert b'name="passphrase"' not in page.content
    response = client.post(
        reverse("config_export"), {"passphrase": PASSPHRASE, "again": PASSPHRASE}
    )
    assert response.status_code == 302 and "reauthenticate" in response["Location"]
    assert not AuditEvent.objects.filter(action="config.exported").exists()
    with pytest.raises(ct.ConfigTransferError):
        ct.export(
            actor=officer,
            passphrase=PASSPHRASE,
            include_keys=False,
            request=_req(officer, fresh=False),
        )


def test_import_is_the_boards_only(client, officer):
    sysadmin = make_member(roles=[Role.SYSADMIN])
    owner = make_member(lots=[LotFactory(street_address="2 Bravo Way")])
    for user in (sysadmin, owner):
        _fresh_client(client, user)
        assert client.get(reverse("setup_import")).status_code == 403
        assert client.post(reverse("setup_import"), {}).status_code == 403


def test_a_weak_passphrase_is_refused(officer):
    with pytest.raises(ct.ConfigTransferError, match="16 characters"):
        ct.export(actor=officer, passphrase="short", include_keys=False, request=_req(officer))  # nosec B105 B106 - fictional test value


def test_export_is_audited_and_the_board_told(officer, django_capture_on_commit_callbacks):
    make_member(board=True, email="second.board@portal-test.invalid")
    with django_capture_on_commit_callbacks(execute=True):
        ct.export(actor=officer, passphrase=PASSPHRASE, include_keys=False, request=_req(officer))
    event = AuditEvent.objects.get(action="config.exported")
    assert event.actor_id == officer.pk
    assert event.metadata["keys_included"] is False
    subjects = [m.subject for m in mail.outbox]
    assert any("configuration was exported" in s for s in subjects), subjects


# --- Import: blank installs only, hostile files refused ----------------------------------


def test_import_is_refused_unless_the_install_is_blank(client, officer):
    out = _exported(officer)
    LotFactory(street_address="3 Charlie Way")
    assert "Homes or owners have been added." in ct.blank_problems()
    with pytest.raises(ct.ConfigTransferError, match="new, empty portal"):
        ct.import_file(
            actor=officer, raw=out["text"].encode(), passphrase=PASSPHRASE, request=_req(officer)
        )
    assert AuditEvent.objects.filter(
        action="config.import_refused", metadata__reason="not_blank"
    ).exists()
    # The page hides the form and refuses a POST on the server too.
    _fresh_client(client, officer)
    page = client.get(reverse("setup_import"))
    assert b'data-testid="config-not-blank"' in page.content and b'type="file"' not in page.content
    from django.core.files.uploadedfile import SimpleUploadedFile

    upload = SimpleUploadedFile("c.portal-config.txt", out["text"].encode(), "text/plain")
    response = client.post(reverse("setup_import"), {"file": upload, "passphrase": PASSPHRASE})
    assert response.status_code == 200 and b"new, empty portal" in response.content
    assert not AuditEvent.objects.filter(action="config.imported").exists()


def test_a_second_import_is_refused(officer):
    out = _exported(officer)
    ct.import_file(
        actor=officer, raw=out["text"].encode(), passphrase=PASSPHRASE, request=_req(officer)
    )
    assert not ct.is_blank()
    with pytest.raises(ct.ConfigTransferError, match="new, empty portal"):
        ct.import_file(
            actor=officer, raw=out["text"].encode(), passphrase=PASSPHRASE, request=_req(officer)
        )


def _import(officer, raw: bytes, passphrase: str = PASSPHRASE):
    return ct.import_file(actor=officer, raw=raw, passphrase=passphrase, request=_req(officer))


def test_a_wrong_passphrase_and_a_changed_byte_give_one_plain_error(officer):
    text = _exported(officer)["text"]
    with pytest.raises(ct.ConfigTransferError) as wrong:
        _import(officer, text.encode(), "another five words entirely here")
    lines = text.splitlines()
    body = bytearray(base64.b64decode("".join(lines[2:])))
    body[len(body) // 2] ^= 0x01
    b64 = base64.b64encode(bytes(body)).decode()
    tampered = "\n".join([lines[0], lines[1], b64]) + "\n"
    with pytest.raises(ct.ConfigTransferError) as changed:
        _import(officer, tampered.encode())
    header = json.loads(lines[1])
    header["made"] = "2020-01-01T00:00Z"  # the header is authenticated too
    moved = "\n".join([lines[0], json.dumps(header), *lines[2:]]) + "\n"
    with pytest.raises(ct.ConfigTransferError) as head:
        _import(officer, moved.encode())
    assert str(wrong.value) == str(changed.value) == str(head.value) == ct.WRONG_PASSPHRASE
    assert ct.is_blank()
    assert (
        AuditEvent.objects.filter(
            action="config.import_refused", metadata__reason="passphrase"
        ).count()
        == 3
    )


def test_a_file_from_a_newer_version_is_refused(officer, settings):
    text = _exported(officer)["text"]
    settings.APP_RELEASE = "0.1.0"
    with pytest.raises(ct.ConfigTransferError, match="newer version"):
        _import(officer, text.encode())
    settings.APP_RELEASE = "99.0.0"  # a newer portal reads an older file
    _import(officer, text.encode())


def test_a_newer_format_or_other_shapes_are_refused(officer):
    text = _exported(officer)["text"]
    lines = text.splitlines()
    header = json.loads(lines[1])
    header["format"] = ct.FORMAT + 1
    with pytest.raises(ct.ConfigTransferError, match="newer version"):
        _import(officer, ("\n".join([lines[0], json.dumps(header), *lines[2:]]) + "\n").encode())
    header = json.loads(lines[1])
    header["n"] = 2**30  # never a cost the file chooses
    with pytest.raises(ct.ConfigTransferError, match="not a configuration file"):
        _import(officer, ("\n".join([lines[0], json.dumps(header), *lines[2:]]) + "\n").encode())
    for raw in (b"", b"hello", b"\x80\x81", text.replace(ct.MAGIC, "OTHER v1").encode()):
        with pytest.raises(ct.ConfigTransferError, match="not a configuration file"):
            _import(officer, raw)


def test_an_oversized_file_is_refused(client, officer):
    with pytest.raises(ct.ConfigTransferError, match="too large"):
        _import(officer, b"x" * (ct.MAX_FILE_BYTES + 1))
    from django.core.files.uploadedfile import SimpleUploadedFile

    _fresh_client(client, officer)
    upload = SimpleUploadedFile("c.portal-config.txt", b"a" * (ct.MAX_FILE_BYTES + 1), "text/plain")
    response = client.post(reverse("setup_import"), {"file": upload, "passphrase": PASSPHRASE})
    assert b"too large" in response.content
    assert ct.is_blank()


def _sealed(payload: dict) -> bytes:
    return ct.seal(payload, PASSPHRASE, keys_included=True).encode()


def test_an_unknown_field_or_a_bad_value_is_refused(officer):
    out = _exported(officer)
    good = out["expected"]
    cases = []
    extra = json.loads(json.dumps(good))
    extra["people"] = [{"name": "Someone"}]
    cases.append(extra)
    unknown_rule = json.loads(json.dumps(good))
    unknown_rule["rules"].append({"key": "made.up", "value": "1", "citation": "", "notes": ""})
    cases.append(unknown_rule)
    bad_value = json.loads(json.dumps(good))
    bad_value["rules"][0]["value"] = "not a number"
    cases.append(bad_value)
    extra_field = json.loads(json.dumps(good))
    extra_field["profile"]["is_superuser"] = True
    cases.append(extra_field)
    other_key = json.loads(json.dumps(good))
    other_key["keys"].append(
        {"service": "stripe", "values": {"STRIPE_SECRET_KEY": "x"}, "use_for_sending": False}  # nosec B105 B106 - fictional test value
    )
    cases.append(other_key)
    bad_choice = json.loads(json.dumps(good))
    bad_choice["keys"][0]["values"]["SMTP2GO_REGION"] = "mars"
    cases.append(bad_choice)
    bad_level = json.loads(json.dumps(good))
    bad_level["security_level"] = "none"
    cases.append(bad_level)
    for payload in cases:
        with pytest.raises(ct.ConfigTransferError, match="does not accept"):
            _import(officer, _sealed(payload))
    assert ct.is_blank()


def test_keys_are_not_taken_by_a_board_member_who_is_not_the_sysadmin(officer):
    text = _exported(officer)["text"]
    board = make_member(board=True)
    result = ct.import_file(
        actor=board, raw=text.encode(), passphrase=PASSPHRASE, request=_req(board)
    )
    credentials.forget()
    assert result.keys == [] and result.keys_skipped == ["Email through SMTP2Go"]
    assert credentials.source("SMTP2GO_API_KEY") != "portal"


def test_import_through_the_page_continues_the_wizard(client, officer):
    from django.core.files.uploadedfile import SimpleUploadedFile

    text = _exported(officer)["text"]
    _fresh_client(client, officer)
    hub = client.get(reverse("settings_hub"))
    assert b'data-testid="setup-import"' in hub.content
    upload = SimpleUploadedFile(ct.filename(), text.encode(), "text/plain")
    response = client.post(reverse("setup_import"), {"file": upload, "passphrase": PASSPHRASE})
    assert response.status_code == 302
    from community import setup

    assert response["Location"] == reverse("setup_step", args=[setup.KEYS[0]])
    event = AuditEvent.objects.get(action="config.imported")
    assert event.actor_id == officer.pk and event.metadata["keys"] == 1
    assert PASSPHRASE not in json.dumps(event.metadata)
    hub = client.get(reverse("settings_hub"))
    assert b'data-testid="setup-import"' not in hub.content


# --- Imported keys are tested like typed ones (SEC-001) ------------------------------------


def test_an_imported_key_is_tested_like_a_typed_one(officer, provider_tests):
    text = _exported(officer)["text"]
    provider_tests["calls"].clear()
    result = ct.import_file(
        actor=officer, raw=text.encode(), passphrase=PASSPHRASE, request=_req(officer)
    )
    assert provider_tests["calls"] == [
        ("smtp2go", ["DEFAULT_FROM_EMAIL", "SMTP2GO_API_KEY", "SMTP2GO_REGION"])
    ]
    assert result.keys == ["Email through SMTP2Go"] and result.keys_failed == []
    tested = AuditEvent.objects.filter(action="system.credential_tested").latest("id")
    assert tested.actor_id == officer.pk
    assert tested.metadata == {"service": "smtp2go", "ok": True, "code": "ok"}
    assert SMTP2GO_KEY not in json.dumps(tested.metadata)


@pytest.mark.parametrize("code", ["auth", "error"])
def test_a_key_that_fails_or_cannot_run_its_test_is_not_saved_and_is_named(
    officer, provider_tests, code
):
    from core import credential_checks

    text = _exported(officer)["text"]
    provider_tests["result"] = credential_checks.failed(code, "The provider refused the key.")
    result = ct.import_file(
        actor=officer, raw=text.encode(), passphrase=PASSPHRASE, request=_req(officer)
    )
    credentials.forget()
    assert result.keys == [] and result.keys_failed == ["Email through SMTP2Go"]
    assert credentials.source("SMTP2GO_API_KEY") != "portal"  # nothing saved
    assert credentials.get("EMAIL_PROVIDER") != "smtp2go"  # sending method not switched
    event = AuditEvent.objects.get(action="config.imported")
    assert event.metadata["keys"] == 0 and event.metadata["keys_failed"] == 1
    failed = AuditEvent.objects.filter(action="system.credential_tested").latest("id")
    assert failed.outcome == "failure" and failed.metadata["code"] == code
    from community.config_views import _done_words

    words = _done_words(result)
    assert (
        "Email through SMTP2Go" in words and "enter them by hand on Keys and connections" in words
    )


def test_a_key_whose_test_needs_the_worker_counts_as_not_tested(
    officer, provider_tests, monkeypatch
):
    from core import credential_checks

    text = _exported(officer)["text"]
    monkeypatch.setattr(credential_checks, "needs_worker", lambda key, values: ["X"])
    provider_tests["calls"].clear()
    result = ct.import_file(
        actor=officer, raw=text.encode(), passphrase=PASSPHRASE, request=_req(officer)
    )
    assert provider_tests["calls"] == []
    assert result.keys == [] and result.keys_failed == ["Email through SMTP2Go"]
