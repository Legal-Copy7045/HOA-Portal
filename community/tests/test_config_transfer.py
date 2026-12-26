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
from django.core.exceptions import PermissionDenied
from django.db import transaction
from django.test import RequestFactory
from django.urls import reverse

from audit.models import AuditEvent
from community import config_transfer as ct
from community import help as helpdocs
from community import privacy_policy, services, welcome_letter
from community.models import Role
from community.tests.factories import LotFactory, make_member
from core import credentials, features, security_level, setup_mode
from ledger import services as ledger

pytestmark = pytest.mark.django_db

# Five words, fictional.
PASSPHRASE = "maple willow harbor lantern quiet"  # nosec B105 B106 - fictional test value
SMTP2GO_KEY = "api-TESTONLYconfigexport0000xyz"  # fictional; ends in letters no hex mark can hold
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
    privacy_policy.save("Our own policy. " + "a" * 9000, actor=user)  # longer than a help page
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


def test_a_policy_that_is_now_the_standard_wording_does_not_stop_an_import(officer, monkeypatch):
    out = _exported(officer)
    body = next(
        e["body"] for e in out["expected"]["help_texts"] if e["topic"] == privacy_policy.TOPIC
    )
    monkeypatch.setattr(privacy_policy, "STANDARD", body)
    ct.import_file(
        actor=officer, raw=out["text"].encode(), passphrase=PASSPHRASE, request=_req(officer)
    )
    credentials.forget()
    assert privacy_policy.version() == "0" and privacy_policy.body() == body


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


def test_an_older_exports_retired_rule_is_skipped_not_refused(officer):
    """Stand-in review SIR-504: a file made before inspection.rain_station was
    retired still imports; the retired rule alone is left out."""
    from community.models import GoverningRule

    payload = json.loads(json.dumps(_exported(officer)["expected"]))
    payload["rules"].append(
        {"key": "inspection.rain_station", "value": "KPIT", "citation": "", "notes": ""}
    )
    _import(officer, _sealed(payload))
    assert not GoverningRule.objects.filter(key="inspection.rain_station").exists()
    assert GoverningRule.objects.filter(key="dues.due_day").exists()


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


# --- The books' structure (format 2, owner 2026-12-03) ------------------------------------

FEED_ACCOUNT_ID = "ACT-TESTONLY-feed-777"  # fictional provider account id
FEED_NAME = "Test bank login (fictional)"


