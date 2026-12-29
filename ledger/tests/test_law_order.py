"""Payments follow the order of 68 Pa.C.S. § 5315(i) (D-LAW-ORDER)."""

from __future__ import annotations

import datetime
from types import SimpleNamespace

import pytest
from django.utils import timezone

from community.tests.factories import make_member, owned_lot
from core.policy import SYSTEM
from core.scoping import system_access
from ledger import allocation, plan_money, services
from ledger.models import EntryKind, LedgerEntry
from ledger.tests.test_late_fee_auto import bank_payment, rule
from payments import bank_status

pytestmark = pytest.mark.django_db
D = datetime.date


@pytest.fixture
def lot():
    rule("dues.monthly_cents", 45_00)
    rule("late_fee.cents", 25_00)
    rule("late_fee.grace_days", 15)
    return owned_lot()


@pytest.fixture
def board():
    return make_member(board=True)


def _dues(lot, month):
    services.post_monthly_assessments(year=2027, month=month, actor=SYSTEM)
    with system_access("t"):
        return LedgerEntry.objects.get(lot=lot, kind="assessment", period=f"2027-{month:02d}")


def _add(lot, kind, cents, on, like):
    with system_access("t"):
        return LedgerEntry.objects.create(
            lot=lot,
            account_id=like.account_id,
            kind=kind,
            amount_cents=cents,
            posted_on=on,
            description=str(kind),
        )


def _pay(lot, cents, on, board, to=()):
    return services.record_payment(
        lot=lot,
        amount_cents=cents,
        received_on=on,
        actor=board,
        apply_to=[c.pk for c in to],
    )


def _open(lot) -> dict[int, int]:
    return {c.entry.pk: c.open_cents for c in allocation.open_charges(lot.pk)}


def _late(lot, month, on) -> bool:
    return lot.pk in {
        r["lot"].pk for r in services.late_fee_candidates(year=2027, month=month, on=on)
    }


@pytest.fixture
def owing(lot):
    """May's dues, then a cost, a late fee and interest, posted in the wrong order."""
    may = _dues(lot, 5)
    cost = _add(lot, EntryKind.LEGAL_COST, 10_00, D(2027, 5, 18), may)
    fee = _add(lot, EntryKind.LATE_FEE, 25_00, D(2027, 5, 19), may)
    interest = _add(lot, EntryKind.INTEREST, 1_00, D(2027, 5, 20), may)
    return may, cost, fee, interest


def test_a_payment_goes_to_interest_late_fees_costs_and_then_dues(lot, owing, board):
    may, cost, fee, interest = owing
    entry = _pay(lot, 50_00, D(2027, 6, 2), board)
    paid = dict(allocation.applications_of(entry.pk))
    assert paid == {interest.pk: 1_00, fee.pk: 25_00, cost.pk: 10_00, may.pk: 14_00}
    assert _open(lot) == {may.pk: 31_00}


def test_the_payers_choice_comes_after_what_the_law_puts_first(lot, owing, board):
    _may, _cost, _fee, _interest = owing
    june = _dues(lot, 6)
    _pay(lot, 90_00, D(2027, 6, 2), board, to=[june])
    # 36.00 of fees, 45.00 of May (past due), 9.00 of June.
    assert _open(lot) == {june.pk: 36_00}


def test_among_charges_not_past_due_the_payer_chooses(lot, board):
    june = _dues(lot, 6)
    special = _add(lot, EntryKind.SPECIAL_ASSESSMENT, 200_00, D(2027, 6, 1), june)
    _pay(lot, 45_00, D(2027, 6, 5), board, to=[special])
    assert _open(lot) == {june.pk: 45_00, special.pk: 155_00}
    # Both past due by now: still the chosen one first.
    _pay(lot, 45_00, D(2027, 7, 20), board, to=[june])
    assert _open(lot) == {special.pk: 155_00}


def test_a_payment_for_a_sale_never_pays_the_accounts_debt(lot, owing, board):
    fee = _add(lot, EntryKind.RESALE_FEE, 100_00, D(2027, 6, 1), owing[0])
    _pay(lot, 100_00, D(2027, 6, 2), board, to=[fee])
    assert fee.pk not in _open(lot) and len(_open(lot)) == 4


