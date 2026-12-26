"""Stripe keys and live payments (D135, owner's decision 2026-11-29):

* first Stripe keys (none in use): one sysadmin, in use at once;
* switching live payments on (test key to live key): one sysadmin with a
  fresh second factor, the board told;
* changing existing keys: every board member emailed at once ("Unusual
  activity: confirm in person"); one other board member confirms (a tick and
  a fresh check) and it goes live on that confirmation; never the initiator;
* moving the pin: unchanged (two board members, 72 hours);
* initial setup mode, or only one board member with a second factor: the
  D112 one-person rule (recorded as approved alone).

Keys are fictional and built from parts so no key-shaped string is in the file.
"""

from __future__ import annotations

import pytest
from django.core import mail
from django.urls import reverse

from audit.models import AuditEvent
from community.models import Role
from community.tests.factories import make_member
from core import credentials, decisions, setup_mode
from core.credential_checks import TestResult as Result
from core.models import CredentialDecision, SoloApproval
from core.tests.test_keys_connections import CHECK, _mfa
from core.tests.test_security_level import fresh

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def _rules_before_0870(monkeypatch):
    """These tests walk the two-person path; the owner's starting values
    (D181 addendum) are tested in core/tests/test_approval_rules_start.py."""
    from core.tests.approval_before import before_0870

    before_0870(
        monkeypatch,
        "keys.bank_connection",
        "keys.stripe_change",
        "keys.pin_move",
        "keys.service_change",
    )


ACCT = "acct_TESTONLYaaaa1111"
TEST_1 = "rk_" + "test_TESTONLYd135first0001"
TEST_2 = "rk_" + "test_TESTONLYd135second002"
LIVE_1 = "rk_" + "live_TESTONLYd135livekey01"
LIVE_2 = "rk_" + "live_TESTONLYd135livekey02"


@pytest.fixture(autouse=True)
def _no_server_key(settings):
    settings.STRIPE_SECRET_KEY = ""  # nosec B105 - nothing on the server
    settings.PAYMENTS_PROVIDER = "none"
    credentials.forget()


@pytest.fixture
def admin():
    return make_member(roles=[Role.SYSADMIN])


@pytest.fixture
def board():
    return make_member(board=True), make_member(board=True)


def _save(actor, key, *, account=ACCT, request=None, **kw):
    return credentials.save(
        actor,
        "stripe",
        {"STRIPE_SECRET_KEY": key},
        test=Result(True, "ok", "ok", account),
        request=request,
        **kw,
    )


def _subjects():
    return [m.subject for m in mail.outbox]


def _recipients():
    return {r for m in mail.outbox for r in (*m.to, *m.bcc)}


def test_the_first_stripe_keys_are_one_sysadmins(admin, board, django_capture_on_commit_callbacks):
    assert credentials.stripe_step({"STRIPE_SECRET_KEY": TEST_1}) == credentials.STRIPE_FIRST
    with django_capture_on_commit_callbacks(execute=True):
        change = _save(admin, TEST_1)
    assert change.approvals_needed == 0 and change.wait_hours == 0
    assert credentials.get("STRIPE_SECRET_KEY") == TEST_1
    assert credentials.pin("stripe") == ACCT
    assert any("Key changed: Online payments (Stripe)" in s for s in _subjects())
    assert any("first Stripe keys" in m.body for m in mail.outbox)
    assert AuditEvent.objects.filter(
        action="system.credential_saved", metadata__stripe_step="first"
    ).exists()


def test_a_change_of_existing_keys_is_confirmed_in_person_by_another_board_member(
    client, admin, board, django_capture_on_commit_callbacks
):
    b1, b2 = board
    _save(admin, TEST_1)
    mail.outbox.clear()
    with django_capture_on_commit_callbacks(execute=True):
        change = _save(admin, TEST_2)
    assert change.approvals_needed == 1 and change.wait_hours == 0
    assert credentials.get("STRIPE_SECRET_KEY") == TEST_1  # not until confirmed
    # Every board member is told at once.
    assert any("Unusual activity: confirm in person" in s for s in _subjects())
    assert {b1.email, b2.email} <= _recipients()
    url = reverse("keys_change", args=[change.pk])
    _mfa(client, b1)
    page = client.get(url).content.decode()
    assert 'data-testid="in-person-tick"' in page and "Confirm the change" in page
    client.post(url, {**CHECK, "decision": "approve"})  # no tick: refused
    assert not CredentialDecision.objects.exists()
    _mfa(client, b1, age=31 * 60)  # past the window (30 at Medium): asked again
    response = client.post(url, {**CHECK, "decision": "approve", "in_person": "on"})
    assert "reauthenticate" in response["Location"]
    assert not CredentialDecision.objects.exists()
    _mfa(client, b1)
    client.post(url, {**CHECK, "decision": "approve", "in_person": "on"})
    # Live at once on the confirmation: no waiting period.
    assert credentials.change_state(change).state == credentials.ACTIVE
    assert credentials.get("STRIPE_SECRET_KEY") == TEST_2
    assert AuditEvent.objects.filter(
        action="system.credential_decided", metadata__in_person=True
    ).exists()


