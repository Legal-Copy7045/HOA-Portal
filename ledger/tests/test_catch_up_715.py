"""Budget figures the money check of 0.183.0 found wrong: owners' Budget and money page
(#713), the budget lines, next year's draft, the adopted amount and the November sweep
(#715). Made-up data."""

from __future__ import annotations

import datetime as dt
import itertools
from types import SimpleNamespace

import pytest
import time_machine
from django.urls import reverse

from community import services as community
from community.models import CommunityProfile, Role
from community.tests.factories import LONG_AGO, LotFactory, make_member
from core import features
from core.policy import SYSTEM
from core.scoping import system_access
from ledger import (
    budget_prep,
    budget_versions,
    dues,
    insights,
    interfund,
    reserve_due,
    reserve_minimum,
    year_end,
)
from ledger import services as ledger
from ledger.books import coding, funds, statements
from ledger.books.models import Fund, GLCategory
from ledger.models import (
    AccountingSetup,
    AssessmentRate,
    BankConnection,
    BankTransaction,
    LedgerEntry,
)
from ledger.tests.budget_helpers import propose_collecting
from operations import services as ops
from operations import spending
from operations.demo_files import attach_sample_invoice
from operations.models import ExpenseCategory

pytestmark = pytest.mark.django_db
D = dt.date
_N = itertools.count(1)


def _at(y, m, d):
    return time_machine.travel(dt.datetime(y, m, d, 16, tzinfo=dt.UTC), tick=False)


BOOKS_START = D(2026, 12, 31)
MIDMONTH = D(2027, 1, 20)


def _world(opened=BOOKS_START):
    profile = CommunityProfile.get()
    profile.fiscal_year_start_month = 1
    profile.save()
    funds.ensure_default_categories()
    board = make_member(board=True)
    lots = [LotFactory(street_address=f"{i} Hillcrest Way") for i in (1, 2)]
    owners = [make_member(since=LONG_AGO, lots=[lot]) for lot in lots]
    setup = AccountingSetup.get()
    setup.opening_cash_on, setup.opening_cash_cents = opened, 1_100_000
    setup.save()
    banks = {}
    for key, fund, cents in (("op", Fund.OPERATING, 1_100_000), ("rs", Fund.RESERVE, 2_500_000)):
        banks[key] = BankConnection.objects.create(
            provider="file", display_name=key, created_by=board
        )
        funds.save_account(
            banks[key],
            fund=fund,
            is_primary=key == "op",
            opening_balance_cents=cents,
            actor=SYSTEM,
        )
    community.set_rule(key="dues.monthly_cents", value="4000", citation="Decl. 8", actor=SYSTEM)
    return SimpleNamespace(
        board=board,
        board2=make_member(board=True),
        manager=make_member(roles=[Role.MANAGER]),
        lots=lots,
        owners=owners,
        grounds=ExpenseCategory.objects.create(code="5191", name="Grounds"),
        **banks,
    )


@pytest.fixture
def w():
    with _at(2027, 1, 1):
        yield _world()


def _adopt(w, year, *, monthly=4_000, other=0):
    """A budget with $600 of Grounds, the monthly amount and the rest to the reserve."""
    b = ledger.create_budget(fiscal_year=year, actor=w.manager)
    ledger.add_line(
        b, kind="expense", name="Grounds", annual_cents=60_000, category=w.grounds, actor=w.manager
    )
    if other:
        ledger.add_line(
            b,
            kind="income",
            name="Other income",
            annual_cents=other,
            income_source="other",
            actor=w.manager,
        )
    propose_collecting(b, monthly * 24, actor=w.manager)
    budget_versions.ensure_balanced(b, actor=w.manager)
    b.refresh_from_db()
    ledger.adopt_budget(b, actor=w.board)
    b.refresh_from_db()
    return b


def _line(conn, day, cents):
    return BankTransaction.objects.create(
        connection=conn,
        bank_id=f"cu715-{next(_N)}",
        posted_on=day,
        amount_cents=cents,
        description="LINE",
        source="csv",
    )


def _code(w, conn, day, cents, key):
    category = GLCategory.objects.get(key=key)
    return coding.code_line(_line(conn, day, cents), category, actor=w.manager, memo="made up")


