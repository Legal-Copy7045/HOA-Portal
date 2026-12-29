"""Historic budgets keyed by fund (0.53.0 full check): a budgets.csv row of
the reserve fund (reserve interest, $1,200) is not operating income. The
historic budget page shows it in its own Reserve fund group beside the
reserve fund's own actuals; the operating figures (the page's balance,
insights.budget for Finance insights and the owners' Budget page progress)
leave it out and agree with one another. Fictional data only."""

from __future__ import annotations

import pytest
from django.urls import reverse

from ledger import insights
from ledger.historic import budgets as historic_budgets
from ledger.tests import historic_helpers as h
from ledger.tests import test_historic_budgets as base
from ledger.tests.test_historic_budgets import today, w  # noqa: F401 - fixtures

pytestmark = pytest.mark.django_db


def _interest() -> str:
    """The chart account the reserve-interest row maps to."""
    plan = historic_budgets.planned(2026)
    return next(a for k, a in plan if k == historic_budgets.RESERVE_INCOME)


@pytest.fixture(autouse=True)
def reserve_interest_budget(monkeypatch):
    plain = base._tables

    def tables(*args, **kwargs):
        out = plain(*args, **kwargs)
        out["budgets"].append(
            h.budget_row(2026, None, "reserve", "income", "reserve-interest", "1200.00")
        )
        return out

    monkeypatch.setattr(base, "_tables", tables)


def test_a_reserve_fund_budget_row_is_its_own_group_not_operating(w):  # noqa: F811
    plan = historic_budgets.planned(2026)
    interest = _interest()
    assert sum(plan[(historic_budgets.RESERVE_INCOME, interest)]) == 120000
    assert not [k for k in plan if k[0] == "income" and k[1] == interest]
    report = historic_budgets.report(2026)
    row = next(r for r in report["rows"] if r["line"].name == interest)
    assert row["line"].get_kind_display() == "Reserve fund income"
    assert row["planned_total"] == 120000
    # The reserve fund's own actuals sit in the reserve group, not operating.
    done = {(k, sum(v)) for (k, _a), v in historic_budgets.actual(2026).items()}
    assert ("income", 510000) not in done and ("expense", 90000) not in done
    assert (historic_budgets.RESERVE_INCOME, 510000) in done
    assert (historic_budgets.RESERVE_EXPENSE, 90000) in done
    s = report["summary"]
    assert s["income_total"] == 0 and s["reserve_fund_income_total"] == 120000
    assert s["expense_total"] == 1200000 + 60000


@pytest.mark.usefixtures("fixed_day")
def test_operating_figures_agree_without_the_reserve_row(client, w):  # noqa: F811
    interest = _interest()
    s = historic_budgets.report(2026)["summary"]
    budget = insights.budget(2026)
    assert interest not in budget["income"]
    assert sum(sum(v) for v in budget["income"].values()) == s["income_total"]
    assert sum(sum(v) for v in budget["expense"].values()) == s["expense_total"]
    progress = insights.budget_progress(2026)
    labels = [r["label"] for kind in ("income", "expense", "reserve") for r in progress[kind]]
    assert interest not in labels
    planned_income = sum(r["annual"] for r in progress["income"])
    planned_expense = sum(r["annual"] for r in progress["expense"])
    assert (planned_income, planned_expense) == (s["income_total"], s["expense_total"])
    owner = historic_budgets.owner_summary(2026)
    assert owner["income"] == s["income_total"]
    assert interest not in [line.name for line in owner["lines"]]
    # The page shows it, in the reserve fund group.
    client.force_login(w["board"])
    page = client.get(reverse("historic_budget", args=[2026])).content.decode()
    assert interest in page and "Reserve fund income" in page
