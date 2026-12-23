"""Approval rules: the 0.87.0 release security review (B1, B2, B4, B5, C5).

* B1: a shorter wait or notice is always a loosening, whatever else changes
  in the same request; only a preset may drop a row's notice with a stricter
  approver, to exactly that level's pair, and never on the rows that guard
  the rules or have a wait before the step.
* B2: "one board member" means a board member: a sysadmin who is not on the
  board never completes a key change or a guarded server task alone.
* B4: every one-person completion under a row's own value asks a fresh
  check and is recorded by name (``ApprovalRuleUse``) and emailed.
* B5: the escalation fallback asks a fresh check.
"""

from __future__ import annotations

import datetime
import re
import time
from types import SimpleNamespace

import pytest
from django.core import mail
from django.utils import timezone

from community.models import Role
from community.tests.factories import make_member
from core import approval_rules as ar
from core import credentials, fresh_mfa
from core.models import ApprovalRuleUse
from core.tests.test_approval_rules import _code_files

pytestmark = pytest.mark.django_db
ONE, OTHER, TWO = ar.ONE, ar.OTHER, ar.TWO


def fresh(user):
    return SimpleNamespace(
        user=user,
        session={
            fresh_mfa.SESSION_KEY: [
                {"method": "mfa", "type": "totp", "at": time.time(), "reauthenticated": True}
            ]
        },
        META={},
        path="/",
    )


def stale(user):
    return SimpleNamespace(user=user, session={}, META={}, path="/")


@pytest.fixture
def board():
    return [make_member(board=True) for _ in range(3)]


# --- B1 ------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("key", "approvers"),
    [(ar.LOOSEN_KEY, OTHER), ("security.lower", OTHER), ("keys.pin_move", OTHER)],
)
def test_a_shorter_notice_with_a_stricter_approver_is_still_a_loosening(board, key, approvers):
    """The probe: one board member pairing an approver tightening with a
    wait of 0 must not drop the notice at once."""
    b1 = board[0]
    before = ar.wait_hours(key)
    assert before > 0
    applied, proposal = ar.change(
        changes=[(key, ar.APPROVERS, approvers), (key, ar.WAIT, 0)],
        actor=b1,
        request=fresh(b1),
    )
    ar.forget()
    assert ar.value(key, ar.APPROVERS) == approvers  # the tightening applies at once
    assert ar.wait_hours(key) == before  # the notice does not
    assert proposal is not None and proposal.kind == ar.LOOSEN_KIND
    waiting = [(c["key"], c["setting"]) for c in proposal.payload["changes"]]
    assert (key, ar.WAIT) in waiting
    assert all(r.setting != ar.WAIT for r in applied)


def test_only_a_preset_drops_a_notice_and_only_to_its_own_pair(board):
    """The High preset may replace books.reopen's 24-hour notice with a
    second board member (High's own pair), at once."""
    b1 = board[0]
    _applied, proposal = ar.apply_preset(ar.HIGH, actor=b1, request=fresh(b1))
    ar.forget()
    assert ar.value("books.reopen", ar.APPROVERS) == OTHER
    assert ar.wait_hours("books.reopen") == 0
    assert proposal is None
    # The same pair typed by hand is a loosening of the notice.
    ar._record("books.reopen", ar.APPROVERS, ONE, actor=None, how="test")
    ar._record("books.reopen", ar.WAIT, 24, actor=None, how="test")
    _applied, proposal = ar.change(
        changes=[("books.reopen", ar.APPROVERS, OTHER), ("books.reopen", ar.WAIT, 0)],
        actor=b1,
        request=fresh(b1),
    )
    assert proposal is not None
    assert not ar._preset_drops_notice("keys.pin_move", ar.HIGH, [])  # a wait, never
    assert not ar._preset_drops_notice("security.lower", ar.HIGH, [])
    assert not ar._preset_drops_notice(ar.LOOSEN_KEY, ar.HIGH, [])


# --- B2 ------------------------------------------------------------------------------------


@pytest.fixture
def sysadmin():
    return make_member(roles=[Role.SYSADMIN])


@pytest.mark.parametrize("service_key", ["stripe", "simplefin", "stripe_fa_1"])
def test_a_sysadmin_off_the_board_needs_a_board_member_for_a_key(board, sysadmin, service_key):
    from unittest import mock

    service = credentials.BY_KEY[service_key]
    rule = credentials.rule_for(service)
    assert rule in credentials.BOARD_MEMBER_ROWS
    assert ar.value(rule, ar.APPROVERS) == ONE  # Medium, the owner's starting value
    # Stripe: a change of keys already in use (D135; first keys stay one sysadmin's).
    with mock.patch.object(credentials, "stripe_step", return_value=credentials.STRIPE_CHANGE):
        needed = credentials.board_terms(service, sysadmin)[0]
    assert needed == 1
    on_board = make_member(board=True, roles=[Role.SYSADMIN])
    with mock.patch.object(credentials, "stripe_step", return_value=credentials.STRIPE_CHANGE):
        assert credentials.board_terms(service, on_board)[0] == 0


def test_a_pin_move_by_a_sysadmin_off_the_board_needs_a_board_member(board, sysadmin):
    needed, wait, _ = credentials.board_terms(
        credentials.BY_KEY["stripe"], sysadmin, pin_change=True
    )
    assert (needed, wait) == (1, 72)
    on_board = make_member(board=True, roles=[Role.SYSADMIN])
    assert credentials.board_terms(credentials.BY_KEY["stripe"], on_board, pin_change=True)[:2] == (
        0,
        72,
    )


