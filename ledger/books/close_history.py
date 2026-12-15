"""Close the history in one go (D-HISTORY-CLOSE, owner 2026-12-15).

The owner's words: "import all historical data, then mark each month and
year as closed in one go, or as a process, so that the books start fresh,
and historical books are for reference but also considered closed outside
of the portal."

The process is three steps, the first two already in the portal:

1. Historic data: the management company's monthly figures, imported as a
   separate, unaudited layer (D129, ``ledger.historic``);
2. Start the books where the history ends (``start_history``, two board
   members);
3. this module: every month and fiscal year from the first month of the
   history (or of the books, if earlier) through a month the board chooses
   (the last month of the history by default) is closed at once, each a
   ``PeriodClose`` with ``how=past`` ("Closed with the history (outside the
   portal)"). The month-end checks are not run for them: the history's
   books were kept and closed outside the portal. Months of the portal's own
   books inside the range are closed the same way; any open exceptions they
   had are counted on the request and in each close's summary, so nobody can
   say they were hidden.

Afterwards the usual lock holds (``periods.refuse_closed`` and the database
trigger): nothing is posted or backdated into those months, the historic
import refuses new or changed figures for them (``ledger.historic.services``)
and the books' start no longer moves (``start_history`` refuses once a month
is closed). Reopening one period is the ordinary reopen (Approval rules,
``books.reopen``). No month-end statements are filed and no year-end
package is built for these periods: their records are the history's.

Two board members (approval rule ``books.close_history``): one asks
(``HistoryCloseRequest``) and a different one confirms
(``HistoryCloseDecision``); in initial setup mode the asker completes it
alone, recorded as approved alone (D112). Everything is checked again at
confirmation.
"""

from __future__ import annotations

import datetime
from dataclasses import dataclass, field

from django.db import transaction
from django.utils import timezone

from audit.services import record_event
from core import locks
from core.policy import require
from ledger.books import funds, periods
from ledger.books.funds import BooksError
from ledger.books.models import (
    CloseHow,
    HistoryCloseDecision,
    HistoryCloseRequest,
    PeriodClose,
    PeriodKind,
)

ACTION = "books.close"  # the permission: board members who close periods
RULE = "books.close_history"  # its approval rule (D181, core.approval_rules)
URL_NAME = "books_close_history"


@dataclass
class Plan:
    history_first: datetime.date | None = None
    history_last: datetime.date | None = None
    books_first: datetime.date | None = None
    through: datetime.date | None = None
    choices: list[datetime.date] = field(default_factory=list)
    months: list[str] = field(default_factory=list)
    years: list[str] = field(default_factory=list)
    already: int = 0
    # Months of the portal's own books in the range with open exceptions.
    exceptions: dict[str, int] = field(default_factory=dict)
    missing: str = ""
    refusal: str = ""
    start_first: bool = False

    @property
    def first(self) -> datetime.date | None:
        if self.months:
            return periods.month_bounds(self.months[0])[0]
        return None

    @property
    def through_end(self) -> datetime.date | None:
        return periods.month_bounds(periods.month_key(self.through))[1] if self.through else None

    @property
    def books_months(self) -> list[str]:
        """The months in the range the portal's books cover."""
        if self.books_first is None:
            return []
        key = periods.month_key(self.books_first)
        return [m for m in self.months if m >= key]

    @property
    def offered(self) -> bool:
        return not self.missing and bool(self.months or self.years)

    @property
    def can_ask(self) -> bool:
        return self.offered and not self.refusal

    def key(self) -> str:
        """What the board saw: a change since stops the confirmation."""
        exc = ",".join(f"{k}={v}" for k, v in sorted(self.exceptions.items()))
        out = (
            f"{self.through}|{','.join(self.months[:1] + self.months[-1:])}|{len(self.months)}|"
            f"{','.join(self.years)}|{funds.books_start()}|{exc}"
        )
        return out[:300]


def _history_months() -> tuple[datetime.date | None, datetime.date | None]:
    from ledger.historic import services as historic

    months = [r.month for r in historic.current_records().values() if r.month is not None]
    if not months:
        return None, None
    return min(months), max(months)