def _books(user):
    """The books set up on the test portal: a renamed and a retired standard
    account, new accounts under a parent, an expense line, a new category,
    three bank accounts (one fed by a bank connection), a coding rule, an
    opening balance and the books' start date (which never travel)."""
    import datetime

    from ledger import chart
    from ledger.accounting import save_setup
    from ledger.bankfeeds.models import FeedConnection
    from ledger.bankfeeds.services import add_file_account
    from ledger.books import coding, funds
    from ledger.books.models import GLCategory
    from ledger.models import AccountingSetup, BankConnection
    from ledger.models_chart import ChartAccount

    funds.ensure_default_categories()
    chart.sync()
    request = _req(user)
    interest = ChartAccount.objects.get(number="4500")
    chart.update(interest, number="4500", name="Interest earned", actor=user, request=request)
    heading = ChartAccount.objects.filter(number="5000").first()
    chart.add(
        number="5150",
        name="Landscaping",
        kind="expense",
        parent=heading,
        for_expenses=True,
        actor=user,
        request=request,
    )
    cash = chart.add(number="1020", name="Cash accounts", kind="asset", actor=user)
    chart.add(
        number="1021",
        name="Reserve money market",
        kind="asset",
        fund="reserve",
        parent=cash,
        actor=user,
    )
    chart.retire(ChartAccount.objects.get(number="4800"), actor=user, request=request)
    category = funds.save_category(
        name="Landscape refunds", account="4810 Landscape refunds", kind="income", actor=user
    )
    setup = AccountingSetup.get()
    save_setup(
        gl_accounts=setup.gl_accounts,
        opening_cash_cents=4_321_00,
        opening_cash_on=datetime.date(2026, 1, 1),
        actor=user,
        request=request,
    )
    operating = add_file_account(
        display_name="Operating checking",
        institution_name="Fictional Community Bank",
        last_four_digits="1234",
        actor=user,
    )
    funds.save_account(
        operating,
        fund="operating",
        gl_account="1005 Operating bank account",
        is_primary=True,
        opening_balance_cents=1_000_00,
        actor=user,
    )
    reserve = add_file_account(display_name="Reserve savings", actor=user)
    funds.save_account(
        reserve,
        fund="reserve",
        gl_account="1021 Reserve money market",
        opening_balance_cents=9_000_00,
        actor=user,
    )
    feed = FeedConnection.objects.create(
        name=FEED_NAME, provider="simplefin", credential="simplefin", created_by=user
    )
    fed = BankConnection.objects.create(
        provider="simplefin",
        display_name="Fed checking",
        feed=feed,
        external_account_id=FEED_ACCOUNT_ID,
        account_last_four="4321",
        created_by=user,
    )
    funds.save_account(
        fed,
        fund="operating",
        gl_account="1030 Fed checking",
        opening_balance_cents=None,
        actor=user,
    )
    coding.save_rule(
        name="Bank service charge",
        contains="SERVICE CHARGE",
        category=GLCategory.objects.get(key="bank_fees"),
        sign="out",
        connection=operating,
        max_cents=50_00,
        priority=10,
        apply_now=False,
        actor=user,
    )
    coding.save_rule(
        name="Landscape refund",
        contains="GREENWAY REFUND",
        category=category,
        sign="in",
        apply_now=False,
        actor=user,
    )


def _exported_books(user, *, include_keys=True):
    out = {}
    try:
        with transaction.atomic():
            _configure(user)
            _books(user)
            out["expected"], _ = ct.collect(include_keys=include_keys)
            out["text"], _ = ct.export(
                actor=user, passphrase=PASSPHRASE, include_keys=include_keys, request=_req(user)
            )
            raise _Rollback
    except _Rollback:
        pass
    credentials.forget()
    return out


def test_books_round_trip_into_a_blank_install(officer):
    from ledger.bankfeeds.models import FeedConnection, SimpleFINAccount
    from ledger.books.models import BankAccountSetup, CodingRule, OpeningBalance
    from ledger.models import AccountingSetup, BankConnection
    from ledger.models_chart import ChartAccount
    from operations.models import ExpenseCategory

    out = _exported_books(officer)
    books = out["expected"]["books"]
    numbers = {a["number"]: a for a in books["accounts"]}
    assert numbers["4500"]["name"] == "Interest earned"
    assert numbers["1021"]["parent"] == "1020" and numbers["1021"]["fund"] == "reserve"
    assert numbers["5150"]["expense_line"] is True and numbers["4800"]["active"] is False
    assert [b["name"] for b in books["bank_accounts"]] == [
        "Operating checking",
        "Fed checking",
        "Reserve savings",
    ]
    assert len(books["coding_rules"]) == 2
    assert ct.is_blank(), ct.blank_problems()
    result = ct.import_file(
        actor=officer, raw=out["text"].encode(), passphrase=PASSPHRASE, request=_req(officer)
    )
    credentials.forget()
    after, _ = ct.collect(include_keys=True)
    assert after == out["expected"]
    assert result.books and result.bank_accounts == 3 and result.coding_rules == 2
    # Every bank account arrives as a statement-file account, no connection.
    assert not FeedConnection.objects.exists() and not SimpleFINAccount.objects.exists()
    assert set(BankConnection.objects.values_list("provider", flat=True)) == {"file"}
    assert set(BankConnection.objects.values_list("external_account_id", flat=True)) == {""}
    assert BankConnection.objects.filter(feed__isnull=False).count() == 0
    # No balances and no books' start date.
    setup = AccountingSetup.get()
    assert setup.opening_cash_on is None and setup.opening_cash_cents == 0
    assert set(BankAccountSetup.objects.values_list("opening_balance_cents", flat=True)) == {None}
    assert not OpeningBalance.objects.exists()
    assert ExpenseCategory.objects.filter(code="5150", active=True).exists()
    assert CodingRule.objects.filter(active=True).count() == 2
    assert ChartAccount.objects.get(number="4800").active is False
    event = AuditEvent.objects.get(action="config.imported")
    assert event.metadata["books"] is True and event.metadata["file_format"] == 2
    assert event.metadata["bank_accounts"] == 3


