"""Every step that waits for another board member reaches them (owner report
2026-12-12: "I proposed a write-off as a board member, but it doesn't appear
... in other Board Members' Dashboard or My items"; "Are there other items
that a board member can propose, that needs other board members to review
that are silently failing?").

Each row of the Approval rules registry (D181, ``core.approval_rules``) is
either surfaced in My items (and so the dashboard, which reads the same list)
by a named function that ``core/my_items.py`` calls, or says why nothing waits
(the step is taken at once by one person, or decided by a vote at the meeting
itself). A new row fails here until it is classified, so a waiting state can
never again be silent. Behaviour tests for each row live with their area
(``ledger/tests/test_writeoffs.py``, ``test_opening_balances.py``,
``operations/tests/test_contracts.py``, ``test_invoice_spending.py``,
``core/tests/test_release_preview.py``, ...).
"""

from __future__ import annotations

import importlib
from pathlib import Path

import pytest

from core import approval_rules

MY_ITEMS = Path(__file__).resolve().parents[1] / "my_items.py"

# Row -> what puts its waiting step in My items: "module.function" (a list
# builder core/my_items.py calls), or "inline:<text>" (a block in
# core/my_items.py itself, found by that text).
SURFACED = {
    "accounts.mfa_reset": 'inline:can(user, "mfa_reset.approve")',
    "accounts.mfa_reset_contact": 'inline:can(user, "mfa_reset.approve")',
    "accounts.recovery_shorten": "inline:recovery_shorten.pending(row)",
    "accounts.recovery_lock": "inline:board_items_queryset()",
    "accounts.new_method_confirm": 'inline:can(user, "new_method.confirm")',
    "accounts.suspension_confirm": "accounts.suspension.waiting_for",
    "accounts.login_remove": "accounts.suspension.waiting_for",
    "community.sysadmin_grant": 'inline:can(user, "role.sysadmin.approve")',
    "community.board_seat": 'inline:can(user, "seat.manage")',
    "community.person_merge": 'inline:can(user, "person.merge", second=True)',
    "community.account_change": 'inline:can(user, "account.approve_change")',
    "core.board_matrix": "core.delayed.board_items",
    "keys.bank_connection": "core.credentials.board_items",
    "keys.stripe_change": "core.credentials.board_items",
    "keys.pin_move": "core.credentials.board_items",
    "keys.service_change": "core.credentials.board_items",
    "server.guarded_task": "core.browser_ops.board_items",
    # 2026-12-12 sweep: only board members saw it; another sysadmin approves.
    "server.release_preview": "core.browser_ops.board_items",
    "server.backups_fewer": "core.delayed.board_items",
    "records.dispose": "documents.retention.my_items",
    "vendor.w9_dispose": "operations.vendor_onboarding.w9_my_items",
    "invoice.approve": 'inline:can(user, "invoice.approve")',
    "service.topup": "operations.service_topups.my_items",
    "automation.turn_on": "operations.standing.my_items",
    "automation.one_approver": "operations.standing.my_items",
    # 2026-12-12 sweep: a draft contract and an estimate waited unseen.
    "contract.approve": "operations.spending.approval_items",
    "workorder.estimate": "operations.spending.approval_items",
    "disbursement.approve": "ledger.disbursements.board_items",
    "reimbursement.approve": "operations.reimbursements.board_items",
    "capital.approve": "operations.capital_projects.my_items",
    "capital.change_order": "operations.capital_projects.my_items",
    "insurance.settlement": "operations.insurance_claims.my_items",
    "autopay.review": "payments.autopay_review.board_items",
    "stripe.difference_close": "payments.differences.board_items",
    "vendor.activate": "operations.vendor_onboarding.my_items",
    "books.reopen": "ledger.books.close.board_items",
    "books.close_note": "ledger.books.close.board_items",
    "books.basis": "ledger.books.basis.board_items",
    "books.start_history": "ledger.books.start_history.board_items",
    # 2026-12-12 sweep: a correction waited unseen on the accounts page.
    "books.opening_correction": "ledger.books.opening.board_items",
    "books.adjustment": "ledger.books.adjustments.board_items",
    "ledger.chargeback": "ledger.chargebacks.board_items",
    "ledger.interfund": "ledger.interfund.board_items",
    "ledger.investment": "ledger.investments.board_items",
    # Owner report 2026-12-12.
    "ledger.writeoff": "ledger.writeoffs.board_items",
    "ledger.charge_reversal": "ledger.charge_reversals.board_items",
    "ledger.payment_plan": "ledger.payment_plans.board_items",
    "ledger.capital_contribution": "ledger.capital_contribution.board_items",
    "ledger.petty_cash_count": "ledger.petty_cash.board_items",
    "owner_comms.approve": "comms.owner_comms.my_items",
    "owner_comms.announcement": "comms.owner_comms.my_items",  # D-SIMPLER
    "owner_comms.prelaunch": "comms.owner_comms.my_items",
    "board_letters.agree": "documents.board_letters.my_items",  # D-LETTERS
    "inbox.purge": "core.delayed.board_items",
    # D-GOLIVE-SIGNUP: each is a core.delayed proposal the other board members agree to.
    "mail_hold.signups_open": "core.delayed.board_items",
    "ledger.opening_import": "core.delayed.board_items",
    "payments.autopay_resume": "core.delayed.board_items",
    "inbox.address": "core.delayed.board_items",
    "thread.anonymity_off": "core.delayed.board_items",
    "committee.sender_name": "inline:_committee_sender_items(user)",
    "agenda.reply": "inline:agenda.offline_waiting(user)",
    "board_letter.approve": "governance.presidents_letter.my_items",
    "live.dispute": "inline:live_meeting.disputes_waiting(user)",
    "live.minutes_publish": "inline:live_minutes.waiting_for(user)",
    "security.lower": "core.delayed.board_items",
    "security.window_longer": "core.delayed.board_items",
    "rules.loosen": "core.delayed.board_items",
    "setup_mode.reopen": "core.delayed.board_items",  # 0.105.0, D-SETUPREOPEN
    "books.close_history": "ledger.books.close_history.board_items",  # 0.112.0
    "assistant.turn_on": "core.delayed.board_items",  # D-ASSISTANT (feature_turn_on)
    "connector.turn_on": "core.delayed.board_items",  # D-CONNECTOR (connector_turn_on)
    "community.delivery_request": "community.delivery_requests.board_items",  # D-NOLOGIN
    "payments.refund_request": "payments.refund_requests.board_items",  # D-REFUND-REQUEST
    "approval_rules.loosen": "core.delayed.board_items",
}

