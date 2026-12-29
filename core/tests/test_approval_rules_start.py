"""Approval rules, the owner's starting values (owner 2026-12-08, D181;
docs/reviews/approval-rules-owner-choices-2026-12-08.md).

"This is just to start - the portal needs to be able to adjust this within
the application." What is checked here:

* each of the 57 rows of the owner's table maps to the row that enforces it,
  with the owner's starting value as its default at every level;
* a "one board member + notice" row: the starter may finish it alone only
  after the notice (which runs from the start, the board told), any other
  board member may decline or decide it meanwhile; the fresh check is asked;
* every step one person completes under a rule is recorded by name and
  emailed to the board;
* each starting value stays adjustable on the page: a tightening by one
  person at once, a loosening like lowering the security level (one board
  member and a 7-day notice);
* every row with a fresh-check setting is read by its enforcement site.
"""

from __future__ import annotations

import datetime
import re
import time
from types import SimpleNamespace

import pytest
import time_machine
from django.core import mail
from django.utils import timezone

from accounts import suspension
from accounts.models import User
from audit.models import AuditEvent
from community.tests.factories import LotFactory, make_member
from core import approval_rules as ar
from core import delayed, fresh_mfa, security_level
from core.models import ApprovalRuleUse
from core.tests.test_approval_rules import ROOT, _code_files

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


def set_now(key, setting, value):
    ar._record(key, setting, value, actor=None, how="test")


# The owner's table, row by row: (number, the row's key, its starting
# approvers or None for "Keep as today", the notice in hours or None), with
# the owner's later answer of 2026-12-25 (D-SIMPLER): rows 6, 18, 19, 25, 35,
# 36, 38, 53 and 55.
OWNER = [
    (1, "accounts.mfa_reset", ONE, None),
    (2, "accounts.recovery_shorten", ONE, None),
    (3, "accounts.new_method_confirm", OTHER, None),
    (4, "accounts.suspension_confirm", None, None),
    (5, "accounts.suspension_lift", None, None),
    (6, "accounts.login_remove", ONE, 24),
    (7, "community.sysadmin_grant", None, None),
    (8, "community.board_seat", None, None),
    (9, "community.person_merge", ONE, None),
    (10, "community.account_change", None, None),
    (11, "core.board_matrix", None, None),
    (12, "keys.bank_connection", ONE, None),
    (13, "keys.stripe_change", ONE, None),
    (14, "keys.pin_move", ONE, None),
    (15, "keys.service_change", ONE, None),
    (16, "server.guarded_task", ONE, None),
    (17, "server.backups_fewer", ONE, 168),
    (18, "security.lower", ONE, 24),
    (19, "security.window_longer", ONE, 24),
    (20, "rules.loosen", None, None),
    (21, "records.dispose", None, None),
    (22, "vendor.w9_dispose", None, None),
    (23, "invoice.approve", None, None),
    (24, "contract.approve", None, None),
    (25, "workorder.estimate", ONE, None),
    (26, "disbursement.approve", None, None),
    (27, None, None, None),  # write, void or clear a check: own matters only (D66)
    (28, "reimbursement.approve", None, None),
    (29, "capital.approve", OTHER, None),
    (30, "capital.change_order", OTHER, None),
    (31, "insurance.settlement", OTHER, None),
    (32, "checks.two_signatures", None, None),
    (33, "autopay.review", None, None),
    (34, "stripe.difference_close", None, None),
    (35, "vendor.activate", ONE, None),
    (36, "books.reopen", ONE, 0),
    (37, "books.close_note", None, None),
    (38, "books.basis", ONE, 24),
    (39, "books.start_history", ONE, None),
    (40, "books.opening_correction", ONE, 24),
    (41, "books.adjustment", None, None),
    (42, "ledger.chargeback", None, None),
    (43, "ledger.interfund", ONE, 24),
    (44, "ledger.investment", None, None),
    (45, "ledger.writeoff", None, None),
    (46, "ledger.charge_reversal", None, None),
    (47, "ledger.payment_plan", None, None),
    (48, "ledger.capital_contribution", None, None),
    (49, "ledger.petty_cash_count", None, None),
    (50, "owner_comms.approve", ONE, None),
    (51, "inbox.purge", None, None),
    (52, "thread.anonymity_off", None, None),
    (53, "inbox.address", ONE, None),
    (54, "committee.sender_name", None, None),
    (55, "agenda.reply", ONE, None),
    (56, "board_letter.approve", ONE, None),
    (57, "live.dispute", None, None),
]


