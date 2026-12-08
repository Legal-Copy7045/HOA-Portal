"""The association inbox's first connection (D171, owner's decision 2026-12-04):

* the first connection (no inbox keys ever saved, none on the server) is one
  sysadmin's with a fresh passkey or app check and a passing test: live at
  once at every security level, the board emailed, audited by name;
* every later change (and keys removed and entered again) keeps the
  email-key rule: a second board member at High, a 24-hour notice at Medium
  and Low (D111);
* a non-sysadmin cannot; no fresh check, no exemption; a failing test saved
  anyway is no first connection.

Fictional values only; the password is built from parts.
"""

from __future__ import annotations

import pytest
from django.core import mail
from django.core.exceptions import PermissionDenied
from django.urls import reverse

from audit.models import AuditEvent
from community.models import Role
from community.tests.factories import make_member
from core import credential_checks, credentials, security_level
from core.credential_checks import TestResult as Result
from core.models import CredentialChange
from core.tests.test_keys_connections import CHECK, _mfa
from core.tests.test_security_level import fresh, stale

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def _rules_before_0870(monkeypatch):
    """These tests walk the two-person path (the rows pinned below); the
    owner's starting values (D181 addendum) are tested in
    core/tests/test_approval_rules_start.py."""
    from core.tests.approval_before import before_0870

    before_0870(monkeypatch, "keys.service_change")


PASSWORD = "app-" + "pass-TESTONLY-d171"  # nosec B105 - fictional
VALUES = {
    "INBOX_IMAP_HOST": "imap.oakcreek-test.example",
    "INBOX_IMAP_PORT": "993",
    "INBOX_IMAP_USER": "board@oakcreek-test.example",
    "INBOX_IMAP_PASSWORD": PASSWORD,
    "INBOX_IMAP_FOLDER": "INBOX",
    "INBOX_REPLY_ADDRESS": "board@oakcreek-test.example",
}
OK = Result(True, "ok", "Fake mailbox accepted it.")


@pytest.fixture(autouse=True)
def _nothing_on_the_server(settings):
    for name in credentials.BY_KEY["inbox"].names:
        setattr(settings, name, "")
        setattr(settings, f"{name}_SET", False)
    credentials.forget()


@pytest.fixture
def admin():
    return make_member(roles=[Role.SYSADMIN])


@pytest.fixture
def board():
    # Two board members with a second factor: someone else could approve.
    return make_member(board=True), make_member(board=True)


def _save(actor, values=None, *, request="fresh", test=OK, **kw):
    if request == "fresh":
        request = fresh(actor)
    return credentials.save(
        actor, "inbox", dict(values or VALUES), test=test, request=request, **kw
    )


def _live() -> bool:
    return credentials.get("INBOX_IMAP_USER") == VALUES["INBOX_IMAP_USER"]


@pytest.mark.parametrize("level", [security_level.HIGH, security_level.MEDIUM, security_level.LOW])
def test_the_first_connection_is_live_at_once_at_every_level(
    level, admin, board, django_capture_on_commit_callbacks
):
    security_level.set_initial(level)
    assert credentials.inbox_step() == credentials.INBOX_FIRST
    with django_capture_on_commit_callbacks(execute=True):
        change = _save(admin)
    assert change.approvals_needed == 0 and change.wait_hours == 0 and change.expires_at is None
    assert credentials.change_state(change).state == credentials.ACTIVE
    assert _live()
    assert credentials.inbox_step() == credentials.INBOX_CHANGE
    # The board is emailed at once.
    first = [m for m in mail.outbox if "first connection" in m.subject]
    assert first, [m.subject for m in mail.outbox]
    to = {r for m in first for r in (*m.to, *m.bcc)}
    assert {board[0].email, board[1].email} <= to
    assert "in use at once" in first[0].body
    # Audited by name, never a value.
    event = AuditEvent.objects.get(action="system.credential_saved")
    assert event.metadata["inbox_step"] == "first"
    assert event.metadata["waits_for_board"] is False
    flat = str(event.metadata)
    for value in VALUES.values():
        if value not in ("993", "INBOX"):
            assert value not in flat
    assert PASSWORD not in "".join(m.body for m in mail.outbox)