def _row(rows, name):
    return next(r for r in rows if name in (r.get("label"), r.get("name")))


def _invoice(w, *, fund, cents=300_000, day=MIDMONTH, approve=True):
    inv = ops.create_invoice(
        vendor=ops.save_vendor(name="Pond Pros", address="1 Water Ln", actor=w.manager),
        number=f"P-{next(_N)}",
        invoice_date=day,
        amount_cents=cents,
        category=w.grounds,
        fund=fund,
        actor=w.manager,
    )
    attach_sample_invoice(inv, w.manager)
    ops.INVOICE.apply(inv, "submit", actor=w.manager)
    for member in (w.board, w.board2) if approve else ():
        inv.refresh_from_db()
        if inv.state != "approved":
            ops.approve(inv, actor=member, note="Over the line")
    inv.refresh_from_db()
    return inv


# --- Owners' Budget and money page (#713) -------------------------------------------------


def test_owners_see_the_other_income_received_on_its_line(client, w):
    for key in ("owner_budget", "owner_finance_dashboard"):
        features.set_feature(key, True, actor=SYSTEM)
    with _at(2027, 1, 2):
        _adopt(w, 2027, other=12_000)
        ledger.post_charge(
            lot=w.lots[0], kind="other_charge", amount_cents=10_000, description="x", actor=SYSTEM
        )
        _code(w, w.op, D(2027, 1, 2), 500, "interest_income")
    with _at(2027, 2, 3):
        client.force_login(w.owners[0])
        rows = client.get(reverse("owner_budget")).context["progress"]["income"]
        books = statements.budget_vs_actual(2027, through=D(2027, 1, 31))
    row = _row(rows, "Other income")
    assert (row["actual"], row["status"]) == (10_500, "On track for the time of year")
    assert row["actual"] == _row(books["rows"], "Other income")["actual_total"]
    assert [r["label"] for r in rows if not r["in_budget"]] == []  # nothing listed twice


def test_owners_see_the_contribution_and_the_sweep_apart(client, w):
    for key in ("owner_budget", "owner_finance_dashboard"):
        features.set_feature(key, True, actor=SYSTEM)
    with _at(2027, 1, 2):
        _adopt(w, 2027)
    with _at(2027, 11, 6):
        for conn, cents in ((w.op, -700_000), (w.rs, 700_000)):
            _code(w, conn, D(2027, 11, 6), cents, "transfer")
    with _at(2027, 12, 2):
        reserve_due.sync()
        books = statements.budget_vs_actual(2027, through=D(2027, 11, 30))
        contribution = next(r for r in books["rows"] if r["line"].role)["actual_total"]
        client.force_login(w.owners[0])
        page = client.get(reverse("owner_budget"))
    (line,) = page.context["progress"]["reserve"]
    assert line["actual"] == contribution > 0
    group = next(g for g in page.context["progress"]["groups"] if g["key"] == "reserve")
    other = _row(group["rows"], statements.RESERVE_OTHER)
    assert (other["actual"], other["in_budget"]) == (700_000 - contribution, False)
    assert statements.RESERVE_OTHER in page.content.decode()


@pytest.mark.usefixtures("fixed_day")
def test_the_surplus_counts_the_sweep_also_with_months_from_the_ledger_only(db):
    """The books start in April and nothing was imported for the months before."""
    with _at(2027, 1, 2):
        w = _world(opened=D(2027, 3, 31))
        _adopt(w, 2027)
    with _at(2027, 11, 6):
        for conn, cents in ((w.op, -700_000), (w.rs, 700_000)):
            _code(w, conn, D(2027, 11, 6), cents, "transfer")
    with _at(2027, 12, 2):
        reserve_due.sync()
        progress = insights.budget_progress(2027)
        assert progress["ledger_months"] and progress["other_transfers"] > 0
        ctx = insights.align_with_progress(insights.owner_view(), progress)
    totals = progress["totals"]
    moved = totals["reserve"]["actual"] + progress["other_transfers"]
    assert ctx["working"]["to_reserve"] == moved
    assert ctx["surplus"] == totals["income"]["actual"] - totals["expense"]["actual"] - moved


