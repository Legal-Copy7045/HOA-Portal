"""The email sending method is an explicit choice (owner's report, 0.48.0):
"Email settings allow api and smtp to both be set, you can't remove smtp and
then email fails if they're both setup."

Causes found: saving either email service silently switched the method
(EMAIL_PROVIDER was implied by every save), so removing the SMTP values that
had been saved last took the method back to the server's .env default
(plain SMTP to a mail server that is not set up) although SMTP2Go was
configured; and with SMTP chosen, Django's send_mail() passed
``username=None, password=None``, which the portal's backend kept, so the
relay saw the .env login instead of the one saved on Keys and connections.

Now: only the chosen method sends; saving keys changes it only with the
explicit tick or the "Use this for sending" step (tested first, fresh second
factor, a second board member, the board told); the keys of the method in
use are removed only once the other method is chosen."""

from __future__ import annotations

import time

import pytest
from django.core import mail
from django.urls import reverse

from audit.models import AuditEvent
from community.models import Role
from community.tests.factories import LotFactory, make_member
from core import credential_checks, credentials
from core import email as core_email
from core.credential_checks import TestResult as Result
from core.models import CredentialChange
from core.policy import SYSTEM

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def _rules_before_0870(monkeypatch):
    """These tests walk the two-person path (the rows pinned below); the
    owner's starting values (D181 addendum) are tested in
    core/tests/test_approval_rules_start.py."""
    from core.tests.approval_before import before_0870

    before_0870(monkeypatch, "keys.service_change")


@pytest.fixture(autouse=True)
def _at_high_security_level(high_security_level):
    """These tests describe the High security level's rules (D111): built
    before the level existed, they keep its two-person and 5-minute rules."""


SMTP2GO_KEY = "api-TESTONLYabcdefghijklmnop1234"  # fictional, never a real key
PASSWORD = "TESTONLY-smtp-password"  # nosec B105 - fictional test value
SENDER = "Oak Creek Test <portal@example.org>"
CHECK = {"check": "keys-confirmed"}
OK = Result(True, "ok", "ok")


@pytest.fixture
def admin():
    return make_member(roles=[Role.SYSADMIN])


@pytest.fixture
def fake_tests(monkeypatch):
    fakes = {k: (lambda: OK) for k in credential_checks.TESTERS}
    monkeypatch.setattr(credential_checks, "TESTERS", fakes)
    return fakes


@pytest.fixture
def relay(monkeypatch):
    """A fake SMTP2Go API: records each call."""
    from comms import smtp2go

    calls = []

    def fake(url, data, headers, timeout):
        calls.append(url)
        return 200, b'{"data": {"succeeded": 1, "failed": 0, "email_id": "1abc-000001-zz"}}'

    monkeypatch.setattr(smtp2go, "transport", fake)
    return calls


def _login(client, user):
    client.force_login(user)
    session = client.session
    session["account_authentication_methods"] = [
        {"method": "mfa", "type": "totp", "at": time.time(), "reauthenticated": True}
    ]
    session.save()


def _smtp(actor, **kw):
    values = {
        "EMAIL_HOST": "smtp.example.org",
        "EMAIL_PORT": "587",
        "EMAIL_HOST_USER": "portal-user",
        "EMAIL_HOST_PASSWORD": PASSWORD,
        "EMAIL_SECURITY": "tls",
        "DEFAULT_FROM_EMAIL": SENDER,
    }
    return credentials.save(actor, "smtp", values, test=OK, **kw)


def _smtp2go(actor, **kw):
    values = {"SMTP2GO_API_KEY": SMTP2GO_KEY, "SMTP2GO_REGION": "global"}
    return credentials.save(actor, "smtp2go", values, test=OK, **kw)


def _send():
    from django.core.mail import get_connection, send_mail

    send_mail(
        "Subject",
        "Body",
        None,
        ["someone@example.com"],
        connection=get_connection("core.email.RedirectingBackend"),
    )


# --- only the chosen method sends ---------------------------------------------------------


