"""The catch-all test phone on Server tasks -> Testers (owner 2026-12-08,
b085: "yes, add it to the Testers page in 85").

A sysadmin sets it on a test system (no fresh check, D168); it is checked to
E.164, shown only as "ends 1234", audited by setting name only; the portal's
value wins over the server's TEST_SMS_NUMBER, which stays the fallback; it
is used wherever the test phone was (texts on the test box and on test
systems, sign-in codes); never on the live portal, where the page is 404;
kept per server, so a database from elsewhere never brings its number, and
carried through a refresh of the test box. Fictional 555 numbers only."""

from __future__ import annotations

import json
import time

import pytest
from django.urls import reverse

from accounts import twilio_verify
from audit.models import AuditEvent
from comms import sms, testmail, testphone
from comms.models import TestPhone
from community.models import Role
from community.tests.factories import LotFactory, make_member
from core import credentials, environment, fresh_mfa
from core import testcopy_credentials as transfer
from core.tests.ops_pages import ops_page

pytestmark = pytest.mark.django_db

PORTAL = "+16105550177"
PORTAL_TYPED = "610-555-0177"
SERVER = "+16105550188"


@pytest.fixture
def test_system(settings):
    """The POC with demo data: a test system (D163)."""
    settings.SEED_DEMO_ALLOWED = True
    settings.DEPLOYMENT_STAGE = "poc"
    settings.EMAIL_BACKEND = testmail.BACKEND
    settings.EMAIL_TRANSPORT_BACKEND = "django.core.mail.backends.locmem.EmailBackend"
    settings.EMAIL_REDIRECT_ALL_TO = "fallback-inbox@example.com"
    settings.TEST_SMS_NUMBER = ""
    return settings


@pytest.fixture
def test_box(test_system):
    test_system.ENVIRONMENT = "test"
    test_system.TEST_EMAIL_INBOX = "operator-inbox@example.org"
    test_system.CREDENTIALS_KEK = "test-box-own-credentials-kek-not-a-secret-0001"
    credentials.forget()
    yield test_system
    credentials.forget()


@pytest.fixture
def live(settings):
    settings.SEED_DEMO_ALLOWED = False
    settings.DEPLOYMENT_STAGE = "production"
    settings.ENVIRONMENT = "production"
    settings.TEST_SMS_NUMBER = SERVER
    return settings


@pytest.fixture
def sysadmin():
    return make_member(roles=[Role.SYSADMIN], email="sys.admin@example.com")


def _signed_in(client, user):
    client.force_login(user)
    session = client.session
    session[fresh_mfa.SESSION_KEY] = [
        {"method": "mfa", "type": "totp", "at": time.time(), "reauthenticated": True}
    ]
    session.save()


def _fresh(client):
    """A fresh authenticator check in this session (release review C2)."""
    import time

    from core import fresh_mfa

    session = client.session
    session[fresh_mfa.SESSION_KEY] = [
        {"method": "mfa", "type": "totp", "at": time.time(), "reauthenticated": True}
    ]
    session.save()


def _save(client, number=PORTAL_TYPED, *, fresh=True):
    if fresh:
        _fresh(client)
    return client.post(reverse("testers"), {"action": "test_phone", "number": number})


class FakeSms(sms.SmsProvider):
    name = "fake"
    available = True

    def __init__(self):
        self.sent = []

    def send(self, to, body):
        self.sent.append((to, body))
        return sms.SendResult(ok=True)


def _audit_text() -> str:
    return json.dumps([[r.action, r.metadata] for r in AuditEvent.objects.all()], default=str)


# --- Setting it -----------------------------------------------------------------------------


def test_a_sysadmin_saves_it_checked_masked_and_audited_by_name(client, test_system, sysadmin):
    client.force_login(sysadmin)
    response = _save(client)
    assert response.status_code == 302
    assert TestPhone.objects.get(environment=environment.current()).number == PORTAL
    page = client.get(reverse("testers")).content.decode()
    assert "Set (ends 0177), saved here" in page
    assert PORTAL not in page and PORTAL_TYPED not in page and "555-0177" not in page
    event = AuditEvent.objects.get(action="testers.test_phone_set")
    assert event.metadata == {"setting": "test_phone"}
    assert "0177" not in _audit_text()


@pytest.mark.parametrize("bad", ["12", "not a number", "+1 610 555", ""])
def test_a_bad_number_is_refused(client, test_system, sysadmin, bad):
    client.force_login(sysadmin)
    _save(client, bad)
    assert not TestPhone.objects.exists()
    assert not AuditEvent.objects.filter(action="testers.test_phone_set").exists()


def test_another_country_is_kept_in_e164(test_system, sysadmin):
    testphone.save(actor=sysadmin, request=None, raw="+44 7700 900123")
    assert testphone.number() == "+447700900123"