# Rows with no waiting step: why nothing needs to reach anyone.
NOTHING_WAITS = {
    "accounts.suspension_lift": "another board member lifts it directly; nothing is proposed",
    "server.auto_install": "one sysadmin only (allowed: one), with a fresh check; the board "
    "is emailed",
    "checks.two_signatures": "both signers are recorded together when the check is written",
    "requests.household_private": "one board member with a fresh check; the board is told",
    "live.owner_vote": "decided by the board's vote at the meeting itself",
}


def test_every_approval_rule_is_classified():
    registry = set(approval_rules.REGISTRY)
    assert not set(SURFACED) & set(NOTHING_WAITS)
    unclassified = registry - set(SURFACED) - set(NOTHING_WAITS)
    assert not unclassified, (
        "New Approval rules rows: say how their waiting step reaches the other board members "
        f"in My items (SURFACED) or why nothing waits (NOTHING_WAITS): {sorted(unclassified)}"
    )
    assert not (set(SURFACED) | set(NOTHING_WAITS)) - registry  # no stale rows


@pytest.mark.parametrize("key", sorted(SURFACED))
def test_each_waiting_step_is_built_into_my_items(key):
    source = MY_ITEMS.read_text()
    how = SURFACED[key]
    if how.startswith("inline:"):
        assert how.removeprefix("inline:") in source, key
        return
    module_name, func = how.rsplit(".", 1)
    module = importlib.import_module(module_name)
    assert callable(getattr(module, func, None)), how
    last = module_name.rsplit(".", 1)[1]
    assert f"from {module_name} import {func}" in source or f"{last}.{func}(" in source, (
        f"{how} is not called from core/my_items.py, so {key} waits unseen"
    )
