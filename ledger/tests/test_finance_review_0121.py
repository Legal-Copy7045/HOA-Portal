"""Finance review fixes, first part (owner 2026-12-16: "Yes, fix all of
them"; findings in the project's finance review, F1-F6 and F16-F17).

F1/F16 amounts between funds are due to / due from (assets and liabilities),
never fund balance; a transfer from operating pays them down. F2 the November
sweep measures the operating fund balance, less bills approved and unpaid.
F3 the reserve is its fund balance, cash beneath. F4-F6 one budget versus
actual from the books, the reserve contribution's actual is the contribution,
every income account maps to a source. F17 accounts with a job of their own
are never merged into another."""

from __future__ import annotations

import datetime

import pytest
import time_machine

from ledger import chart, money, reserve_due, year_end
from ledger import services as ledger
from ledger.books import funds, journal, statements
from ledger.books.journal import JLine
from ledger.models import AccountingSetup, IncomeSource
from ledger.models_chart import ChartAccount
from ledger.tests import test_reserve_due as rd
from ledger.tests import test_year_end_resolutions as ye
from operations.models import ExpenseCategory, Invoice, Vendor

pytestmark = pytest.mark.django_db

w, books, contribution = rd.w, rd.books, rd.contribution
NOV = ye.NOV


def _line(account, debit, credit, fund, kind, pair):
    return JLine(
        datetime.date(2027, 3, 1), "Test", "T1", account, debit, credit, "", "", fund, kind, pair
    )


# --- F1 / F16: due to and due from -----------------------------------------------------------


def test_a_cross_fund_pair_is_due_to_and_due_from_not_fund_balance():
    # A reserve special assessment owed by a home: receivable in operating,
    # income in the reserve.
    lines = [
        _line("1200 Owner receivables", 50_000, 0, "operating", "asset", 1),
        _line("4400 Special assessment income", 0, 50_000, "reserve", "income", 1),
    ]
    added = journal.with_interfund(lines)[2:]
    assert {(x.account, x.fund, x.debit, x.credit, x.kind) for x in added} == {
        (funds.DUE_TO_RESERVE_ACCOUNT, "operating", 0, 50_000, "liability"),
        (funds.DUE_FROM_OPERATING_ACCOUNT, "reserve", 50_000, 0, "asset"),
    }
    b = journal.sum_lines(lines)
    # Each fund balances by itself; the reserve's fund balance includes it.
    for fund in ("operating", "reserve"):
        assert sum(v for (f, _a), v in b.net.items() if f == fund) == 0
    assert b.total("asset", "reserve") == 50_000
    assert funds.INTERFUND_ACCOUNT not in {a for _f, a in b.net}


def test_the_reserve_owing_operating_uses_its_own_pair():
    # A surplus credited out of the reserve fund to owner receivables.
    lines = [
        _line("3100 Reserve and surplus fund", 30_000, 0, "reserve", "equity", 1),
        _line("1200 Owner receivables", 0, 30_000, "operating", "asset", 1),
    ]
    added = journal.with_interfund(lines)[2:]
    assert {(x.account, x.fund) for x in added} == {
        (funds.DUE_TO_OPERATING_ACCOUNT, "reserve"),
        (funds.DUE_FROM_RESERVE_ACCOUNT, "operating"),
    }


def test_every_between_funds_account_is_in_the_standard_chart():
    funds.ensure_default_categories()
    chart.sync()
    for label in (
        funds.DUE_TO_RESERVE_ACCOUNT,
        funds.DUE_FROM_OPERATING_ACCOUNT,
        funds.DUE_TO_OPERATING_ACCOUNT,
        funds.DUE_FROM_RESERVE_ACCOUNT,
    ):
        account = chart.resolve(label)
        assert account is not None and account.number and account.fixed, label
    assert chart.needs_number() == []


def test_a_transfer_pays_reserve_money_held_in_operating(w, books, contribution, monkeypatch):
    """Reserve money operating holds besides the contribution (a reserve
    special assessment paid into operating) is paid down by the transfer too,
    so the reserve never counts it twice (income and a transfer in)."""
    rd._sync(datetime.date(2027, 11, 5))
    real = journal.balances_as_of

    def with_levy(as_of, basis="modified_cash"):
        b = real(as_of, basis)
        net = dict(b.net)
        key = ("operating", funds.DUE_TO_RESERVE_ACCOUNT)
        net[key] = net.get(key, 0) - 300_000  # $3,000 of a reserve levy held
        return journal.Balances(net, b.kinds)

    monkeypatch.setattr(journal, "balances_as_of", with_levy)
    with time_machine.travel(NOV, tick=False):
        assert reserve_due.owed() == 200_000
        assert reserve_due.owed_in_all() == 500_000


# --- F2: the sweep measures the operating fund balance --------------------------------------


def test_the_sweep_leaves_unpaid_bills_in_operating(w, books):
    ye._target(w, 2_000_000, 400_000)
    vendor = Vendor.objects.create(name="Mower Co")
    cat = ExpenseCategory.objects.get(code="5100")
    with time_machine.travel(NOV, tick=False):
        ye._balances(books, 2_100_000, 500_000)
        before = year_end.sweep_working(2027)
        Invoice.objects.create(
            vendor=vendor,
            number="A-1",
            invoice_date=datetime.date(2027, 10, 20),
            amount_cents=169_300,
            category=cat,
            state="approved",
            fund="operating",
            entered_by=w["board"][0],
        )
        after = year_end.sweep_working(2027)
    assert ["Less bills approved but not yet paid", -169_300] in after["working"]
    moved = before["amount"] + before["credit"]
    assert after["amount"] + after["credit"] == moved - 169_300