def _last_ended_month(today: datetime.date) -> datetime.date:
    return (today.replace(day=1) - datetime.timedelta(days=1)).replace(day=1)


def _exceptions(keys: list[str]) -> dict[str, int]:
    """Open blocking exceptions of the portal's own months (counts only)."""
    from ledger.books import close as bclose

    out = {}
    for key in keys:
        try:
            ev = bclose.evaluate_month(key)
        except Exception:  # an unreadable month still closes; say so
            out[key] = -1
            continue
        if ev.blocking:
            out[key] = ev.blocking
    return out


def _years(first: datetime.date, through_end: datetime.date) -> list[str]:
    """Fiscal years that have ended by ``through_end`` and touch the range."""
    out = []
    fy = periods.fiscal_year_of(first)
    while True:
        _start, end = periods.year_bounds(fy)
        if end > through_end:
            break
        out.append(periods.year_key(fy))
        fy += 1
    return out


def plan(
    through: datetime.date | None = None, *, with_exceptions: bool = True, confirming: bool = False
) -> Plan:
    """What closing the history through ``through`` (any day of that month;
    default the last month of the history) would close now."""
    today = timezone.localdate()
    out = Plan()
    out.history_first, out.history_last = _history_months()
    out.books_first = funds.first_month()
    if out.history_first is None:
        out.missing = (
            "No historic data is imported yet: import the history on Historic data first, then "
            "close it here."
        )
        return out
    last_ended = _last_ended_month(today)
    first = out.history_first
    if out.books_first is not None and out.books_first < first:
        first = out.books_first
    if first > last_ended:
        out.missing = "The history has no month that has ended yet."
        return out
    out.choices = [periods.month_bounds(k)[0] for k in periods.months_between(first, last_ended)][
        ::-1
    ]
    default = min(out.history_last, last_ended)
    chosen = (through or default).replace(day=1)
    if chosen not in out.choices:
        raise BooksError("Choose a month between the first month of the history and last month.")
    out.through = chosen
    through_end = periods.month_bounds(periods.month_key(chosen))[1]
    standing = periods.standing_closes()
    keys = periods.months_between(first, through_end)
    out.months = [k for k in keys if k not in standing]
    out.already = len(keys) - len(out.months)
    standing_years = periods.standing_closes(PeriodKind.YEAR)
    out.years = [y for y in _years(first, through_end) if y not in standing_years]
    if with_exceptions:
        out.exceptions = _exceptions(out.books_months)
    if not out.months and not out.years:
        out.refusal = f"Every month and year through {chosen:%B %Y} is already closed."
        return out
    if not confirming and pending() is not None:
        out.refusal = "A request to close the history is already waiting for a second board member."
        return out
    from ledger.books import start_history

    try:
        start = start_history.plan()
    except Exception:  # its own page says what is wrong
        start = None
    if start is not None and start.can_confirm and start_history.pending() is None:
        # Closing a month fixes the books' start for good: do step 2 first.
        out.start_first = True
        out.refusal = (
            "The books do not start where the history ends yet, and closing a month fixes the "
            "start for good. Start the books where the history ends first."
        )
    elif start_history.pending() is not None:
        out.refusal = (
            "A request to start the books where the history ends is waiting for a second board "
            "member: decide it first."
        )
    return out


def pending() -> HistoryCloseRequest | None:
    return (
        HistoryCloseRequest.objects.filter(decision__isnull=True)
        .select_related("requested_by")
        .first()
    )


def _check(view: Plan, *, expect: str, changed_words: str) -> None:
    if view.missing:
        raise BooksError(view.missing)
    if view.refusal:
        raise BooksError(view.refusal)
    if view.key() != expect:
        raise BooksError(changed_words)


def _lock_books():
    from ledger.models import AccountingSetup

    return AccountingSetup.objects.select_for_update().get(pk=AccountingSetup.get().pk)