def test_the_initiator_cannot_confirm_their_own_change(board):
    both = make_member(board=True, roles=[Role.SYSADMIN])
    _save(both, TEST_1)
    change = _save(both, TEST_2, request=fresh(both))
    assert change.approvals_needed == 1  # the other board members could confirm it
    with pytest.raises(credentials.CredentialError, match="another board member"):
        credentials.decide(both, change, "approve", request=fresh(both), confirmed_in_person=True)
    assert credentials.get("STRIPE_SECRET_KEY") == TEST_1
    # On Decisions waiting for you: recused for the initiator, a single item
    # (its own page) for the others.
    assert ("key_change", change.pk) in {
        (r["kind"], r["target_id"]) for r in decisions.recused(both)
    }
    rows = [r for r in decisions.waiting(board[0]) if r["kind"] == "key_change"]
    assert rows and rows[0]["target_id"] == change.pk and not rows[0]["batch"]


def test_switching_live_payments_on_is_one_sysadmin_and_the_board_is_told(
    admin, board, django_capture_on_commit_callbacks
):
    _save(admin, TEST_1)
    assert credentials.stripe_step({"STRIPE_SECRET_KEY": LIVE_1}) == credentials.STRIPE_LIVE_ON
    mail.outbox.clear()
    with django_capture_on_commit_callbacks(execute=True):
        change = _save(admin, LIVE_1, request=fresh(admin))
    assert change.approvals_needed == 0
    assert credentials.get("STRIPE_SECRET_KEY") == LIVE_1
    assert any("Live payments switched on: Online payments (Stripe)" in s for s in _subjects())
    assert {m.email for m in board} <= _recipients()
    # A later change of the live keys is a change: it waits for a board member.
    again = _save(admin, LIVE_2)
    assert again.approvals_needed == 1
    assert credentials.get("STRIPE_SECRET_KEY") == LIVE_1


def test_moving_the_pin_is_unchanged(admin, board):
    _save(admin, TEST_1)
    move = _save(admin, TEST_2, account="acct_TESTONLYbbbb2222", pin_change=True)
    assert (move.approvals_needed, move.wait_hours) == (2, credentials.PIN_CHANGE_WAIT_HOURS)
    with pytest.raises(credentials.CredentialError, match="different stripe account"):
        _save(admin, TEST_2, account="acct_TESTONLYbbbb2222")


def test_in_setup_mode_one_board_member_changes_keys_alone(board):
    setup_mode.start()
    both = make_member(board=True, roles=[Role.SYSADMIN])
    _save(both, TEST_1)
    change = _save(both, TEST_2, request=fresh(both))
    assert change.approvals_needed == 0
    assert credentials.get("STRIPE_SECRET_KEY") == TEST_2
    assert setup_mode.approved_alone(change)
    # Live payments still can't be switched on while one person holds every power.
    with pytest.raises(credentials.CredentialError, match="setup mode"):
        credentials.save(both, "payments_live", {"PAYMENTS_LIVE_ALLOWED": "true"})


def test_with_only_one_board_member_with_mfa_the_change_is_approved_alone(
    django_capture_on_commit_callbacks,
):
    both = make_member(board=True, roles=[Role.SYSADMIN])
    make_member(board=True, mfa=False)  # no second factor: cannot confirm
    _save(both, TEST_1)
    with django_capture_on_commit_callbacks(execute=True):
        change = _save(both, TEST_2, request=fresh(both))
    assert change.approvals_needed == 0
    assert credentials.get("STRIPE_SECRET_KEY") == TEST_2
    assert SoloApproval.objects.filter(action="credentials.save_sole_mfa").exists()
    assert AuditEvent.objects.filter(action="setup_mode.approved_alone").exists()
    assert any("approved alone" in m.body for m in mail.outbox)