def test_a_guarded_server_task_by_a_sysadmin_off_the_board_needs_a_board_member(board, sysadmin):
    from core import browser_ops

    assert ar.value(browser_ops.RULE, ar.APPROVERS) == ONE
    assert not browser_ops.approves_alone(sysadmin, fresh(sysadmin))
    on_board = make_member(board=True, roles=[Role.SYSADMIN])
    assert browser_ops.approves_alone(on_board, fresh(on_board))


# --- B4 ------------------------------------------------------------------------------------

# Rows where "one" is the ordinary single approver (a reviewer, a signer),
# not the one who started it completing it alone.
NOT_A_STARTER = {"autopay.review", "checks.two_signatures"}
ONE_ROWS = sorted(k for k, e in ar.REGISTRY.items() if ONE in e.allowed and k not in NOT_A_STARTER)


@pytest.mark.parametrize("key", ONE_ROWS)
def test_every_row_offering_one_board_member_records_its_one_person_completions(key):
    """Each file enforcing a row that may be set to "one board member" goes
    through ``alone`` / ``finish_alone`` / ``starter_alone`` (the fresh check) or a notice
    (``core.delayed``), and records the completion (``record_alone``)."""
    readers = [
        (rel, t) for rel, t in _code_files() if f'"{key}"' in t and rel != "core/approval_rules.py"
    ]
    assert readers, key
    text = "\n".join(t for _rel, t in readers)
    checks = re.search(
        r"approval_rules\.(alone|finish_alone|starter_alone|propose|wait_hours)\(", text
    ) or ("_alone_ok(" in text or "rule_key=" in text or "board_terms" in text)
    records = "record_alone(" in text or "rule_key=" in text or "lock_hours" in text
    assert checks and records, key


def _surplus(actor, total=1000):
    from community import services as community
    from community.tests.factories import LotFactory
    from core.policy import SYSTEM
    from ledger import disbursements as disb

    community.set_rule(
        key="disbursement.surplus_by_share_paid",
        value="false",
        citation="Declaration (test)",
        actor=SYSTEM,
    )
    for n in range(2):
        make_member(lots=[LotFactory(street_address=f"{n + 1} Review Way")])
    return disb.propose_surplus(
        total_cents=total, year=2026, resolution_ref="Resolution 2026-99", actor=actor
    )


def test_a_disbursement_approved_by_its_proposer_under_one_is_recorded_and_emailed(
    board, django_capture_on_commit_callbacks
):
    from ledger import disbursements as disb

    b1 = board[0]
    ar._record("disbursement.approve", ar.APPROVERS, ONE, actor=None, how="test")
    batch = _surplus(b1)
    with pytest.raises(disb.DisbursementError, match="confirm it's you"):
        disb.approve(batch, actor=b1, request=stale(b1))
    mail.outbox.clear()
    with django_capture_on_commit_callbacks(execute=True):
        state = disb.approve(batch, actor=b1, request=fresh(b1))
    assert state.status == "approved"
    use = ApprovalRuleUse.objects.get(key="disbursement.approve")
    assert use.by_id == b1.pk and use.basis == ar.BASIS_RULE
    assert any("Done by one person" in m.subject for m in mail.outbox)


def test_a_surplus_proposer_who_is_a_recipient_still_needs_a_second_approver_under_one(board):
    """Aikido #33 (owner 2026-12-16): D67's two approvers hold for a
    recipient, the proposer included, even with the row set to one."""
    from community.tests.factories import LotFactory
    from ledger import disbursements as disb

    b1 = make_member(board=True, lots=[LotFactory(street_address="9 Review Way")])
    ar._record("disbursement.approve", ar.APPROVERS, ONE, actor=None, how="test")
    batch = _surplus(b1)
    state = disb.approve(batch, actor=b1, request=fresh(b1))
    assert state.status == "awaiting" and state.needed == 2
    assert not ApprovalRuleUse.objects.filter(key="disbursement.approve").exists()
    assert disb.approve(batch, actor=board[0], request=fresh(board[0])).status == "approved"


def test_a_surplus_recipient_never_approves_alone_by_a_fallback(board, monkeypatch):
    """0.118 Aikido PR comment: setup mode or a sole board member's fallback
    never lets a recipient complete a surplus distribution alone (D67)."""
    from community.tests.factories import LotFactory
    from ledger import disbursements as disb

    b1 = make_member(board=True, lots=[LotFactory(street_address="9 Review Way")])
    ar._record("disbursement.approve", ar.APPROVERS, ONE, actor=None, how="test")
    batch = _surplus(b1)
    monkeypatch.setattr(ar, "fallback", lambda *a, **k: "Nobody else can act (test).")
    state = disb.approve(batch, actor=b1, request=fresh(b1))
    assert state.status == "awaiting" and state.needed == 2


# --- B5 ------------------------------------------------------------------------------------


def test_escalation_asks_a_fresh_check(board):
    b1 = board[0]
    ar._record("community.sysadmin_grant", ar.ESCALATE, 3, actor=None, how="test")
    started = timezone.now() - datetime.timedelta(days=4)
    assert ar.fallback("community.sysadmin_grant", b1, stale(b1), started_at=started) == ""
    assert ar.fallback("community.sysadmin_grant", b1, None, started_at=started) == ""
    assert (
        ar.fallback("community.sysadmin_grant", b1, fresh(b1), started_at=started)
        == ar.BASIS_ESCALATED
    )


# --- C5 ------------------------------------------------------------------------------------


def test_the_nobody_else_fallback_is_named_on_its_rows():
    for key in ("keys.bank_connection", "keys.stripe_change", "server.guarded_task"):
        assert "no other board member has signed up" in ar.REGISTRY[key].note, key
