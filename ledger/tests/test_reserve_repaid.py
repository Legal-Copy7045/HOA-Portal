# ruff: noqa: F811
"""A transfer from the reserve pays operating back for the reserve's bills (review
2026-12-28, B4)."""

from __future__ import annotations

import datetime

import pytest

from core.policy import SYSTEM
from ledger import reserve_due
from ledger.bankfeeds import matching, services, settle
from ledger.books import close, coding, funds
from ledger.books.models import Fund, GLCategory
from ledger.models import ReserveDue
from ledger.tests.test_bill_bookkeeping import (  # noqa: F401 - w is a fixture
    DAY,
    END,
    FIXED_DAY,
    balanced,
    bill,
    close_january,
    line,
    net,
    typed,
    w,
)
from operations import services as operations

pytestmark = [pytest.mark.django_db, pytest.mark.usefixtures("fixed_day")]


def dredging(w, *, paid_on=15, cents=100_000):
    """A reserve bill, paid from the operating account as every bill is."""
    invoice = bill(w, cents, vendor="ponds", number=f"R-{paid_on}", fund="reserve")
    when = datetime.date(2027, 1, paid_on)
    settle.settle(line(w, -cents, "ACH TANGLEFOOT PONDS", on=when), [invoice], actor=w["board"])
    return invoice


def transfer(w, cents, *, on, sides=("reserve", "conn")):
    kind = GLCategory.objects.get(key="transfer")
    out = line(w, -cents, "TRANSFER TO CHECKING", on=on, conn=sides[0])
    back = line(w, cents, "TRANSFER FROM SAVINGS", on=on, conn=sides[1])
    return [coding.code_line(x, kind, actor=w["board"]) for x in (out, back)]


def owed(day=FIXED_DAY):
    b = net(day)
    reserve = -b.get((Fund.RESERVE, funds.DUE_TO_OPERATING_ACCOUNT), 0)
    assert b.get((Fund.OPERATING, funds.DUE_FROM_RESERVE_ACCOUNT), 0) == reserve
    return reserve


def balances(day=FIXED_DAY, basis="accrual"):
    at = close.fund_positions(day, basis)
    return at[Fund.OPERATING]["balance"], at[Fund.RESERVE]["balance"]


def test_a_transfer_from_the_reserve_pays_operating_back(w):
    dredging(w)
    assert owed() == 100_000 and balances() == (0, 4_900_000)
    transfer(w, 100_000, on=datetime.date(2027, 1, 20))
    assert reserve_due.repay() == 1
    assert owed() == 0 and balances() == (0, 4_900_000)  # one $1,000 bill, borne once
    assert owed(datetime.date(2027, 1, 19)) == 100_000
    # On the cash basis operating's payment was its expense: the transfer makes it whole.
    assert balances(basis="modified_cash") == (0, 4_900_000)
    balanced(FIXED_DAY)
    assert reserve_due.repay() == 0
    assert reserve_due.owed() == 0  # the contribution's own figure is untouched


def test_only_what_is_owed_is_paid_back_and_the_rest_moves_the_funds(w):
    dredging(w)
    transfer(w, 150_000, on=datetime.date(2027, 1, 20))
    reserve_due.repay()
    assert owed() == 0 and balances() == (50_000, 4_850_000)
    balanced(FIXED_DAY)


def test_part_paid_back_then_the_rest(w):
    dredging(w)
    transfer(w, 40_000, on=datetime.date(2027, 1, 20))
    reserve_due.repay()
    assert owed() == 60_000
    transfer(w, 60_000, on=datetime.date(2027, 2, 3))
    reserve_due.repay()
    assert owed() == 0 and balances() == (0, 4_900_000)


def test_money_moved_shortly_before_the_bill_is_paid_counts(w):
    transfer(w, 100_000, on=datetime.date(2027, 1, 11))
    assert reserve_due.repay() == 0
    dredging(w)
    assert reserve_due.repay() == 1
    assert owed() == 0 and balances() == (0, 4_900_000)
    assert ReserveDue.objects.get(kind="repaid").posted_on == datetime.date(2027, 1, 15)


def test_the_contribution_operating_owes_is_left_alone(w):
    row = ReserveDue.objects.create(
        kind="accrued", fiscal_year=2027, month=DAY.replace(day=1), posted_on=END, amount_cents=9000
    )
    dredging(w)
    transfer(w, 100_000, on=datetime.date(2027, 2, 2))
    reserve_due.repay()
    assert owed() == 0 and reserve_due.owed() == row.amount_cents
    assert net(FIXED_DAY)[(Fund.OPERATING, funds.DUE_TO_RESERVE_ACCOUNT)] == -9000


def test_a_transfer_uncoded_is_owed_again(w):
    dredging(w)
    out, _back = transfer(w, 100_000, on=datetime.date(2027, 1, 20))
    reserve_due.repay()
    coding.uncode(out, reason="wrong", actor=w["board"])
    assert owed() == 100_000
    assert reserve_due.repay() == 0


def test_a_move_between_two_reserve_accounts_pays_nothing_back(w):
    savings = services.add_file_account(display_name="Reserve CD", actor=w["board"])
    funds.save_account(savings, fund=Fund.RESERVE, opening_balance_cents=0, actor=SYSTEM)
    w["savings"] = savings
    dredging(w)
    transfer(w, 100_000, on=datetime.date(2027, 1, 20), sides=("reserve", "savings"))
    assert reserve_due.repay() == 0 and owed() == 100_000


def test_a_closed_month_stays_as_it_is(w):
    dredging(w)
    transfer(w, 100_000, on=datetime.date(2027, 1, 20))
    close_january()
    before = net(END)
    reserve_due.repay()
    assert net(END) == before and owed() == 0
    assert ReserveDue.objects.get(kind="repaid").posted_on == FIXED_DAY


def test_the_nightly_close_pays_it_back_before_the_month_closes(w):
    dredging(w)
    transfer(w, 100_000, on=datetime.date(2027, 1, 20))
    close.run()
    assert ReserveDue.objects.get(kind="repaid").posted_on == datetime.date(2027, 1, 20)


def test_a_payment_typed_by_mistake_is_never_paid_back(w):
    """Not while the bank hasn't shown it, nor once it is undone."""
    invoice = bill(w, 100_000, vendor="ponds", fund="reserve")
    transfer(w, 100_000, on=datetime.date(2027, 1, 20))
    payment = typed(w, invoice, 100_000)
    assert reserve_due.repay() == 0
    before = balances()
    operations.undo_payment(payment, actor=w["board"])
    assert reserve_due.repay() == 0 and balances() == before
    again = typed(w, invoice, 100_000)
    matching.confirm(
        line(w, -100_000, "ACH TANGLEFOOT PONDS"),
        kind="payment",
        object_id=again.pk,
        actor=SYSTEM,
    )
    assert reserve_due.repay() == 1
    assert balances() == (0, 4_900_000)
    balanced(FIXED_DAY)
