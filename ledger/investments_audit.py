"""Audit actions of investments (0.54.0), registered here so the work merges
cleanly. Ids, kinds, funds and amounts only: never an institution's account
digits, never a person."""

from __future__ import annotations

from audit import actions


def _spec(name: str, description: str, *fields: str) -> None:
    actions.register(actions.ActionSpec(name, description, frozenset(fields)))


_spec(
    "investments.purchase_recorded",
    "Investment purchase recorded",
    "investment_id",
    "kind",
    "fund",
    "amount_cents",
    "needs_second",
)
_spec(
    "investments.purchase_approved",
    "Investment purchase approved",
    "investment_id",
    "fund",
    "amount_cents",
    "alone",
)
_spec(
    "investments.purchase_declined",
    "Investment purchase declined",
    "investment_id",
    "fund",
    "amount_cents",
)
_spec(
    "investments.event_recorded",
    "Investment interest, redemption or rollover recorded",
    "investment_id",
    "event_id",
    "kind",
    "amount_cents",
    "interest_cents",
)
_spec(
    "investments.line_linked",
    "Investment linked to the bank line where its money moved",
    "investment_id",
    "event_id",
    "transaction_id",
)
_spec(
    "investments.event_reversed",
    "Investment event reversed",
    "investment_id",
    "event_id",
    "reversal_id",
    "kind",
)
