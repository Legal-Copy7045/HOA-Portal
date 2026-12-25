"""Fund balances before any month is closed (owner: the books show the
reserve opening at one figure, Where our money stands another).

While the books are in use the owners' figures, the cash-flow forecast's
opening and the reserve plan's starting balance all come from the books as
of today (the opening balances plus everything posted since), not closed
yet; a closed month keeps its closed positions. Without the books the
reserve plan's estimate runs only from the typed balance's own date, and the
money pages show the typed balance itself (D147)."""

from __future__ import annotations

import datetime

import pytest
from django.urls import reverse

from core import features
from core.policy import SYSTEM
from ledger import cashflow, owner_finance, reserve_plan, reserves
from ledger.books import close, coding
from ledger.tests.test_books import (  # noqa: F401
    OCT_END,
    _close_october,
    _october,
    _rules,
    w,
)

pytestmark = pytest.mark.django_db

TODAY = datetime.date(2026, 11, 30)
TYPED_ON = datetime.date(2026, 11, 28)


def _plan(board, *, cents=1250000, as_of=TYPED_ON, contribution=1056000, interest_bp=0):
    features.set_feature("reserves", True, actor=SYSTEM)
    reserve_plan.save_settings(
        starting_balance_cents=cents,
        balance_as_of=as_of,
        annual_contribution_cents=contribution,
        inflation_bp=0,
        interest_bp=interest_bp,
        horizon_years=10,
        actor=board,
    )


def _october_posted(w):  # noqa: F811
    _rules(w)
    _october(w)
    coding.apply_rules()


# --- Books in use, no month closed ---------------------------------------------------------


def test_books_in_use_no_month_closed_reads_the_books_not_the_plan(w):  # noqa: F811
    features.set_feature("books", True, actor=SYSTEM)
    _plan(w["board"])
    _october_posted(w)
    assert close.books_in_use() and close.closed_fund_positions() is None
    books = close.fund_positions(TODAY)
    # The opening balance (5,000.00) plus October's interest and transfer.
    assert books["reserve"]["cash"] == 500000 + 125 + 50000
    funds = owner_finance.fund_balances(TODAY)
    assert funds.closed is False and funds.as_of == TODAY
    assert funds.reserve == books["reserve"]["cash"]
    assert funds.operating == books["operating"]["cash"]
    assert funds.reserve != 1250000  # never the plan's typed or projected figure


def test_owners_page_and_the_forecast_agree(w):  # noqa: F811
    features.set_feature("books", True, actor=SYSTEM)
    _plan(w["board"])
    _october_posted(w)
    opening = cashflow.opening_balances(TODAY)
    funds = owner_finance.fund_balances(TODAY)
    assert (funds.operating, funds.reserve, funds.as_of, funds.closed) == (
        opening.operating,
        opening.reserve,
        opening.as_of,
        opening.closed,
    )
    assert opening.source == "books (not closed yet)"
    forecast = cashflow.build(TODAY)
    assert forecast.inputs.opening_reserve == funds.reserve
    assert "not a closed month" in forecast.notes[0]


def test_reserve_plan_starts_from_the_books_while_in_use(client, w):  # noqa: F811
    features.set_feature("books", True, actor=SYSTEM)
    _plan(w["board"])
    _october_posted(w)
    balance = reserve_plan.plan_balance()
    assert balance.source == "books"
    assert balance.cents == close.fund_positions(balance.as_of)["reserve"]["cash"]
    result, shown = reserve_plan.current_projection()
    assert result.inputs.starting_balance_cents == shown.cents == 550125
    client.force_login(w["board"])
    page = client.get(reverse("reserve_plan")).content.decode()
    assert "From the books" in page and "$5,501.25" in page
    # The typed figure is only the fallback without the books.
    assert reserve_plan.starting_balance().cents == 1250000


# --- A closed month -------------------------------------------------------------------------


def test_a_closed_month_uses_the_closed_positions(w):  # noqa: F811
    features.set_feature("books", True, actor=SYSTEM)
    _plan(w["board"])
    _close_october(w)
    end, positions = close.closed_fund_positions()
    assert end == OCT_END
    funds = owner_finance.fund_balances(TODAY)
    assert funds.closed is True and funds.as_of == OCT_END
    # Cash, as the forecast (0.53.0 full check): one measure on both sides.
    assert funds.reserve == positions["reserve"]["cash"]
    opening = cashflow.opening_balances(TODAY)
    # The forecast starts from today's books: what moved since the close counts.
    assert opening.closed is False and opening.as_of == TODAY
    assert opening.reserve == close.fund_positions(TODAY)["reserve"]["cash"]
    assert "(not a closed month)" in cashflow.build(TODAY).notes[0]


def test_the_forecast_reads_everything_at_one_moment(monkeypatch):
    """#542: a payment recorded between two reads was counted twice, or missed."""
    import contextlib

    from core import locks

    inside = []

    @contextlib.contextmanager
    def snapshot():
        inside.append(True)
        yield
        inside.clear()

    monkeypatch.setattr(locks, "one_snapshot", snapshot)
    monkeypatch.setattr(cashflow, "_build", lambda *a: list(inside))
    assert cashflow.build(TODAY) == [True] and not inside