def ask(*, through: datetime.date, expect: str, actor, request=None) -> HistoryCloseRequest:
    """A board member asks; a different board member confirms (alone in
    initial setup mode, D112)."""
    from core import approval_rules
    from core.delayed import name, tell_board

    require(actor, ACTION)
    approval_rules.require_fresh(RULE, request, error=BooksError)
    alone = approval_rules.alone(RULE, actor, request)
    with transaction.atomic():
        _lock_books()
        if pending() is not None:
            raise BooksError("A request is already waiting for a second board member.")
        view = plan(through)
        _check(
            view,
            expect=expect,
            changed_words="The history or the books changed since this page was shown. Check "
            "the new list and ask again.",
        )
        req = HistoryCloseRequest.objects.create(
            through=view.through,
            months=view.months,
            years=view.years,
            exceptions=view.exceptions,
            plan_key=view.key(),
            requested_by=actor,
        )
        record_event(
            "books.history_close_requested",
            actor=actor,
            request=request,
            target=req,
            metadata={
                "request_id": req.pk,
                "through": f"{view.through:%Y-%m}",
                "months": len(view.months),
                "years": len(view.years),
                "with_exceptions": len(view.exceptions),
                "alone": bool(alone),
            },
        )
        if alone:
            _apply(req, view, actor=actor, request=request, how="alone")
            approval_rules.record_alone(RULE, actor, request, RULE, req, basis=alone)
        else:
            from django.urls import reverse

            tell_board(
                "Close the history: a second board member is needed",
                f"{name(actor)} asked to close {_span(view)} with the history (closed outside "
                "the portal). Another board member confirms it or declines it.",
                reverse(URL_NAME),
            )
    return req


def confirm(req: HistoryCloseRequest, *, actor, request=None) -> HistoryCloseDecision:
    """A board member who did not ask confirms; everything is checked again."""
    from core import approval_rules

    require(actor, ACTION)
    approval_rules.require_fresh(RULE, request, error=BooksError)
    alone = ""
    if req.requested_by_id == getattr(actor, "pk", None):
        alone = approval_rules.alone(RULE, actor, request, started_at=req.requested_at)
        if not alone:
            raise BooksError(
                approval_rules.refusal(
                    RULE, "Another board member must confirm a request you made."
                )
            )
    with transaction.atomic():
        _lock_books()
        # An advisory lock, not a row lock: the request is append-only.
        locks.lock(HistoryCloseRequest, req.pk)
        req = HistoryCloseRequest.objects.get(pk=req.pk)
        if HistoryCloseDecision.objects.filter(request=req).exists():
            raise BooksError("This request is already decided.")
        view = _plan_for(req)
        _check(
            view,
            expect=req.plan_key,
            changed_words="The history or the books changed since this was asked. Decline it, "
            "and ask again with the new list.",
        )
        decision = _apply(
            req, view, actor=actor, request=request, how="alone" if alone else "agreed"
        )
        if alone:
            approval_rules.record_alone(RULE, actor, request, RULE, req, basis=alone)
    return decision


def _plan_for(req: HistoryCloseRequest) -> Plan:
    """The plan again, as at confirmation (the request itself is waiting)."""
    return plan(req.through, confirming=True)


def decline(
    req: HistoryCloseRequest, *, note: str = "", actor, request=None
) -> HistoryCloseDecision:
    """Any board member declines (with a reason); the asker withdraws."""
    require(actor, ACTION)
    note = " ".join((note or "").split())[:500]
    asker = req.requested_by_id == getattr(actor, "pk", None)
    if not asker and len(note) < 3:
        raise BooksError("Say why the request is declined.")
    with transaction.atomic():
        locks.lock(HistoryCloseRequest, req.pk)
        req = HistoryCloseRequest.objects.get(pk=req.pk)
        if HistoryCloseDecision.objects.filter(request=req).exists():
            raise BooksError("This request is already decided.")
        decision = HistoryCloseDecision.objects.create(
            request=req, approved=False, note=note, decided_by=actor
        )
        record_event(
            "books.history_close_declined",
            actor=actor,
            request=request,
            target=req,
            metadata={"request_id": req.pk, "how": "withdrawn" if asker else "declined"},
        )
    return decision


