"""How much money the association has: one answer for every page (D147).

Owner decision (2026-11-30): the books (D69-D71) are the single source for
"how much money we have", everywhere: each fund's cash in its bank accounts
(plus investments, when that feature lands: ``register_investments``), the
same figure as the month close (``ledger.books.close.fund_positions``) and
the cash-flow forecast's opening. ``position`` is that figure:

* the books in use and a month closed: each fund at the end of the last
  closed month (``source="books"``, ``closed=True``);
* the books in use and nothing closed yet: the books today (the opening
  balances plus everything posted since), not closed;
* before the books start: the typed figures, labelled "typed, before the
  books started": operating is the cash book from Accounting's typed
  opening balance (plus owner payments received and not yet deposited),
  reserve is the reserve plan's typed balance at its own date (else the
  figure typed on Letters and certificates). Never an estimate or a
  projection: the reserve plan's path is a plan, not money we have.

Readers: the board's Finance overview, the owners' Budget and money page
(``owner_finance``), Finance insights, the reserve plan's current balance
and percent funded (``reserve_plan.plan_balance``), the reserve minimum, the
dashboard money line, the meeting packet, the resale certificate and the
cash-flow forecast's opening (``cashflow.opening_balances``). Each names
its source in small text with ``Position.label``.

Association totals only: never a home, an owner or an account.
"""

from __future__ import annotations

import datetime
from collections.abc import Callable
from dataclasses import dataclass

from django.utils import timezone

from core.scoping import internal

BOOKS = "books"
TYPED = "typed"
TYPED_LABEL = "typed, before the books started"
FUNDS = ("operating", "reserve")

# Investments (certificates of deposit, treasuries) held for a fund: the
# investments feature registers one function here, ``fn(as_of) -> {fund:
# cents}``; until then every fund's investments are zero.
_INVESTMENT_SOURCES: list[Callable[[datetime.date], dict[str, int]]] = []


def register_investments(fn: Callable[[datetime.date], dict[str, int]]) -> None:
    """The hook for the investments feature: ``fn(as_of)`` returns each
    fund's investments at the end of ``as_of`` in cents."""
    if fn not in _INVESTMENT_SOURCES:
        _INVESTMENT_SOURCES.append(fn)


def _investments(as_of: datetime.date) -> dict[str, int]:
    out = dict.fromkeys(FUNDS, 0)
    for fn in _INVESTMENT_SOURCES:
        for fund, cents in (fn(as_of) or {}).items():
            out[fund] = out.get(fund, 0) + int(cents)
    return out


@dataclass(frozen=True)
class FundMoney:
    fund: str
    cash: int
    investments: int
    as_of: datetime.date | None  # a typed figure keeps its own date
    # What another fund holds for this one, net (finance review F3, owner
    # chose 2026-12-16): for the reserve, the budget contribution and any
    # reserve special assessment held in the operating account until the
    # transfer. Zero for typed figures.
    held_elsewhere: int = 0

    @property
    def total(self) -> int:
        """Cash and investments: the money in this fund's own accounts."""
        return self.cash + self.investments

    @property
    def fund_balance(self) -> int:
        return self.total + self.held_elsewhere


@dataclass(frozen=True)
class Position:
    as_of: datetime.date
    source: str  # "books" or "typed"
    closed: bool  # True: the end of the last closed month
    funds: dict[str, FundMoney]

    @property
    def operating(self) -> int:
        return self.funds["operating"].total

    @property
    def reserve(self) -> int:
        """The reserve fund balance (owner chose 2026-12-16): its cash and
        investments plus what operating holds for it until the transfer."""
        return self.funds["reserve"].fund_balance

    @property
    def reserve_cash(self) -> int:
        """The reserve's own cash and investments (shown beneath the fund
        balance; the cash-flow forecast starts from it)."""
        return self.funds["reserve"].total

    @property
    def reserve_held_in_operating(self) -> int:
        return self.funds["reserve"].held_elsewhere

    @property
    def cash(self) -> int:
        return sum(f.cash for f in self.funds.values())

    @property
    def investments(self) -> int:
        return sum(f.investments for f in self.funds.values())

    @property
    def total(self) -> int:
        return self.cash + self.investments

    @property
    def from_books(self) -> bool:
        return self.source == BOOKS

    @property
    def reserve_as_of(self) -> datetime.date:
        return self.funds["reserve"].as_of or self.as_of

    @property
    def label(self) -> str:
        """The small text under every figure: where it comes from."""
        if self.source == BOOKS:
            if self.closed:
                return f"From the books, end of {self.as_of:%B %Y} (closed)"
            return f"From the books, {_day(self.as_of)} (not a closed month)"
        reserve_on = self.funds["reserve"].as_of
        on = f"; reserve as of {_day(reserve_on)}" if reserve_on else ""
        return f"Typed, before the books started{on}"

    def percent_funded(self, fully_funded_cents: int | None) -> int | None:
        """The reserve against a fully funded balance (whole percent, down)."""
        if not fully_funded_cents:
            return None
        return max(0, self.reserve) * 100 // fully_funded_cents