def test_the_funds_figure_does_not_change_on_close_day(w, monkeypatch):  # noqa: F811
    """0.53.0 full check: with only bills owed and money owed to the
    association (the fund balance differs from cash), the owners' figure is
    cash before and after the first month close, as the forecast's opening."""
    positions = {
        "operating": {"cash": 48500, "balance": 48500 + 30000 - 12000},
        "reserve": {"cash": 550125, "balance": 550125 - 9000},
    }
    monkeypatch.setattr(close, "books_in_use", lambda: True)
    monkeypatch.setattr(close, "fund_positions", lambda as_of, basis=None: positions)
    monkeypatch.setattr(close, "closed_fund_positions", lambda: None)
    before = owner_finance.fund_balances(OCT_END)
    monkeypatch.setattr(close, "closed_fund_positions", lambda: (OCT_END, positions))
    after = owner_finance.fund_balances(OCT_END)
    assert (before.closed, after.closed) == (False, True)
    assert (before.operating, before.reserve) == (after.operating, after.reserve)
    assert (after.operating, after.reserve) == (48500, 550125)
    opening = cashflow.opening_balances(OCT_END)
    assert (opening.operating, opening.reserve) == (after.operating, after.reserve)


# --- No books: the plan's estimate from the typed balance's date ---------------------------


def test_no_books_a_late_balance_adds_only_the_months_after_its_date(w):  # noqa: F811
    features.set_feature("books", False, actor=SYSTEM)
    _plan(w["board"])
    assert not close.books_in_use()
    result, balance = reserve_plan.current_projection()
    assert balance.source == "typed" and balance.as_of == TYPED_ON
    first = result.rows[0]
    # Typed on Nov 28: the year row covers December only ($10,560 a year).
    assert (first.year, first.first_month, first.begin_cents) == (2026, 12, 1250000)
    assert first.contribution_cents == 88000
    assert result.rows[1].contribution_cents == 1056000
    # D147: the money pages read the typed figure itself, never the plan's
    # projection from it (labelled "typed, before the books started").
    assert cashflow.opening_balances(TODAY).reserve == 1250000
    assert owner_finance.fund_balances(TODAY).reserve == 1250000
    assert cashflow.opening_balances(datetime.date(2026, 12, 15)).reserve == 1250000


def test_no_books_balance_on_the_first_counts_that_month(w):  # noqa: F811
    features.set_feature("books", False, actor=SYSTEM)
    _plan(w["board"], as_of=datetime.date(2026, 1, 1))
    result, _balance = reserve_plan.current_projection()
    assert result.rows[0].first_month == 1 and result.rows[0].contribution_cents == 1056000
    # D147: the typed figure, not the plan's path to today.
    assert cashflow.opening_balances(TODAY).reserve == 1250000


def test_project_first_year_share_of_contribution_and_interest():
    inputs = reserves.PlanInputs(
        start_year=2026,
        starting_balance_cents=1000000,
        annual_contribution_cents=1200000,
        inflation_bp=0,
        interest_bp=1200,
        horizon_years=2,
        first_month=10,  # October to December
    )
    rows = reserves.project(inputs)
    assert (rows[0].contribution_cents, rows[0].interest_cents) == (300000, 30000)
    assert rows[0].end_cents == 1330000 == rows[1].begin_cents
    assert (rows[1].contribution_cents, rows[1].first_month) == (1200000, 1)
    assert reserves.first_month_after(datetime.date(2026, 11, 28)) == 12
    assert reserves.first_month_after(datetime.date(2026, 11, 1)) == 11
    assert reserves.first_month_after(datetime.date(2026, 12, 31)) == 13
    with pytest.raises(ValueError):
        reserves.PlanInputs(2026, 0, 0, 0, 0, 1, first_month=14)


# --- Authorization unchanged ----------------------------------------------------------------


def test_owner_sees_the_books_figure_and_others_are_refused(client, w):  # noqa: F811
    features.set_feature("books", True, actor=SYSTEM)
    features.set_feature("owner_finance_dashboard", True, actor=SYSTEM)
    _plan(w["board"])
    _october_posted(w)
    url = reverse("owner_budget")
    assert client.get(url).status_code == 302  # anonymous: sign in first
    client.force_login(w["owner"])
    page = client.get(url).content.decode()
    assert "$5,501.25" in page and "$12,500.00" not in page
    assert "not a closed month" in page
    assert 'data-testid="funds-measure"' in page and "same measure as the board" in page
    # Owners still never reach the board's reserve plan or forecast.
    assert client.get(reverse("reserve_plan")).status_code in (403, 404)
    assert client.get(reverse("cashflow")).status_code in (403, 404)


# --- Reserve surplus prompt -----------------------------------------------------------------


def test_reserve_surplus_uses_the_books_reserve_not_the_typed_balance(w):  # noqa: F811
    from django.utils import timezone

    from ledger import disbursements as disb
    from ledger.models import ReserveStudySnapshot

    features.set_feature("books", True, actor=SYSTEM)
    _plan(w["board"])  # typed $12,500.00
    _october_posted(w)  # the books' reserve: $5,501.25
    adopted = timezone.localdate() - datetime.timedelta(days=20)
    ReserveStudySnapshot.objects.create(
        adopted_by=w["board"],
        adopted_on=adopted,
        start_year=adopted.year,
        horizon_years=10,
        starting_balance_cents=1250000,
        annual_contribution_cents=0,
        inflation_bp=0,
        interest_bp=0,
        fully_funded_cents=500000,
        needed_contribution_cents=0,
        total_expense_cents=0,
        lowest_end_cents=0,
        lowest_year=adopted.year,
    )
    surplus = disb.reserve_surplus()
    assert surplus["source"] == "books"
    assert surplus["balance_cents"] == 550125 == reserve_plan.plan_balance().cents
    assert surplus["above_cents"] == 50125  # not 750000 from the typed balance
    # The books' figure is dated today; a proposal since the adoption answers it.
    assert surplus["since"] == adopted
    # Without the books, the typed balance as before.
    features.set_feature("books", False, actor=SYSTEM)
    surplus = disb.reserve_surplus()
    assert (surplus["source"], surplus["above_cents"]) == ("typed", 750000)
    assert surplus["since"] == TYPED_ON
