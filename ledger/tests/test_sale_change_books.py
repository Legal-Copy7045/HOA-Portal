# ruff: noqa: F811
"""A sale changed several times, and a reserve bill part paid, closed and undone: the books
agree with the owners' accounts (D-SALE-MOVED-MONEY). Fictional data only."""

import datetime

import pytest

from community import sale_change
from community import services as community
from community.models import Account
from community.tests.factories import LONG_AGO, LotFactory, PersonFactory, make_member
from core.policy import SYSTEM
from core.scoping import system_access
from ledger import accounting, late_fee_auto, reserve_due, services
from ledger.books import funds, journal
from ledger.books.models import Fund, PeriodClose
from ledger.models import AccountingSetup, LedgerEntry
from ledger.tests.test_bill_bookkeeping import bill, line, typed, w  # noqa: F401
from ledger.tests.test_late_fee_auto import on_day, rule
from ledger.tests.test_reserve_repaid import transfer

pytestmark = pytest.mark.django_db
D = datetime.date


@pytest.fixture
def fixed_day():
    with on_day(2027, 2, 20):
        yield


def check(day):
    """Each fund balances on both bases, and owners' money in the books is the accounts' sum."""
    with system_access("t"):
        total = sum(
            LedgerEntry.objects.filter(posted_on__lte=day).values_list("amount_cents", flat=True)
        )
        for basis in ("accrual", "modified_cash"):
            by = {}
            net = journal.balances_as_of(day, basis).net
            for (fund, _a), cents in net.items():
                by[fund] = by.get(fund, 0) + cents
            assert not any(by.values()), (day, basis, by)
            receivable = AccountingSetup.get().accounts()["receivable"]
            assert net.get((Fund.OPERATING, receivable), 0) == total, basis


def test_books_follow_a_sale_changed_twice_with_a_closed_month(w):
    rule("dues.monthly_cents", 45_00)
    rule("dues.due_day", 1)
    rule("resale.capital_contribution_cents", 500_00)
    lot = LotFactory(street_address="12 Juniper Court")
    make_member(lots=[lot], since=LONG_AGO)
    buyer = PersonFactory(display_name="Lee Okoro", email="lee.okoro@example.org")
    with on_day(2027, 4, 1):
        services.post_monthly_assessments(year=2027, month=4, actor=SYSTEM)
    with on_day(2027, 4, 22):
        community.transfer_lot(
            lot,
            new_owners=[buyer],
            transfer_date=D(2027, 4, 20),
            actor=w["board"],
            contribution={"method": "closing", "check_reference": "4417"},
        )
        pay = LedgerEntry.objects.unscoped("t").get(kind="payment", amount_cents=-500_00)
        accounting.create_deposit(entry_ids=[pay.pk], deposited_on=D(2027, 4, 22), actor=w["board"])
        check(D(2027, 4, 22))
    with on_day(2027, 5, 1):
        services.post_monthly_assessments(year=2027, month=5, actor=SYSTEM)
        PeriodClose.objects.create(
            kind="month",
            period="2027-04",
            starts_on=D(2027, 4, 1),
            ends_on=D(2027, 4, 30),
            how="manual",
        )
        april = journal.balances_as_of(D(2027, 4, 30), "accrual").net
    with on_day(2027, 5, 10):
        sale_change.change(lot, to=D(2027, 6, 3), expected=D(2027, 4, 20), actor=w["board"])
        check(D(2027, 5, 10))
        may = journal.balances_as_of(D(2027, 5, 10), "accrual").net
        # The title company's $500.00 has been in the bank since April 22.
        assert may.get((Fund.OPERATING, "1000 Operating cash"), 0) == 500_00
    with on_day(2027, 6, 1):
        services.post_monthly_assessments(year=2027, month=6, actor=SYSTEM)
        check(D(2027, 6, 1))
    with on_day(2027, 6, 5):
        sale_change.change(lot, to=None, expected=D(2027, 6, 3), actor=w["board"])
        check(D(2027, 6, 5))
        assert journal.balances_as_of(D(2027, 4, 30), "accrual").net == april
        with system_access("t"):
            ids = list(Account.objects.filter(lot=lot).order_by("id").values_list("pk", flat=True))
        assert [services.balance(lot.pk, account=a) for a in ids] == [135_00, -500_00]


