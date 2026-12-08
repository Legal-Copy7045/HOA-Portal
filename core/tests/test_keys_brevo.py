"""Brevo's key on Keys and connections (0.87.0, D93): sysadmins only, a fresh
second factor, tested before saving with a harmless call, write-only,
audited by name, the board told; the email row of the approval rules, as
SMTP2Go; the choice between SMTP2Go, Brevo and SMTP is the email-key change
rule, and the keys of the provider in use go only after another is chosen.
No network: the provider tests are fakes."""

from __future__ import annotations

import logging
import time

import pytest
from django.core import mail
from django.urls import reverse

from audit.models import AuditEvent
from community.models import Role
from community.tests.factories import LotFactory, make_member
from core import credential_checks, credentials
from core.credential_checks import TestResult as Result
from core.models import CredentialChange, CredentialValue

pytestmark = pytest.mark.django_db

BREVO_KEY = "xkeysib-" + "TESTONLY0123456789abcdef-notreal"  # nosec B105 - fictional
SMTP2GO_KEY = "api-TESTONLYabcdefghijklmnop1234"  # nosec B105 - fictional
SENDER = "Oak Creek Test <portal@example.org>"
CHECK = {"check": "keys-confirmed"}
OK = Result(True, "ok", "ok")

ROLES = {
    "owner": lambda: make_member(lots=[LotFactory()]),
    "manager": lambda: make_member(roles=[Role.MANAGER]),
    "board": lambda: make_member(board=True),
    "auditor": lambda: make_member(roles=[Role.AUDITOR]),
    "arc": lambda: make_member(roles=[Role.ARC_REVIEWER]),
}


@pytest.fixture
def admin():
    return make_member(roles=[Role.SYSADMIN])


@pytest.fixture
def fake_tests(monkeypatch):
    fakes = {k: (lambda: OK) for k in credential_checks.TESTERS}
    monkeypatch.setattr(credential_checks, "TESTERS", fakes)
    return fakes


def _mfa(client, user, *, method="mfa", kind="totp", age=0):
    client.force_login(user)
    session = client.session
    session["account_authentication_methods"] = [
        {"method": method, "type": kind, "at": time.time() - age, "reauthenticated": True}
    ]
    session.save()


def _post(client, *, extra=None, action="save"):
    data = {
        **CHECK,
        "action": action,
        "BREVO_API_KEY": BREVO_KEY,
        "DEFAULT_FROM_EMAIL": SENDER,
        "confirm": "on",
        "use_for_sending": "on",
        **(extra or {}),
    }
    return client.post(reverse("keys_service", args=["brevo"]), data)


def test_brevo_is_an_email_service_on_the_email_row():
    service = credentials.BY_KEY["brevo"]
    assert service.method == credentials.METHOD_BREVO == "brevo"
    assert service.approval and not service.pinned  # the email rule, as SMTP2Go
    assert credentials.BY_METHOD["brevo"] is service
    assert credentials.FIELDS["BREVO_API_KEY"].secret
    assert ("brevo", "Brevo API") in credentials.METHOD_CHOICES


@pytest.mark.parametrize("who", sorted(ROLES))
def test_only_sysadmins_reach_or_save_brevo(client, who, fake_tests):
    user = ROLES[who]()
    _mfa(client, user)  # even with a fresh second factor: the role decides first
    url = reverse("keys_service", args=["brevo"])
    assert client.get(url).status_code == 403
    assert _post(client).status_code == 403
    assert not CredentialChange.objects.exists()
    with pytest.raises(Exception, match=r"system\.manage_keys"):
        credentials.save(user, "brevo", {"BREVO_API_KEY": BREVO_KEY})


def test_signed_out_goes_to_sign_in(client):
    response = client.get(reverse("keys_service", args=["brevo"]))
    assert response.status_code == 302 and "/accounts/login/" in response["Location"]


@pytest.mark.parametrize(("method", "kind"), [("password", ""), ("code", ""), (None, None)])
def test_without_a_fresh_second_factor_nothing_is_saved(client, admin, fake_tests, method, kind):
    if method is None:
        client.force_login(admin)
    else:
        _mfa(client, admin, method=method, kind=kind)
    response = _post(client)
    assert response.status_code == 302 and "reauthenticate" in response["Location"]
    assert not CredentialChange.objects.exists()


def test_a_stale_check_is_asked_again(client, admin, fake_tests):
    from core import fresh_mfa

    _mfa(client, admin, age=fresh_mfa.window_seconds() + 5)
    assert "reauthenticate" in _post(client)["Location"]
    assert not CredentialChange.objects.exists()