def _span(view) -> str:
    months = view.months
    if not months:
        return f"{len(view.years)} fiscal year{'s' if len(view.years) != 1 else ''}"
    first = periods.month_bounds(months[0])[0]
    last = periods.month_bounds(months[-1])[0]
    n = len(months)
    return f"{n} month{'s' if n != 1 else ''} ({first:%B %Y} to {last:%B %Y})"


def _apply(req: HistoryCloseRequest, view: Plan, *, actor, request, how: str):
    """Inside the caller's transaction: one ``PeriodClose`` per month and
    year (how=past), the decision, one audit event and the board mail."""
    from django.urls import reverse

    from core.delayed import name, tell_board

    now = timezone.now()
    rows = []
    for key in view.months:
        start, end = periods.month_bounds(key)
        rows.append(
            PeriodClose(
                kind=PeriodKind.MONTH,
                period=key,
                starts_on=start,
                ends_on=end,
                how=CloseHow.PAST,
                closed_by=actor,
                closed_at=now,
                summary={
                    "history_close_request": req.pk,
                    "source": "books" if key in view.books_months else "history",
                    "exceptions": view.exceptions.get(key, 0),
                },
            )
        )
    for key in view.years:
        start, end = periods.year_bounds(int(key[2:]))
        rows.append(
            PeriodClose(
                kind=PeriodKind.YEAR,
                period=key,
                starts_on=start,
                ends_on=end,
                how=CloseHow.PAST,
                closed_by=actor,
                closed_at=now,
                summary={"history_close_request": req.pk},
            )
        )
    PeriodClose.objects.bulk_create(rows, batch_size=500)
    decision = HistoryCloseDecision.objects.create(
        request=req,
        approved=True,
        how=how,
        closed_months=len(view.months),
        closed_years=len(view.years),
        decided_by=actor,
    )
    record_event(
        "books.history_closed",
        actor=actor,
        request=request,
        target=decision,
        metadata={
            "request_id": req.pk,
            "through": f"{view.through:%Y-%m}",
            "months": len(view.months),
            "years": len(view.years),
            "with_exceptions": len(view.exceptions),
            "how": how,
        },
    )
    asked = (
        "alone, in initial setup mode"
        if how == "alone"
        else f"asked by {name(req.requested_by)}, confirmed by {name(actor)}"
    )
    lines = [
        f"The history is closed ({asked}): {_span(view)}"
        + (
            f" and {len(view.years)} fiscal year{'s' if len(view.years) != 1 else ''}"
            if view.months and view.years
            else ""
        )
        + ".",
        "",
        "They are reference only now, closed outside the portal: nothing can be posted or "
        "backdated into them and the historic import keeps their figures as they are. "
        "Reopening one follows the approval rule for reopening a closed month.",
    ]
    if view.exceptions:
        lines += [
            "",
            f"{len(view.exceptions)} month(s) of the portal's own books in the range had open "
            "exceptions; they were closed as they stood.",
        ]
    tell_board("History closed", "\n".join(lines), reverse(URL_NAME))
    return decision


def history() -> list[HistoryCloseRequest]:
    return list(
        HistoryCloseRequest.objects.filter(decision__isnull=False).select_related(
            "requested_by", "decision__decided_by"
        )[:10]
    )


def closed_range() -> tuple[datetime.date, datetime.date, int] | None:
    """(first month, last month, months) closed with the history, for the
    close page."""
    rows = [c for c in periods.standing_closes().values() if c.how == CloseHow.PAST]
    if not rows:
        return None
    return min(c.starts_on for c in rows), max(c.starts_on for c in rows), len(rows)


def board_items(user) -> list:
    """A waiting request for every other board member (core.my_items)."""
    from django.urls import reverse

    from core.my_items import Item as MyItem
    from core.policy import can

    req = pending()
    if req is None or not can(user, ACTION) or req.requested_by_id == user.pk:
        return []
    url = reverse(URL_NAME)
    return [
        MyItem(
            "Month and year close",
            "Confirm or decline closing the history",
            f"Another board member asked to close every month through {req.through:%B %Y} "
            "with the history.",
            url,
            "warning",
            action_label="Decide",
            action_url=url,
        )
    ]
