"""Audit actions of the chart of accounts (0.54.0), registered here so the
work merges cleanly. The account's id, number and name only (an account name
is the association's, never a person's)."""

from __future__ import annotations

from audit import actions


def _spec(name: str, description: str, *fields: str) -> None:
    actions.register(actions.ActionSpec(name, description, frozenset(fields)))


_FIELDS = ("account_id", "number", "name")
_spec("chart.account_added", "Account added to the chart of accounts", *_FIELDS, "kind")
_spec(
    "chart.account_changed",
    "Chart of accounts: account changed",
    *_FIELDS,
    "old_number",
    "old_name",
    "what",
)
_spec(
    "chart.account_merged",
    "Chart of accounts: account merged into another",
    *_FIELDS,
    "into_id",
    "into_number",
    "into_name",
)
_spec(
    "chart.grouped", "Chart of accounts grouped under the standard headings", "headings", "accounts"
)
_spec("chart.account_retired", "Chart of accounts: account retired", *_FIELDS)
_spec("chart.account_reactivated", "Chart of accounts: account brought back", *_FIELDS)
_spec(
    "budget.prepared_from_historic",
    "Next year's budget prepared from a historic budget",
    "fiscal_year",
    "source_year",
    "lines",
    "chosen",
)
_spec(
    "books.general_ledger_exported",
    "General ledger downloaded",
    "accounts",
    "lines",
    "basis",
)