@pytest.mark.parametrize(
    ("level", "needed", "wait"),
    [
        (security_level.HIGH, 1, 0),
        (security_level.MEDIUM, 0, 24),
        (security_level.LOW, 0, 24),
    ],
)
def test_a_later_change_keeps_the_email_key_rule(level, needed, wait, admin, board):
    security_level.set_initial(level)
    _save(admin)
    change = _save(admin, {**VALUES, "INBOX_IMAP_FOLDER": "Portal"})
    assert (change.approvals_needed, change.wait_hours) == (needed, wait)
    assert credentials.change_state(change).state != credentials.ACTIVE
    assert credentials.get("INBOX_IMAP_FOLDER") == "INBOX"  # the old one still in use
    event = AuditEvent.objects.filter(action="system.credential_saved").latest("id")
    assert event.metadata["inbox_step"] == "change"


def test_keys_removed_and_entered_again_are_not_a_first_connection(admin, board):
    security_level.set_initial(security_level.HIGH)
    _save(admin)
    removal = credentials.clear(admin, "inbox", request=fresh(admin))
    credentials.decide(board[0], removal, "approve", request=fresh(board[0]))
    credentials.forget()
    assert not credentials.get("INBOX_IMAP_USER")
    assert credentials.inbox_step() == credentials.INBOX_CHANGE
    again = _save(admin)
    assert again.approvals_needed == 1


def test_a_refused_or_pending_change_also_ends_the_first_connection(admin, board):
    security_level.set_initial(security_level.HIGH)
    pending = _save(admin, request=None)  # trusted code, no fresh check: the rule applies
    assert pending.approvals_needed == 1
    credentials.decide(board[0], pending, "reject", request=fresh(board[0]))
    assert credentials.inbox_step() == credentials.INBOX_CHANGE
    assert _save(admin).approvals_needed == 1


def test_inbox_settings_on_the_server_mean_it_is_already_connected(settings, admin, board):
    security_level.set_initial(security_level.HIGH)
    settings.INBOX_IMAP_HOST = "imap.oakcreek-test.example"
    credentials.forget()
    assert credentials.inbox_step() == credentials.INBOX_CHANGE
    assert _save(admin).approvals_needed == 1


def test_the_audit_history_alone_ends_the_first_connection(admin, board):
    security_level.set_initial(security_level.HIGH)
    AuditEvent.objects.create(
        action="system.credential_saved", metadata={"service": "inbox"}, outcome="success"
    )
    assert credentials.inbox_step() == credentials.INBOX_CHANGE


def test_without_a_fresh_check_there_is_no_exemption(admin, board):
    security_level.set_initial(security_level.HIGH)
    change = _save(admin, request=stale(admin))
    assert change.approvals_needed == 1
    assert not _live()


def test_a_failing_test_saved_anyway_is_no_first_connection(admin, board):
    security_level.set_initial(security_level.LOW)
    change = _save(admin, test=Result(False, "auth", "refused"), saved_anyway=True)
    assert change.wait_hours == 24
    assert not _live()


def test_without_a_test_there_is_no_exemption(admin, board):
    security_level.set_initial(security_level.MEDIUM)
    change = _save(admin, test=None)
    assert change.wait_hours == 24


def test_a_non_sysadmin_cannot(board):
    b1, _ = board
    with pytest.raises(PermissionDenied):
        _save(b1)
    assert not CredentialChange.objects.exists()
    assert credentials.inbox_step() == credentials.INBOX_FIRST


def test_the_page_refuses_a_non_sysadmin_and_asks_for_a_fresh_check(client, admin, board):
    url = reverse("keys_service", args=["inbox"])
    _mfa(client, board[0])
    assert client.get(url).status_code == 403
    assert client.post(url, {**CHECK, "action": "save", **VALUES}).status_code == 403
    client.force_login(admin)  # signed in, no fresh check
    response = client.post(url, {**CHECK, "action": "save", "confirm": "on", **VALUES})
    assert response.status_code == 302
    assert response["Location"].startswith(reverse("mfa_reauthenticate"))
    assert not CredentialChange.objects.exists()


