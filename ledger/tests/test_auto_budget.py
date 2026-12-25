"""The portal drafts next year's budget (D-AUTO-BUDGET). Fictional data only."""

from __future__ import annotations

import datetime

import pytest
from django.urls import reverse

from community.tests.factories import make_member
from ledger import auto_budget
from ledger.models import Budget
from ledger.tests import test_budget_integration_048
from ledger.tests.test_budget_integration_048 import FY
from operations.models import Contract, ExpenseCategory, Vendor
from operations.standing_specs import BUDGET
from operations.tests.standing_helpers import turn_on

pytestmark = pytest.mark.django_db
w = test_budget_integration_048.w
BEFORE, DUE = datetime.date(FY, 8, 31), datetime.date(FY, 9, 3)


def allow(w):
    board = w["board"]
    return turn_on(BUDGET, by=board[0], second=board[1], limits={"days_before": 120})


def contract(category, cents, **over):
    fields = {
        "vendor": Vendor.objects.create(name=f"Vendor {category.code} (demo)"),
        "title": "Service",
        "category": category,
        "amount_cap_cents": cents,
        "schedule": "monthly",
        "citation": "Board, demo",
        "entered_by": make_member(board=True),
        "state": "active",
        "starts_on": datetime.date(FY, 1, 1),
        **over,
    }
    return Contract.objects.create(**fields)


def lines(budget):
    return {ln.name: ln.annual_cents for ln in budget.lines.all()}


def test_it_drafts_once_on_its_day_and_never_adopts(w):
    assert auto_budget.run(DUE) is None  # off
    allow(w)
    assert auto_budget.run(BEFORE) is None
    budget = auto_budget.run(DUE)
    assert budget.fiscal_year == FY + 1 and budget.status == "draft"
    assert lines(budget)["Grounds"] == 900_000
    assert auto_budget.run(DUE) is None  # once
    assert Budget.objects.filter(fiscal_year=FY + 1).count() == 1


def test_no_line_is_below_what_its_contracts_cost(w):
    allow(w)
    contract(w["cat"], 100_000, ends_on=datetime.date(FY + 3, 12, 31))
    snow = ExpenseCategory.objects.create(code="5300", name="Snow removal")
    contract(snow, 50_000, ends_on=datetime.date(FY + 1, 3, 31))
    over = ExpenseCategory.objects.create(code="5400", name="Gone by then")
    contract(over, 50_000, ends_on=datetime.date(FY, 12, 31))
    got = lines(auto_budget.run(DUE))
    assert got["Grounds"] == 1_200_000
    assert got["Snow removal"] == 150_000 and "Gone by then" not in got


@pytest.mark.parametrize("schedule,count", [("monthly", 12), ("quarterly", 4), ("annual", 1)])
def test_a_year_that_starts_in_july_holds_each_invoice_once(w, schedule, count):
    row = contract(w["cat"], 10_000, schedule=schedule)
    year = datetime.date(FY, 8, 1), datetime.date(FY + 1, 7, 31)
    assert auto_budget._invoices(row, *year) == count
    row.starts_on = datetime.date(FY + 1, 7, 15)  # mid-month, in the year's last month
    assert auto_budget._invoices(row, *year) == 1


def test_the_board_sees_the_draft_and_others_dont(w, monkeypatch):
    allow(w)
    monkeypatch.setattr("django.utils.timezone.localdate", lambda *a, **k: DUE)
    (item,) = auto_budget.my_items(w["board"][2])
    assert item.title == f"Start the FY{FY + 1} budget"
    budget = auto_budget.run(DUE)
    (item,) = auto_budget.my_items(w["board"][2])
    assert item.url == reverse("budget_detail", args=[budget.pk])
    assert not auto_budget.my_items(w["owner"])


def test_a_year_somebody_started_is_left_alone(w):
    allow(w)
    Budget.objects.create(fiscal_year=FY + 1)
    assert auto_budget.run(DUE) is None and not auto_budget.recent()


def test_a_contract_costs_no_more_than_what_is_left_of_it(w, monkeypatch):
    monkeypatch.setattr("operations.spending.contract_spent_cents", lambda c, **k: 900_000)
    contract(w["cat"], 100_000, total_cap_cents=1_000_000)
    assert auto_budget.contract_costs(FY + 1) == {w["cat"].pk: 100_000}