def _day(d: datetime.date) -> str:
    return f"{d:%b} {d.day}, {d.year}"


def position(today: datetime.date | None = None) -> Position:
    """How much money the association has (see the module docstring).
    Worked out once per page read (``core.request_cache``): the menu, the
    tiles and the page ask for it several times."""
    from core import request_cache

    today = today or timezone.localdate()
    return request_cache.remember(f"money.position:{today.isoformat()}", lambda: _position(today))


@internal("money: the books today")
def open_position(today: datetime.date) -> Position:
    """The books today, not closed: what was posted since the last closed
    month too (the cash-flow forecast's opening)."""
    from ledger.books import close

    return _books_position(today, close.fund_positions(today), False)


def _books_position(as_of: datetime.date, positions: dict, closed: bool) -> Position:
    inv = _investments(as_of)
    funds = {
        f: FundMoney(
            f,
            positions.get(f, {}).get("cash", 0),
            inv.get(f, 0),
            as_of,
            # Operating keeps its cash figure; the reserve is its fund
            # balance with what operating holds for it (F3).
            positions.get(f, {}).get("between", 0) if f == "reserve" else 0,
        )
        for f in FUNDS
    }
    return Position(as_of, BOOKS, closed, funds)


@internal("money position")
def _position(today: datetime.date) -> Position:
    from ledger.books import close

    if close.books_in_use():
        found = close.closed_fund_positions()
        if found is not None:
            as_of, positions = found
        else:
            return open_position(today)
        return _books_position(as_of, positions, True)
    return _typed(today)


def _typed(today: datetime.date) -> Position:
    from ledger import accounting, reserve_plan

    undeposited = -sum(e.amount_cents for e in accounting.undeposited_payments())
    operating = accounting.book_balance(today) + undeposited
    reserve = reserve_plan.starting_balance()
    funds = {
        "operating": FundMoney("operating", operating, 0, today),
        "reserve": FundMoney("reserve", reserve.cents, 0, reserve.as_of),
    }
    return Position(today, TYPED, False, funds)


# --- The month's financial statements, for the packet and the resale certificate -------


@internal("money: closed statements")
def latest_closed_statements(on: datetime.date | None = None) -> dict | None:
    """The statement set of the last month closed on or before ``on`` (the
    books' own statements, D69-D71), or None while the books are not in use
    or no month is closed."""
    from ledger.books import close, periods, statements

    if not close.books_in_use():
        return None
    on = on or timezone.localdate()
    keys = sorted(k for k in periods.own_closes() if periods.month_bounds(k)[1] <= on)
    if not keys:
        return None
    return statements.statement_set(statements.period_for(month=keys[-1]), month_end=False)


def statement_paragraphs(s: dict, *, letterhead: bool = False) -> list[tuple[str, str]]:
    """The balance sheet and income statement against the budget of ``s``
    as PDF paragraphs, without anything per home (no unpaid balances by
    age): for a packet (no letterhead) or the resale certificate's
    attachment (``letterhead``: the board's report as printed, 0.89.0)."""
    from ledger.books import statements

    return statements.pdf_paragraphs(s, letterhead=letterhead, totals_only=True)


@internal("money: current budget")
def current_budget(on: datetime.date | None = None):
    """The adopted budget of the fiscal year ``on`` falls in (by date, never
    simply the newest adopted: next year's may already be adopted)."""
    from ledger.books import periods
    from ledger.models import Budget, BudgetStatus

    on = on or timezone.localdate()
    return Budget.objects.filter(
        status=BudgetStatus.ADOPTED, fiscal_year=periods.fiscal_year_of(on)
    ).first()


def budget_paragraphs(budget) -> list[tuple[str, str]]:
    """An adopted budget's lines (income, then expenses) as PDF paragraphs."""
    from core.money import format_cents
    from ledger.books.statements import _row, is_reserve_contribution

    out: list[tuple[str, str]] = [
        ("subheading", f"Operating budget: {budget}"),
        ("small", f"Adopted. Fiscal year {budget.fiscal_year}."),
        ("rowhead", _row("", "For the year")),
    ]
    lines = list(budget.lines.select_related("category"))
    aside = [ln for ln in lines if is_reserve_contribution(ln)]
    sections = [
        ("Income", [ln for ln in lines if ln.kind == "income"]),
        ("Expenses", [ln for ln in lines if ln.kind == "expense" and ln not in aside]),
    ]
    if aside:
        sections.append(("Set aside for the reserve fund", aside))
    for title, mine in sections:
        out.append(("rowhead", _row(title, "")))
        for ln in mine:
            out.append(("row", _row(f"  {ln.name}", format_cents(ln.annual_cents))))
        out.append(("row", _row(f"  Total {title.lower()}", format_cents(_sum(mine)))))
    return out


def _sum(lines) -> int:
    return sum(ln.annual_cents for ln in lines)