# --- What the reserve pays (#715) ---------------------------------------------------------


@pytest.mark.usefixtures("fixed_day")
def test_a_bill_the_reserve_pays_uses_nothing_of_the_operating_budget(client, w):
    with _at(2027, 1, 2):
        budget = _adopt(w, 2027)
    with _at(2027, 1, 20):
        waiting = _invoice(w, fund="reserve", approve=False)
        assert spending.budget_view(waiting)["found"] is False
        assert not [x for x in spending.approval_view(waiting)["warnings"] if "udget" in str(x)]
        client.force_login(w.board)
        page = client.get(reverse("invoice_detail", args=[waiting.pk])).content.decode()
        assert "uses nothing of the operating budget" in page
        ops.approve(waiting, actor=w.board, note="Paid by the reserve")
        ops.approve(waiting, actor=w.board2, note="Paid by the reserve")
        # Another bill, of the operating fund: the reserve's is not in what is spent.
        own = _invoice(w, fund="operating", cents=2_000)
        view = spending.budget_view(own)
        assert (view["spent_cents"], view["left_cents"]) == (0, 58_000)
    with _at(2027, 2, 3):
        books = statements.budget_vs_actual(2027, through=D(2027, 1, 31))
        shown = _row(insights.budget_progress(2027)["expense"], "Grounds")
        assert _row(books["rows"], "Grounds")["actual_total"] == shown["actual"] == 2_000
        apart = _row(books["unbudgeted"], "5191 Grounds (reserve fund)")
        assert (apart["kind"], apart["actual_total"]) == ("expense", 300_000)
        assert ledger.budget_position(w.grounds.pk, D(2027, 1, 25))["spent_cents"] == 2_000
        assert budget.pk


# --- Next year's draft (#715) -------------------------------------------------------------


def test_a_draft_from_actuals_says_which_months_it_covers(client, w):
    with _at(2027, 1, 2):
        budget = _adopt(w, 2027)
        assert "So far" not in budget.notes
    for month in range(1, 11):
        with _at(2027, month, 15):
            _code(w, w.op, D(2027, month, 15), -5_000, "bank_fees")
    with _at(2027, 11, 5):
        _invoice(w, fund="reserve", day=D(2027, 11, 4))
        draft = budget_prep.prepare_next(budget, basis="actual", actor=w.board)
        client.force_login(w.board)
        page = client.get(reverse("budget_detail", args=[draft.pk])).content.decode()
        assert "so far cover January 1 to November 5, 2027" in page
    assert "so far cover January 1 to November 5, 2027, not twelve months" in draft.notes
    lines = {x.name: x.annual_cents for x in draft.lines.all()}
    assert next(v for k, v in lines.items() if "ank" in k) == 50_000
    assert 300_000 not in lines.values()  # the reserve's bill is no operating line


@pytest.mark.usefixtures("fixed_day")
def test_a_draft_from_the_budget_or_a_whole_year_needs_no_such_note(w):
    with _at(2027, 1, 2):
        budget = _adopt(w, 2027)
    with _at(2027, 11, 5):
        assert "so far" not in budget_prep.prepare_next(budget, basis="budget", actor=w.board).notes
        assert budget_prep.actuals_so_far(2027) == "January 1 to November 5, 2027"
    with _at(2028, 1, 5):
        assert budget_prep.actuals_so_far(2027) == ""


@pytest.mark.usefixtures("fixed_day")
def test_the_first_year_counts_from_the_day_the_books_start(db):
    with _at(2027, 4, 1):
        w = _world(opened=D(2027, 3, 31))
    with _at(2027, 11, 5):
        assert budget_prep.actuals_so_far(2027) == "April 1 to November 5, 2027"
        # A bill from before the books started is counted in the draft too.
        _invoice(w, fund="operating", cents=2_000, day=D(2027, 2, 10))
        assert budget_prep.actuals_so_far(2027) == "February 1 to November 5, 2027"


# --- The adopted monthly amount (#715) ----------------------------------------------------


