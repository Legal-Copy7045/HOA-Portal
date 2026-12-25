"""Audit actions of the books and close (D69-D71), registered when the ledger
app loads. Ids, kinds, counts, dates and amounts only: never a bank
description, a name or an address."""

from audit.actions import _spec, register

SPECS = [
    # Audit export (D105)
    _spec("books.audit_export_requested", "Audit export requested", "starts_on", "ends_on"),
    _spec(
        "books.audit_export_built", "Audit export built", "files", "documents", "skipped", "days"
    ),
    _spec("books.audit_export_failed", "Audit export failed", "error"),
    _spec("books.audit_export_downloaded", "Audit export downloaded", "files", "size"),
    # Anomaly checks (D106)
    _spec("anomaly.run", "Financial anomaly checks ran", "found", "rules"),
    _spec("anomaly.decided", "Anomaly finding decided", "finding_id", "rule", "outcome"),
    # Budgets and the reserve minimum (D115)
    _spec(
        "budget.line_changed", "Budget line changed", "line_id", "kind", "annual_cents", "by_month"
    ),
    _spec("budget.line_removed", "Budget line removed", "line_id"),
    _spec("budget.balanced", "Budget balanced to zero", "how", "amount_cents"),
    # Owner 2026-12-12: today's monthly amount kept, the difference to the reserve.
    _spec(
        "budget.reserve_synced",
        "Budget assessment line and the rest of it as reserve contribution set",
        "monthly_cents",
        "assessment_cents",
        "reserve_rest_cents",
        "kept",
    ),
    _spec("budget.keep_assessment_set", "Keep today's monthly amount box changed", "keep"),
    _spec(
        "budget.assessment_proposed",
        "Proposed monthly assessment amount changed on a draft budget",
        "amount_cents",
        "before_cents",
        "paying_homes",
        "homes_before",
    ),
    _spec(
        "budget.restated",
        "Budget restated by board resolution",
        "fiscal_year",
        "version",
        "lines",
        "effective_on",
    ),
    _spec(
        "reserves.minimum_adopted",
        "Reserve target recorded",
        "amount_cents",
        "operating_minimum_cents",
    ),
    _spec(
        "reserves.contribution_from_budget",
        "Reserve contribution set from the budget",
        "fiscal_year",
        "annual_contribution_cents",
    ),
    _spec(
        "reserves.year_end_found",
        "Reserve above the minimum found at year end",
        "fiscal_year",
        "balance_cents",
        "minimum_cents",
        "excess_cents",
    ),
    _spec(
        "reserves.excess_proposed",
        "Reserve above the minimum proposed as credits",
        "fiscal_year",
        "batch_id",
    ),
    _spec("category.saved", "Expense category changed", "active"),
    _spec(
        "books.account_saved",
        "Bank account put in the books",
        "connection_id",
        "fund",
        "primary",
        "opening_set",
    ),
    # Opening balances with evidence and their corrections (D123).
    _spec(
        "books.opening_recorded",
        "Opening balance recorded",
        "connection_id",
        "opening_id",
        "evidence",
    ),
    _spec(
        "books.opening_correction_proposed",
        "Opening balance correction proposed",
        "connection_id",
        "correction_id",
        "reverses_id",
    ),
    _spec(
        "books.opening_correction_agreed",
        "Opening balance correction agreed",
        "connection_id",
        "correction_id",
    ),
    # Start the books where the history ends (owner, 2026-11-29): ids, dates
    # and counts only, never an amount.
    _spec(
        "books.started_from_history",
        "Books started where the historic import ends",
        "record_id",
        "batch_id",
        "last_month",
        "old_start",
        "new_start",
        "accounts",
        "changed",
        "request_id",
        "how",
    ),
    _spec(
        "books.start_from_history_requested",
        "Starting the books where the history ends requested",
        "request_id",
        "batch_id",
        "last_month",
        "accounts",
        "alone",
    ),
    _spec(
        "books.start_from_history_declined",
        "Starting the books where the history ends declined or withdrawn",
        "request_id",
        "how",
    ),
    # Close the history in one go (D-HISTORY-CLOSE): ids, months and counts only.
    _spec(
        "books.history_close_requested",
        "Closing the history requested",
        "request_id",
        "through",
        "months",
        "years",
        "alone",
    ),
    _spec(
        "books.history_closed",
        "History closed (outside the portal)",
        "request_id",
        "through",
        "months",
        "years",
        "how",
    ),
    _spec(
        "books.history_close_declined",
        "Closing the history declined or withdrawn",
        "request_id",
        "how",
    ),
    _spec("books.category_saved", "Books category saved", "category_id", "kind", "active"),
    _spec(
        "books.line_coded",
        "Bank line coded to a category",
        "line_id",
        "category_id",
        "rule_id",
        "correction",
    ),
    _spec("books.line_uncoded", "Bank line coding undone", "line_id", "entry_id"),
    _spec("books.rules_applied", "Coding rules applied to new bank lines", "count"),
    _spec("books.rule_saved", "Coding rule saved", "rule_id", "category_id", "sign"),
    _spec("books.rule_ended", "Coding rule ended", "rule_id"),
    _spec("books.balance_entered", "Statement balance entered", "connection_id", "as_of"),
    _spec(
        "books.exception_noted",
        "Close exception explained",
        "period",
        "check",
        "item",
        "amount_cents",
        "needs_agreement",
    ),
    _spec(
        "books.exception_agreed",
        "Close exception agreed by a second board member",
        "period",
        "check",
        "amount_cents",
    ),
    _spec("books.period_closed", "Books period closed", "period", "kind", "how"),
    _spec("books.reopen_requested", "Reopening a closed period requested", "period", "kind"),
    _spec("books.reopen_approved", "Reopening a closed period approved", "period", "kind"),
    _spec("books.reopen_declined", "Reopening a closed period declined", "period", "kind"),
    _spec("books.auto_close_ran", "Automatic close ran", "coded", "matched", "closed"),
    _spec(
        "books.statements_exported",
        "Financial statements downloaded",
        "period",
        "format",
        "closed",
        "basis",
    ),
    # Each closed month's statements filed in Documents (owner 2026-12-12).
    _spec(
        "books.statements_filed",
        "Financial statements filed in Documents",
        "period",
        "version",
        "basis",
    ),
    # The itemized accounting, 9 months actual + 3 estimated (G-03, owner 2026-12-12).
    _spec(
        "books.itemized_accounting_published",
        "Itemized accounting (9 + 3) published to owners in Documents",
        "fiscal_year",
        "version",
        "basis",
    ),
    # The accrual basis (D138)
    _spec(
        "books.invoice_accrued",
        "Approved invoice posted to the accrual books",
        "invoice_id",
        "amount_cents",
        "fund",
        "months",
        "moved",
    ),
    _spec(
        "books.invoice_accrual_reversed",
        "Invoice accrual reversed (voided or declined)",
        "invoice_id",
        "amount_cents",
        "why",
    ),
    _spec(
        "books.basis_change_proposed",
        "Change of the official reporting basis proposed",
        "fiscal_year",
        "basis",
    ),
    _spec(
        "books.basis_changed",
        "Official reporting basis changed",
        "fiscal_year",
        "basis",
        "how",
    ),
    _spec(
        "books.basis_change_declined",
        "Change of the official reporting basis declined",
        "fiscal_year",
        "basis",
        "how",
    ),
    # Adjusting journal entries and charge-backs (0.54.0): ids, amounts, dates only.
    _spec(
        "books.journal_entered",
        "Adjusting journal entry entered",
        "entry_id",
        "reverses_id",
        "lines",
        "total_cents",
        "entry_on",
    ),
    _spec(
        "books.journal_decided",
        "Adjusting journal entry approved, refused or withdrawn",
        "entry_id",
        "outcome",
        "how",
        "posted_on",
    ),
    _spec(
        "chargeback.proposed",
        "Charge-back to a home's account proposed",
        "chargeback_id",
        "lot_id",
        "amount_cents",
        "invoice_id",
    ),
    _spec(
        "chargeback.decided",
        "Charge-back approved, refused or withdrawn",
        "chargeback_id",
        "lot_id",
        "outcome",
        "how",
        "entry_id",
    ),
    # No one on a (former owner's) charged account has an email: the board
    # is told instead (0.54.0 BUG-006). Ids and counts only.
    _spec(
        "chargeback.notice_unsent",
        "Charge-back notice could not be emailed; the board was told",
        "chargeback_id",
        "lot_id",
    ),
    _spec("invoice.books_details_set", "Invoice fund and period set", "fund", "months"),
    _spec(
        "books.package_built",
        "Year-end package built",
        "fiscal_year",
        "files",
        "documents",
        "skipped",
        "automatic",
        "closed",
    ),
    _spec(
        "books.package_downloaded", "Year-end package downloaded", "fiscal_year", "files", "size"
    ),
    _spec(
        "tax.exported", "Tax worksheet or 1099 file downloaded", "year", "format", "count", "basis"
    ),
    _spec("tax.deadlines_added", "Tax and state filings put on Recurring deadlines", "count"),
    _spec(
        "accounting.quickbooks_exported",
        "QuickBooks journal downloaded",
        "start",
        "end",
        "rows",
        "basis",
    ),
]


def register_all() -> None:
    for spec in SPECS:
        register(spec)