@pytest.mark.parametrize("who", ["owner", "board", "manager", "auditor"])
def test_only_a_sysadmin_may_set_it(client, test_system, who):
    users = {
        "owner": lambda: make_member(lots=[LotFactory()]),
        "board": lambda: make_member(board=True),
        "manager": lambda: make_member(roles=[Role.MANAGER]),
        "auditor": lambda: make_member(roles=[Role.AUDITOR]),
    }
    _signed_in(client, users[who]())
    assert _save(client).status_code == 403
    assert not TestPhone.objects.exists()


def test_removing_it_falls_back_to_the_server_number(client, test_system, sysadmin):
    test_system.TEST_SMS_NUMBER = SERVER
    client.force_login(sysadmin)
    assert testphone.source() == testphone.SERVER
    page = client.get(reverse("testers")).content.decode()
    assert "Set (ends 0188), from the server's settings" in page and SERVER not in page
    _save(client)
    assert testphone.number() == PORTAL and testphone.source() == testphone.PORTAL
    client.post(reverse("testers"), {"action": "test_phone_clear"})
    assert testphone.number() == SERVER and testphone.source() == testphone.SERVER
    assert AuditEvent.objects.get(action="testers.test_phone_cleared").metadata == {
        "setting": "test_phone"
    }


# --- Never on the live portal -------------------------------------------------------------


def test_the_page_is_404_on_the_live_portal(client, live, sysadmin):
    _signed_in(client, sysadmin)
    assert client.get(reverse("testers")).status_code == 404
    assert _save(client).status_code == 404
    assert not TestPhone.objects.exists()


def test_it_is_never_read_on_the_live_portal(live):
    TestPhone.objects.create(environment="production", number=PORTAL)
    assert testphone.number() == "" and testphone.status()["set"] is False
    # Texts and codes go to the real number there.
    assert environment.sms_target() is None
    assert twilio_verify.target("+12155550142") == "+12155550142"
    assert environment.summary()["test_phone"] is None


# --- Used wherever the test phone was -----------------------------------------------------


def test_the_test_box_sends_texts_and_codes_to_the_portal_value(test_box, sysadmin):
    test_box.TEST_SMS_NUMBER = SERVER
    testphone.save(actor=sysadmin, request=None, raw=PORTAL_TYPED)
    assert environment.sms_target() == PORTAL
    assert twilio_verify.target("+12155550142") == PORTAL
    fake = FakeSms()
    testmail.wrap_sms(fake).send("+16105559999", "x")
    assert fake.sent == [(PORTAL, "[TEST] x")]


def test_a_test_system_sends_codes_to_the_portal_value(test_system, sysadmin):
    testphone.save(actor=sysadmin, request=None, raw=PORTAL_TYPED)
    assert twilio_verify.target("+12155550142") == PORTAL


def test_a_test_system_sends_texts_to_the_test_phone_too(test_system, sysadmin):
    """Owner 2027-01-02: it was set on Testers, yet "no tester's phone is set" and no text
    went out, because only a server marked as the test box used it for texts."""
    fake = FakeSms()
    assert not testmail.wrap_sms(fake).send("+16105559999", "x").ok and not sms.answers(PORTAL)
    testphone.save(actor=sysadmin, request=None, raw=PORTAL_TYPED)
    assert testmail.wrap_sms(fake).send("+16105559999", "x").ok
    assert fake.sent == [(PORTAL, "[TEST] x")]
    # The helper answers the test phone, and nobody else who may share the number.
    assert sms.answers(PORTAL) and not sms.answers("+16105559999")
    assert testmail.any_phone()


def test_the_live_portal_texts_the_real_number_whatever_is_saved(live):
    TestPhone.objects.create(environment="production", number=PORTAL)
    assert testmail.sms_target("+16105559999") == ""  # never asked there, and empty if it were
    assert type(sms.provider()).__name__ != "TestersSmsProvider" and sms.answers("+16105559999")


def test_a_sysadmin_changes_the_phone_of_a_tester(client, test_system, sysadmin):
    from comms.models import Tester

    row = Tester.objects.create(email="alice@example.com")
    _signed_in(client, sysadmin)
    page = reverse("testers")
    post = {"action": "phone", "tester": row.pk}
    client.post(page, {**post, "phone": "610-555-0123"})
    row.refresh_from_db()
    assert row.phone == "+16105550123" and sms.answers("+16105550123")
    assert AuditEvent.objects.get(action="testers.phone_changed").metadata == {"set": True}
    client.post(page, {**post, "phone": "12"})
    row.refresh_from_db()
    assert row.phone == "+16105550123"  # refused, kept
    client.post(page, {**post, "phone": ""})
    row.refresh_from_db()
    assert row.phone == ""
    assert client.post(page, {**post, "tester": "x", "phone": ""}).status_code == 302
    _signed_in(client, make_member(board=True))
    assert client.post(page, {**post, "phone": "610-555-0123"}).status_code == 403


