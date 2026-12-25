"""The portal drafts next year's budget (D-AUTO-BUDGET, owner 2026-12-24). Off until the
board turns it on (``operations.standing``).

A set number of days before the fiscal year starts (``run``, each morning) it makes the
draft a person makes with "Start next year's budget": each line the higher of this year's
budget and what was spent so far, no line below what the contracts in force will cost,
and the reserve plan's contribution. Once a year; a year that has a budget is left alone.

It stays a draft that a person can change. The portal never puts it before the board
or adopts it.
"""

from __future__ import annotations

import datetime

from django.db import transaction
from django.urls import reverse
from django.utils import timezone

from core.policy import SYSTEM, can
from core.scoping import system_access
from ledger import budget_prep
from ledger.books import periods
from ledger.models import Budget, BudgetStatus
from operations import standing, standing_acts
from operations.standing_specs import BUDGET

MOST_DAYS = 300


def check_limits(limits: dict) -> None:
    if limits["days_before"] > MOST_DAYS:
        raise standing.StandingError(f"Enter {MOST_DAYS} days or fewer.")


def _next_year(today: datetime.date) -> int:
    return periods.fiscal_year_of(today) + 1


def _due(st: standing.State, today: datetime.date) -> bool:
    start, _end = periods.year_bounds(_next_year(today))
    return today >= start - datetime.timedelta(days=st.limits["days_before"])


def _source(year: int) -> Budget | None:
    """This year's budget, when it has lines to start from."""
    budget = Budget.objects.filter(fiscal_year=year - 1).first()
    return budget if budget is not None and budget.lines.exists() else None


def contract_costs(year: int) -> dict[int, int]:
    """{expense category: cents} the contracts in force cost in fiscal ``year``: its last
    approved invoice (the most one may be, before there is any) for each period."""
    from operations.models import Contract
    from operations.spending import contract_spent_cents

    start, end = periods.year_bounds(year)
    out: dict[int, int] = {}
    for contract in Contract.objects.filter(state="active"):
        count = _invoices(contract, start, end)
        if not count:
            continue
        last = (
            contract.invoices.filter(state__in=["approved", "paid"])
            .order_by("-invoice_date", "-pk")
            .first()
        )
        each = last.amount_cents if last is not None else contract.amount_cap_cents
        cents = each * count
        if contract.total_cap_cents is not None:  # what was invoiced can't be again
            cents = min(cents, max(contract.total_cap_cents - contract_spent_cents(contract), 0))
        out[contract.category_id] = out.get(contract.category_id, 0) + cents
    return out


def _invoices(contract, start: datetime.date, end: datetime.date) -> int:
    """How many invoices the contract may have between the two days, by the months it
    covers in them (a month in part counts). Not by ``period_for``, whose years and
    quarters are the calendar's, so a year that starts in July would hold two of them."""
    from operations.models import Schedule

    first = max(start, contract.starts_on)
    last = end if contract.ends_on is None else min(end, contract.ends_on)
    if first > last:
        return 0
    months = (last.year - first.year) * 12 + last.month - first.month + 1
    each = {Schedule.MONTHLY: 1, Schedule.QUARTERLY: 3}.get(contract.schedule, 12)
    return -(-months // each)


def run(today: datetime.date | None = None) -> Budget | None:
    st = standing.in_force(BUDGET)
    if st is None:
        return None
    today = today or timezone.localdate()
    year = _next_year(today)
    source = _source(year)
    if source is None or not _due(st, today) or Budget.objects.filter(fiscal_year=year).exists():
        return None
    try:
        with transaction.atomic(), system_access("next year's budget: this year's figures"):
            if not standing_acts.record(st, f"budget:{year}"):
                return None
            return budget_prep.prepare_next(
                source, basis="higher", floors=contract_costs(year), actor=SYSTEM
            )
    except ValueError:  # somebody just started it, or the chart of accounts needs a look
        return None


# --- What people see ----------------------------------------------------------------------


def my_items(user) -> list:
    """The draft to read, until the board has it; or why there is none."""
    from core.my_items import Item

    if not can(user, "budget.adopt"):
        return []
    st = standing.shown(BUDGET)
    today = timezone.localdate()
    if st is None or not _due(st, today):
        return []
    year = _next_year(today)
    start, _end = periods.year_bounds(year)
    budget = Budget.objects.filter(fiscal_year=year).first()
    if budget is None:
        why = (
            f"The FY{year - 1} budget has no lines to start from"
            if _source(year) is None
            else "The portal tries each morning and has no draft yet"
        )
        title, url, tone = f"Start the FY{year} budget", reverse("budgets"), "warning"
        detail = f"{why}. Start it on the Budgets page"
    elif budget.status == BudgetStatus.DRAFT and standing_acts.done(BUDGET, f"budget:{year}"):
        from governance import agenda_sources

        if agenda_sources.with_the_board("budget", budget.pk):
            return []
        title, tone = f"Read the FY{year} budget the portal drafted", "info"
        url = reverse("budget_detail", args=[budget.pk])
        detail = "Change what is wrong, then put it before the board"
    else:
        return []
    return [Item("Budget", title, detail, url, tone, due=start)]


def recent() -> list[tuple]:
    out = []
    for a in standing_acts.rows(BUDGET):
        year = int(a.key.split(":")[1])
        budget = Budget.objects.filter(fiscal_year=year).first()
        url = reverse("budget_detail", args=[budget.pk]) if budget else reverse("budgets")
        out.append((a.at, f"Drafted the FY{year} budget", url))
    return out