def test_the_owners_table_has_57_rows_each_mapped():
    assert [n for n, *_ in OWNER] == list(range(1, 58))
    text = (ROOT / "docs/reviews/approval-rules-owner-choices-2026-12-08.md").read_text()
    assert len(re.findall(r"^\| (\d+) \|", text, re.M)) == 57
    keys = [k for _n, k, *_ in OWNER if k]
    assert len(keys) == len(set(keys)) == 56
    # Beyond the table: the loosening row, the recovery lock and the 0.86.0
    # privacy setting (D184 follow-up).
    extra = {
        ar.LOOSEN_KEY,
        "accounts.recovery_lock",
        "requests.household_private",
        "accounts.mfa_reset_contact",  # D193 addendum, owner 2026-12-09
        "server.release_preview",  # D198 (0.90.0): Use preview on a test system
        "server.auto_install",  # D-AUTOINSTALL (0.98.0): automatic installs on a test system
        "live.owner_vote",  # 0.90.0, D195
        "live.minutes_publish",  # 0.90.0, D195
        "setup_mode.reopen",  # 0.105.0, D-SETUPREOPEN
        "books.close_history",  # 0.112.0, D-HISTORY-CLOSE
        "assistant.turn_on",  # D-ASSISTANT (2026-12-17): a second board member turns it on
        "connector.turn_on",  # D-CONNECTOR (2026-12-21): a second board member turns it on
        "community.delivery_request",  # D-NOLOGIN, owner 2026-12-17
        "payments.refund_request",  # D-REFUND-REQUEST, owner 2026-12-17
        "owner_comms.prelaunch",  # D-PRELAUNCH, owner 2026-12-18
        "mail_hold.signups_open",  # G1, go-live plan, owner 2026-12-21
        "ledger.opening_import",  # G4, go-live plan, owner 2026-12-21
        "payments.autopay_resume",  # G6, go-live plan, owner 2026-12-21
        "board_letters.agree",  # D-LETTERS, owner 2026-12-21
        "automation.turn_on",  # D-AUTOMATIONS, owner 2026-12-24
        "automation.one_approver",  # D-ONE-APPROVER, owner 2026-12-24
        "service.topup",  # D-SERVICE-TOPUPS (0.184.0): a second board member approves a rule
        "owner_comms.announcement",  # D-SIMPLER, owner 2026-12-25
    }
    assert set(keys) | extra == set(ar.REGISTRY)


# Owner 2026-12-08 (second answer): the starting values are Medium's and
# Low's; at High these rows keep two people (money, keys, server secrets).
HIGH_BEFORE = {
    "accounts.mfa_reset",  # 1
    "accounts.recovery_shorten",  # 2
    "community.person_merge",  # 9
    "keys.bank_connection",  # 12
    "keys.stripe_change",  # 13
    "keys.pin_move",  # 14
    "keys.service_change",  # 15
    "server.guarded_task",  # 16
    "server.backups_fewer",  # 17
    "books.reopen",  # 36
    "books.basis",  # 38
    "books.start_history",  # 39
    "books.opening_correction",  # 40
    "ledger.interfund",  # 43
    "workorder.estimate",  # 25, D-SIMPLER
    "vendor.activate",  # 35, D-SIMPLER
    "owner_comms.announcement",  # D-SIMPLER
    "owner_comms.approve",  # 50, D-ASK
    "owner_comms.prelaunch",  # D-ASK
    "board_letter.approve",  # 56, D-ASK
    "board_letters.agree",  # D-ASK
    "community.delivery_request",  # D-SIMPLER: only its fresh check changed
}


