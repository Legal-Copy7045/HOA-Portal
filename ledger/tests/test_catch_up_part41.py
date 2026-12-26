"""Catch-up part 41 (#595): undoing the match of a returned payment asks where the payment
really goes back to, and the answer to a reversal request is saved with its audit line.
Fictional data only."""

from __future__ import annotations

import datetime
from collections import Counter
from unittest import mock

import pytest
import time_machine
from django.urls import reverse

from core.scoping import system_access
from ledger import anomalies
from ledger import services as ledger_services
from ledger.bankfeeds import matching, reversal, services
from ledger.bankfeeds.base import BalanceInfo, BankFeedError, TransactionInfo
from ledger.bankfeeds.models import ImportReversalDecision
from ledger.books import close
from ledger.models import BankTransaction, DepositItem
from ledger.tests.test_catch_up_part35_bank import (
    DAY,
    _close_month,
    _day_line,
    _matched_on_another_account,
    _requested,
    _sync_balance,
    w,  # noqa: F401 - fixture
)
from ledger.tests.test_import_safety import _commit, _import

pytestmark = pytest.mark.django_db


@pytest.mark.parametrize("same_account", [True, False])
def test_a_returned_payment_goes_back_to_where_its_deposit_is(w, same_account):  # noqa: F811
    """The deposit is matched in the reserve account, not the primary one. The return
    matched there too stays there without its match; matched in the primary it would move."""
    match, _batch = _matched_on_another_account(w)
    reserve = match.transaction.connection
    with system_access("t"):
        payment = DepositItem.objects.get(batch_id=match.object_id).entry
    with time_machine.travel(datetime.datetime(2026, 10, 30, 16, tzinfo=datetime.UTC)):
        returned = ledger_services.reverse_entry(payment, reason="Returned NSF", actor=w["board"])
    csv = b"Date,Description,Amount\n2026-11-02,RETURNED ITEM,-40.00\n"
    imp = _import({**w, "conn": reserve if same_account else w["conn"]}, csv)
    _commit(w, imp, confirm=True)
    line = BankTransaction.objects.get(statement_import=imp)
    with mock.patch.object(matching, "reference_in", return_value=True):
        own = matching.confirm(line, kind="returned", object_id=returned.pk, actor=w["board"])
    _close_month(10)
    if same_account:
        matching.undo(own, actor=w["board"])
        assert not matching.active_matches().filter(pk=own.pk).exists()
    else:
        with pytest.raises(BankFeedError, match="closed month; the match stays"):
            matching.undo(own, actor=w["board"])


def test_a_reversal_answer_never_stands_without_its_audit_line(w, monkeypatch):  # noqa: F811
    _imp, _batch, req = _requested(w)

    def stopped(*_args, **_kw):
        raise RuntimeError("stopped")

    monkeypatch.setattr(reversal, "record_event", stopped)
    with pytest.raises(RuntimeError, match="stopped"):
        reversal.decide(req, reason="It is the right statement", actor=w["board"])
    assert not ImportReversalDecision.objects.exists()


MONDAY = datetime.date(2026, 3, 9)


@pytest.mark.parametrize("tuesday, monday", [(1000, 1000), (1500, 1500), (1700, None)])
def test_the_next_balance_says_whether_a_files_line_was_in_it(w, tuesday, monday):  # noqa: F811
    """Read at 1000, then a file brings a deposit of 500 of that day."""
    _sync_balance(w, MONDAY, 1000)
    _day_line(w, "file:1", 500, "DEPOSIT")
    assert services.balance_on(w["conn"], MONDAY) == (None, True)
    _sync_balance(w, MONDAY + DAY, tuesday)
    assert services.feed_balance(w["conn"], MONDAY) == monday
    # A balance neither answer explains is still reported.
    assert bool(anomalies._bank_balances(MONDAY - DAY)) is (monday is None)
    # The day before is held against the same answer: at 1000 the deposit explains nothing.
    _sync_balance(w, MONDAY - DAY, 1000)
    assert bool(anomalies._bank_balances(MONDAY - DAY)) is (monday != 1500)


def test_the_lines_between_are_taken_off_the_next_balance(w):  # noqa: F811
    _sync_balance(w, MONDAY, 1000)
    _day_line(w, "file:1", 500, "DEPOSIT")
    _sync_balance(w, MONDAY + DAY, 1200, [("t", MONDAY + DAY, 200)])
    assert services.feed_balance(w["conn"], MONDAY) == 1000


