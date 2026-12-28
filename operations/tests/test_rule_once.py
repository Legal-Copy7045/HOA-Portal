"""A bank rule never books money out a second time that the portal already recorded: expense
claims and several bills paid together (D-RULE-ONCE). Fictional data only."""

import pytest

from community.models import Person
from core.models import FeatureSetting
from core.policy import SYSTEM
from core.scoping import system_access
from ledger.bankfeeds import matching, services
from ledger.books import basis, coding, funds, statements
from ledger.books.models import Fund, GLCategory, GLEntry
from ledger.models import BankTransaction
from ledger.tests.test_settle import DAY, bill, line
from ledger.tests.test_settle import w as vendors  # noqa: F401
from operations import claim_requests as cr
from operations import reimbursements as rb
from operations import services as operations
from operations.tests.test_claim_credit import CENTS, START, TODAY, _claim, w  # noqa: F401
from operations.tests.test_claim_requests import TOTAL, _decide, _request, tools  # noqa: F401

pytestmark = pytest.mark.django_db


@pytest.fixture
def bank(w):  # noqa: F811
    for key in ("bank_feeds", "books"):
        FeatureSetting.objects.update_or_create(key=key, defaults={"enabled": True})
    with system_access("t"):
        Person.objects.filter(user=w.steve).update(display_name="Morgan Reed")
    conn = services.add_file_account(display_name="Operating", actor=w.board2)
    funds.save_account(
        conn, fund=Fund.OPERATING, is_primary=True, opening_balance_cents=0, actor=SYSTEM
    )
    category = funds.save_category(
        name="Legal", account="5500 Legal and filing fees", kind="expense", actor=SYSTEM
    )
    coding.save_rule(name="Morgan", contains="MORGAN REED", category=category, actor=w.board2)
    return conn


def _out(conn, cents, day=TODAY):
    return BankTransaction.objects.create(
        connection=conn,
        bank_id=f"out{BankTransaction.objects.count()}",
        posted_on=day,
        amount_cents=-cents,
        description="BILLPAY MORGAN REED",
        source="csv",
    )


def _spent():
    return statements.income_statement(START, TODAY, basis=basis.MODIFIED_CASH)["expense_total"]


def _run():
    coding.apply_rules()
    coding.auto_match()


def test_a_claim_paid_by_transfer_is_booked_once(w, bank):  # noqa: F811
    rb.pay_by_transfer(_claim(w), paid_on=TODAY, reference="TRF-1", actor=w.board2)
    _out(bank, CENTS)
    _run()
    assert _spent() == CENTS and matching.active_matches().count() == 1


def test_a_request_of_several_claims_is_booked_once(w, tools, bank):  # noqa: F811
    request = _request(w, tools)
    _decide(w, request)
    cr.pay_by_transfer(request, paid_on=TODAY, reference="TRF-2", cents=TOTAL, actor=w.board2)
    _out(bank, TOTAL)
    _run()
    assert _spent() == TOTAL


def test_an_approved_claim_seen_at_the_bank_first_is_booked_once(w, bank):  # noqa: F811
    claim = _claim(w)
    _out(bank, CENTS)
    _run()
    assert not GLEntry.objects.exists()
    rb.pay_by_transfer(claim, paid_on=TODAY, reference="TRF-1", actor=w.board2)
    _run()
    assert _spent() == CENTS


def test_another_amount_to_the_same_person_still_follows_the_rule(w, bank):  # noqa: F811
    rb.pay_by_transfer(_claim(w), paid_on=TODAY, reference="TRF-1", actor=w.board2)
    _out(bank, CENTS + 100)
    _run()
    assert _spent() == 2 * CENTS + 100


@pytest.mark.usefixtures("fixed_day")
def test_one_transfer_for_several_recorded_bills_is_left_for_a_person(vendors):  # noqa: F811
    for number, cents in (("B-1", 10_000), ("B-2", 20_000), ("B-3", 5_000)):
        operations.record_payment(
            bill(vendors, cents, number=number),
            paid_on=DAY,
            method="ach",
            amount_cents=cents,
            reference="",
            actor=vendors["board"],
        )
    fees = GLCategory.objects.get(key="bank_fees")
    coding.save_rule(name="lawns", contains="BRAMBLEWICK", category=fees, actor=vendors["board"])
    line(vendors, 30_000)  # the first two
    _run()
    assert not GLEntry.objects.exists()
    line(vendors, 31_000)
    _run()
    assert GLEntry.objects.count() == 1


def test_amounts_that_add_up():
    assert coding._adds_up(300, [100, 200, 500])
    assert not coding._adds_up(250, [100, 200])
    assert not coding._adds_up(100, [])
    assert coding._adds_up(10**12, [2**n for n in range(39)])  # too many to try: a person looks
