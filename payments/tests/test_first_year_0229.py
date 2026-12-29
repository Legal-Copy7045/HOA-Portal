"""0.229.0: the first year, when the portal's first charge is April 1 (D-FIRST-YEAR-BUDGET),
and the late fee of a month skipped after a special assessment installment was paid together
with another charge (#830). Fictional data only."""

import contextlib
import datetime
from zoneinfo import ZoneInfo

import pytest
import time_machine

from community import services as community
from community.models import Lot
from community.tests.factories import make_member
from core.models import FeatureSetting
from core.policy import SYSTEM
from core.scoping import system_access
from ledger import (
    budget_versions,
    finance_overview,
    go_live,
    insights,
    late_fee_auto,
    owner_finance,
    special_assessments,
)
from ledger import services as ledger
from ledger.models import BankConnection, LedgerEntry
from operations.models import ExpenseCategory
from operations.standing_specs import LATE_FEES
from operations.tests.standing_helpers import turn_on

FIXED_DAY = datetime.date(2027, 1, 20)
pytestmark = [pytest.mark.django_db, pytest.mark.usefixtures("fixed_day")]
D = datetime.date
DUES = 9500


@contextlib.contextmanager
def at(m, d, hour=13):
    when = datetime.datetime(2027, m, d, hour, tzinfo=ZoneInfo("America/New_York"))
    with time_machine.travel(when, tick=True):
        yield


def _rules(**values):
    for key, value in values.items():
        community.set_rule(
            key=key.replace("__", "."), value=str(value), citation="Resolution 1", actor=SYSTEM
        )


def _start(**extra):
    _rules(
        golive__first_charge_on="2027-04-01",
        golive__no_opening_balances="true",
        dues__monthly_cents=DUES,
        dues__due_day=1,
        dues__auto_post="true",
        **extra,
    )


def _budget(w, *, books: bool) -> int:
    """A balanced 2027 budget of all homes' dues, spent on one category; the homes."""
    board = w["board"]
    with system_access("t"):
        homes = Lot.objects.count()
    year = homes * 12 * DUES
    if books:
        from ledger.bankfeeds import services as bank
        from ledger.books import funds
        from ledger.books.models import Fund
        from ledger.models import AccountingSetup

        FeatureSetting.objects.get_or_create(key="bank_feeds", defaults={"enabled": True})
        funds.ensure_default_categories()
        setup = AccountingSetup.get()
        setup.opening_cash_on = D(2027, 3, 31)
        setup.save()
        account = bank.add_file_account(display_name="Operating", actor=board)
        funds.save_account(
            account,
            fund=Fund.OPERATING,
            is_primary=True,
            opening_balance_cents=1_000_000,
            actor=SYSTEM,
        )
    category = ExpenseCategory.objects.get_or_create(code="5200", defaults={"name": "Grounds"})[0]
    budget = ledger.create_budget(fiscal_year=2027, actor=board)
    ledger.add_line(
        budget, kind="expense", name="Grounds", annual_cents=year, category=category, actor=board
    )
    ledger.add_line(
        budget,
        kind="income",
        name="Assessments",
        annual_cents=year,
        income_source="assessments",
        actor=board,
    )
    assert budget_versions.summary(budget)["balanced"]
    ledger.adopt_budget(budget, actor=board)
    return homes


def _rows(progress) -> dict:
    return {r["label"]: r for g in progress["groups"] for r in g["rows"]}