def test_no_bank_connection_balance_or_key_is_ever_in_the_file(officer):
    out = _exported_books(officer)
    payload = out["expected"]
    blob = json.dumps(payload)
    for secret in (FEED_ACCOUNT_ID, FEED_NAME, "simplefin", "stripe_fa", "opening", "4321_00"):
        assert secret not in blob, secret
    assert {k["service"] for k in payload["keys"]} <= set(ct.KEY_SERVICES)
    for bank in payload["books"]["bank_accounts"]:
        assert set(bank) == {"name", "institution", "last_four", "fund", "account", "primary"}
        assert bank["last_four"] in ("", "1234", "4321")
    assert "432100" not in blob and "100000" not in blob and "900000" not in blob
    assert "2026-01-01" not in blob
    assert out["text"].count(FEED_ACCOUNT_ID) == 0


def test_a_format_1_file_still_imports_without_books(officer):
    from ledger.models import BankConnection

    out = _exported(officer)
    v1 = {k: v for k, v in out["expected"].items() if k != "books"}
    raw = ct.seal(v1, PASSPHRASE, keys_included=True, fmt=1).encode()
    result = _import(officer, raw)
    assert result.books is False and result.rules == 1
    assert not BankConnection.objects.exists()
    event = AuditEvent.objects.get(action="config.imported")
    assert event.metadata["file_format"] == 1 and event.metadata["books"] is False
    from community.config_views import _done_words

    assert "no books section" in _done_words(result)
    # A format 1 file carrying a books section is not format 1.
    with_books = ct.seal(out["expected"], PASSPHRASE, keys_included=True, fmt=1).encode()
    with pytest.raises(ct.ConfigTransferError):
        ct.open_file(with_books, PASSPHRASE)


def test_a_format_3_file_is_refused(officer):
    out = _exported_books(officer)
    raw = ct.seal(out["expected"], PASSPHRASE, keys_included=True, fmt=3).encode()
    with pytest.raises(ct.ConfigTransferError, match="newer version"):
        _import(officer, raw)
    assert AuditEvent.objects.filter(
        action="config.import_refused", metadata__reason="version"
    ).exists()
    assert ct.is_blank()


def _books_case(books: dict, case: str) -> dict:
    books = json.loads(json.dumps(books))
    accounts = {a["number"]: a for a in books["accounts"]}
    if case == "cycle":
        accounts["1020"]["parent"] = "1021"  # 1021 already sits under 1020
    elif case == "duplicate_number":
        books["accounts"].append(dict(accounts["5150"], name="Another landscaping"))
    elif case == "unknown_fund":
        accounts["1021"]["fund"] = "capital"
    elif case == "fund_not_in_file":
        books["funds"] = ["operating"]
    elif case == "rule_to_missing_category":
        books["coding_rules"][0]["category"] = "no_such_category"
    elif case == "category_to_missing_account":
        books["categories"][0]["account"] = "4999"
    elif case == "rule_to_missing_bank_account":
        books["coding_rules"][0]["bank_account"] = 9
    elif case == "missing_parent":
        accounts["1021"]["parent"] = "1999"
    elif case == "wrong_type":
        accounts["5150"]["kind"] = "income"
    elif case == "unknown_key":
        books["accounts"][0]["routing_number"] = "000000000"
    elif case == "connection_in_bank_account":
        books["bank_accounts"][0]["external_account_id"] = FEED_ACCOUNT_ID
    elif case == "full_account_number":
        books["bank_accounts"][0]["last_four"] = "123456789"
    elif case == "two_primaries":
        for bank in books["bank_accounts"]:
            bank["primary"], bank["fund"] = True, "operating"
            bank["account"] = "1005"
    elif case == "unknown_mapping_line":
        books["account_mapping"]["made_up"] = "1005"
    return books