def test_an_adopted_amount_holds_when_this_year_is_raised_later(w):
    with _at(2027, 1, 2):
        this_year = _adopt(w, 2027)
    with _at(2027, 11, 5):
        next_year = _adopt(w, 2028)
        rate = AssessmentRate.objects.get(budget=next_year)
        assert (rate.amount_cents, rate.effective_month) == (4_000, D(2028, 1, 1))
        assert dues.next_change() is None  # the same amount is no change to announce
    with _at(2027, 11, 20):
        budget_versions.restate(
            this_year,
            annual={},
            resolution_ref="R-9",
            effective_on=D(2027, 12, 1),
            reason="Storm",
            monthly_cents=6_000,
            actor=w.board,
        )
        assert (dues.amount_for(2027, 12), dues.amount_for(2028, 1)) == (6_000, 4_000)
    with _at(2027, 12, 2):
        assert dues.next_change()["amount_cents"] == 4_000  # back down in January
    with _at(2028, 1, 1):
        ledger.post_monthly_assessments(year=2028, month=1, actor=SYSTEM)
        with system_access("test"):
            posted = LedgerEntry.objects.filter(period="2028-01", kind="assessment")
            assert {e.amount_cents for e in posted} == {4_000}


def test_a_budget_adopted_in_its_own_year_at_the_same_amount_schedules_nothing(w):
    with _at(2027, 3, 5):
        budget = _adopt(w, 2027)
        assert not AssessmentRate.objects.filter(budget=budget).exists()


# --- The November sweep (#715) ------------------------------------------------------------


def _lend(w, day, cents):
    loan = interfund.propose(
        lender_fund="reserve",
        borrower_fund="operating",
        principal_cents=cents,
        purpose="storm",
        resolution="R-1",
        schedule=[(D(2028, 6, 1), cents)],
        actor=w.board,
    )
    interfund.approve(loan, actor=w.board2)
    interfund.record_movement(
        loan,
        kind="advance",
        lender_line_id=_line(w.rs, day, -cents).pk,
        borrower_line_id=_line(w.op, day, cents).pk,
        actor=w.board,
    )


@pytest.mark.parametrize("target", [1_500_000, 2_500_000])
@pytest.mark.parametrize("borrowed", [0, 1_000_000])
def test_the_sweep_gives_owners_the_same_with_and_without_a_loan(w, borrowed, target):
    """$11,000 of operating money and a $4,000 minimum leave $7,000 for owners. The loan
    counts toward the reserve's target ($25,000 in it), so its repayment never overfills it."""
    with _at(2027, 10, 1):
        reserve_minimum.adopt(
            amount_cents=target,
            operating_minimum_cents=400_000,
            resolution_ref="R-2",
            effective_on=D(2027, 1, 1),
            actor=w.board,
        )
        if borrowed:
            _lend(w, D(2027, 10, 1), borrowed)
    with _at(2027, 11, 5):
        work = year_end.sweep_working(2027)
    assert (work["amount"], work["credit"]) == (0, 700_000)
    rows = {r[0]: r[1] for r in work["working"]}
    assert rows.get("Less money borrowed from the reserve, not repaid yet", 0) == -borrowed
    assert rows.get("Plus money lent to operating, not repaid yet", 0) == borrowed


def test_a_loan_keeps_none_of_the_reserves_own_money_in_operating(w, monkeypatch):
    """$21,000 in the bank, $10,000 of it borrowed; $16,000 held for the reserve all moves."""
    with _at(2027, 10, 1):
        reserve_minimum.adopt(
            amount_cents=9_000_000,
            operating_minimum_cents=400_000,
            resolution_ref="R-2",
            effective_on=D(2027, 1, 1),
            actor=w.board,
        )
        _lend(w, D(2027, 10, 1), 1_000_000)
    monkeypatch.setattr(reserve_due, "owed_in_all", lambda on: 1_600_000)
    monkeypatch.setattr(reserve_due, "owed", lambda on: 600_000)
    with _at(2027, 11, 5):
        work = year_end.sweep_working(2027)
    assert (work["amount"], work["credit"]) == (1_600_000, 0)
    assert not [row for row in work["working"] if "still" in row[0]]