def test_the_page_says_both_rules_and_saves_the_first_connection_live(
    client, admin, board, monkeypatch, django_capture_on_commit_callbacks
):
    security_level.set_initial(security_level.HIGH)
    testers = dict(credential_checks.TESTERS)
    testers["inbox"] = lambda: OK
    monkeypatch.setattr(credential_checks, "TESTERS", testers)
    url = reverse("keys_service", args=["inbox"])
    _mfa(client, admin)
    page = client.get(url).content.decode()
    assert 'data-testid="inbox-key-rule"' in page
    assert "First connection: live once the test passes; the board is told." in page
    assert "Later changes" in page and "approves it within" in page
    with django_capture_on_commit_callbacks(execute=True):
        client.post(url, {**CHECK, "action": "save", "confirm": "on", **VALUES})
    change = CredentialChange.objects.get(service="inbox")
    assert change.approvals_needed == 0 and _live()


@pytest.mark.parametrize(
    ("level", "words"),
    [
        (security_level.HIGH, "approves it within"),
        (security_level.MEDIUM, "24-hour notice"),
        (security_level.LOW, "24-hour notice"),
    ],
)
def test_the_rule_words_follow_the_level(level, words, admin, board):
    security_level.set_initial(level)
    text = credentials.inbox_rule_words(admin)
    assert text.startswith("First connection: live once the test passes; the board is told.")
    assert words in text and "Approval rules" in text


def test_the_setup_wizard_step_says_both_rules(client, admin, board):
    security_level.set_initial(security_level.MEDIUM)
    _mfa(client, board[0])
    page = client.get(reverse("setup_step", args=["inbox"])).content.decode()
    assert 'data-testid="setup-key-rule"' in page
    assert "First connection: live once the test passes" in page
    assert "24-hour notice" in page


# --- the reply address (owner-reported 2026-12-04: "board+@" never matched) ------------------


@pytest.mark.parametrize("typed", ["board+@oakcreek-test.example", "board+x@oakcreek-test.example"])
def test_a_reply_address_with_a_plus_is_refused(typed, admin):
    with pytest.raises(credentials.CredentialError, match="without a \\+"):
        _save(admin, {**VALUES, "INBOX_REPLY_ADDRESS": typed})
    assert not CredentialChange.objects.exists()


@pytest.mark.parametrize(
    "typed",
    [
        "Board <board@oakcreek-test.example>",
        "board@oakcreek-test.example, arc@oakcreek-test.example",
        "board",
        "b" * 250 + "@oakcreek-test.example",
    ],
)
def test_a_reply_address_must_be_one_plain_address(typed, admin):
    with pytest.raises(credentials.CredentialError, match="Enter one plain address"):
        _save(admin, {**VALUES, "INBOX_REPLY_ADDRESS": typed})


def test_a_reply_address_is_trimmed_and_lower_cased(admin, board):
    _save(admin, {**VALUES, "INBOX_REPLY_ADDRESS": " Board@OakCreek-Test.Example "})
    assert credentials.get("INBOX_REPLY_ADDRESS") == "board@oakcreek-test.example"


def test_the_page_refuses_a_plus_before_testing(client, admin, monkeypatch):
    called = []
    testers = dict(credential_checks.TESTERS)
    testers["inbox"] = lambda: called.append(1) or OK
    monkeypatch.setattr(credential_checks, "TESTERS", testers)
    url = reverse("keys_service", args=["inbox"])
    _mfa(client, admin)
    data = {**CHECK, "action": "save", "confirm": "on", **VALUES}
    data["INBOX_REPLY_ADDRESS"] = "board+@oakcreek-test.example"
    page = client.post(url, data, follow=True).content.decode()
    assert "the portal adds +code itself" in page
    assert not called and not CredentialChange.objects.exists()