def test_the_reconciliation_says_it_is_not_sure(w, client):  # noqa: F811
    end = datetime.date(2026, 3, 31)
    _sync_balance(w, end, 1000)
    line = TransactionInfo("file:1", end, 500, "DEPOSIT", "")
    services.store_lines(w["conn"], [line], source="csv", actor=w["board"])
    client.force_login(w["board"])
    page = client.get(reverse("reconcile"), {"date": f"{end}"}, follow=True).content.decode()
    assert "Not sure of the bank's balance on Mar 31" in page
    march = close.evaluate_month("2026-03")
    said = [i.detail for c in march.checks for i in c.items]
    assert any("isn't sure whether that balance includes it" in x for x in said)
    # The statement's own balance settles it.
    services.store_balance(w["conn"], BalanceInfo(end, 1500), "entered")
    assert services.feed_balance(w["conn"], end) == 1500


@pytest.mark.parametrize("same_account", [True, False])
def test_a_returned_payment_of_a_closed_month_stays_in_its_account(w, same_account):  # noqa: F811
    """SIR-4797, SIR-4802: matched where its deposit is nothing moves; in the primary it would."""
    match, _batch = _matched_on_another_account(w)
    reserve = match.transaction.connection
    with system_access("t"):
        payment = DepositItem.objects.get(batch_id=match.object_id).entry
    with time_machine.travel(datetime.datetime(2026, 10, 30, 16, tzinfo=datetime.UTC)):
        returned = ledger_services.reverse_entry(payment, reason="Returned NSF", actor=w["board"])
    csv = b"Date,Description,Amount\n2026-11-02,RETURNED ITEM,-40.00\n"
    imp = _import({**w, "conn": reserve if same_account else w["conn"]}, csv)
    _commit(w, imp, confirm=True)
    line = BankTransaction.objects.get(statement_import=imp)
    _close_month(10)
    with mock.patch.object(matching, "reference_in", return_value=True):
        if same_account:
            matching.confirm(line, kind="returned", object_id=returned.pk, actor=w["board"])
        else:
            with pytest.raises(BankFeedError, match="closed month: it stays in its account"):
                matching.confirm(line, kind="returned", object_id=returned.pk, actor=w["board"])


def test_only_some_of_the_days_lines_were_in_the_balance(w):  # noqa: F811
    """SIR-4796."""
    _sync_balance(w, MONDAY, 1000)
    _day_line(w, "file:1", 50, "DEPOSIT")
    _day_line(w, "file:2", 20, "DEPOSIT LATER")
    assert services.balance_on(w["conn"], MONDAY) == (None, True)
    _sync_balance(w, MONDAY + DAY, 1020)
    assert services.feed_balance(w["conn"], MONDAY) == 1020
    assert not anomalies._bank_balances(MONDAY - DAY)


def test_an_unsure_day_is_one_figure_for_the_days_on_both_sides(w):  # noqa: F811
    """Monday had to be 1500 for Sunday's 1000 and 1000 for Tuesday's: a deposit is not there."""
    _sync_balance(w, MONDAY - DAY, 1000)
    _sync_balance(w, MONDAY, 1000)
    _day_line(w, "file:1", 500, "DEPOSIT")
    _sync_balance(w, MONDAY + DAY, 1000)
    later = TransactionInfo("file:2", MONDAY + DAY, 300, "DEPOSIT", "")
    services.store_lines(w["conn"], [later], source="csv", actor=w["board"])
    assert services.balance_on(w["conn"], MONDAY) == (None, True)
    assert [f.key for f in anomalies._bank_balances(MONDAY - DAY)] == [
        f"bal:{w['conn'].pk}:{MONDAY}:{MONDAY + DAY}"
    ]


def test_very_many_unsure_lines_leave_two_answers():
    lines = Counter({(2**n, "x", ""): 1 for n in range(9)})
    assert services._with_some(0, lines) == (0, 511)


def test_two_lines_that_cancel_out_are_unsure_too(w):  # noqa: F811
    """The balance may have been read between them."""
    _sync_balance(w, MONDAY, 1000)
    _day_line(w, "file:1", 500, "DEPOSIT")
    _day_line(w, "file:2", -500, "CHECK")
    assert services.balance_on(w["conn"], MONDAY) == (None, True)
    _sync_balance(w, MONDAY + DAY, 500)
    assert services.feed_balance(w["conn"], MONDAY) == 500