def test_save_tests_first_audits_by_name_and_tells_the_board(
    client, admin, fake_tests, django_capture_on_commit_callbacks, caplog
):
    caplog.set_level(logging.DEBUG)
    make_member(board=True)
    calls = []
    fake_tests["brevo"] = lambda: calls.append(1) or OK
    _mfa(client, admin)
    mail.outbox.clear()
    with django_capture_on_commit_callbacks(execute=True):
        assert _post(client).status_code == 302
    assert calls == [1]  # tested before saving
    change = CredentialChange.objects.get()
    assert change.service == "brevo" and change.test_ok is True
    assert credentials.get("BREVO_API_KEY") == BREVO_KEY
    assert credentials.get("EMAIL_PROVIDER") == "brevo"
    tested = AuditEvent.objects.get(action="system.credential_tested")
    assert tested.metadata == {"service": "brevo", "ok": True, "code": "ok"}
    saved = AuditEvent.objects.get(action="system.credential_saved")
    assert saved.metadata["service"] == "brevo"
    assert "BREVO_API_KEY" in repr(saved.metadata)  # audited by name
    assert mail.outbox  # the board is told
    # Write-only: never on a page, in a log, an audit row or an email.
    for url in (reverse("keys_connections"), reverse("keys_service", args=["brevo"])):
        assert BREVO_KEY not in client.get(url).content.decode()
    for event in AuditEvent.objects.all():
        assert BREVO_KEY not in repr(event.metadata)
    for message in mail.outbox:
        assert BREVO_KEY not in message.subject + message.body
    for record in caplog.records:
        assert BREVO_KEY not in record.getMessage() + repr(vars(record))
    for value in CredentialValue.objects.all():
        assert BREVO_KEY not in repr(value) + value.shown


def test_a_failed_test_refuses_the_save(client, admin, fake_tests):
    fake_tests["brevo"] = lambda: Result(False, "auth", "Brevo refused it.")
    _mfa(client, admin)
    page = _post(client).content.decode()
    assert "Test failed" in page and "Brevo refused it." in page
    assert not CredentialChange.objects.exists()


@pytest.mark.parametrize(
    ("key", "words"),
    [
        ("xsmtpsib-" + "TESTONLY0123456789abcdef-notreal", "Brevo SMTP key"),
        ("not-a-key", "not a Brevo API key"),
    ],
)
def test_a_wrong_kind_of_key_is_refused_before_any_call(client, admin, fake_tests, key, words):
    called = []
    fake_tests["brevo"] = lambda: called.append(1) or OK
    _mfa(client, admin)
    page = _post(client, extra={"BREVO_API_KEY": key}).content.decode()
    assert words in page and not called
    assert not CredentialChange.objects.exists()


def test_the_pages_compare_smtp2go_and_brevo_without_prices(client, admin, fake_tests):
    import html

    _mfa(client, admin)
    words = html.escape(credentials.EMAIL_API_COMPARISON)
    assert words in client.get(reverse("keys_connections")).content.decode()
    for service in ("smtp2go", "brevo"):
        page = client.get(reverse("keys_service", args=[service])).content.decode()
        assert words in page, service
    assert "$" not in credentials.EMAIL_API_COMPARISON


# --- switching provider -----------------------------------------------------------------


def test_switching_between_smtp2go_and_brevo_keeps_the_rules(admin, settings, fake_tests):
    settings.EMAIL_PROVIDER = "smtp"
    settings.EMAIL_HOST = "localhost"  # nothing on the server to fall back to
    credentials.save(admin, "smtp2go", {"SMTP2GO_API_KEY": SMTP2GO_KEY}, test=OK,
                     use_for_sending=True)  # fmt: skip
    credentials.save(admin, "brevo", {"BREVO_API_KEY": BREVO_KEY}, test=OK, use_for_sending=True)
    assert credentials.sending_method() == "brevo"
    # The provider in use cannot lose its key: the message names the one ready.
    with pytest.raises(credentials.CredentialError, match="Email through SMTP2Go"):
        credentials.clear(admin, "brevo")
    assert AuditEvent.objects.filter(
        action="system.credential_refused", metadata__service="brevo"
    ).exists()
    # Switching back is one more email-key change; then Brevo's key can go.
    credentials.save(admin, "smtp2go", {}, test=OK, use_for_sending=True)
    assert credentials.sending_method() == "smtp2go"
    credentials.clear(admin, "brevo")
    assert credentials.get("BREVO_API_KEY") == settings.BREVO_API_KEY
    assert credentials.sending_method() == "smtp2go"


def test_choosing_brevo_without_a_key_is_refused(admin, settings):
    settings.BREVO_API_KEY = ""
    with pytest.raises(credentials.CredentialError, match="not set up yet"):
        credentials.save(admin, "brevo", {}, test=OK, use_for_sending=True)
    assert credentials.method_problem("brevo")
    assert not CredentialChange.objects.exists()


def test_brevo_can_travel_in_a_configuration_export_and_is_on_the_server_step():
    from community import config_transfer, setup

    assert "brevo" in config_transfer.KEY_SERVICES
    assert "brevo" in setup.KEY_SERVICES["server"]


def test_page_search_finds_keys_and_connections_by_brevo():
    from core import page_search

    assert "brevo" in page_search.KEYWORDS["keys_connections"].split()