def test_a_waived_fee_is_credited_to_that_fee(lot, owing):
    may, cost, fee, interest = owing
    with system_access("t"):
        credit = LedgerEntry(
            lot=lot,
            account_id=may.account_id,
            kind=EntryKind.CREDIT,
            amount_cents=-10_00,
            posted_on=D(2027, 6, 2),
            description="Waived",
        )
        credit._apply_to = [cost.pk]
        credit.save()
    assert _open(lot) == {may.pk: 45_00, fee.pk: 25_00, interest.pk: 1_00}


def test_the_declaration_can_put_dues_first(lot, owing, board):
    _may, cost, fee, interest = owing
    rule("ledger.assessments_before_fees", "true")
    _pay(lot, 50_00, D(2027, 6, 2), board)
    assert _open(lot) == {cost.pk: 5_00, fee.pk: 25_00, interest.pk: 1_00}


# --- No second late fee ------------------------------------------------------------------------


@pytest.fixture
def one_fee(lot, board):
    """May paid late: its dues came after the late fee was charged."""
    may = _dues(lot, 5)
    fee = _add(lot, EntryKind.LATE_FEE, 25_00, D(2027, 5, 17), may)
    _pay(lot, 45_00, D(2027, 5, 20), board)
    assert _open(lot) == {may.pk: 25_00} and fee
    return may


@pytest.mark.parametrize("month", [6, 7])
def test_no_new_late_fee_when_the_months_dues_were_paid_in_full(lot, one_fee, board, month):
    for m in range(6, month + 1):
        dues = _dues(lot, m)
        _pay(lot, 45_00, D(2027, m, 5), board, to=[dues])
    assert _open(lot) == {dues.pk: 25_00}  # the fee's part is still owed
    assert not _late(lot, month, D(2027, month, 25))


@pytest.mark.parametrize(("cents", "day"), [(44_00, 5), (45_00, 17)], ids=["short", "too-late"])
def test_a_month_not_paid_in_full_in_time_is_late(lot, one_fee, board, cents, day):
    _dues(lot, 6)
    _pay(lot, cents, D(2027, 6, day), board)
    assert _late(lot, 6, D(2027, 6, 25))


def test_a_payment_that_came_back_does_not_count(lot, one_fee, board):
    _dues(lot, 6)
    entry = _pay(lot, 45_00, D(2027, 6, 5), board)
    assert not _late(lot, 6, D(2027, 6, 25))
    with system_access("t"):
        services.reverse_entry(entry, reason="Came back", actor=board)
        reversed_on = LedgerEntry.objects.get(reverses=entry).posted_on
    assert _late(lot, 6, max(reversed_on, D(2027, 6, 25)))


def test_money_the_owner_sent_to_something_else_does_not_count(lot, one_fee, board):
    june = _dues(lot, 6)
    special = _add(lot, EntryKind.SPECIAL_ASSESSMENT, 200_00, D(2027, 6, 1), june)
    # May's 25.00 is within its reach only when past due: it is, so 45.00 leaves 20.00.
    _pay(lot, 45_00, D(2027, 6, 5), board, to=[special])
    assert _late(lot, 6, D(2027, 6, 25))


def test_a_bank_payment_sent_in_time_counts(lot, one_fee):
    _dues(lot, 6)
    assert _late(lot, 6, D(2027, 6, 25))
    bank_payment(lot, 45_00, D(2027, 6, 12))
    assert not _late(lot, 6, D(2027, 6, 25))


@pytest.mark.parametrize("fee", [True, False])
def test_a_month_behind_and_then_paying_in_full_brings_no_more_fees(lot, board, fee):
    """SIR-501: May and its fee stay owed, June and July are paid in full and in time."""
    may = _dues(lot, 5)
    if fee:
        _add(lot, EntryKind.LATE_FEE, 25_00, D(2027, 5, 17), may)
    for month in (6, 7):
        dues = _dues(lot, month)
        _pay(lot, 45_00, D(2027, month, 5), board, to=[dues])
        assert _open(lot)[dues.pk] == 45_00  # the law paid what is older
        assert not _late(lot, month, D(2027, month, 25))
    aug = _dues(lot, 8)
    assert _late(lot, 8, D(2027, 8, 25)) and aug.pk in _open(lot)  # nothing paid for August


def test_a_payment_sent_for_the_older_month_is_not_this_months(lot, board):
    may = _dues(lot, 5)
    _dues(lot, 6)
    _pay(lot, 45_00, D(2027, 6, 5), board, to=[may])
    assert _late(lot, 6, D(2027, 6, 25))