# The small steps one person finishes with the signed-in session alone, until the
# board switches the row's own check on (D-SIMPLER).
# D-SIMPLER cut these waits to 24 hours at Medium and Low; High keeps 7 days.
HIGH_WAITS = {
    "accounts.login_remove",
    "security.lower",
    "security.window_longer",
    "approval_rules.loosen",
}
NO_CHECK = {"community.delivery_request", "inbox.address", "agenda.reply"}


def test_the_high_preset_restores_two_people_on_money_keys_and_server_rows():
    rows = {k for k, e in ar.REGISTRY.items() if ar.HIGH not in e.start_levels}
    assert rows == HIGH_BEFORE
    for key in HIGH_BEFORE:
        assert ar.preset(key, ar.APPROVERS, ar.HIGH) in (OTHER, TWO), key
        assert ar.preset(key, ar.APPROVERS, ar.MEDIUM) == ONE, key
    # D-SIMPLER: the steps that ask for no check while signed in, and only these.
    assert {k for k, e in ar.REGISTRY.items() if e.no_check} == NO_CHECK


def test_a_recorded_value_survives_a_level_change(w):
    """As before 0.87.0: switching the level changes only the rules nobody
    recorded; a value the board set on the page stays until changed there."""
    security_level.set_initial(ar.MEDIUM)
    ar.forget()
    set_now("books.reopen", ar.APPROVERS, OTHER)  # a board override
    security_level.set_initial(ar.HIGH)
    ar.forget()
    assert ar.value("books.reopen", ar.APPROVERS) == OTHER
    assert ar.value("keys.stripe_change", ar.APPROVERS) == OTHER  # High's preset
    security_level.set_initial(ar.LOW)
    ar.forget()
    assert ar.value("books.reopen", ar.APPROVERS) == OTHER  # still the override
    assert ar.value("keys.stripe_change", ar.APPROVERS) == ONE  # the starting value


@pytest.mark.parametrize("level", ar.LEVELS)
def test_each_row_starts_at_the_owners_value_at_every_level(level):
    if security_level.current() != level:
        security_level.set_initial(level)
    ar.forget()
    signed_in = stale(make_member(board=True))
    for n, key, approvers, notice in OWNER:
        if key is None:
            continue
        e = ar.REGISTRY[key]
        if approvers is None:
            assert ar.APPROVERS not in e.started, (n, key)
            assert ar.value(key, ar.APPROVERS) == e.before[level][ar.APPROVERS], (n, key)
            continue
        if level == ar.HIGH and key in HIGH_BEFORE:
            # The High preset restores what applied before on rows touching
            # money, keys or server secrets (owner 2026-12-08).
            assert ar.value(key, ar.APPROVERS) == e.before[level][ar.APPROVERS], (n, key)
            assert ar.value(key, ar.APPROVERS) != ONE, (n, key)
            continue
        assert ar.value(key, ar.APPROVERS) == approvers, (n, key, level)
        kept = level == ar.HIGH and key in HIGH_WAITS
        if notice is not None or kept:
            assert ar.wait_hours(key) == (168 if kept else notice), (n, key)
        if approvers == ONE and ar.FRESH in e.settings:
            # Every "one board member" row needs a fresh second factor (asked by
            # ``alone`` also where the row's own check is off), but the small
            # steps the owner freed of it (D-SIMPLER).
            free = key in NO_CHECK and level != ar.HIGH
            assert ar._rule_fresh_missing(key, signed_in) is not free, (n, key)
    # The rows the owner set to "one board member + notice" that are
    # decided after they start: the notice runs from the start.
    starts = {k for k, e in ar.REGISTRY.items() if e.notice_from_start}
    assert starts == {
        "accounts.login_remove",
        "books.reopen",
        "books.basis",
        "books.opening_correction",
        "ledger.interfund",
    }
    # Loosening an approval rule is guarded like lowering the security level.
    assert ar.value(ar.LOOSEN_KEY, ar.APPROVERS) == ar.value("security.lower", ar.APPROVERS)
    wait = 168 if level == ar.HIGH else 24
    assert ar.wait_hours(ar.LOOSEN_KEY) == ar.wait_hours("security.lower") == wait


