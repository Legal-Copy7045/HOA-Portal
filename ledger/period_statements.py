"""Owner statements for a chosen period or year (0.55, finance review M7).

"Statement for..." on My account, on My history (former owners) and on the
board's home account page: a date range, a calendar year or a fiscal year,
as a PDF with a summary of the period (charges by kind, payments, credits,
reversals) for taxes, escrow, a refinance or a rental's books.

What each reader may see is decided by the caller, which passes the
account and the dates the reader is allowed (``clamp``):

* a current owner: their home's current account, from their ownership
  start to today;
* a former owner: their own period's account, from their start to the day
  they sold (nothing after the sale, except entries on their own dormant
  account, as My history shows);
* the board and manager (``finance.view`` / ``ledger.manage``, home fetched
  through its scoping): any of the home's accounts, any dates.

The figures come from ``ledger.services.period_statement``, the same as My
history and the statement PDFs; nothing here writes anything.
"""

from __future__ import annotations

import calendar
import datetime
from dataclasses import dataclass

from django.utils import timezone

EARLIEST = datetime.date(2000, 1, 1)


class PeriodError(ValueError):
    """A period that cannot be read or is outside what the reader may see."""


@dataclass(frozen=True)
class Period:
    start: datetime.date
    end: datetime.date  # inclusive
    label: str


def _fiscal_start_month() -> int:
    from community.models import CommunityProfile

    return CommunityProfile.get().fiscal_year_start_month or 1


def fiscal_year_bounds(year: int) -> tuple[datetime.date, datetime.date]:
    """Fiscal year ``year`` starts in its start month of calendar ``year``
    (``ledger.services.fiscal_months``) and runs twelve months."""
    month = _fiscal_start_month()
    start = datetime.date(year, month, 1)
    end_month = month - 1 or 12
    end_year = year if month == 1 else year + 1
    end = datetime.date(end_year, end_month, calendar.monthrange(end_year, end_month)[1])
    return start, end


def _year(value) -> int:
    try:
        year = int(str(value).strip())
    except (TypeError, ValueError):
        raise PeriodError("Choose a year.") from None
    if not EARLIEST.year <= year <= timezone.localdate().year + 1:
        raise PeriodError("Choose a year from the list.")
    return year


def _date(value, what: str) -> datetime.date:
    try:
        return datetime.date.fromisoformat(str(value or "").strip())
    except ValueError:
        raise PeriodError(f"Enter the {what} date.") from None


def parse(data) -> Period:
    """The period from the form: ``period`` is ``year`` (a calendar year),
    ``fiscal`` (a fiscal year) or ``range`` (``from`` and ``to``)."""
    kind = (data.get("period") or "").strip()
    if kind == "year":
        year = _year(data.get("year"))
        return Period(datetime.date(year, 1, 1), datetime.date(year, 12, 31), f"Year {year}")
    if kind == "fiscal":
        year = _year(data.get("year"))
        start, end = fiscal_year_bounds(year)
        if start.month == 1:
            return Period(start, end, f"Fiscal year {year}")
        return Period(start, end, f"Fiscal year {year} ({start:%b %Y} to {end:%b %Y})")
    if kind == "range":
        start = _date(data.get("from"), "first")
        end = _date(data.get("to"), "last")
        if end < start:
            raise PeriodError("The last date is before the first date.")
        if start < EARLIEST:
            raise PeriodError("Choose a first date from 2000 on.")
        return Period(start, end, f"{start:%b %-d, %Y} to {end:%b %-d, %Y}")
    raise PeriodError("Choose a year, a fiscal year or a date range.")


def clamp(period: Period, lo: datetime.date | None, hi: datetime.date | None) -> Period:
    """The part of ``period`` between ``lo`` and ``hi`` (inclusive), never
    after today; PeriodError when nothing of it is left."""
    today = timezone.localdate()
    hi = min(hi or today, today)
    start = max(period.start, lo) if lo else period.start
    end = min(period.end, hi)
    if end < start:
        raise PeriodError("That period is outside the time this statement can cover.")
    return Period(start, end, period.label)


def statement(lot_id: int, account_id: int, period: Period):
    """The account's entries posted in the period (inclusive) with the
    balance brought forward from before it."""
    from ledger.services import period_statement

    return period_statement(
        lot_id, period.start, period.end + datetime.timedelta(days=1), account=account_id
    )


def pdf(*, lot, account, name: str, period: Period, clipped_from: Period | None = None) -> bytes:
    """The statement PDF with the period's summary."""
    from ledger.letters import period_statement_pdf

    note = ""
    if clipped_from is not None and (
        clipped_from.start != period.start or clipped_from.end != period.end
    ):
        note = (
            f"You asked for {clipped_from.label}; this statement covers only "
            f"{period.start:%b %-d, %Y} to {period.end:%b %-d, %Y}, the part of it "
            "this account's statement can show (your ownership, and nothing after today)."
        )
    return period_statement_pdf(
        name=name,
        lot=lot,
        account_number=account.number,
        start=period.start,
        end=period.end,
        statement=statement(lot.pk, account.pk, period),
        totals=True,
        note=note,
        portal=True,
        former=not account.is_active,  # a sale planned for later has not ended it
    )


def years(first: datetime.date | None) -> list[int]:
    """Years to offer, newest first, from ``first`` (or 2000) to this year."""
    this = timezone.localdate().year
    start = max((first or EARLIEST).year, EARLIEST.year)
    return list(range(this, start - 1, -1))[:30]


def filename(account, period: Period) -> str:
    # No names in the file name.
    return f"statement-{account.number}-{period.start:%Y%m%d}-{period.end:%Y%m%d}.pdf"


def download(request, lot, account_id, *, lo, hi=None, back: str, name=None):
    """The response for "Statement for...": the caller has checked the
    reader may see this account of ``lot`` and passes the dates they may see
    (``lo``..``hi``, inclusive; None is open). A bad or out-of-range period
    goes back to ``back`` with a message. Audited like every statement
    download (no amounts or names in the audit)."""
    from django.contrib import messages
    from django.http import Http404
    from django.shortcuts import redirect

    from audit.services import record_event
    from community.models import Account
    from core.scoping import system_access
    from documents.attachments import pdf_response
    from ledger import letters

    with system_access("period statement account"):
        account = Account.objects.filter(pk=account_id, lot_id=lot.pk).first()
    if account is None:
        raise Http404
    try:
        asked = parse(request.GET)
        period = clamp(asked, lo, hi)
    except PeriodError as exc:
        messages.error(request, str(exc))
        return redirect(back)
    if name is None:
        name = letters._recipients(lot)[0] if account.is_active else ""
    record_event(
        "ledger.statement_downloaded",
        request=request,
        actor=request.user,
        target=lot,
        metadata={"lot_id": lot.pk, "period": True},
    )
    return pdf_response(
        pdf(lot=lot, account=account, name=name, period=period, clipped_from=asked),
        filename(account, period),
    )
