"""The automatic match takes a vendor check only by its number (0.62.x).

The 18-month simulation (seed 47) broke at month 13: the treasurer moved
$16,400 from the reserve account to checking on the 15th, a check for the same
$16,400 storm invoice was written on the 17th, and the daily books run matched
the reserve account's "ONLINE TRANSFER TO CHECKING" line to that check on the
amount alone, so only one side of the transfer was left to code. A vendor
check is now matched by itself only when the bank line carries its number;
a person can still match it by hand.
"""

from __future__ import annotations

import datetime

import pytest

from community.models import Role
from community.tests.factories import make_member
from core.policy import SYSTEM
from ledger.bankfeeds import matching, settle
from ledger.bankfeeds.matching import active_matches
from ledger.books import coding, funds
from ledger.books.models import Fund, GLCategory
from ledger.models import AccountingSetup, BankConnection, BankTransaction

pytestmark = pytest.mark.django_db

START = datetime.date(2026, 5, 31)
AMOUNT = 1_640_000
_SEQ = [0]


def _line(conn, day, cents, text, check_number=""):
    _SEQ[0] += 1
    return BankTransaction.objects.create(
        connection=conn,
        bank_id=f"am{_SEQ[0]}",
        posted_on=day,
        amount_cents=cents,
        description=text,
        check_number=check_number,
        source="csv",
    )


@pytest.fixture
def w():
    from operations.models import ExpenseCategory, Invoice, InvoicePayment, Vendor

    funds.ensure_default_categories()
    board = make_member(board=True)
    board2 = make_member(board=True)
    manager = make_member(roles=[Role.MANAGER])
    setup = AccountingSetup.get()
    setup.opening_cash_on = START
    setup.opening_cash_cents = 5_000_000
    setup.save()
    op = BankConnection.objects.create(provider="file", display_name="Operating", created_by=board)
    rs = BankConnection.objects.create(provider="file", display_name="Reserve", created_by=board)
    funds.save_account(
        op, fund=Fund.OPERATING, is_primary=True, opening_balance_cents=5_000_000, actor=SYSTEM
    )
    funds.save_account(rs, fund=Fund.RESERVE, opening_balance_cents=9_000_000, actor=SYSTEM)
    vendor = Vendor.objects.create(name="Pond Pros (test)", address="1 Test Rd")
    cat = ExpenseCategory.objects.create(code="5800", name="Repairs")

    def pay(cents, method, reference, on):
        inv = Invoice.objects.create(
            vendor=vendor,
            number=f"I-{reference or method}-{cents}-{on:%m%d}",
            invoice_date=on,
            amount_cents=cents,
            category=cat,
            state="paid",
            entered_by=manager,
        )
        return InvoicePayment.objects.create(
            invoice=inv,
            paid_on=on,
            method=method,
            reference=reference,
            amount_cents=cents,
            recorded_by=board,
        )

    return {"board": board, "board2": board2, "op": op, "rs": rs, "pay": pay}


def _reserve_transfer(w):
    day = datetime.date(2026, 6, 15)
    out = _line(w["rs"], day, -AMOUNT, "ONLINE TRANSFER TO CHECKING SIM")
    into = _line(w["op"], day, AMOUNT, "TRANSFER FROM SAVINGS SIM")
    return out, into


def test_a_reserve_transfer_is_not_taken_for_a_vendor_check_of_the_same_amount(w):
    out, into = _reserve_transfer(w)
    w["pay"](AMOUNT, "check", "5012", datetime.date(2026, 6, 17))
    assert coding.auto_match() == 0
    assert not active_matches().exists()
    # Both sides are left to be coded as the transfer they are.
    unhandled = {x.pk for x in coding.unhandled_lines()}
    assert {out.pk, into.pk} <= unhandled
    cat = GLCategory.objects.get(key="transfer")
    for line in (out, into):
        coding.code_line(line, cat, actor=w["board2"], memo="Reserve funds (test)")
    handled = coding.handled_line_ids()
    assert out.pk in handled and into.pk in handled


def test_a_line_a_top_up_rule_deals_with_is_left_to_it(w, monkeypatch):
    """#725: a top-up waiting for a person is not taken for a check of its amount."""
    w["pay"](AMOUNT, "check", "5012", datetime.date(2026, 6, 17))
    _line(w["op"], datetime.date(2026, 6, 24), -AMOUNT, "CHECK 5012")
    monkeypatch.setattr(settle, "OWN_MATCHERS", ("ledger.tests.test_settle.every_line",))
    assert coding.auto_match() == 0 and not active_matches().exists()


def test_the_check_is_still_matched_by_itself_when_the_line_carries_its_number(w):
    _reserve_transfer(w)
    payment = w["pay"](AMOUNT, "check", "5012", datetime.date(2026, 6, 17))
    cashed = _line(w["op"], datetime.date(2026, 6, 24), -AMOUNT, "CHECK 5012")
    assert coding.auto_match() == 1
    match = active_matches().get()
    assert match.transaction_id == cashed.pk and match.object_id == payment.pk