def test_saving_keys_does_not_switch_the_method_without_the_tick(admin, settings):
    settings.EMAIL_PROVIDER = "smtp"
    _smtp2go(admin)
    assert credentials.sending_method() == "smtp"
    assert credentials.get("SMTP2GO_API_KEY") == SMTP2GO_KEY
    _smtp2go(admin, use_for_sending=True)
    assert credentials.sending_method() == "smtp2go"
    _smtp(admin)  # setting up SMTP as well leaves SMTP2Go sending
    assert credentials.sending_method() == "smtp2go"


def test_with_both_set_up_smtp2go_chosen_sends_through_the_api_only(admin, settings, relay):
    settings.EMAIL_PROVIDER = "smtp"
    _smtp(admin)
    _smtp2go(admin, use_for_sending=True)
    mail.outbox.clear()
    _send()
    assert len(relay) == 1 and relay[0].endswith("/v3/email/send")
    assert mail.outbox == []  # the SMTP transport (locmem here) was not used


def test_with_both_set_up_smtp_chosen_sends_through_smtp_only(admin, settings, relay):
    settings.EMAIL_PROVIDER = "smtp2go"
    _smtp2go(admin)
    _smtp(admin, use_for_sending=True)
    mail.outbox.clear()
    _send()
    assert relay == []
    assert len(mail.outbox) == 1 and mail.outbox[0].from_email == SENDER


def test_send_mail_uses_the_smtp_login_saved_in_the_portal(admin, settings):
    """send_mail() passes username=None / password=None; they mean "the
    configured login", so the portal's saved one applies, not .env's."""
    settings.EMAIL_HOST_USER = "env-user"
    settings.EMAIL_HOST_PASSWORD = "env-password"  # nosec B105 - fictional
    settings.EMAIL_TRANSPORT_BACKEND = "django.core.mail.backends.smtp.EmailBackend"
    _smtp(admin, use_for_sending=True)
    backend = core_email.RedirectingBackend(username=None, password=None)
    assert backend._inner.host == "smtp.example.org"
    assert backend._inner.username == "portal-user"
    assert backend._inner.password == PASSWORD
    assert backend._inner.use_tls is True and backend._inner.use_ssl is False
    # An explicit login still wins (a caller that passes its own).
    explicit = core_email.RedirectingBackend(username="other", password="x")  # nosec B106
    assert explicit._inner.username == "other"


def test_the_api_backend_gets_no_smtp_options(admin, settings):
    _smtp2go(admin, use_for_sending=True)
    backend = core_email.RedirectingBackend(username=None, password=None, host="x")
    assert type(backend._inner).__name__ == "Smtp2goBackend"


# --- removing either set of keys ----------------------------------------------------------


def test_the_keys_of_the_method_in_use_go_only_after_switching(admin, settings, relay):
    settings.EMAIL_PROVIDER = "smtp"
    settings.EMAIL_HOST = "localhost"  # nothing on the server to fall back to
    _smtp2go(admin, use_for_sending=True)
    _smtp(admin, use_for_sending=True)  # SMTP saved last, as in the report
    assert credentials.sending_method() == "smtp"
    with pytest.raises(credentials.CredentialError, match="would stop"):
        credentials.clear(admin, "smtp")
    assert AuditEvent.objects.filter(
        action="system.credential_refused", metadata__reason="method_in_use"
    ).exists()
    _smtp2go(admin, use_for_sending=True)  # switch back
    removal = credentials.clear(admin, "smtp")
    assert "EMAIL_PROVIDER" not in set(removal.values.values_list("name", flat=True))
    # The method stays SMTP2Go and mail still goes out (the reported failure).
    assert credentials.sending_method() == "smtp2go"
    mail.outbox.clear()
    _send()
    assert len(relay) == 1
    # And the SMTP2Go keys can be removed once SMTP is chosen again.
    _smtp(admin, use_for_sending=True)
    credentials.clear(admin, "smtp2go")
    assert credentials.get("SMTP2GO_API_KEY") == settings.SMTP2GO_API_KEY
    assert credentials.sending_method() == "smtp"