@pytest.mark.parametrize(
    "case",
    [
        "cycle",
        "duplicate_number",
        "unknown_fund",
        "fund_not_in_file",
        "rule_to_missing_category",
        "category_to_missing_account",
        "rule_to_missing_bank_account",
        "missing_parent",
        "wrong_type",
        "unknown_key",
        "connection_in_bank_account",
        "full_account_number",
        "two_primaries",
        "unknown_mapping_line",
    ],
)
def test_a_bad_books_section_is_refused_and_nothing_changes(officer, case):
    from ledger.models_chart import ChartAccount

    out = _exported_books(officer)
    payload = dict(out["expected"], books=_books_case(out["expected"]["books"], case))
    with pytest.raises(ct.ConfigTransferError, match="does not accept"):
        _import(officer, _sealed(payload))
    assert ct.is_blank()
    assert not ChartAccount.objects.exclude(updated_by=None).exists()
    assert AuditEvent.objects.filter(
        action="config.import_refused", metadata__reason="shape"
    ).exists()


def test_the_default_chart_is_replaced_only_while_untouched(client, officer):
    """A new install's standard chart (made on the first finance page) is
    replaced; once a person changed it, or anything uses the books, the
    import is refused, on the page and on every POST."""
    from django.core.files.uploadedfile import SimpleUploadedFile

    from ledger import chart
    from ledger.models_chart import ChartAccount

    out = _exported_books(officer)
    chart.sync()  # the standard chart, as the first finance page makes it
    assert ChartAccount.objects.exists() and ct.is_blank(), ct.blank_problems()
    sid = transaction.savepoint()
    _import(officer, out["text"].encode())
    assert ChartAccount.objects.get(number="4500").name == "Interest earned"
    transaction.savepoint_rollback(sid)
    assert ct.is_blank()
    # A board member renames an account: no longer the untouched standard.
    chart.update(
        ChartAccount.objects.get(number="4900"),
        number="4900",
        name="Miscellaneous income",
        actor=officer,
    )
    words = " ".join(ct.blank_problems())
    assert "chart of accounts" in words
    with pytest.raises(ct.ConfigTransferError, match="new, empty portal"):
        _import(officer, out["text"].encode())
    _fresh_client(client, officer)
    page = client.get(reverse("setup_import"))
    # Only a file with the books is refused now (BUG-004): the page says so.
    assert b'data-testid="config-books-not-blank"' in page.content
    upload = SimpleUploadedFile("c.portal-config.txt", out["text"].encode(), "text/plain")
    response = client.post(reverse("setup_import"), {"file": upload, "passphrase": PASSPHRASE})
    assert response.status_code == 200 and b"new, empty portal" in response.content
    assert not AuditEvent.objects.filter(action="config.imported").exists()
    assert ChartAccount.objects.get(number="4500").name != "Interest earned"


@pytest.mark.parametrize("use", ["bank_account", "coding_rule", "expense_line"])
def test_books_in_use_block_the_import(officer, use):
    from ledger import chart
    from ledger.bankfeeds.services import add_file_account
    from ledger.books import coding, funds
    from ledger.books.models import GLCategory
    from ledger.models_chart import ChartAccount

    out = _exported_books(officer)
    funds.ensure_default_categories()
    if use == "bank_account":
        add_file_account(display_name="Someone's checking", actor=officer)
    elif use == "coding_rule":
        coding.save_rule(
            name="Fees",
            contains="FEE CHARGED",
            category=GLCategory.objects.get(key="bank_fees"),
            apply_now=False,
            actor=officer,
        )
    else:
        chart.sync()
        chart.use_for_expenses(ChartAccount.objects.get(number="5300"), actor=officer)
    assert any("books here are already in use" in p for p in ct.blank_problems())
    with pytest.raises(ct.ConfigTransferError, match="new, empty portal"):
        _import(officer, out["text"].encode())