def test_the_check_number_field_counts_and_leading_zeros_do_not(w):
    payment = w["pay"](48_000, "check", "0777", datetime.date(2026, 6, 3))
    line = _line(w["op"], datetime.date(2026, 6, 10), -48_000, "CHECK PAID", check_number="777")
    assert coding.auto_match() == 1
    assert active_matches().get().object_id == payment.pk
    assert active_matches().get().transaction_id == line.pk


def test_another_number_in_the_line_is_not_the_check(w):
    w["pay"](48_000, "check", "5013", datetime.date(2026, 6, 3))
    _line(w["op"], datetime.date(2026, 6, 10), -48_000, "CHECK 5031")
    assert coding.auto_match() == 0


def test_a_payment_without_a_check_number_keeps_the_amount_match(w):
    # An ACH payment carries no check number; the amount and date stay enough.
    w["pay"](23_500, "ach", "", datetime.date(2026, 6, 3))
    _line(w["op"], datetime.date(2026, 6, 4), -23_500, "ACH DEBIT POND PROS")
    assert coding.auto_match() == 1


def test_a_person_can_still_match_the_check_to_a_line_without_its_number(w):
    payment = w["pay"](48_000, "check", "5014", datetime.date(2026, 6, 3))
    line = _line(w["op"], datetime.date(2026, 6, 10), -48_000, "CHECK PAID")
    assert coding.auto_match() == 0
    row = next(r for r in matching.suggestions([line]))
    assert [c.object_id for c in row["candidates"]] == [payment.pk]
    assert not matching.carries_reference(line, row["candidates"][0])
    match = matching.confirm(line, kind="payment", object_id=payment.pk, actor=w["board"])
    assert match.confirmed_by_id == w["board"].pk


# --- 0.63.0 review: the paying account and the full candidate list (BUG-001, BUG-002) ---


def test_a_check_recorded_without_its_number_is_left_for_a_person(w):
    out, _into = _reserve_transfer(w)
    payment = w["pay"](AMOUNT, "check", "", datetime.date(2026, 6, 17))
    cashed = _line(w["op"], datetime.date(2026, 6, 24), -AMOUNT, "CHECK PAID")
    assert coding.auto_match() == 0
    assert not active_matches().exists()
    assert out.pk in {x.pk for x in coding.unhandled_lines()}
    # A person can still match it.
    matching.confirm(cashed, kind="payment", object_id=payment.pk, actor=w["board"])
    assert active_matches().get().object_id == payment.pk


def test_an_ach_payment_is_not_taken_for_a_reserve_account_transfer(w):
    out = _line(w["rs"], datetime.date(2026, 6, 15), -AMOUNT, "ONLINE TRANSFER TO CHECKING SIM")
    payment = w["pay"](AMOUNT, "ach", "", datetime.date(2026, 6, 16))
    assert coding.auto_match() == 0
    assert not active_matches().exists()
    # Shown to a person, who decides (manual matching is unchanged).
    row = matching.suggestions([out])[0]
    assert [c.object_id for c in row["candidates"]] == [payment.pk]


def test_an_ach_payment_on_the_paying_account_is_still_matched(w):
    _line(w["rs"], datetime.date(2026, 6, 15), -AMOUNT, "ONLINE TRANSFER TO CHECKING SIM")
    payment = w["pay"](AMOUNT, "ach", "", datetime.date(2026, 6, 16))
    paid = _line(w["op"], datetime.date(2026, 6, 17), -AMOUNT, "ACH DEBIT POND PROS")
    assert coding.auto_match() == 1
    match = active_matches().get()
    assert (match.transaction_id, match.object_id) == (paid.pk, payment.pk)


def test_the_paying_account_is_the_primary_operating_account(w):
    assert matching.paying_connection_ids() == {w["op"].pk}


def test_an_item_fitting_two_lines_beyond_the_top_three_is_not_matched(w):
    # BUG-002: one debit's top three held two numbered checks and the ACH
    # payment, which also fits the other debit where it was cut as the 4th.
    cents = 31_500
    for n, day in (("101", 1), ("102", 2), ("103", 3)):
        w["pay"](cents, "check", n, datetime.date(2026, 6, day))
    w["pay"](cents, "ach", "", datetime.date(2026, 6, 4))
    first = _line(w["op"], datetime.date(2026, 6, 5), -cents, "DEBIT")
    second = _line(w["op"], datetime.date(2026, 6, 2), -cents, "DEBIT")
    tops = {r["line"].pk: r["candidates"] for r in matching.suggestions([first, second])}
    assert len(tops[first.pk]) == len(tops[second.pk]) == 3
    assert coding.auto_match() == 0
    assert not active_matches().exists()


def test_a_numbered_check_beyond_the_top_three_is_still_matched(w):
    # BUG-002, the other way: three closer payments of the same amount used
    # to push the check the line names out of the list.
    cents = 27_700
    for day in (8, 9, 10):
        w["pay"](cents, "ach", "", datetime.date(2026, 6, day))
    check = w["pay"](cents, "check", "6001", datetime.date(2026, 6, 1))
    line = _line(w["op"], datetime.date(2026, 6, 10), -cents, "CHECK 6001")
    assert check.pk not in [c.object_id for c in matching.suggestions([line])[0]["candidates"]]
    assert coding.auto_match() == 1
    assert active_matches().get().object_id == check.pk
    assert active_matches().get().transaction_id == line.pk
