"""Audit actions of the financial controls (0.55.0), registered here so the
work merges cleanly. Ids, dates, amounts and counts only, never names."""

from __future__ import annotations

from audit import actions


def _spec(name: str, description: str, *fields: str) -> None:
    actions.register(actions.ActionSpec(name, description, frozenset(fields)))


_spec("signers.added", "Bank signer added", "connection_id", "person_id", "event_id", "on")
_spec("signers.removed", "Bank signer removed", "connection_id", "person_id", "event_id", "on")
_spec(
    "signers.check_signed",
    "Signers recorded on a check",
    "check_kind",
    "check_id",
    "signers",
    "two_required",
)
_spec(
    "budget.increase_vote_linked",
    "Owners' vote approving an assessment increase above the cap linked to a budget",
    "budget_id",
    "vote_id",
    "approval_id",
    "old_cents",
    "new_cents",
    "cap_bp",
)
_spec(
    "budget.increase_over_cap_refused",
    "Budget adoption refused: assessment increase above the cap without an owners' vote",
    "budget_id",
    "old_cents",
    "new_cents",
    "cap_bp",
)
