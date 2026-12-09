"""Amazon SES's keys on Keys and connections (0.87.0, D93): sysadmins only, a
fresh second factor, tested before saving with harmless calls, write-only,
audited by name, the board told; the email row of the approval rules, as
SMTP2Go; a changed region, key ID or queue asks for the secret again; the
provider in use keeps its keys until another is chosen. No network: the
provider tests are fakes."""

from __future__ import annotations

import html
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

KEY_ID = "AKIA" + "TESTONLY00000000"  # nosec B105 - fictional
SECRET = "TESTONLY" + "k" * 32  # nosec B105 - fictional, 40 characters
QUEUE = "https://sqs.us-east-1.amazonaws.com/" + "000000000000/portal-reports"
SMTP2GO_KEY = "api-TESTONLYabcdefghijklmnop1234"  # nosec B105 - fictional
SENDER = "Oak Creek Test <portal@example.org>"
CHECK = {"check": "keys-confirmed"}
OK = Result(True, "ok", "ok")
VALUES = {
    "SES_REGION": "us-east-1",
    "SES_ACCESS_KEY_ID": KEY_ID,
    "SES_SECRET_ACCESS_KEY": SECRET,
    "SES_CONFIGURATION_SET": "portal-events",
    "SES_QUEUE_URL": QUEUE,
}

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
        **VALUES,
        "DEFAULT_FROM_EMAIL": SENDER,
        "confirm": "on",
        "use_for_sending": "on",
        **(extra or {}),
    }
    return client.post(reverse("keys_service", args=["ses"]), data)


def test_ses_is_an_email_service_on_the_email_row():
    service = credentials.BY_KEY["ses"]
    assert service.method == credentials.METHOD_SES == "ses"
    assert service.approval and not service.pinned  # the email rule, as SMTP2Go
    assert credentials.BY_METHOD["ses"] is service
    assert credentials.FIELDS["SES_SECRET_ACCESS_KEY"].secret
    assert set(service.endpoint) == {"SES_REGION", "SES_ACCESS_KEY_ID", "SES_QUEUE_URL"}
    assert ("ses", "Amazon SES API") in credentials.METHOD_CHOICES


@pytest.mark.parametrize("who", sorted(ROLES))
def test_only_sysadmins_reach_or_save_ses(client, who, fake_tests):
    user = ROLES[who]()
    _mfa(client, user)
    assert client.get(reverse("keys_service", args=["ses"])).status_code == 403
    assert _post(client).status_code == 403
    assert not CredentialChange.objects.exists()
    with pytest.raises(Exception, match=r"system\.manage_keys"):
        credentials.save(user, "ses", VALUES)


def test_signed_out_goes_to_sign_in(client):
    response = client.get(reverse("keys_service", args=["ses"]))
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


def test_save_tests_first_audits_by_name_and_tells_the_board(
    client, admin, fake_tests, django_capture_on_commit_callbacks, caplog
):
    caplog.set_level(logging.DEBUG)
    make_member(board=True)
    calls = []
    fake_tests["ses"] = lambda: calls.append(1) or OK
    _mfa(client, admin)
    mail.outbox.clear()
    with django_capture_on_commit_callbacks(execute=True):
        assert _post(client).status_code == 302
    assert calls == [1]
    change = CredentialChange.objects.get()
    assert change.service == "ses" and change.test_ok is True
    # Another board member has a second factor: the email row applies (High:
    # a second board member; Medium and Low: a 24-hour notice), not at once.
    assert change.approvals_needed or change.wait_hours
    assert credentials.change_state(change).state != credentials.ACTIVE
    tested = AuditEvent.objects.get(action="system.credential_tested")
    assert tested.metadata == {"service": "ses", "ok": True, "code": "ok"}
    saved = AuditEvent.objects.get(action="system.credential_saved")
    assert saved.metadata["service"] == "ses" and "SES_SECRET_ACCESS_KEY" in repr(saved.metadata)
    assert mail.outbox  # the board is told
    for url in (reverse("keys_connections"), reverse("keys_service", args=["ses"])):
        assert SECRET not in client.get(url).content.decode()
    for event in AuditEvent.objects.all():
        assert SECRET not in repr(event.metadata)
    for message in mail.outbox:
        assert SECRET not in message.subject + message.body
    for record in caplog.records:
        assert SECRET not in record.getMessage() + repr(vars(record))
    for value in CredentialValue.objects.all():
        assert SECRET not in repr(value) + value.shown


def test_a_failed_test_refuses_the_save(client, admin, fake_tests):
    fake_tests["ses"] = lambda: Result(False, "auth", "AWS refused it.")
    _mfa(client, admin)
    page = _post(client).content.decode()
    assert "Test failed" in page and "AWS refused it." in page
    assert not CredentialChange.objects.exists()