def test_the_method_in_use_can_go_when_the_server_still_sends_that_way(admin, settings):
    settings.EMAIL_HOST = "mail.example.org"  # .env has its own relay
    _smtp(admin, use_for_sending=True)
    credentials.clear(admin, "smtp")
    assert credentials.get("EMAIL_HOST") == "mail.example.org"


def test_a_removal_made_before_0_48_never_takes_the_method_away(admin, settings):
    """Older removals listed EMAIL_PROVIDER with the service's names."""
    from core.models import CredentialValue

    settings.EMAIL_PROVIDER = "smtp"
    change = _smtp2go(admin, use_for_sending=True)
    legacy = CredentialChange.objects.create(
        service="smtp2go", kind=CredentialChange.Kind.CLEAR, requested_by=admin
    )
    for name in ("SMTP2GO_API_KEY", "EMAIL_PROVIDER"):
        CredentialValue.objects.create(change=legacy, name=name, cleared=True)
    credentials.forget()
    assert credentials.get("EMAIL_PROVIDER") == "smtp2go"
    assert change.pk < legacy.pk


def test_choosing_a_method_that_is_not_set_up_is_refused(admin, settings):
    settings.SMTP2GO_API_KEY = ""
    with pytest.raises(credentials.CredentialError, match="not set up yet"):
        credentials.save(admin, "smtp2go", {}, test=OK, use_for_sending=True)
    assert not CredentialChange.objects.exists()


def test_choosing_the_method_needs_a_second_board_member(admin, settings):
    approver = make_member(board=True)
    settings.EMAIL_PROVIDER = "smtp"
    _smtp2go(admin)
    for c in CredentialChange.objects.all():
        credentials.decide(approver, c, "approve")
    choice = credentials.save(admin, "smtp2go", {}, test=OK, use_for_sending=True)
    assert choice.approvals_needed == 1
    assert credentials.sending_method() == "smtp"
    credentials.decide(approver, choice, "approve")
    assert credentials.sending_method() == "smtp2go"


# --- the page -----------------------------------------------------------------------------


ROLES = {
    "owner": lambda: make_member(lots=[LotFactory()]),
    "manager": lambda: make_member(roles=[Role.MANAGER]),
    "board": lambda: make_member(board=True),
    "auditor": lambda: make_member(roles=[Role.AUDITOR]),
}


@pytest.mark.parametrize("who", sorted(ROLES))
def test_only_sysadmins_choose_the_method(client, who, admin, fake_tests):
    _smtp2go(admin)
    _login(client, ROLES[who]())
    url = reverse("keys_service", args=["smtp2go"])
    response = client.post(url, {**CHECK, "action": "use", "confirm": "on"})
    assert response.status_code == 403
    assert not CredentialChange.objects.filter(values__name="EMAIL_PROVIDER").exists()


def test_use_this_for_sending_needs_a_fresh_second_factor(client, admin, fake_tests):
    _smtp2go(admin)
    client.force_login(admin)  # signed in, no fresh check
    url = reverse("keys_service", args=["smtp2go"])
    response = client.post(url, {**CHECK, "action": "use", "confirm": "on"})
    assert response.status_code == 302 and "reauthenticate" in response["Location"]
    assert credentials.sending_method() != "smtp2go"


def test_use_this_for_sending_tests_then_switches(client, admin, settings, fake_tests):
    settings.EMAIL_PROVIDER = "smtp"
    _smtp2go(admin)
    _login(client, admin)
    url = reverse("keys_service", args=["smtp2go"])
    page = client.get(url).content.decode()
    assert 'data-testid="sending-method"' in page and "Use this for sending" in page
    assert client.post(url, {**CHECK, "action": "use"}).status_code == 302  # no confirmation
    assert credentials.sending_method() == "smtp"
    response = client.post(url, {**CHECK, "action": "use", "confirm": "on"}, follow=True)
    assert "now sent through Email through SMTP2Go" in response.content.decode()
    assert credentials.sending_method() == "smtp2go"
    assert AuditEvent.objects.filter(
        action="system.credential_tested", metadata__service="smtp2go"
    ).exists()
    saved = AuditEvent.objects.filter(action="system.credential_saved").latest("id")
    assert saved.metadata["names"] == "EMAIL_PROVIDER"
    overview = client.get(reverse("keys_connections")).content.decode()
    assert overview.count("Sending email") == 1  # one service sends (status only, owner 2026-12-02)


