"""Full review 2026-12-28, bills and the bank (findings B1 to B9): each test
passes with the fix and asserts the right behavior."""

from __future__ import annotations

import datetime

import pytest

from community.models import Role
from community.tests.factories import make_member
from core.models import FeatureSetting
from core.policy import SYSTEM
from ledger import accounting
from ledger.bankfeeds import csvfile, imports, services
from ledger.books import funds
from ledger.books.models import Fund, PeriodClose
from ledger.models import AccountingSetup, BankTransaction
from operations import services as operations
from operations.models import ExpenseCategory, Invoice, Vendor

pytestmark = [pytest.mark.django_db, pytest.mark.usefixtures("fixed_day")]
FIXED_DAY = datetime.date(2027, 1, 20)
DAY = datetime.date(2027, 1, 10)


@pytest.fixture
def w():
    for key in ("bank_feeds", "books"):
        FeatureSetting.objects.create(key=key, enabled=True)
    funds.ensure_default_categories()
    board = make_member(board=True)
    setup = AccountingSetup.get()
    setup.opening_cash_on = datetime.date(2026, 12, 31)
    setup.save()
    conn = services.add_file_account(display_name="Operating", actor=board)
    funds.save_account(
        conn, fund=Fund.OPERATING, is_primary=True, opening_balance_cents=0, actor=SYSTEM
    )
    return {
        "board": board,
        "board2": make_member(board=True),
        "manager": make_member(roles=[Role.MANAGER]),
        "conn": conn,
        "lawns": Vendor.objects.create(name="Bramblewick Lawns LLC (test)"),
        "ponds": Vendor.objects.create(name="Tanglefoot Ponds (test)"),
        "cat": ExpenseCategory.objects.create(code="5200", name="Landscaping"),
    }


def bill(w, cents, *, vendor="lawns", number="B-1", day=DAY):
    return Invoice.objects.create(
        vendor=w[vendor],
        number=number,
        invoice_date=day,
        amount_cents=cents,
        category=w["cat"],
        state="approved",
        entered_by=w["manager"],
    )


def line(w, cents, text="ACH DEBIT BRAMBLEWICK LAWNS", *, day=12):
    return BankTransaction.objects.create(
        connection=w["conn"],
        bank_id=f"fr{BankTransaction.objects.count()}",
        posted_on=DAY.replace(day=day),
        amount_cents=-cents,
        description=text,
        source="csv",
    )


# --- B3: PNC's CSV (unsigned amounts with a DEBIT/CREDIT column) -----------------------------

PNC = (
    "5001234567,2026/11/01,2026/11/30,1000.00,1318.00\n"
    '2026/11/03,450.00,"DEPOSIT","","D0450","CREDIT"\n'
    '2026/11/05,120.00,"CHECK 1043","","1043","DEBIT"\n'
    '2026/11/07,12.00,"SERVICE CHARGE","","","DEBIT"\n'
)


def test_b3_unsigned_amounts_take_their_sign_from_the_debit_credit_column():
    rows = csvfile._rows(PNC)
    lines, skipped, _reading = imports.parse_rows(
        rows, {"date": 0, "description": 2, "amount": 1}, "csv"
    )
    # The deposit is money in, the check and the service charge are money out.
    assert [x.amount_cents for x in lines] == [45_000, -12_000, -1_200]
    assert skipped == 0
    # "Money out is positive" changes nothing where the column says which way.
    flipped, _s, _r = imports.parse_rows(
        rows, {"date": 0, "description": 2, "amount": 1, "flip": True}, "csv"
    )
    assert [x.amount_cents for x in flipped] == [45_000, -12_000, -1_200]


def test_b3_signed_amounts_are_left_alone_beside_a_debit_credit_column():
    text = (
        "Date,Amount,Description,Type\n"
        "2026/11/03,450.00,DEPOSIT,CREDIT\n"
        "2026/11/05,-120.00,CHECK 1043,DEBIT\n"
    )
    lines, _skipped, _reading = imports.parse_rows(
        csvfile._rows(text), {"date": 0, "description": 2, "amount": 1}, "csv"
    )
    assert [x.amount_cents for x in lines] == [45_000, -12_000]
