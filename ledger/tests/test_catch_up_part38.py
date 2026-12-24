"""Catch-up 0.179.6 (#574): a sole board member's step on their own home's refund is never taken
without its record, and the page leads to the check. Fictional data only."""

from __future__ import annotations

import datetime
from unittest import mock

import pytest

from community import services as community
from community.models import BoardSeat
from core import conflicts, fresh_resume, sole_board
from core.models import SoloApproval
from core.policy import SYSTEM
from core.scoping import system_access
from core.tests.test_sole_board import fresh, stale
from ledger import disbursements as disb
from ledger import services
from ledger.tests.test_disbursements import TODAY, _account, _home, days_ago
from ledger.tests.test_disbursements import w as w

pytestmark = pytest.mark.django_db


@pytest.fixture
def own_refund(w):
    lot = _home(w, "board_owner2")
    services.record_payment(
        lot=lot, amount_cents=5000, received_on=days_ago(10), reference="8", actor=w["board"]
    )
    old, sole = _account(lot), w["board_owner"]
    with mock.patch("community.tasks.notify_board.defer"):
        community.transfer_lot(
            lot, new_owners=[sole.person], transfer_date=days_ago(2), actor=SYSTEM
        )
    batch = disb.propose_refund(
        account=old, amount_cents=5000, forwarding_address="9 Far Road", actor=w["manager"]
    )
    with system_access("t"):
        BoardSeat.objects.exclude(person=sole.person).update(
            ended_on=TODAY - datetime.timedelta(days=1), end_reason="term_expired"
        )
    return batch, sole


def test_a_check_that_ran_out_while_the_step_waited_refuses_it(own_refund, monkeypatch):
    batch, sole = own_refund
    monkeypatch.setattr(disb, "_refuse_own_refund", lambda *args: None)  # it passed, then waited
    with pytest.raises(disb.DisbursementError, match="confirm it's you"):
        disb.approve(batch, actor=sole, request=stale(sole))
    assert disb.batch_state(batch).status == "awaiting"
    assert not SoloApproval.objects.exists()


def test_the_refusal_leads_to_the_check(own_refund):
    batch, sole = own_refund
    request = stale(sole)
    with pytest.raises(disb.DisbursementError, match="confirm it's you"):
        disb.approve(batch, actor=sole, request=request)
    offered = [words for words, _seconds in getattr(request, fresh_resume._OFFERED_ATTR)]
    assert offered == [sole_board.fresh_needed_words()]


def test_someone_elses_matter_is_never_refused_for_want_of_a_check(own_refund, w):
    batch, _sole = own_refund
    line = batch.lines.unscoped("t").first() if hasattr(batch, "lines") else None
    conflicts.record_own_step(w["manager"], line or batch, area="t", action="t")


def test_a_note_that_needs_nobody_else_asks_for_the_check(w):
    """#589: a board member's own note on a money difference, with the rule at one member."""
    from core.models import ApprovalRuleUse
    from core.tests.test_catch_up_part32 import _one
    from ledger.books import close
    from ledger.books.funds import BooksError

    board = w["board"]
    _one(close.RULE)
    asked = {
        "period": "2026-10",
        "check_key": "reconciliation",
        "item": "1",
        "reason": "Bank error, corrected in November",
        "actor": board,
    }
    with pytest.raises(BooksError, match="confirm it's you"):
        close.record_note(amount_cents=-100, request=stale(board), **asked)
    note = close.record_note(amount_cents=-100, request=fresh(board), **asked)
    assert not note.needs_agreement
    assert ApprovalRuleUse.objects.filter(key=close.RULE).count() == 1
    close.record_note(amount_cents=0, request=stale(board), **asked)  # no money: a plain note
    assert ApprovalRuleUse.objects.filter(key=close.RULE).count() == 1


def test_a_note_the_manager_records_still_waits_for_the_board(w):
    from core.tests.test_catch_up_part32 import _one
    from ledger.books import close

    _one(close.RULE)
    note = close.record_note(
        period="2026-10",
        check_key="reconciliation",
        item="1",
        reason="Bank error",
        amount_cents=-100,
        actor=w["manager"],
        request=stale(w["manager"]),
    )
    assert note.needs_agreement
