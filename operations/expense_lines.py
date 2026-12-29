"""The approver changes a bill's expense line (D-EXPENSE-LINE, owner 2026-12-24: "The
approver needs to be able to recategorise as needed").

One piece for vendor invoices and members' expense claims: ``record`` keeps who
changed it, from which line to which, and ``check`` refuses a line that can't be
used. The caller decides who may and when, and shows the budget of the new line.
"""

from __future__ import annotations

from audit.services import record_event
from operations.models import ExpenseCategory, ExpenseLineChange


def choices():
    return ExpenseCategory.objects.filter(active=True).order_by("code", "name")


def check(category_id, now_id: int, *, error) -> ExpenseCategory:
    """The active line chosen, another than ``now_id``; else ``error``."""
    line = ExpenseCategory.objects.filter(pk=category_id or 0, active=True).first()
    if line is None:
        raise error("Choose the expense line from the list.")
    if line.pk == now_id:
        raise error("It is on that expense line already.")
    return line


def record(
    *, was: ExpenseCategory, now: ExpenseCategory, invoice=None, claim=None, actor, request=None
) -> ExpenseLineChange:
    """Call it inside the transaction that makes the change."""
    row = ExpenseLineChange.objects.create(
        invoice=invoice, claim=claim, was=was, now=now, changed_by=actor
    )
    record_event(
        "expense_line.changed",
        actor=actor,
        request=request,
        target=invoice if invoice is not None else claim,
        metadata={"from_id": was.pk, "to_id": now.pk},
    )
    return row


def changes(*, invoice=None, claim=None) -> list[ExpenseLineChange]:
    """Its changes, oldest first."""
    which = {"invoice_id": invoice.pk} if invoice is not None else {"claim_id": claim.pk}
    return list(
        ExpenseLineChange.objects.filter(**which).select_related("was", "now", "changed_by")
    )