def test_a_year_paid_ahead_covers_its_last_month(lot, board):
    """SIR-503: a fee open when the year was paid took part of the money."""
    may = _dues(lot, 5)
    _pay(lot, 45_00, D(2027, 5, 3), board)
    _add(lot, EntryKind.LATE_FEE, 25_00, D(2027, 5, 4), may)
    _pay(lot, 135_00, D(2027, 5, 6), board)
    for month in (6, 7, 8):
        last = _dues(lot, month)
    assert _open(lot) == {last.pk: 25_00}
    assert not _late(lot, 8, D(2027, 8, 25))
    _dues(lot, 9)
    assert _late(lot, 9, D(2027, 9, 25))


def test_an_installment_paid_in_full_brings_no_late_fee(lot, one_fee, board):
    """SIR-502: the same words hold for a special assessment's installment."""
    june = _dues(lot, 6)
    special = _add(lot, EntryKind.SPECIAL_ASSESSMENT, 100_00, D(2027, 6, 1), june)
    late_from = D(2027, 6, 17)
    _pay(lot, 100_00, D(2027, 6, 5), board, to=[special])
    assert _open(lot)[special.pk] == 25_00
    assert bank_status.paid_but_for_fees(special, late_from, D(2027, 6, 25))
    assert not bank_status.paid_but_for_fees(june, late_from, D(2027, 6, 25))


def _stands(plan, on):
    """(What is open of one installment of $45.00, the fees that wait for the plan's end.)"""
    got = plan_money.standing(plan, on, installments=[(D(2027, 6, 5), 45_00)])
    return got.open, list(got.waits.values())


def test_a_plan_installment_paid_in_full_is_met(lot, board):
    """SIR-504: a cost charged after the plan began takes part of the payment."""
    may = _dues(lot, 5)
    _add(lot, EntryKind.LEGAL_COST, 8_00, D(2027, 6, 3), may)
    _pay(lot, 45_00, D(2027, 6, 5), board, to=[may])
    plan = SimpleNamespace(
        account_id=may.account_id,
        charge_ids=[may.pk],
        created_at=may.created_at,
    )
    assert _stands(plan, D(2027, 6, 10)) == ([0], [8_00])


def test_the_preview_is_what_happens(lot, owing, board):
    shares, credit = allocation.preview(lot.pk, 130_00, [owing[0].pk], account=owing[0].account_id)
    assert [(s.kind, s.cents) for s in shares] == [
        ("interest", 1_00),
        ("late_fee", 25_00),
        ("legal_cost", 10_00),
        ("assessment", 45_00),
    ]
    assert credit == 49_00 and len(_open(lot)) == 4  # nothing recorded


def test_an_installments_check_is_not_given_to_the_next_months_dues(lot, board):
    """BUG-001: nobody ticked a charge, and July's dues came before the late day."""
    june = _dues(lot, 6)
    _pay(lot, 45_00, D(2027, 6, 1), board)
    _add(lot, EntryKind.LATE_FEE, 25_00, D(2027, 6, 3), june)
    special = _add(lot, EntryKind.SPECIAL_ASSESSMENT, 200_00, D(2027, 6, 20), june)
    _pay(lot, 200_00, D(2027, 6, 20), board)
    july = _dues(lot, 7)
    assert _open(lot) == {special.pk: 25_00, july.pk: 45_00}
    assert bank_status.paid_but_for_fees(special, D(2027, 7, 8), D(2027, 7, 8))
    assert _late(lot, 7, D(2027, 7, 25))  # nothing was paid for July


def test_dues_paid_ahead_stay_paid_when_an_installment_takes_the_credit(lot, board):
    june = _dues(lot, 6)
    _pay(lot, 90_00, D(2027, 6, 1), board)  # June and July
    _add(lot, EntryKind.SPECIAL_ASSESSMENT, 200_00, D(2027, 6, 20), june)
    july = _dues(lot, 7)
    assert _open(lot)[july.pk] == 45_00
    assert not _late(lot, 7, D(2027, 7, 25))


def test_refunded_money_does_not_count(lot, one_fee, board):
    """BUG-002, SIR-503: June was paid, and the association sent the money back."""
    june = _dues(lot, 6)
    entry = _pay(lot, 45_00, D(2027, 6, 5), board)
    assert not _late(lot, 6, D(2027, 6, 25))
    _add(lot, EntryKind.REFUND, 45_00, D(2027, 6, 8), june)
    assert entry and _late(lot, 6, D(2027, 6, 25))


def test_a_part_refund_leaves_what_still_pays_the_month(lot, one_fee, board):
    june = _dues(lot, 6)
    _pay(lot, 65_00, D(2027, 6, 5), board)
    _add(lot, EntryKind.REFUND, 20_00, D(2027, 6, 8), june)
    assert not _late(lot, 6, D(2027, 6, 25))