@pytest.mark.parametrize(
    ("extra", "words"),
    [
        ({"SES_REGION": "moon-1"}, "must look like us-east-1"),
        ({"SES_ACCESS_KEY_ID": "not-a-key"}, "not an AWS access key ID"),
        ({"SES_SECRET_ACCESS_KEY": "short"}, "not an AWS secret access key"),  # nosec B105
        ({"SES_CONFIGURATION_SET": "bad name!"}, "letters, digits, - and _"),
        (
            {"SES_QUEUE_URL": "https://sqs.eu-west-1.amazonaws.com/000000000000/q"},
            "same region",
        ),
        ({"SES_QUEUE_URL": "https://evil.example.org/000000000000/q"}, "same region"),
    ],
)
def test_wrong_values_are_refused_before_any_call(client, admin, fake_tests, extra, words):
    called = []
    fake_tests["ses"] = lambda: called.append(1) or OK
    _mfa(client, admin)
    page = html.unescape(_post(client, extra=extra).content.decode())
    assert words in page and not called
    assert not CredentialChange.objects.exists()


def test_a_new_region_or_queue_asks_for_the_secret_again(admin, fake_tests, settings):
    """SEC-001: the saved secret is never sent to a new endpoint."""
    credentials.save(admin, "ses", VALUES, test=OK)
    moved = {"SES_QUEUE_URL": "https://sqs.us-east-1.amazonaws.com/000000000000/other"}
    assert credentials.secrets_to_retype("ses", moved)


def test_the_pages_compare_smtp2go_and_ses_without_prices(client, admin, fake_tests):
    _mfa(client, admin)
    words = html.escape(credentials.EMAIL_API_COMPARISON)
    assert words in client.get(reverse("keys_connections")).content.decode()
    for service in ("smtp2go", "ses"):
        page = client.get(reverse("keys_service", args=[service])).content.decode()
        assert words in page, service
    assert "$" not in credentials.EMAIL_API_COMPARISON


def test_switching_between_smtp2go_and_ses_keeps_the_rules(admin, settings, fake_tests):
    settings.EMAIL_PROVIDER = "smtp"
    settings.EMAIL_HOST = "localhost"
    credentials.save(
        admin, "smtp2go", {"SMTP2GO_API_KEY": SMTP2GO_KEY}, test=OK, use_for_sending=True
    )
    credentials.save(admin, "ses", VALUES, test=OK, use_for_sending=True)
    assert credentials.sending_method() == "ses"
    with pytest.raises(credentials.CredentialError, match="Email through SMTP2Go"):
        credentials.clear(admin, "ses")
    assert AuditEvent.objects.filter(
        action="system.credential_refused", metadata__service="ses"
    ).exists()
    credentials.save(admin, "smtp2go", {}, test=OK, use_for_sending=True)
    assert credentials.sending_method() == "smtp2go"
    credentials.clear(admin, "ses")
    assert credentials.get("SES_SECRET_ACCESS_KEY") == settings.SES_SECRET_ACCESS_KEY
    assert credentials.sending_method() == "smtp2go"


def test_choosing_ses_without_its_keys_is_refused(admin, settings):
    for name in VALUES:
        setattr(settings, name, "")
    with pytest.raises(credentials.CredentialError, match="not set up yet"):
        credentials.save(admin, "ses", {}, test=OK, use_for_sending=True)
    assert not CredentialChange.objects.exists()


def test_ses_travels_in_a_configuration_export_and_is_on_the_server_step():
    from community import config_transfer, setup

    assert "ses" in config_transfer.KEY_SERVICES
    assert "ses" in setup.KEY_SERVICES["server"]


def test_page_search_finds_keys_and_connections_by_ses():
    from core import page_search

    words = page_search.KEYWORDS["keys_connections"].split()
    assert {"ses", "amazon", "aws"} <= set(words)


def test_the_page_warns_before_removing_the_previous_providers_keys(client, admin, settings):
    """0.87.0: after a switch away from SES, its page says to keep the keys
    until its reports stop being read (7 days after its last send)."""
    from django.utils import timezone

    from comms.models import OutgoingEmail
    from core.scoping import system_access

    for name, value in VALUES.items():
        setattr(settings, name, value)
    settings.EMAIL_PROVIDER = "smtp2go"
    settings.SMTP2GO_API_KEY = SMTP2GO_KEY
    _mfa(client, admin)
    url = reverse("keys_service", args=["ses"])
    assert 'data-testid="keys-reports-tail"' not in client.get(url).content.decode()
    with system_access("test"):
        OutgoingEmail.objects.create(
            ref="tail-1", provider="ses", mail_kind="notice", sent_at=timezone.now()
        )
    page = client.get(url).content.decode()
    assert 'data-testid="keys-reports-tail"' in page and "Keep these keys until" in page
    assert "Amazon SES" in page.split('data-testid="keys-reports-tail"', 1)[1][:600]
    # The chosen provider's own page never shows it.
    settings.EMAIL_PROVIDER = "ses"
    assert 'data-testid="keys-reports-tail"' not in client.get(url).content.decode()