def test_the_books_check_runs_again_inside_the_import(officer, monkeypatch):
    """Even past the page's check, the books service refuses a changed
    chart in the same transaction (a race between two requests)."""
    from ledger import chart
    from ledger.models_chart import ChartAccount

    out = _exported_books(officer)
    real = ct.blank_problems
    chart.sync()
    chart.update(
        ChartAccount.objects.get(number="4900"), number="4900", name="Other money in", actor=officer
    )
    monkeypatch.setattr(
        ct, "blank_problems", lambda **kw: [p for p in real(**kw) if "chart" not in p]
    )
    monkeypatch.setattr(ct, "books_problems", lambda: [])
    with pytest.raises(ct.ConfigTransferError, match="Nothing was imported"):
        _import(officer, out["text"].encode())
    assert not AuditEvent.objects.filter(action="config.imported").exists()
    assert ChartAccount.objects.get(number="4500").name != "Interest earned"


def test_a_renumbered_standard_account_is_retired_never_deleted(officer):
    from ledger import chart
    from ledger.models_chart import ChartAccount

    out = {}
    try:
        with transaction.atomic():
            chart.sync()
            chart.update(
                ChartAccount.objects.get(number="6100"),
                number="6110",
                name="Bank fees",
                actor=officer,
            )
            out["text"], _ = ct.export(
                actor=officer, passphrase=PASSPHRASE, include_keys=False, request=_req(officer)
            )
            raise _Rollback
    except _Rollback:
        pass
    result = _import(officer, out["text"].encode())
    assert result.accounts_retired >= 1
    old = ChartAccount.objects.get(number="6100")
    assert old.active is False
    assert ChartAccount.objects.get(number="6110").active is True
    from ledger.books.models import GLCategory

    assert GLCategory.objects.get(key="bank_fees").account == "6110 Bank fees"


def test_an_export_with_an_unnumbered_account_is_refused(officer):
    from ledger import chart
    from ledger.models_chart import ChartAccount

    chart.sync()
    ChartAccount.objects.create(name="Found in the books", kind="expense", found_as="Misc")
    with pytest.raises(ct.ConfigTransferError, match="need a number"):
        ct.export(actor=officer, passphrase=PASSPHRASE, include_keys=False, request=_req(officer))


def test_who_may_import_books_is_unchanged(client, officer):
    """Cross-role: the books travel only with the board's import and the
    board or sysadmin's export; the manager, an owner and an ARC reviewer
    get neither page, and nothing is created."""
    from ledger.models import BankConnection

    out = _exported_books(officer)
    manager = make_member(roles=[Role.MANAGER])
    owner = make_member(lots=[LotFactory(street_address="4 Delta Way")])
    arc = make_member(roles=[Role.ARC_REVIEWER])
    from django.core.files.uploadedfile import SimpleUploadedFile

    for user in (manager, owner, arc):
        _fresh_client(client, user)
        assert client.get(reverse("config_export")).status_code == 403
        upload = SimpleUploadedFile("c.portal-config.txt", out["text"].encode(), "text/plain")
        response = client.post(reverse("setup_import"), {"file": upload, "passphrase": PASSPHRASE})
        assert response.status_code == 403
        with pytest.raises(PermissionDenied):
            ct.import_file(
                actor=user, raw=out["text"].encode(), passphrase=PASSPHRASE, request=_req(user)
            )
    assert not BankConnection.objects.exists()
    assert not AuditEvent.objects.filter(action="config.imported").exists()


# --- 0.66.0 security review: BUG-001..004, EXP-001, SEC-001 --------------------------------

LONG_NAME = "Common area snow removal, salting and plowing of every driveway in phase two AB"