def test_money_sent_for_the_fee_does_not_pay_a_later_month(lot, board):
    """BUG-003: the owner paid the fee by name, and nothing for June."""
    may = _dues(lot, 5)
    _pay(lot, 45_00, D(2027, 5, 17), board)
    fee = _add(lot, EntryKind.LATE_FEE, 45_00, D(2027, 5, 18), may)
    _pay(lot, 45_00, D(2027, 5, 21), board, to=[fee])
    _dues(lot, 6)
    assert _late(lot, 6, D(2027, 6, 25))


def test_the_months_dues_come_before_a_fee_chosen_with_them(lot, board):
    may = _dues(lot, 5)
    _pay(lot, 45_00, D(2027, 5, 17), board)
    fee = _add(lot, EntryKind.LATE_FEE, 25_00, D(2027, 5, 18), may)
    june = _dues(lot, 6)
    _pay(lot, 45_00, D(2027, 6, 5), board, to=[fee, june])
    assert not _late(lot, 6, D(2027, 6, 25))


def test_a_plan_payment_sent_for_a_newer_fee_is_not_the_installments(lot, board):
    """BUG-009: the law took nothing, the payer sent it there."""
    may = _dues(lot, 5)
    cost = _add(lot, EntryKind.LEGAL_COST, 8_00, D(2027, 6, 3), may)
    _pay(lot, 8_00, D(2027, 6, 5), board, to=[cost])
    plan = SimpleNamespace(
        account_id=may.account_id,
        charge_ids=[may.pk],
        created_at=may.created_at,
    )
    assert _stands(plan, D(2027, 6, 10)) == ([45_00], [])


def test_a_refund_never_takes_a_payment_that_came_after_it(lot, board):
    """SIR-601: the open refund takes July's money in the books, not in this question."""
    may = _dues(lot, 5)
    _pay(lot, 90_00, D(2027, 5, 1), board)
    _dues(lot, 6)  # pays with the credit
    _add(lot, EntryKind.REFUND, 45_00, D(2027, 6, 5), may)
    july = _dues(lot, 7)
    _pay(lot, 45_00, D(2027, 7, 1), board)
    assert _open(lot)[july.pk] == 45_00
    assert not _late(lot, 7, D(2027, 7, 25))


def test_fees_paid_with_the_whole_balance_are_no_dues_paid_ahead(lot, board):
    """SIR-602: a home that pays all it owes, late every month, is late every month."""
    for month in (5, 6):
        dues = _dues(lot, month)
        _add(lot, EntryKind.LATE_FEE, 25_00, D(2027, month, 17), dues)
        _pay(lot, 70_00, D(2027, month, 18), board)
        assert _open(lot) == {}
    _dues(lot, 7)
    assert _late(lot, 7, D(2027, 7, 25))


def test_a_check_for_a_fee_that_came_back_changes_no_installment(lot, board):
    """SIR-603: the fee was ticked, and its undoing isn't the law's either."""
    may = _dues(lot, 5)
    cost = _add(lot, EntryKind.LEGAL_COST, 100_00, D(2027, 6, 2), may)
    first = _pay(lot, 100_00, D(2027, 6, 3), board, to=[cost])
    with system_access("t"):
        services.reverse_entry(first, reason="Came back", actor=board)
    on = timezone.localdate() + datetime.timedelta(days=400)
    _pay(lot, 100_00, D(2027, 6, 4), board, to=[cost])
    _add(lot, EntryKind.LATE_FEE, 25_00, D(2027, 6, 5), may)
    _pay(lot, 45_00, D(2027, 6, 6), board, to=[may])
    plan = SimpleNamespace(
        account_id=may.account_id,
        charge_ids=[may.pk],
        created_at=may.created_at,
    )
    assert _stands(plan, on) == ([0], [25_00])


def test_a_year_of_dues_paid_ahead_is_not_an_open_installments_money(lot, board):
    """SIR-702: the law put 300.00 of it on the installment; the dues were still paid."""
    may = _dues(lot, 5)
    _pay(lot, 45_00, D(2027, 5, 1), board)
    special = _add(lot, EntryKind.SPECIAL_ASSESSMENT, 300_00, D(2027, 5, 15), may)
    _pay(lot, 6 * 45_00, D(2027, 5, 20), board)  # June to November
    for month in range(6, 12):
        _dues(lot, month)
    assert _open(lot)[special.pk] == 30_00
    assert not _late(lot, 11, D(2027, 11, 25))
    _dues(lot, 12)
    assert _late(lot, 12, D(2027, 12, 25))