def test_former_floors_now_looser_carry_a_warning_not_a_refusal():
    """Owner: "The application shouldn't restrict, maybe warn about the
    risk, but not restrict"."""
    rows = {r.entry.key: r for r in ar.rows()}  # Medium, the default level
    for key in ("accounts.mfa_reset", "keys.stripe_change", "books.reopen", "security.lower"):
        assert rows[key].warning.startswith("Below the rule that applied before"), key
        assert any(s.starting for s in rows[key].settings), key
    # A row kept as today has no warning.
    assert rows["community.sysadmin_grant"].warning == ""


def test_every_row_with_a_fresh_setting_is_enforced_by_its_site():
    """A fresh-check setting on the page must change what happens: the file
    reading the row asks for it (``alone`` asks it of one person completing
    a step under the rule; or ``require_fresh`` / ``fresh_on`` /
    ``is_fresh`` / a ``core.delayed`` handler)."""
    files = list(_code_files())
    for key, e in ar.REGISTRY.items():
        if ar.FRESH not in e.settings or key == ar.LOOSEN_KEY:
            continue
        readers = [t for rel, t in files if f'"{key}"' in t and rel != "core/approval_rules.py"]
        assert readers, key
        assert any(
            re.search(
                r"approval_rules\.(alone|finish_alone|require_fresh|fresh_on|is_fresh|propose)\(", t
            )
            or "_alone_ok(" in t
            or "_require_fresh(" in t
            # A live meeting's own steps (D-LIVE-SESSION, 0.106.0): the rule's check
            # unless the session's own sign-in stands in for it.
            or "require_fresh_unless_live(" in t
            or "rule_key=" in t
            for t in readers
        ), key


# --- One board member + notice ---------------------------------------------------------


@pytest.fixture
def w():
    return {
        "a": make_member(board=True),
        "b": make_member(board=True),
        "c": make_member(board=True),
        "owner": make_member(lots=[LotFactory()]),
    }


def test_login_removal_one_board_member_after_a_day_of_notice(
    w, django_capture_on_commit_callbacks
):
    with django_capture_on_commit_callbacks(execute=True):
        proposal = suspension.propose_removal(
            w["owner"], actor=w["a"], reason="left", request=fresh(w["a"])
        )
    told = [m for m in mail.outbox if "removing the login" in m.body.lower()]
    assert told and "may approve it from" in told[-1].body
    # During the notice the proposer cannot finish it; another board member can.
    with pytest.raises(suspension.SuspensionError, match="complete it yourself from"):
        suspension.decide_removal(proposal, decision="approve", actor=w["a"], request=fresh(w["a"]))
    assert not suspension.proposer_may_approve(proposal, w["a"])
    # The proposal does not lapse while the notice runs (7 days after it ends).
    assert suspension.lapse_after() == datetime.timedelta(days=8)
    # The notice ends: the proposer finishes it, with a fresh check.
    with time_machine.travel(timezone.now() + datetime.timedelta(hours=25)):
        assert suspension.proposer_may_approve(proposal, w["a"])
        with pytest.raises(suspension.SuspensionError, match="confirm it's you"):
            suspension.decide_removal(
                proposal, decision="approve", actor=w["a"], request=stale(w["a"])
            )
        suspension.decide_removal(proposal, decision="approve", actor=w["a"], request=fresh(w["a"]))
    assert not User.objects.get(pk=w["owner"].pk).is_active
    assert ApprovalRuleUse.objects.filter(key="accounts.login_remove", by=w["a"]).exists()


def test_login_removal_with_another_board_member_first(w):
    """ "One who did not start it" (a tightening, at once) restores the old
    rule: no notice for the proposer at all."""
    set_now("accounts.login_remove", ar.APPROVERS, OTHER)
    proposal = suspension.propose_removal(
        w["owner"], actor=w["a"], reason="left", request=fresh(w["a"])
    )
    with pytest.raises(suspension.SuspensionError, match="different board member must approve"):
        suspension.decide_removal(proposal, decision="approve", actor=w["a"], request=fresh(w["a"]))
    suspension.decide_removal(proposal, decision="approve", actor=w["b"], request=fresh(w["b"]))
    assert not User.objects.get(pk=w["owner"].pk).is_active
    assert suspension.lapse_after() == datetime.timedelta(days=7)