def _odd_names(user):
    """Names the portal's own pages make that the chart page would not
    (BUG-001): expense lines with a colon, '#' and 79 characters, an
    Accounting setup line with a colon, a bank account kept in another fund
    than its chart account, and an active category on a retired account."""
    from ledger import chart
    from ledger.accounting import save_setup
    from ledger.bankfeeds.services import add_file_account
    from ledger.books import funds
    from ledger.models import AccountingSetup
    from ledger.models_chart import ChartAccount
    from operations import services as ops

    assert len(LONG_NAME) == 79
    ops.save_category(code="5700", name="Snow removal: driveways", actor=user)
    ops.save_category(code="5710", name="Pool #2 chemicals", actor=user)
    ops.save_category(code="5720", name=LONG_NAME, actor=user)
    setup = AccountingSetup.get()
    save_setup(
        gl_accounts=setup.gl_accounts.replace("4100 Late fee income", "4105 Late fees: owners"),
        opening_cash_cents=setup.opening_cash_cents,
        opening_cash_on=setup.opening_cash_on,
        actor=user,
    )
    chart.add(number="1040", name="Reserve CD", kind="asset", fund="reserve", actor=user)
    cd = add_file_account(display_name="Certificate of deposit", actor=user)
    funds.save_account(
        cd, fund="operating", gl_account="1040 Reserve CD", opening_balance_cents=None, actor=user
    )
    retired = ChartAccount.objects.get(number="4800")
    assert retired.active is False
    funds.save_category(name="Old landscaping", account=retired.label, kind="income", actor=user)


def test_names_the_portal_makes_export_and_import_alike(officer):
    """BUG-001: whatever the portal's own pages can make, an export carries
    and an import takes, and the round trip gives the same books."""
    from ledger.books.models import GLCategory
    from ledger.models_chart import ChartAccount
    from operations.models import ExpenseCategory

    out = {}
    try:
        with transaction.atomic():
            _configure(officer)
            _books(officer)
            _odd_names(officer)
            out["expected"], _ = ct.collect(include_keys=False)
            out["text"], _ = ct.export(
                actor=officer, passphrase=PASSPHRASE, include_keys=False, request=_req(officer)
            )
            raise _Rollback
    except _Rollback:
        pass
    credentials.forget()
    names = {a["number"]: a["name"] for a in out["expected"]["books"]["accounts"]}
    assert names["5700"] == "Snow removal: driveways"
    assert names["5710"] == "Pool #2 chemicals" and names["5720"] == LONG_NAME
    assert names["4105"] == "Late fees: owners"
    _import(officer, out["text"].encode())
    credentials.forget()
    after, _ = ct.collect(include_keys=False)
    assert after["books"] == out["expected"]["books"]
    assert ChartAccount.objects.get(number="5720").name == LONG_NAME
    assert ExpenseCategory.objects.filter(code="5700", active=True).exists()
    old = GLCategory.objects.get(name="Old landscaping")
    assert old.active and not ChartAccount.objects.get(number="4800").active


def test_an_export_the_import_would_refuse_is_refused_naming_the_account(officer):
    """BUG-001: the export runs the import's own check; a name no import
    could take (a control character) is named with what to do."""
    from operations import services as ops

    ops.save_category(code="5730", name="Bell\x07rings", actor=officer)
    with pytest.raises(ct.ConfigTransferError, match=r"Account 5730.*Chart of accounts"):
        ct.export(actor=officer, passphrase=PASSPHRASE, include_keys=False, request=_req(officer))
    assert not AuditEvent.objects.filter(action="config.exported").exists()


def test_the_file_name_rule_is_what_the_portal_can_make():
    from ledger import chart
    from ledger.books_config import BooksConfigError

    for ok in ("Snow removal: driveways", "Pool #2 chemicals", LONG_NAME, "#1 & co."):
        assert chart.stored_name_ok(ok), ok
    for bad in ("", " lead", "two  spaces", "x" * 81, "bell\x07", "tab\there", "a=b", "zw​"):
        assert not chart.stored_name_ok(bad), bad
    with pytest.raises(BooksConfigError, match="name of account 5700"):
        chart_entry = {
            "number": "5700",
            "name": "x" * 81,
            "kind": "expense",
            "fund": "",
            "parent": None,
            "active": True,
            "expense_line": False,
        }
        ledger.books_config_check(
            {
                "funds": ["operating"],
                "accounts": [chart_entry],
                "account_mapping": {},
                "categories": [],
                "bank_accounts": [],
                "coding_rules": [],
            }
        )