def test_a_failed_test_does_not_switch(client, admin, settings, fake_tests):
    settings.EMAIL_PROVIDER = "smtp"
    _smtp2go(admin)
    fake_tests["smtp2go"] = lambda: Result(False, "auth", "Fake provider refused it.")
    _login(client, admin)
    url = reverse("keys_service", args=["smtp2go"])
    response = client.post(url, {**CHECK, "action": "use", "confirm": "on"}, follow=True)
    assert "Not switched" in response.content.decode()
    assert credentials.sending_method() == "smtp"


def test_the_page_refuses_removing_the_method_in_use(client, admin, settings, fake_tests):
    settings.EMAIL_HOST = "localhost"
    _smtp(admin, use_for_sending=True)
    _login(client, admin)
    url = reverse("keys_service", args=["smtp"])
    response = client.post(url, {**CHECK, "action": "clear", "confirm": "on"}, follow=True)
    assert "would stop" in response.content.decode()
    assert credentials.get("EMAIL_HOST") == "smtp.example.org"


def test_the_save_form_offers_the_tick(client, admin, settings, fake_tests):
    settings.EMAIL_PROVIDER = "smtp"
    settings.EMAIL_HOST = "localhost"
    _login(client, admin)
    page = client.get(reverse("keys_service", args=["smtp2go"])).content.decode()
    assert 'name="use_for_sending"' in page
    # SMTP is chosen but not set up, so the tick starts on for SMTP2Go.
    at = page.index('name="use_for_sending"')
    tick = page[at : at + 200]
    assert "checked" in tick


def test_removing_the_backups_key_keeps_the_sender_in_use(admin, settings):
    """The email services share the sender: the one sending keeps it (D-EMAIL-BACKUP)."""
    settings.EMAIL_PROVIDER = "smtp"
    sender = "Backup <backup@example.org>"
    values = {"SMTP2GO_API_KEY": SMTP2GO_KEY, "SMTP2GO_REGION": "global"}
    credentials.save(admin, "smtp2go", {**values, "DEFAULT_FROM_EMAIL": sender}, test=OK)
    assert credentials.sending_method() == "smtp"
    assert credentials.get("DEFAULT_FROM_EMAIL") == sender
    assert "DEFAULT_FROM_EMAIL" in credentials.portal_names("smtp2go")  # exported with it
    assert "DEFAULT_FROM_EMAIL" not in credentials.removable_names("smtp2go")
    credentials.clear(admin, "smtp2go")
    credentials.forget()
    assert credentials.get("DEFAULT_FROM_EMAIL") == sender
    assert credentials.source("SMTP2GO_API_KEY") != "portal"
    credentials.clear(SYSTEM, "smtp2go", from_server=True)  # the server operator removes all of it
    credentials.forget()
    assert credentials.source("DEFAULT_FROM_EMAIL") != "portal"


def test_the_kept_sender_is_exported_with_the_method_that_sends(admin, settings):
    from community import config_transfer

    settings.EMAIL_PROVIDER = "smtp2go"
    _smtp2go(admin)
    _smtp(admin)  # the unused method's change holds the sender
    credentials.clear(admin, "smtp")
    credentials.forget()
    entries = config_transfer._keys(config_transfer.KeysLeftOut())
    assert [e["service"] for e in entries] == ["smtp2go"]
    assert entries[0]["values"]["DEFAULT_FROM_EMAIL"] == SENDER
    assert credentials.override_note("smtp") == ""