@pytest.mark.parametrize("books", [True, False], ids=["books", "ledger-only"])
def test_the_first_years_budget_so_far_starts_with_the_portals_first_charge(client, w, books):
    with at(1, 22):
        _start()
        homes = _budget(w, books=books)
    for m in (4, 5, 6):
        with at(m, 1):
            ledger.post_monthly_assessments(year=2027, month=m, actor=SYSTEM)
    with at(7, 15):
        progress = insights.budget_progress(2027)
        row = _rows(progress)["Assessments"]
        assert row["actual"] == row["budget_ytd"] == 3 * homes * DUES
        assert row["annual"] == 12 * homes * DUES  # the year's budget stays the whole year's
        assert not progress["full_year"]
        assert D(2027, 4, 1) in [c["day"] for c in progress["counted_from"]]
        line = next(x for x in owner_finance.budget_vs_actual_ytd().lines if x.kind == "income")
        assert line.budget_ytd == line.actual_ytd == 3 * homes * DUES
        client.force_login(w["owner"])
        page = client.get("/finance/budget/").content.decode()
        if "progress-counted-from" in page:
            assert "begin in April 2027" in page


def test_before_the_first_charge_nothing_is_compared(w):
    with at(1, 22):
        _start()
        _budget(w, books=False)
    with at(3, 15):
        progress = insights.budget_progress(2027)
        assert _rows(progress)["Assessments"]["budget_ytd"] == 0
        assert [c["day"] for c in progress["counted_from"]] == [None]


def test_without_a_first_charge_date_every_month_counts(w):
    with at(1, 22):
        _rules(dues__monthly_cents=DUES, dues__due_day=1)
        homes = _budget(w, books=False)
    with at(3, 15):
        progress = insights.budget_progress(2027)
        assert _rows(progress)["Assessments"]["budget_ytd"] == 2 * homes * DUES
        assert progress["counted_from"] == []


@pytest.mark.parametrize(
    ("first", "with_figures", "left_out"),
    [
        (None, (), 0),
        (D(2027, 4, 1), (), 3),
        (D(2027, 4, 15), (), 3),
        (D(2027, 4, 1), (1,), 1),
        (D(2027, 4, 1), (0,), 0),
        (D(2026, 4, 1), (), 0),
    ],
    ids=["no-date", "april", "mid-april", "february-has-figures", "january-has", "last-year"],
)
def test_which_months_are_left_out(first, with_figures, left_out):
    months = [D(2027, m, 1) for m in range(1, 7)]
    assert go_live.months_not_kept(months, first, lambda i: i not in with_figures) == left_out


def test_the_finance_overview_says_from_when_it_compares():
    progress = {
        "through": D(2027, 6, 1),
        "counted_from": [
            {"what": "money in", "day": D(2027, 4, 1)},
            {"what": "money out", "day": None},
        ],
    }
    words = finance_overview._compared_from(progress["counted_from"])
    assert "For money in it is compared from April 2027" in words
    assert "no figures for money out yet" in words


# --- The late fee after an installment ------------------------------------------------------


def _day(m, d, board):
    with at(m, d, 5):
        special_assessments.post_due()
        if d == 1:
            ledger.post_monthly_assessments(year=2027, month=m, actor=SYSTEM)
    with at(m, d, 11):
        BankConnection.objects.update(last_synced_at=datetime.datetime.now(datetime.UTC))
        late_fee_auto.run()