def test_a_sysadmin_only_export_leaves_the_books_out(client, officer):
    """BUG-002/EXP-001/SEC-001 (cross-role): the books' structure travels
    only for a login that may view the books. A sysadmin with no seat gets
    no books section (no chart, bank account or coding rule text), and the
    page says so; a board member's export still carries it."""
    sysadmin = make_member(roles=[Role.SYSADMIN])
    board = make_member(board=True)
    texts = {}
    with transaction.atomic():
        _configure(officer)
        _books(officer)
        for who, user in (("sysadmin", sysadmin), ("board", board)):
            texts[who], _ = ct.export(
                actor=user, passphrase=PASSPHRASE, include_keys=False, request=_req(user)
            )
        events = list(
            AuditEvent.objects.filter(action="config.exported")
            .order_by("pk")
            .values_list("metadata", flat=True)
        )
        transaction.set_rollback(True)
    _h, payload = ct.open_file(texts["sysadmin"].encode(), PASSPHRASE)
    assert payload["books"] is None
    blob = json.dumps(payload)
    for words in (
        "SERVICE CHARGE",
        "GREENWAY REFUND",
        "Operating checking",
        "Fictional Community Bank",
        "1234",
        "Reserve money market",
    ):
        assert words not in blob, words
    assert events[0]["books"] is False and events[0]["accounts"] == 0
    _h, payload = ct.open_file(texts["board"].encode(), PASSPHRASE)
    assert payload["books"] is not None and len(payload["books"]["coding_rules"]) == 2
    assert events[1]["books"] is True
    # The page: the sysadmin is told; the board member sees what the books hold.
    _fresh_client(client, sysadmin)
    page = client.get(reverse("config_export")).content.decode()
    assert ct.BOOKS_LEFT_OUT.replace("'", "&#x27;") in page
    assert "chart of accounts" not in page.lower() and "coding rules" not in page.lower()
    _fresh_client(client, board)
    page = client.get(reverse("config_export")).content.decode()
    assert 'data-testid="config-export-no-books"' not in page
    assert "payer&#x27;s or vendor&#x27;s name" in page


def test_a_file_without_books_imports_when_the_books_here_are_in_use(client, officer):
    """BUG-004: the books' part of the blank check applies only to a file
    that carries a books section; a file with one is still refused."""
    from django.core.files.uploadedfile import SimpleUploadedFile

    from ledger.bankfeeds.services import add_file_account
    from ledger.models import BankConnection

    out = _exported_books(officer)
    v1 = {k: v for k, v in out["expected"].items() if k != "books"}
    raw_v1 = ct.seal(v1, PASSPHRASE, keys_included=True, fmt=1).encode()
    add_file_account(display_name="Already here", actor=officer)
    assert ct.books_problems() and ct.is_blank()
    _fresh_client(client, officer)
    page = client.get(reverse("setup_import")).content
    assert b'data-testid="config-books-not-blank"' in page
    assert b'data-testid="config-not-blank"' not in page and b'type="submit"' in page
    with pytest.raises(ct.ConfigTransferError, match="carries the books' structure"):
        _import(officer, out["text"].encode())
    assert AuditEvent.objects.filter(
        action="config.import_refused", metadata__reason="not_blank"
    ).exists()
    upload = SimpleUploadedFile("c.portal-config.txt", raw_v1, "text/plain")
    response = client.post(reverse("setup_import"), {"file": upload, "passphrase": PASSPHRASE})
    assert response.status_code == 302
    event = AuditEvent.objects.get(action="config.imported")
    assert event.metadata["books"] is False
    assert list(BankConnection.objects.values_list("display_name", flat=True)) == ["Already here"]


