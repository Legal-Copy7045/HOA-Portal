"""Owner 2026-12-15 (D-PROPOSE-AMOUNT): a draft is modeled on a proposed
monthly amount and the reserve contribution is the rest. Tests that type an
assessment income line propose the amount that collects it."""

from __future__ import annotations


def propose_collecting(budget, income_cents: int, *, actor=None) -> int:
    """Record the proposed monthly amount per home that collects
    ``income_cents`` a year (rounded up to the cent, never below the need) on
    the draft, without balancing it: Balance to Zero then sets the lines, as
    on the page. Returns the amount."""
    from ledger import budget_prep
    from ledger.models import Budget

    homes = budget_prep.homes()
    cents = -(-income_cents // (homes * 12))
    needed = budget_prep.per_home(budget, proposed=cents)["needed_monthly_cents"]
    cents = max(cents, needed)
    Budget.objects.filter(pk=budget.pk).update(proposed_monthly_cents=cents)
    budget.refresh_from_db()
    return cents