def test_an_installments_check_that_came_early_is_no_dues_paid_ahead(lot, board):
    """SIR-801: recorded two days before the installment was posted."""
    may = _dues(lot, 5)
    _pay(lot, 45_00, D(2027, 5, 1), board)
    _pay(lot, 300_00, D(2027, 5, 18), board)
    _add(lot, EntryKind.SPECIAL_ASSESSMENT, 300_00, D(2027, 5, 20), may)
    _dues(lot, 6)
    assert _late(lot, 6, D(2027, 6, 25))


def test_a_fee_paid_on_top_of_the_ticked_dues_is_no_dues_paid_ahead(lot, board):
    """SIR-803: 70.00 for dues of 45.00 and a fee of 25.00, only the dues ticked."""
    for month in (5, 6):
        dues = _dues(lot, month)
        _add(lot, EntryKind.LATE_FEE, 25_00, D(2027, month, 17), dues)
        _pay(lot, 70_00, D(2027, month, 18), board, to=[dues])
    _dues(lot, 7)
    assert _late(lot, 7, D(2027, 7, 25))


def test_dues_and_an_installment_paid_together_early_are_no_dues_paid_ahead(lot, board):
    """SIR-901: 345.00 three days before July's dues and the installment were posted."""
    june = _dues(lot, 6)
    _pay(lot, 45_00, D(2027, 6, 1), board)
    _pay(lot, 345_00, D(2027, 6, 28), board)
    july = _dues(lot, 7)
    _add(lot, EntryKind.SPECIAL_ASSESSMENT, 300_00, D(2027, 7, 5), june)
    assert _open(lot).get(july.pk, 0) == 0
    assert not _late(lot, 7, D(2027, 7, 25))
    _dues(lot, 8)
    assert _late(lot, 8, D(2027, 8, 25))


def test_fees_and_dues_paid_exactly_beside_a_coming_installment(lot, board):
    """SIR-902: the installment due a week later changes nothing."""
    june = _dues(lot, 6)
    _pay(lot, 45_00, D(2027, 6, 1), board)
    _add(lot, EntryKind.LEGAL_COST, 150_00, D(2027, 6, 20), june)
    _dues(lot, 7)
    _pay(lot, 195_00, D(2027, 7, 1), board)
    _add(lot, EntryKind.SPECIAL_ASSESSMENT, 300_00, D(2027, 7, 8), june)
    _pay(lot, 300_00, D(2027, 7, 8), board)
    _dues(lot, 8)
    assert _late(lot, 8, D(2027, 8, 25))


def test_months_paid_ahead_stay_paid_beside_an_installment_paid_that_day(lot, board):
    """SIR-1001: the dues first, then the installment, with an older cost open."""
    june = _dues(lot, 6)
    _pay(lot, 45_00, D(2027, 6, 1), board)
    _add(lot, EntryKind.LEGAL_COST, 45_00, D(2027, 6, 3), june)
    _add(lot, EntryKind.SPECIAL_ASSESSMENT, 300_00, D(2027, 6, 5), june)
    _pay(lot, 90_00, D(2027, 6, 5), board)  # July and August
    _pay(lot, 300_00, D(2027, 6, 5), board)
    for month in (7, 8):
        _dues(lot, month)
        assert not _late(lot, month, D(2027, month, 25))


def test_month_close_counts_a_full_payment_that_cleared_since(lot, one_fee, board):
    """It was sent in June and cleared in July; the older fee took part of it."""
    from payments.models import CheckoutState, PendingCheckout, StripePayment

    _dues(lot, 6)
    end = D(2027, 6, 30)
    paying = bank_payment(lot, 45_00, D(2027, 6, 12))
    assert not _late(lot, 6, end)
    entry = _pay(lot, 45_00, D(2027, 7, 2), board)
    PendingCheckout.objects.unscoped("t").filter(pk=paying.pk).update(state=CheckoutState.PAID)
    StripePayment.objects.create(
        checkout=paying,
        lot=lot,
        entry=entry,
        payment_intent_id="pi_t",
        charge_id="ch_t",
        method="bank",
        base_cents=45_00,
    )
    assert not _late(lot, 6, end)
    services.reverse_entry(entry, reason="Came back", actor=board)
    assert _late(lot, 6, end)
