"""Audit actions of bad-debt write-offs (0.55.0, ledger/writeoffs.py). Ids,
counts, amounts and kinds only: never names, addresses or free text."""

from __future__ import annotations

from audit import actions


def _spec(name: str, description: str, *fields: str) -> None:
    actions.register(actions.ActionSpec(name, description, frozenset(fields)))


_spec(
    "writeoff.proposed",
    "Write-off of an owner's charges proposed",
    "write_off_id",
    "lot_id",
    "amount_cents",
    "charges",
    "reason",
)
_spec(
    "writeoff.approved",
    "Write-off approved and posted",
    "write_off_id",
    "lot_id",
    "amount_cents",
    "charges",
    "case_closed",
)
_spec("writeoff.declined", "Write-off declined", "write_off_id", "lot_id")
_spec(
    "writeoff.recovered",
    "Money recovered on written-off charges",
    "write_off_id",
    "lot_id",
    "amount_cents",
    "from_credit",
)
# What the association owes (0.55.0, ledger/payables.py).
_spec("payables.statement_exported", "Vendor statement downloaded", "vendor_id", "rows")