def test_imports_are_serialised_and_checked_again_under_the_lock(officer, monkeypatch):
    """BUG-003: the import takes its lock first inside its transaction, and
    the blank check runs again after it; a second import that passed the
    first check (a race) is refused there and writes nothing."""
    from core import locks

    out = _exported(officer)
    calls = []
    real_lock, real_blank = locks.lock, ct.blank_problems

    def lock(model, *keys, **kw):
        if keys == ("config.import",):
            calls.append(("lock", None))
        return real_lock(model, *keys, **kw)

    def blank(**kw):
        calls.append(("check", kw.get("books", True)))
        return real_blank(**kw)

    monkeypatch.setattr(locks, "lock", lock)
    monkeypatch.setattr(ct, "blank_problems", blank)
    _import(officer, out["text"].encode())
    first_lock = calls.index(("lock", None))
    assert ("check", True) in calls[first_lock + 1 :]  # the check, after the lock
    # A second import that slipped past the first checks (two at once):
    monkeypatch.setattr(ct, "books_problems", lambda: [])
    seen = []

    def once(**kw):
        seen.append(kw)
        return [] if len(seen) == 1 else real_blank(**kw)

    monkeypatch.setattr(ct, "blank_problems", once)
    with pytest.raises(ct.ConfigTransferError, match="already imported"):
        _import(officer, out["text"].encode())
    assert AuditEvent.objects.filter(action="config.imported").count() == 1
    assert AuditEvent.objects.filter(
        action="config.import_refused", metadata__reason="not_blank"
    ).exists()


def test_a_last_four_of_another_shape_is_left_blank_not_refused():
    """A connected bank can report a last four that is not four digits; the
    file carries it only when it is exactly four digits, so such an account
    never stops an export."""
    from ledger import books_config

    assert books_config._export_last_four("4321") == "4321"
    assert books_config._export_last_four(" 4321 ") == "4321"
    for odd in ("", None, "321", "x4321", "43210", "ab12"):
        assert books_config._export_last_four(odd) == ""


# --- The sender every email service shares (catch-up #551) -----------------------------------


def test_the_sender_travels_when_its_keys_are_only_on_the_server(officer, settings, monkeypatch):
    credentials.save(
        officer,
        "smtp2go",
        {"SMTP2GO_API_KEY": SMTP2GO_KEY, "SMTP2GO_REGION": "us", "DEFAULT_FROM_EMAIL": SENDER},
        request=_req(officer),
    )
    credentials.forget()
    real = credentials.portal_names
    monkeypatch.setattr(
        credentials, "portal_names", lambda key: [] if key == "smtp2go" else real(key)
    )
    monkeypatch.setattr(credentials, "sending_method", lambda: credentials.BY_KEY["smtp2go"].method)
    (entry,) = ct._keys(ct.KeysLeftOut())
    assert entry == {
        "service": "smtp2go",
        "values": {"DEFAULT_FROM_EMAIL": SENDER},
        "use_for_sending": True,
    }


def test_a_service_saved_for_later_never_changes_the_sender(officer, monkeypatch):
    found = _exported(officer)
    payload = found["expected"]
    (entry,) = [e for e in payload["keys"] if e["service"] == "smtp2go"]
    assert entry["values"]["DEFAULT_FROM_EMAIL"] == SENDER and not entry["use_for_sending"]
    # This portal already sends email, with its own sender.
    monkeypatch.setattr(credentials, "method_configured", lambda method: True)
    ct._apply(payload, actor=officer, request=_req(officer))
    credentials.forget()
    values = credentials.snapshot().values
    assert "SMTP2GO_API_KEY" in values and "DEFAULT_FROM_EMAIL" not in values


def test_the_page_says_what_an_imported_first_charge_date_turned_on():
    from community.config_transfer import ImportResult
    from community.config_views import _done_words

    result = ImportResult(rules=1, auto_post_note="Automatic posting is on.")
    assert _done_words(result).endswith("Automatic posting is on.")
    result.auto_post_note = ""
    assert "Automatic posting" not in _done_words(result)