@pytest.mark.parametrize("levy", [True, False], ids=["installment", "no-installment"])
def test_an_installment_paid_with_a_fine_is_not_dues_paid_ahead(w, levy):
    """April and all of May are paid; June to August are not: three late fees either way."""
    lot, board = w["other_lot"], w["board"]
    with at(1, 20):
        _start(
            late_fee__cents=2500,
            late_fee__grace_days=15,
            special_assessment__late_fees="true",
            golive__grace_start="2027-02-01",
            golive__grace_end="2027-03-31",
            golive__grace_all_charges="true",
        )
        second = make_member(board=True)
        limits = {"fee_cents": 2500, "homes": 40, "bank_days": 3}
        turn_on(LATE_FEES, by=board, second=second, limits=limits, days=1)
        if not BankConnection.objects.exists():
            BankConnection.objects.create(provider="file", display_name="Op", created_by=board)
        with system_access("t"):
            old = list(LedgerEntry.objects.filter(kind="other_charge", lot=lot))
        for entry in old:
            ledger.reverse_entry(entry, reason="not owed", actor=second)
    if levy:
        with at(4, 1, 15):
            special_assessments.levy(
                title="Pond dam repair",
                purpose="Dam",
                total_cents=2 * 30_000,
                due_dates=[D(2027, 5, 10)],
                resolution_ref="R-7",
                actor=board,
            )

    def pay_all(m, d):
        cents = ledger.balance(lot.pk)
        ledger.record_payment(
            lot=lot, amount_cents=cents, received_on=D(2027, m, d), reference=f"{m}{d}", actor=board
        )
        return cents

    for m in (4, 5, 6, 7, 8):
        for d in (1, 10, 17, 18):
            _day(m, d, board)
            with at(m, d):
                if (m, d) == (4, 1):
                    pay_all(m, d)
                if (m, d) == (5, 10):
                    ledger.post_charge(
                        lot=lot,
                        kind="other_charge",
                        amount_cents=3500,
                        description="Mailbox repair charged back",
                        actor=SYSTEM,
                    )
                    assert pay_all(m, d) == DUES + 3500 + (30_000 if levy else 0)
    with system_access("t"):
        fees = LedgerEntry.objects.filter(lot=lot, kind="late_fee").order_by("id")
        assert [e.period for e in fees] == ["2027-06", "2027-07", "2027-08"]


def test_one_figure_in_march_never_brings_january_back(w):
    """The board's and the owners' comparison: the month of the first figure on counts."""
    from ledger.books import funds
    from ledger.books.statements import _budget_account
    from ledger.models import AccountingSetup, BudgetLine

    with at(1, 22):
        _start()
        homes = _budget(w, books=True)
        real = insights.live_total
        line = BudgetLine.objects.get(name="Grounds")
        grounds = _budget_account(line, AccountingSetup.get().accounts())

        def march_only(first, last):
            month = real(first, last)
            if month is not None:
                month.expense_op.clear()
                if first <= D(2027, 3, 1) <= last:
                    month.expense_op[grounds] = 500
            return month

    setup_day = D(2026, 12, 31)
    AccountingSetup.objects.update(opening_cash_on=setup_day)
    assert funds.books_start() == setup_day
    with at(5, 15), pytest.MonkeyPatch.context() as patch:
        patch.setattr(insights, "live_total", march_only)
        row = _rows(insights.budget_progress(2027))["Grounds"]
    assert row["budget_ytd"] == 2 * homes * DUES  # March and April, not January or February


def test_the_boards_table_leaves_the_same_months_out(w):
    with at(1, 22):
        _start()
        homes = _budget(w, books=False)
    blank = [insights.Month(D(2027, m, 1), insights.LIVE) for m in range(1, 7)]
    blank[4].income_op["Assessments"] = 1
    (row,) = insights._category_rows(
        blank, {"income": {"Assessments": [homes * DUES] * 12}}, 6, "income", "income_op"
    )
    assert row["budget_ytd"] == 3 * homes * DUES and row["annual"] == 12 * homes * DUES


@pytest.mark.parametrize("day", [(2027, 1, 10), (2027, 3, 10), (2028, 2, 10)])
def test_the_money_part_opens_with_nothing_kept_before_the_first_charge(w, day):
    """January 2027 shows all of 2026, a year wholly before the first charge."""
    with at(1, 10):
        _start()
        homes = _budget(w, books=False)
    plan = {"income": {}, "expense": {"Landscaping": [100_00] * 12}}
    months = [insights.Month(D(2027, m, 1), insights.LIVE) for m in range(1, 13)]
    (row,) = insights._category_rows(months[:3], plan, 3, "expense", "expense_op")
    assert homes and (row["budget_ytd"], row["start"]) == (0, 3)
    assert "left out of the budget so far" in insights.left_out_note([{"rows": [row]}])
    assert insights.left_out_note([{"rows": [{"start": 0}]}]) == ""
    shown = insights.owner_view(D(*day))
    assert shown["fiscal_year"] <= day[0]
    insights.board_view(D(*day))