def test_the_sweep_moves_reserve_money_held_in_operating(w, books, monkeypatch):
    """A reserve special assessment collected into operating is the
    reserve's: the sweep moves it whatever the target, it never counts as
    operating surplus, and it fills the room under the target first."""
    ye._target(w, 2_000_000, 400_000)
    with time_machine.travel(NOV, tick=False):
        ye._balances(books, 2_100_000, 500_000)
        before = year_end.sweep_working(2027)
        monkeypatch.setattr(reserve_due, "owed_in_all", lambda on=None: 300_000)
        after = year_end.sweep_working(2027)
    assert ["Operating → reserve: the reserve money held in operating", 300_000] in after["working"]
    assert after["held"] == 300_000
    # The levy counts toward the target first: the reserve still ends at the
    # target, and operating's own surplus is smaller by the levy.
    assert after["amount"] == before["amount"]
    assert after["credit"] == before["credit"] - 300_000 or before["credit"] < 300_000
    rows = {r[0]: r[1] for r in after["working"]}
    assert rows["Reserve, after the transfer"] == 2_000_000


# --- F3: the reserve is its fund balance --------------------------------------------------------


def test_the_reserve_is_its_fund_balance_with_cash_beneath(w, books, contribution):
    rd._sync(datetime.date(2027, 11, 5))
    with time_machine.travel(NOV, tick=False):
        pos = money.position()
    assert pos.reserve_held_in_operating == 200_000
    assert pos.reserve == pos.reserve_cash + 200_000
    assert pos.percent_funded(pos.reserve) == 100


def test_the_certificate_names_the_reserve_held_in_operating():
    from ledger import letters

    class F:
        reserve_cents = 1_200_000
        reserve_held_cents = 200_000
        reserve_source = "from the books"

    # Only the reserves sentence is built here: the same expression as the
    # certificate's item 5.
    text = letters._reserves_text(F)
    assert "$12,000.00" in text and "the reserve fund balance" in text
    assert "$2,000.00" in text and "until the annual transfer" in text


# --- F4 / F5 / F6: one budget versus actual -----------------------------------------------------


def test_the_contributions_actual_is_the_contribution_and_other_transfers_apart(
    w, books, contribution
):
    rd._sync(datetime.date(2027, 11, 5))
    with time_machine.travel(NOV, tick=False):
        bva = statements.budget_vs_actual(2027)
    reserve = next(r for r in bva["rows"] if r["line"].role)
    assert reserve["actual_total"] == 200_000  # ten months of $200
    assert not any(u["name"] == statements.RESERVE_OTHER for u in bva["unbudgeted"])


def test_every_page_reads_the_same_budget_versus_actual(w, books, contribution):
    from ledger.models import Budget

    budget = Budget.objects.get(fiscal_year=2027)
    rd._sync(datetime.date(2027, 11, 5))
    with time_machine.travel(NOV, tick=False):
        books_rows = statements.budget_vs_actual(2027)["rows"]
        page_rows = ledger.budget_vs_actual(budget)["rows"]
    assert [r["actual_total"] for r in page_rows] == [r["actual_total"] for r in books_rows]
    assert ledger.budget_vs_actual(budget)["from_books"] is True


def test_every_income_account_maps_to_a_source():
    funds.ensure_default_categories()
    gl = AccountingSetup.get().accounts()
    table = statements.income_accounts()
    assert gl["credit"] in table[IncomeSource.ASSESSMENTS]
    assert gl["capital_contrib"] in table[IncomeSource.CAPITAL]
    assert "4500 Interest income" in table[IncomeSource.OTHER]
    assert gl["interest"] in table[IncomeSource.OTHER]
    # Each account counts once; a fee's own line (D-FEES) is the alternative
    # to Other income for its account (budget_vs_actual reads it first).
    from ledger.models import FEE_INCOME_KEYS

    every = [a for s, accounts in table.items() if s not in FEE_INCOME_KEYS for a in accounts]
    assert len(every) == len(set(every))
    for source in FEE_INCOME_KEYS:
        assert set(table[source]) <= set(table[IncomeSource.OTHER])


# --- F17: accounts with a job of their own ------------------------------------------------------


def test_accounts_with_a_job_are_never_merged_into_another(w):
    funds.ensure_default_categories()
    chart.sync()
    assessment = chart.resolve(AccountingSetup.get().accounts()["assessment"])
    other = ChartAccount.objects.create(number="4990", name="Misc income", kind="income")
    assert chart.role_of(assessment)
    assert chart.merge_choices(assessment) == []
    with pytest.raises(chart.ChartError):
        chart.merge(assessment, other, actor=w["board"][0])
    # An ordinary account may be merged into it, never into a books' account.
    assert assessment in chart.merge_choices(other)
    transfers = chart.resolve(funds.TRANSFER_ACCOUNT)
    assert transfers not in chart.merge_choices(
        ChartAccount.objects.create(number="3990", name="Odd equity", kind="equity")
    )