def test_a_number_from_people_is_never_shown(client, test_system, sysadmin):
    from comms.models import Tester

    Tester.objects.create(email="bo@example.com", phone="+16105550124", from_people=True)
    client.force_login(sysadmin)
    assert "6105550124" not in client.get(reverse("testers")).content.decode()


def test_with_neither_nothing_is_sent(test_box):
    assert environment.sms_target() == ""
    assert twilio_verify.target("+12155550142") == ""


def test_system_status_says_set_and_the_last_four_only(client, test_box, sysadmin):
    testphone.save(actor=sysadmin, request=None, raw=PORTAL_TYPED)
    client.force_login(sysadmin)
    page = ops_page(client, "system_status").content.decode()
    assert "Test phone" in page and "set (ends 0177)" in page and PORTAL not in page


# --- Kept per server: a refresh, another server's database, a backup ------------------------


def test_a_row_of_another_environment_is_never_read(test_box):
    # A database copied from the POC or production may hold their row.
    TestPhone.objects.create(environment="production", number=SERVER)
    assert testphone.number() == "" and environment.sms_target() == ""


def test_it_survives_a_refresh_of_the_test_box(test_box, sysadmin):
    testphone.save(actor=sysadmin, request=None, raw=PORTAL_TYPED)
    blob, _ = transfer.export_sealed()
    assert b"0177" not in blob  # sealed
    # The masked copy is loaded: the masker drops the table (core/maskcopy_fields).
    TestPhone.objects.all().delete()
    assert testphone.number() == ""
    transfer.restore_sealed(blob)
    assert testphone.number() == PORTAL
    event = AuditEvent.objects.filter(action="testcopy.credentials_kept").latest("id")
    assert event.metadata["test_phone"] is True and "0177" not in _audit_text()


def test_the_masker_drops_the_table_and_the_reseed_keeps_it():
    from core import keep_config, maskcopy_fields

    assert "comms.TestPhone" in maskcopy_fields.DROPPED
    assert "comms.TestPhone" in maskcopy_fields.DROP_ORDER
    assert ("comms.TestPhone", "testers") in keep_config.CONFIG_MODELS


def test_a_backup_of_the_same_server_brings_its_own_value_back(test_box, sysadmin):
    """A backup is this server's own database: the row, keyed by this
    server's environment, comes back with it and applies at once."""
    testphone.save(actor=sysadmin, request=None, raw=PORTAL_TYPED)
    saved = list(TestPhone.objects.values("environment", "number"))
    TestPhone.objects.all().delete()  # the database is emptied
    TestPhone.objects.create(**saved[0])  # the backup is loaded
    assert testphone.number() == PORTAL


def test_saving_the_test_phone_needs_a_fresh_check_and_the_board_is_told(
    client, test_system, sysadmin, monkeypatch, django_capture_on_commit_callbacks
):
    """0.86.0 release review (C2): sign-in codes go to the test phone off the
    live portal, so saving it asks for a fresh passkey or authenticator check,
    and the board is told (by setting name, never the number)."""
    from community import tasks

    told = []
    monkeypatch.setattr(tasks.notify_board, "defer", lambda **kw: told.append(kw))
    client.force_login(sysadmin)
    _save(client, fresh=False)
    assert not TestPhone.objects.exists() and told == []
    with django_capture_on_commit_callbacks(execute=True):
        _save(client)
    assert TestPhone.objects.filter(environment=environment.current()).exists()
    assert told == [{"kind": "test_phone_changed"}]
    assert "0177" not in tasks.NOTICES["test_phone_changed"]


def test_a_key_export_refuses_when_saved_keys_cant_be_read(test_box, sysadmin, monkeypatch):
    """CodeRabbit sweep (core): a failed read, or a key this server can't
    open, stops the export instead of keeping nothing."""
    from django.db import DatabaseError

    from core import credentials as creds

    def broken(now=None):
        raise DatabaseError("connection lost")

    monkeypatch.setattr(creds, "_load", broken)
    with pytest.raises(transfer.TransferError, match="could not be read"):
        transfer.export_sealed()
    monkeypatch.undo()

    real = creds._load

    def one_unreadable(now=None):
        st = real(now)
        st.values["GEMINI_API_KEY"] = type(
            "Cur", (), {"unreadable": True, "change": None, "value": "", "last4": "", "shown": ""}
        )()
        return st

    monkeypatch.setattr(creds, "_load", one_unreadable)
    with pytest.raises(transfer.TransferError, match="can't be opened"):
        transfer.export_sealed()