def test_alone_by_rule_needs_the_notice_and_the_fresh_check(w):
    key = "books.opening_correction"  # one board member + 24 h
    start = timezone.now()
    assert ar.alone(key, w["a"], fresh(w["a"]), started_at=start) == ""
    assert ar.alone(key, w["a"], fresh(w["a"])) == ""  # no start: the notice has not run
    later = start - datetime.timedelta(hours=25)
    assert ar.alone(key, w["a"], stale(w["a"]), started_at=later) == ""
    assert ar.alone(key, w["a"], fresh(w["a"]), started_at=later) == ar.BASIS_RULE
    words = ar.refusal(key, "Another board member must decide.", request=None, started_at=start)
    assert "complete it yourself from" in words
    words = ar.refusal(
        key, "Another board member must decide.", request=stale(w["a"]), started_at=later
    )
    assert "confirm it's you" in words
    # Notice off: at once (with the fresh check).
    set_now(key, ar.WAIT, 0)
    assert ar.alone(key, w["a"], fresh(w["a"]), started_at=start) == ar.BASIS_RULE
    # The fresh check switched off on the page: still asked of one who finishes it alone
    # (#556); a second board member is asked for none.
    set_now(key, ar.FRESH, False)
    assert ar.alone(key, w["a"], stale(w["a"]), started_at=start) == ""
    assert ar.alone(key, w["a"], fresh(w["a"]), started_at=start) == ar.BASIS_RULE
    ar.require_fresh(key, stale(w["b"]))


def test_a_step_done_alone_is_recorded_by_name_and_emailed_to_the_board(
    w, django_capture_on_commit_callbacks
):
    from accounts import mfa_reset
    from accounts.models import VerificationMethod

    subject = make_member()
    reset = mfa_reset.start_reset(
        subject=subject,
        actor=w["a"],
        verification_method=VerificationMethod.IN_PERSON,
        request=fresh(w["a"]),
    )
    mail.outbox.clear()
    with django_capture_on_commit_callbacks(execute=True):
        assert mfa_reset.approve_reset(reset, actor=w["a"], request=fresh(w["a"]))
    use = ApprovalRuleUse.objects.get(key="accounts.mfa_reset")
    assert use.by_id == w["a"].pk and use.basis == ar.BASIS_RULE
    event = AuditEvent.objects.get(action="approval_rules.completed_alone")
    assert event.actor_id == w["a"].pk and "@" not in str(event.metadata)
    told = [m for m in mail.outbox if m.subject.endswith(ar.REGISTRY["accounts.mfa_reset"].name)]
    assert told and "alone" in told[-1].body
    assert {w["b"].email, w["c"].email} <= {a for m in told for a in m.to + m.bcc}


def test_the_starting_values_stay_adjustable_on_the_page(w):
    """Tightening is one person's, at once; loosening is proposed like
    lowering the security level (one board member and a 24-hour notice)."""
    applied, proposal = ar.change(
        changes=[("accounts.mfa_reset", ar.APPROVERS, OTHER)], actor=w["a"], request=fresh(w["a"])
    )
    assert applied and proposal is None
    assert ar.value("accounts.mfa_reset", ar.APPROVERS) == OTHER
    _applied, proposal = ar.change(
        changes=[("accounts.mfa_reset", ar.APPROVERS, ONE)], actor=w["a"], request=fresh(w["a"])
    )
    assert proposal is not None and proposal.approvals_needed == 0
    assert proposal.delay_hours == 24
    assert ar.value("accounts.mfa_reset", ar.APPROVERS) == OTHER  # not yet
    delayed.cancel(proposal, actor=w["b"], request=fresh(w["b"]))
    assert ar.value("accounts.mfa_reset", ar.APPROVERS) == OTHER