def test_a_month_moved_back_has_its_grace_days_on_the_boards_list_too(w):
    rule("dues.monthly_cents", 45_00)
    rule("dues.due_day", 1)
    rule("late_fee.cents", 25_00)
    rule("late_fee.grace_days", 15)
    lot = LotFactory(street_address="12 Juniper Court")
    make_member(lots=[lot], since=LONG_AGO)
    buyer = PersonFactory(display_name="Lee Okoro", email="lee.okoro@example.org")
    with on_day(2027, 4, 20):
        community.transfer_lot(
            lot, new_owners=[buyer], transfer_date=D(2027, 4, 20), actor=w["board"]
        )
    with on_day(2027, 5, 1):
        services.post_monthly_assessments(year=2027, month=5, actor=SYSTEM)
    with on_day(2027, 5, 4):
        services.record_payment(
            lot=lot,
            amount_cents=45_00,
            received_on=D(2027, 5, 4),
            reference="b-1",
            actor=w["board"],
        )
    with on_day(2027, 5, 20):
        assert late_fee_auto.rows(D(2027, 5, 20)) == []
        sale_change.change(lot, to=None, expected=D(2027, 4, 20), actor=w["board"])
        assert late_fee_auto.rows(D(2027, 5, 20)) == []
        late_fee_auto.post_by_hand(D(2027, 5, 20), actor=w["board"])
        fees = LedgerEntry.objects.unscoped("t").filter(kind="late_fee")
        assert not fees.exists()
    with on_day(2027, 6, 5):  # 15 days after May 20: late like any other
        assert [r["lot"].pk for r in late_fee_auto.rows(D(2027, 6, 5))] == [lot.pk]


def owes(day):
    n = journal.balances_as_of(day, "accrual").net
    a = -n.get((Fund.RESERVE, funds.DUE_TO_OPERATING_ACCOUNT), 0)
    assert a == n.get((Fund.OPERATING, funds.DUE_FROM_RESERVE_ACCOUNT), 0)
    return a, -n.get((Fund.RESERVE, funds.PAYABLE_ACCOUNT), 0)


@pytest.mark.usefixtures("fixed_day")
def test_a_reserve_bill_part_paid_closed_for_less_undone_and_paid_back(w):
    """Part paid by a typed payment, matched, reserve pays back, rest closed, closing undone,
    rest paid; January closes in between."""
    from ledger.bankfeeds import matching, settle
    from operations import services as ops

    lawns = bill(w, 1000_00, number="R-1", fund="reserve")
    p = typed(w, lawns, 900_00, paid_on=D(2027, 1, 12))
    ln = line(w, -900_00, "ACH BRAMBLEWICK LAWNS")
    matching.confirm(ln, kind="payment", object_id=p.pk, actor=w["board"])
    check(D(2027, 2, 20))
    transfer(w, 900_00, on=D(2027, 1, 20))
    reserve_due.sync(D(2027, 2, 20))
    assert owes(D(2027, 2, 20)) == (0, 100_00)
    PeriodClose.objects.create(
        kind="month",
        period="2027-01",
        starts_on=D(2027, 1, 1),
        ends_on=D(2027, 1, 31),
        how="manual",
    )
    jan = journal.balances_as_of(D(2027, 1, 31), "accrual").net
    less = ops.close_rest(lawns, rest_cents=100_00, note="Credit", actor=w["board"])
    check(D(2027, 2, 20))
    assert owes(D(2027, 2, 20)) == (0, 0)
    ops.undo_payment(less, actor=w["board2"])
    check(D(2027, 2, 20))
    lawns.refresh_from_db()
    last = line(w, -100_00, "ACH BRAMBLEWICK LAWNS", on=D(2027, 2, 18))
    settle.settle(last, [lawns], actor=w["board"])
    reserve_due.sync(D(2027, 2, 20))
    check(D(2027, 2, 20))
    assert owes(D(2027, 2, 20)) == (100_00, 0)
    transfer(w, 100_00, on=D(2027, 2, 19))
    assert reserve_due.sync(D(2027, 2, 20))["repaid"] == 1
    assert reserve_due.sync(D(2027, 2, 20))["repaid"] == 0
    check(D(2027, 2, 20))
    assert owes(D(2027, 2, 20)) == (0, 0)
    assert journal.balances_as_of(D(2027, 1, 31), "accrual").net == jan
    assert [r["total_cents"] for r in accounting.vendor_1099_totals(2027)] == [1000_00]
