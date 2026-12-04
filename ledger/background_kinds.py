"""Ledger work that runs on the worker with a progress panel
(core/background.py, owner 2026-12-04)."""

from __future__ import annotations

from core import background


@background.register(
    "ledger.budget_notice",
    label="Sending the budget notice",
    permission="budget.manage",
    waiting_for="the email service",
)
def budget_notice(run, progress):
    from ledger import services
    from ledger.models import Budget

    budget = Budget.objects.filter(pk=run.params.get("budget_id")).first()
    if budget is None:
        raise background.RunError("The budget is no longer there.")
    try:
        result = services.send_budget_notice(
            budget,
            stage=run.params.get("stage", ""),
            actor=run.requested_by,
            progress=progress,
            skip=run.done,
        )
    except services.LedgerError as exc:
        raise background.RunError(str(exc)) from exc
    words = f"Notice emailed to {result['emailed']} address(es)."
    if result["paper"]:
        words += f" {len(result['paper'])} owner(s) need a paper copy of this notice."
    return words
