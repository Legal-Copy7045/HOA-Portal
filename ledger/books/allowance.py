"""The year-end allowance for uncollectible assessments (finance review F13,
2026-12-16).

Write-offs go straight to bad debt when the board approves them (the direct
write-off method). On the accrual basis GAAP also expects, at year end, an
allowance for the part of owner receivables that will likely not be
collected, when it is material. The portal suggests one: the balances more
than 90 days old at the fiscal year's end. The board may propose it as an
ordinary adjusting entry (``ledger.books.adjustments``: a different board
member approves it), which brings the allowance account (a contra-asset in
the operating fund) to the figure: Dr bad debt, Cr the allowance, or the
other way when the allowance falls. Nothing is posted by itself, and the
year close only reminds (a warning, never a block).
"""

from __future__ import annotations

import datetime

from django.db import transaction
from django.utils import timezone

from core.locks import lock
from core.money import format_cents
from ledger.books import funds, periods
from ledger.books.models import Fund

ACCOUNT = "1250 Allowance for uncollectible assessments"
SUGGESTED_BUCKETS = ("over_90",)


class AllowanceError(ValueError):
    """A refusal with a message safe to show."""


def _account() -> str:
    """The allowance account in the chart (added on first use)."""
    from ledger import chart

    return chart.claim(ACCOUNT, kind="asset", fund=Fund.OPERATING).label


def held(as_of: datetime.date) -> int:
    """The allowance in the books at the end of ``as_of`` (a credit balance,
    shown positive)."""
    from ledger import chart
    from ledger.books import journal

    if funds.books_start() is None:
        return 0
    b = journal.balances_as_of(as_of, "accrual")
    label = chart.canonical(ACCOUNT)
    return -sum(v for (f, a), v in b.net.items() if a == label and f == Fund.OPERATING)


def suggestion(fiscal_year: int) -> dict:
    """The suggested allowance at the year's end and what an entry would
    change: ``suggested`` (balances over 90 days), ``held`` (in the books)
    and ``change`` (suggested less held)."""
    from ledger.books import statements

    _start, end = periods.year_bounds(fiscal_year)
    aging = statements.aging_totals(end)
    by_bucket = dict(zip(aging["labels"], [c for _l, c in aging["rows"]], strict=True))
    from ledger.services import BUCKET_LABELS

    suggested = sum(by_bucket.get(BUCKET_LABELS[b], 0) for b in SUGGESTED_BUCKETS)
    now = held(end)
    return {
        "fiscal_year": fiscal_year,
        "as_of": end,
        "suggested": suggested,
        "held": now,
        "change": suggested - now,
    }


def check(fiscal_year: int):
    """The reminder (a warning) that the allowance differs from the suggested
    figure: on the close of the fiscal year's last month, while that month is
    open and the adjusting entry can still be dated the year's last day, and
    again on the year close. Once the last month is closed the entry can't be
    dated in it (D70), so the item says to record the change in the first open
    month instead and offers no proposal."""
    from ledger.books.close import Check, Item

    c = Check(
        "allowance",
        "Allowance for uncollectible assessments",
        False,
        "The allowance in the books matches the balances more than 90 days old at year end.",
        help="Optional on the accrual basis: propose the adjusting entry below (a second "
        "board member approves it), or explain why none is needed (for example the "
        "amount is not material or will be collected).",
    )
    _start, end = periods.year_bounds(fiscal_year)
    first = funds.first_month()
    if first is None or end < first:
        c.skipped = "The books had not started."
        return c
    if end >= timezone.localdate():
        c.skipped = "Checked once the fiscal year has ended."
        return c
    s = suggestion(fiscal_year)
    s["can_propose"] = not periods.is_closed(end)
    if s["change"]:
        late = (
            ""
            if s["can_propose"]
            else f". {end:%B %Y} is closed: enter the change as an adjusting entry "
            "in the first open month"
        )
        c.items.append(
            Item(
                "allowance",
                f"Suggested {format_cents(s['suggested'])} (balances over 90 days at "
                f"{end:%B %-d, %Y}); the books hold {format_cents(s['held'])}{late}",
                amount_cents=s["change"],
                show_amount=False,
                obj=s,
            )
        )
    return c


def propose(fiscal_year: int, *, actor, request=None):
    """Enter the adjusting entry that brings the allowance to the suggested
    figure, dated the year's last day (a proposal: a different board member
    approves it, ``adjustments.approve``)."""
    from core.policy import require
    from ledger.books import adjustments
    from ledger.models import AccountingSetup

    # Before anything is claimed in the chart (the allowance account).
    require(actor, "books.journal_enter")
    with transaction.atomic():
        lock("ledger_allowance", str(fiscal_year))
        return _propose(fiscal_year, adjustments, AccountingSetup, actor=actor, request=request)


def waiting(fiscal_year: int):
    """The year's allowance entry that still waits for a second board member."""
    from ledger.books import adjustments

    start = _reason_start(fiscal_year)
    return next((e for e in adjustments.pending() if e.reason.startswith(start)), None)


def _reason_start(fiscal_year: int) -> str:
    return f"Year-end allowance for uncollectible assessments, fiscal year {fiscal_year}:"


def _propose(fiscal_year, adjustments, AccountingSetup, *, actor, request):
    if waiting(fiscal_year) is not None:
        raise AllowanceError(
            "This year's allowance is already proposed and waits for a second board member: "
            "decide or withdraw that entry first."
        )
    s = suggestion(fiscal_year)
    end = s["as_of"]
    if end >= timezone.localdate():
        raise AllowanceError("The allowance is proposed after the fiscal year has ended.")
    if periods.is_closed(end):
        raise AllowanceError(
            f"{end:%B %Y} is closed, so the entry can't be dated the year's last day: "
            "enter the change as an adjusting entry in the first open month."
        )
    if not s["change"]:
        raise AllowanceError("The allowance already matches the suggested figure.")
    allowance = _account()
    bad_debt = AccountingSetup.get().accounts()["bad_debt"]
    cents = abs(s["change"])
    up = s["change"] > 0
    memo = "Allowance for uncollectible assessments"
    lines = [
        adjustments.LineInput(
            bad_debt, Fund.OPERATING, cents if up else 0, 0 if up else cents, memo
        ),
        adjustments.LineInput(
            allowance, Fund.OPERATING, 0 if up else cents, cents if up else 0, memo
        ),
    ]
    reason = (
        f"{_reason_start(fiscal_year)} "
        f"{format_cents(s['suggested'])}, the balances more than 90 days old at "
        f"{end:%B %-d, %Y} (was {format_cents(s['held'])})."
    )
    try:
        return adjustments.enter(
            entry_on=end,
            reason=reason,
            lines=lines,
            basis="accrual",
            actor=actor,
            request=request,
        )
    except adjustments.JournalError as exc:
        raise AllowanceError(str(exc)) from exc
