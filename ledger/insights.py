"""Finance insights (D130): "Where our money stands" for owners and the board's
insights page, from one month-by-month series.

``months(first, last)`` merges the two sources by month and labels each:
before go-live (the first month of the portal's books, ``funds.first_month``)
the historic layer (D129, unaudited, from management company reports); from
go-live the live books (``ledger.books.journal``). Association totals only:
the owners' figures never name or count a single home's money beyond "homes
paid up of the total".

Every month carries its reporting basis (D139): a historic month the basis
its package stated (accrual, modified cash, or "not stated" for format v1),
a live month the portal books' basis (``portal_basis``). Wherever historic
figures sit next to the portal's, the pages show the basis of each side and
say so when they differ: bases are never mixed silently.

All amounts are integer cents; every figure is a sum of the underlying rows
(tests check it). Read-only: nothing here writes, except the board's one-off
flag (``set_one_off``).
"""

from __future__ import annotations

import datetime
import re
from collections import defaultdict
from dataclasses import dataclass, field

from django.db import transaction
from django.utils import timezone

from audit.services import record_event
from core.policy import SYSTEM, require
from core.scoping import system_access
from ledger.historic import package as pk
from ledger.historic.models import UNAUDITED, InsightAccountFlag

HISTORIC, LIVE = "historic", "live"
SOURCE_LABELS = {HISTORIC: UNAUDITED, LIVE: "The portal's books"}
FUNDS = ("operating", "reserve")


@dataclass
class Month:
    month: datetime.date
    source: str
    income: dict = field(default_factory=lambda: defaultdict(int))  # account -> cents
    expense: dict = field(default_factory=lambda: defaultdict(int))
    income_fund: dict = field(default_factory=lambda: dict.fromkeys(FUNDS, 0))
    expense_fund: dict = field(default_factory=lambda: dict.fromkeys(FUNDS, 0))
    # Income and expenses by fund and account (owner, 2026-11-30): the
    # category tables group their rows by fund, so the Operating group adds
    # up to the operating tile and reserve income is never read as operating.
    income_by: dict = field(default_factory=lambda: {f: defaultdict(int) for f in FUNDS})
    expense_by: dict = field(default_factory=lambda: {f: defaultdict(int) for f in FUNDS})

    @property
    def income_op(self) -> dict:
        return self.income_by["operating"]

    @property
    def income_res(self) -> dict:
        return self.income_by["reserve"]

    @property
    def expense_op(self) -> dict:
        return self.expense_by["operating"]

    @property
    def expense_res(self) -> dict:
        return self.expense_by["reserve"]

    to_reserve: int = 0  # net transfers into the reserve fund
    closing: dict = field(default_factory=lambda: dict.fromkeys(FUNDS))
    collections: dict | None = None
    basis: str = pk.NOT_STATED

    @property
    def basis_label(self) -> str:
        return pk.BASIS_LABELS.get(self.basis, pk.BASIS_LABELS[pk.NOT_STATED])

    @property
    def total_income(self) -> int:
        return sum(self.income.values())

    @property
    def total_expense(self) -> int:
        return sum(self.expense.values())

    @property
    def label(self) -> str:
        return f"{self.month:%b %Y}"


# --- Sources ---------------------------------------------------------------------------------


def go_live() -> datetime.date | None:
    """The first month of the portal's books (None: the books have no start)."""
    from ledger.books import funds

    return funds.first_month()


def portal_basis(day: datetime.date | None = None) -> str:
    """The reporting basis of the portal's books for the month of ``day``
    (today when omitted): the official basis of that fiscal year (D138,
    ``ledger.books.basis.official_for``; accrual unless the board changed
    it, and a closed year keeps the basis it closed on). The live months'
    figures are computed on this same basis, so the label is never only a
    label."""
    from ledger.books import basis as books_basis

    value = books_basis.official_for(day or timezone.localdate())
    return str(value) if value in pk.BASES else pk.MODIFIED_CASH


def has_history() -> bool:
    """Whether any history was imported (once per page): without it the
    history layer is not read at all."""
    from core import request_cache
    from ledger.historic.models import HistoricRecord

    return request_cache.remember("insights.has_history", lambda: HistoricRecord.objects.exists())


def historic_months() -> dict[datetime.date, Month]:
    """The historic layer by month (current versions only), each with the
    basis its package stated; read once per page (``request_cache``), and
    not at all when nothing was imported."""
    from core import request_cache

    if not has_history():
        return {}
    return request_cache.remember("insights.historic_months", _historic_months)


def _historic_months() -> dict[datetime.date, Month]:
    from ledger.historic import services

    maps = services.mapping()
    bases = services.month_bases()
    out: dict[datetime.date, Month] = {}

    def at(day):
        if day not in out:
            out[day] = Month(day, HISTORIC, basis=bases.get(day, pk.NOT_STATED))
        return out[day]

    for v in services.current_values("lines"):
        day = pk.parse_month(v.get("month", ""))
        if day is None or v.get("amount") is None:
            continue
        m = at(day)
        amount, fund, kind = v["amount"], v.get("fund"), v.get("kind")
        if kind == "income":
            account = services.account_for(v, maps)
            m.income[account] += amount
            m.income_fund[fund] += amount
            if fund in FUNDS:
                m.income_by[fund][account] += amount
        elif kind == "expense":
            account = services.account_for(v, maps)
            m.expense[account] += amount
            m.expense_fund[fund] += amount
            if fund in FUNDS:
                m.expense_by[fund][account] += amount
        elif fund == "reserve":
            m.to_reserve += amount if kind == "transfer_in" else -amount
    for v in services.current_values("balances"):
        day = pk.parse_month(v.get("month", ""))
        if day is None or v.get("bank_balance") is None or v.get("account") not in FUNDS:
            continue
        m = at(day)
        m.closing[v["account"]] = (m.closing[v["account"]] or 0) + v["bank_balance"]
    for v in services.current_values("collections"):
        day = pk.parse_month(v.get("month", ""))
        if day is None:
            continue
        at(day).collections = {
            "homes_total": v.get("homes_total"),
            "homes_paid": v.get("homes_paid"),
            "prepaid_total": v.get("prepaid_total"),
            "prepaid_homes": v.get("prepaid_homes"),
            "owed_total": v.get("owed_total"),
        }
    return out


def _cash_accounts() -> dict[str, str]:
    """Bank cash account in the chart -> its fund."""
    from ledger.books import funds
    from ledger.models import AccountingSetup

    setups = list(funds.accounts())
    if setups:
        return {s.gl_account: s.fund for s in setups}
    return {AccountingSetup.get().accounts()["cash"]: "operating"}


def collections_at(as_of: datetime.date) -> dict:
    """Totals of every home's balance at the end of ``as_of``: homes paid up
    of the total, credit held for homes that prepaid, and the total owed.
    Counts and sums only."""
    from django.db.models import Sum

    from community.models import Lot
    from ledger.models import LedgerEntry

    with system_access("insights: collection totals"):
        sums = list(
            LedgerEntry.objects.filter(posted_on__lte=as_of)
            .values("lot_id")
            .annotate(s=Sum("amount_cents"))
            .values_list("s", flat=True)
        )
        homes = Lot.objects.count()
    owing = sum(1 for s in sums if s > 0)
    return {
        "homes_total": homes,
        "homes_paid": homes - owing,
        "prepaid_total": -sum(s for s in sums if s < 0),
        "prepaid_homes": sum(1 for s in sums if s < 0),
        "owed_total": sum(s for s in sums if s > 0),
    }


def live_months(first: datetime.date, last: datetime.date) -> dict[datetime.date, Month]:
    """The portal's books by month, from go-live: income and expenses by
    account on the official basis of each month's fiscal year (D138, as the
    statements), transfers into the reserve, each fund's bank cash at month end and the
    collection totals."""
    from ledger.books import funds, journal
    from ledger.books.funds import EQUITY, EXPENSE, INCOME, TRANSFER_ACCOUNT

    start = funds.books_start()
    begin = go_live()
    if start is None or begin is None:
        return {}
    first = max(first.replace(day=1), begin)
    if first > last:
        return {}
    cash = _cash_accounts()
    # Cash accounts carry the same lines on both bases, so the running bank
    # cash does not depend on the basis; income and expenses do (D138).
    before = journal.balances_as_of(first - datetime.timedelta(days=1), portal_basis(first))
    running = dict.fromkeys(FUNDS, 0)
    for (fund, account), net in before.net.items():
        if account in cash and fund in running:
            running[fund] += net
    out = {}
    day = first
    while day <= last:
        end = pk.next_month(day) - datetime.timedelta(days=1)
        basis = portal_basis(day)
        b = journal.activity(day, end, basis)
        m = Month(day, LIVE, basis=basis)
        for (fund, account), net in b.net.items():
            kind = b.kinds.get(account)
            if kind == INCOME:
                m.income[account] += -net
                if fund in m.income_fund:
                    m.income_fund[fund] += -net
                    m.income_by[fund][account] += -net
            elif kind == EXPENSE:
                m.expense[account] += net
                if fund in m.expense_fund:
                    m.expense_fund[fund] += net
                    m.expense_by[fund][account] += net
            elif kind == EQUITY and account == TRANSFER_ACCOUNT and fund == "reserve":
                m.to_reserve += -net
            if account in cash and fund in running:
                running[fund] += net
        m.closing = dict(running)
        m.collections = collections_at(end)
        out[day] = m
        day = pk.next_month(day)
    return out


def live_total(first: datetime.date, last: datetime.date) -> Month | None:
    """The portal's books from the month of ``first`` to the end of the month
    of ``last`` as one Month (income and expenses by fund and account,
    transfers into the reserve): one read of the books, for sums over a
    year's months (the dashboard's surplus, the budget comparison). None
    before the books start or when the range is before go-live. Cash and
    collections are not read (``live_months`` has them per month)."""
    from ledger.books import funds, journal
    from ledger.books.funds import EQUITY, EXPENSE, INCOME, TRANSFER_ACCOUNT

    begin = go_live()
    if begin is None or funds.books_start() is None:
        return None
    first = max(first.replace(day=1), begin)
    if first > last:
        return None
    end = pk.next_month(last.replace(day=1)) - datetime.timedelta(days=1)
    basis = portal_basis(first)
    b = journal.activity(first, end, basis)
    m = Month(first, LIVE, basis=basis)
    for (fund, account), net in b.net.items():
        kind = b.kinds.get(account)
        if kind == INCOME:
            m.income[account] += -net
            if fund in m.income_fund:
                m.income_fund[fund] += -net
                m.income_by[fund][account] += -net
        elif kind == EXPENSE:
            m.expense[account] += net
            if fund in m.expense_fund:
                m.expense_fund[fund] += net
                m.expense_by[fund][account] += net
        elif kind == EQUITY and account == TRANSFER_ACCOUNT and fund == "reserve":
            m.to_reserve += -net
    return m


def months(first: datetime.date, last: datetime.date) -> list[Month]:
    """Every month from ``first`` to ``last`` that has figures: the historic
    layer before go-live, the live books from go-live, each labelled."""
    cut = go_live()
    hist = historic_months()
    live = live_months(first, last) if cut else {}
    out = []
    for day in pk.months_between(first.replace(day=1), last):
        if cut is not None and day >= cut:
            if day in live:
                out.append(live[day])
        elif day in hist:
            out.append(hist[day])
    return out


def last_complete_month(today: datetime.date) -> datetime.date:
    return (today.replace(day=1) - datetime.timedelta(days=1)).replace(day=1)


def first_month_with_data() -> datetime.date | None:
    from ledger.historic.models import HistoricRecord

    first = (
        HistoricRecord.objects.filter(month__isnull=False)
        .order_by("month")
        .values_list("month", flat=True)
    ).first()
    # An import that starts after the books never hides the books' earlier months.
    return min((d for d in (first, go_live()) if d is not None), default=None)


# --- Budgets ---------------------------------------------------------------------------------


def budget(fiscal_year: int) -> dict:
    """The year's budget by account and fiscal month: the portal's adopted
    budget, else the historic layer's budget rows. ``{"source", "income":
    {account: [12]}, "expense": {account: [12]}}``.

    INTEGRATION HOOK (0.48.0 budgets with monthly amounts and versions): the
    monthly figures come from ``BudgetLine.monthly_cents()``, where the
    monthly phasing lands; when budgets gain versions, read the adopted
    version here."""
    from ledger.books.statements import _budget_account, is_reserve_contribution
    from ledger.models import AccountingSetup, Budget, BudgetStatus

    out = {
        "source": None,
        "income": defaultdict(lambda: [0] * 12),
        "expense": defaultdict(lambda: [0] * 12),
    }
    live = Budget.objects.filter(fiscal_year=fiscal_year, status=BudgetStatus.ADOPTED).first()
    if live is not None:
        gl = AccountingSetup.get().accounts()
        for line in live.lines.select_related("category"):
            if is_reserve_contribution(line):
                continue  # shown as money moved to the reserve, never as spending
            account = _budget_account(line, gl) or line.name
            monthly = list(line.monthly_cents())[:12]
            row = out[line.kind][account]
            for i, v in enumerate(monthly):
                row[i] += v
        out["source"] = LIVE
        return out
    from ledger.historic import budgets as historic_budgets

    found = False
    for (kind, account), values in historic_budgets.planned(fiscal_year).items():
        if kind not in ("income", "expense"):
            continue
        found = True
        row = out[kind][account]
        for i, v in enumerate(values):
            row[i] += v
    out["source"] = HISTORIC if found else None
    return out


# --- One-off income --------------------------------------------------------------------------


def one_off_accounts() -> set[str]:
    latest: dict[str, bool] = {}
    for f in InsightAccountFlag.objects.order_by("set_at", "id"):
        latest[f.account] = f.one_off
    return {a for a, on in latest.items() if on}


def income_accounts(today: datetime.date | None = None) -> list[str]:
    """Every income account with figures, historic or live (the one-off
    flag's choices)."""
    today = today or timezone.localdate()
    first = first_month_with_data()
    if first is None:
        return []
    series = months(first, last_complete_month(today))
    return sorted({a for m in series for a in m.income})


def set_one_off(account: str, one_off: bool, *, actor, request=None) -> None:
    require(actor, "insights.flag")
    account = (account or "").strip()[:80]
    if not account:
        raise ValueError("Choose an income account.")
    if (account in one_off_accounts()) == one_off:
        return
    with transaction.atomic():
        row = InsightAccountFlag.objects.create(
            account=account, one_off=one_off, set_by=None if actor is SYSTEM else actor
        )
        record_event(
            "insights.account_flagged",
            actor=None if actor is SYSTEM else actor,
            request=request,
            target=row,
            metadata={"one_off": one_off},
        )


# --- Helpers for both pages ------------------------------------------------------------------


def _fiscal(today: datetime.date):
    """(fiscal year, its months that have ended) for "year to date"; in the
    first month of a year, the year just ended."""
    from ledger.books import periods

    last = last_complete_month(today)
    fy = periods.fiscal_year_of(last)
    keys = periods.year_months(fy)
    done = [pk.parse_month(k) for k in keys if pk.parse_month(k) <= last]
    return fy, done


# --- Which year is shown (owner, 2026-11-30: "Homeowners should be able to change which
# year they're looking at") ---------------------------------------------------------------------


def current_year(today: datetime.date | None = None) -> int:
    """The year the pages show by default: the fiscal year of the last
    complete month (as ``_fiscal``)."""
    return _fiscal(today or timezone.localdate())[0]


def available_years(today: datetime.date | None = None) -> list[int]:
    """Every fiscal year with figures, newest first: the historic layer's
    months and budgets, the portal's books from go-live, adopted portal
    budgets, and the current year. Never a year after the current one."""
    from ledger.books import periods
    from ledger.historic import budgets as historic_budgets
    from ledger.historic.models import HistoricRecord
    from ledger.models import Budget, BudgetStatus

    today = today or timezone.localdate()
    current = current_year(today)
    found = {current, *historic_budgets.years()}
    for month in (
        HistoricRecord.objects.filter(month__isnull=False)
        .values_list("month", flat=True)
        .distinct()
    ):
        found.add(periods.fiscal_year_of(month))
    start = go_live()
    if start is not None:
        found.update(range(periods.fiscal_year_of(start), current + 1))
    found.update(
        Budget.objects.filter(status=BudgetStatus.ADOPTED).values_list("fiscal_year", flat=True)
    )
    return sorted((y for y in found if y <= current), reverse=True)


def choose_year(value, today: datetime.date | None = None) -> int:
    """``?fy=`` checked against the years with figures; anything else (empty,
    not a number, a year without figures, a later year) is the current year."""
    current = current_year(today)
    try:
        year = int(str(value or "").strip())
    except ValueError:
        return current
    return year if year in available_years(today) else current


def year_choices(selected: int, today: datetime.date | None = None) -> list[dict]:
    """The selector's options: each year, whether it is shown, and a label
    that says when its figures are unaudited history."""
    from ledger.books import periods

    current = current_year(today)
    start = go_live()
    live_from = periods.fiscal_year_of(start) if start else None
    out = []
    for year in available_years(today):
        note = ""
        if year == current:
            note = "this year"
        elif live_from is None or year < live_from:
            note = "unaudited history"
        out.append(
            {
                "year": year,
                "selected": year == selected,
                "label": f"FY{year}" + (f" ({note})" if note else ""),
            }
        )
    return out


def _year_end_funds(done: list[datetime.date], by_day: dict):
    """The operating and reserve balances at the end of a past year: the
    last month of the year with balances (historic or the books)."""
    from ledger import owner_finance

    month = next(
        (
            by_day[d]
            for d in reversed(done)
            if d in by_day and any(v is not None for v in by_day[d].closing.values())
        ),
        None,
    )
    as_of = pk.next_month(month.month if month else done[-1]) - datetime.timedelta(days=1)
    funds = owner_finance.Funds(
        operating=(month.closing["operating"] or 0) if month else 0,
        reserve=(month.closing["reserve"] or 0) if month else 0,
        as_of=as_of,
        closed=True,
        reserve_target=None,
        percent_funded=None,
        plan_adopted_on=None,
    )
    return funds, (month.source if month else None)


def _reserve_minimum() -> int | None:
    """INTEGRATION HOOK (0.48.0 reserve minimum): the board's minimum reserve
    balance. Read from the rule when that branch has registered it."""
    from community import rules

    for key in ("reserve.minimum_cents", "books.reserve_minimum_cents", "reserves.minimum_cents"):
        if key in rules.REGISTRY:
            try:
                value = rules.rule(key)
            except Exception:
                return None
            return int(value) if value not in (None, "") else None
    return None


def anomaly_links() -> list[dict]:
    """INTEGRATION HOOK: links into anomaly findings when a merged feature
    provides them ({"label", "url"}); none on this branch."""
    return []


def basis_text(months_: list[Month]) -> str:
    """The bases of a run of months, as people read them: "accrual basis", or
    "accrual basis (12 months) and basis not stated (3 months)"."""
    counts: dict[str, int] = defaultdict(int)
    for m in months_:
        counts[m.basis] += 1
    if not counts:
        return ""
    if len(counts) == 1:
        return pk.BASIS_LABELS[next(iter(counts))].lower()
    parts = [
        f"{pk.BASIS_LABELS[b].lower()} ({n} month{'s' if n != 1 else ''})"
        for b, n in sorted(counts.items(), key=lambda kv: -kv[1])
    ]
    return ", ".join(parts[:-1]) + " and " + parts[-1]


def source_note(series: list[Month]) -> dict:
    hist = [m for m in series if m.source == HISTORIC]
    live = [m for m in series if m.source == LIVE]
    bases = {m.basis for m in series}
    return {
        "historic": bool(hist),
        "live": bool(live),
        "historic_end": hist[-1].month if hist else None,
        "live_start": live[0].month if live else None,
        "label": UNAUDITED,
        "historic_basis": basis_text(hist),
        "live_basis": basis_text(live),
        # More than one basis among the months shown: the pages say so.
        "mixed": len(bases) > 1,
        "not_stated": pk.NOT_STATED in bases,
    }


def basis_line(note: dict) -> str:
    """One sentence naming the basis of each side shown (never mixed
    silently)."""
    parts = []
    if note["historic"]:
        parts.append(f"historic figures: {note['historic_basis']}")
    if note["live"]:
        parts.append(f"the portal's books: {note['live_basis']}")
    if not parts:
        return ""
    text = "Basis: " + "; ".join(parts) + "."
    if note["mixed"] and note["not_stated"]:
        text += " Some months do not state their basis, so they may not compare directly."
    elif note["mixed"]:
        text += " The bases differ, so these figures do not compare directly."
    return text


def _marker(series: list[Month]) -> int | None:
    for i, m in enumerate(series):
        if m.source == LIVE and i > 0 and series[i - 1].source == HISTORIC:
            return i
    return None


def _years(series: list[Month]) -> list[dict]:
    from ledger.books import periods

    years: dict[int, list[Month]] = defaultdict(list)
    for m in series:
        years[periods.fiscal_year_of(m.month)].append(m)
    out = []
    for fy in sorted(years):
        ms = years[fy]
        income = sum(m.total_income for m in ms)
        spending = sum(m.total_expense for m in ms)
        reserve = next(
            (m.closing["reserve"] for m in reversed(ms) if m.closing["reserve"] is not None), None
        )
        sources = {m.source for m in ms}
        bases = {m.basis for m in ms}
        out.append(
            {
                "fiscal_year": fy,
                "months": len(ms),
                "full": len(ms) == 12,
                "income": income,
                "spending": spending,
                "net": income - spending,
                "reserve_end": reserve,
                "source": "both" if len(sources) > 1 else next(iter(sources)),
                "basis": basis_text(ms),
                "mixed_basis": len(bases) > 1,
            }
        )
    return out


def status_for(kind: str, actual: int, ytd: int, annual: int) -> str:
    """The plain status of a category against its budget for the time of
    year: spending more than 5% above, or income more than 5% below."""
    if not annual:
        return "Not in the budget"
    if kind == "expense":
        return (
            "On track for the time of year"
            if actual <= ytd + ytd // 20
            else "Above the budget for the time of year"
        )
    return (
        "On track for the time of year"
        if actual + ytd // 20 >= ytd
        else "Below the budget for the time of year"
    )


def is_over(kind: str, actual: int, ytd: int, annual: int) -> bool:
    return bool(kind == "expense" and annual and actual > ytd + ytd // 20)


def _category_rows(
    fy_months: list[Month], plan: dict, done: int, kind: str, attr: str | None = None
) -> list[dict]:
    """Each account against its budget; ``attr`` names the Month figures
    counted (default ``kind``; ``expense_op`` for the operating fund's)."""
    actual: dict[str, int] = defaultdict(int)
    by_month: dict[str, list[int]] = defaultdict(lambda: [0] * 12)
    for i, m in enumerate(fy_months):
        for account, v in getattr(m, attr or kind).items():
            actual[account] += v
            by_month[account][i] += v
    # As ``budget_progress``: no budget for the leading months the portal holds nothing of.
    from ledger import go_live as go_live_dates

    first = go_live_dates.first_charge_on() if fy_months else None

    def empty(i, account):
        if fy_months[i].source != LIVE:
            return False
        rows_ = [account] if kind == "income" else list(by_month)
        return not any(by_month[a][i] for a in rows_ if a in by_month)

    rows = []
    for account in sorted(set(actual) | set(plan[kind])):
        planned = plan[kind].get(account, [0] * 12)
        start = go_live_dates.months_not_kept(
            [m.month for m in fy_months[:done]], first, lambda i, a=account: empty(i, a)
        )
        ytd = sum(planned[start:done])
        annual = sum(planned)
        a = actual.get(account, 0)
        if not annual and not a:
            continue
        rows.append(
            {
                "label": account,
                "actual": a,
                "budget_ytd": ytd,
                "annual": annual,
                "start": start if annual else 0,
                "planned": planned,
                "months": by_month[account],
                "status": status_for(kind, a, ytd, annual),
                "over": is_over(kind, a, ytd, annual),
            }
        )
    rows.sort(key=lambda r: -max(r["actual"], r["annual"]))
    return rows


FUND_LABELS = {"operating": "Operating fund", "reserve": "Reserve fund"}


def left_out_note(groups: list[dict]) -> str:
    """Said beside a table of ``fund_groups`` whose budget so far leaves the first months out
    (``_category_rows``), else empty."""
    if not any(r["start"] for g in groups for r in g["rows"]):
        return ""
    return (
        "Months before the portal's first charge with nothing recorded are left out of the "
        "budget so far."
    )


def fund_groups(
    fy_months: list[Month], plan: dict, done: int, kind: str, *, one_off=frozenset()
) -> list[dict]:
    """The category rows of ``kind`` grouped by fund, Operating first, each
    with its subtotal (``actual`` counts one-off income too, shown apart as
    ``one_off_rows``, so the Operating group's income is the tile's). The
    budget is the operating budget: reserve rows are compared with nothing
    ("Not in the budget") rather than with an operating line of the same
    name. A fund with no rows is left out."""
    empty = {"income": {}, "expense": {}}
    out = []
    for fund in FUNDS:
        attr = f"{kind}_{'op' if fund == 'operating' else 'res'}"
        rows = _category_rows(fy_months, plan if fund == "operating" else empty, done, kind, attr)
        apart = [r for r in rows if r["label"] in one_off]
        regular = [r for r in rows if r["label"] not in one_off]
        if not rows:
            continue
        out.append(
            {
                "fund": fund,
                "label": FUND_LABELS[fund],
                "rows": regular,
                "one_off_rows": apart,
                "one_off": sum(r["actual"] for r in apart),
                "subtotal": {
                    "actual": sum(r["actual"] for r in rows),
                    "budget_ytd": sum(r["budget_ytd"] for r in regular),
                    "annual": sum(r["annual"] for r in regular),
                },
            }
        )
    return out


def _money(cents: int) -> str:
    from core.money import format_cents

    return format_cents(cents)


# --- Owners: "Where our money stands" ---------------------------------------------------------


def surplus_working(fy_months: list[Month], with_data: list[Month] | None = None) -> dict:
    """The working behind the operating surplus or deficit tile (owner,
    2026-11-30: "The owner can't tell why"): operating income, less operating
    expenses, less the net moved to the reserve fund (or plus the net moved
    back from it), equals the result. Association totals only."""
    income = sum(m.income_fund["operating"] for m in fy_months)
    expense = sum(m.expense_fund["operating"] for m in fy_months)
    to_reserve = sum(m.to_reserve for m in fy_months)
    result = income - expense - to_reserve
    sources = {m.source for m in (fy_months if with_data is None else with_data)}
    return {
        "income": income,
        "expense": expense,
        "to_reserve": to_reserve,
        "to_reserve_abs": abs(to_reserve),
        "from_reserve": to_reserve < 0,
        "result": result,
        "word": "Deficit" if result < 0 else "Surplus",
        "label": "Operating after transfers to the reserve" if to_reserve else "Operating",
        "historic": HISTORIC in sources,
        "live": LIVE in sources,
    }


def ytd_surplus(today: datetime.date | None = None) -> dict | None:
    """The operating result of this fiscal year to date, worked out as
    ``surplus_working`` (income, less expenses, less moved to the reserve),
    in a fixed number of queries for the dashboard's Money at a glance: the
    imported history's months before go-live and one read of the portal's
    books for the months after. None when no month of the year has figures."""

    today = today or timezone.localdate()
    fy, done = _fiscal(today)
    if not done:
        return None
    cut = go_live()
    hist = historic_months()
    shown = [hist[d] for d in done if (cut is None or d < cut) and d in hist]
    live = live_total(done[0], done[-1]) if cut is not None else None
    if live is not None:
        shown.append(live)
    if not shown:
        return None
    working = surplus_working(shown)
    working.update({"fiscal_year": fy, "through": done[-1]})
    return working


def owner_view(
    today: datetime.date | None = None, *, board: bool = False, fiscal_year: int | None = None
) -> dict:
    """The owners' page. How many homes are paid up is the board's to know,
    never on the owners' page or in its notes (owner, 2026-11-29); the
    board's view passes ``board=True``. ``fiscal_year`` (checked by the view
    with ``choose_year``) shows a past year: its twelve months, the full
    year against its budget and the balances at its end."""
    from ledger import charts, owner_finance
    from ledger.books import periods

    today = today or timezone.localdate()
    fy, done = _fiscal(today)
    past = fiscal_year is not None and fiscal_year < fy
    if past:
        fy = fiscal_year
        done = [pk.parse_month(k) for k in periods.year_months(fy)]
        last = done[-1]
    else:
        last = last_complete_month(today)
    first_data = first_month_with_data()
    all_months = months(first_data, last) if first_data else []
    by_day = {m.month: m for m in all_months}
    fy_months = [by_day.get(d) or Month(d, LIVE) for d in done]
    shown = [by_day[d] for d in done if d in by_day]
    funds_source = None
    if past:
        funds, funds_source = _year_end_funds(done, by_day)
        last = shown[-1].month if shown else last
    else:
        funds = owner_finance.fund_balances(today)
    surplus = sum(
        m.income_fund["operating"] - m.expense_fund["operating"] - m.to_reserve for m in fy_months
    )
    working = surplus_working(fy_months, shown)
    latest_collections = (
        next((m.collections for m in reversed(all_months) if m.collections), None)
        if board
        else None
    )
    recent = shown if past else all_months[-12:]
    plan = budget(fy)
    spend_groups = fund_groups(fy_months, plan, len(done), "expense")
    spend = next((g["rows"] for g in spend_groups if g["fund"] == "operating"), [])
    reserve_points = [m.closing["reserve"] for m in all_months]
    years = _years(all_months)
    year_sources = {m.source for m in shown}
    ctx = {
        "today": today,
        "through": last,
        "fiscal_year": fy,
        "current_year": current_year(today),
        "past": past,
        "months_done": len(done),
        "funds": funds,
        "funds_source": funds_source,
        # The shown year's own source: unaudited history, the portal's
        # books, or both (a year that straddles go-live).
        "year_source": ("both" if len(year_sources) > 1 else next(iter(year_sources)))
        if year_sources
        else None,
        "year_choices": year_choices(fy, today),
        "surplus": surplus,
        "working": working,
        "collections": latest_collections,
        "recent": recent,
        "spend": spend,
        "spend_groups": spend_groups,
        "budget_source": plan["source"],
        "years": years,
        "reserve_months": all_months,
        "sources": source_note(all_months),
        "unaudited": UNAUDITED,
    }
    ctx["basis_line"] = basis_line(ctx["sources"])
    if recent:
        ctx["chart_in_out"] = charts.paired_bars(
            [f"{m.month:%b}" for m in recent],
            [
                ("Money in", "c-flow-in", [m.total_income for m in recent]),
                ("Money out", "c-flow-out", [m.total_expense for m in recent]),
            ],
            title=f"Money in and money out, FY{fy}"
            if past
            else "Money in and money out, last 12 months",
            desc="Bars for each month; the table below gives the same figures. "
            + basis_line(source_note(recent)),
        )
    if spend:
        ctx["chart_spend"] = charts.budget_bars(
            spend[:10],
            title=f"Spending by category, {fy}, against the budget"
            if past
            else f"Spending by category, {fy} so far, against the budget",
            desc=(
                f"Each bar is the spending of {fy}; the mark is the budget. "
                if past
                else "Each bar is spending so far this year; the mark is the budget for the "
                "time of year. "
            )
            + "The table below gives the same figures.",
        )
    if any(v is not None for v in reserve_points):
        ctx["chart_reserve"] = charts.line_chart(
            [m.label for m in all_months],
            [("Reserve fund", "c-line", reserve_points)],
            title="Reserve fund balance over time",
            desc="The reserve fund's bank balance at each month end. Before the line marked "
            "'Portal books start' the figures are unaudited, from management company reports. "
            + ctx["basis_line"],
            marker_at=_marker(all_months),
            marker_label="Portal books start",
        )
    ctx["notes"] = owner_notes(ctx)
    return ctx


def _plain_name(label: str) -> str:
    """A category without its account number, for a plain sentence:
    "5300 Insurance, 5310 Bonds" -> "Insurance, Bonds" (#722)."""
    return re.sub(r"(^|, )\d{3,}\s+(?=\S)", r"\1", label)


def owner_notes(ctx: dict) -> list[str]:
    """Plain-English notes made from the figures (no AI): each sentence names
    a total the page shows. A past year is described as a whole year."""
    notes = []
    past = ctx.get("past", False)
    fy = ctx["fiscal_year"]
    spend = ctx["spend"]
    total_ytd = sum(r["budget_ytd"] for r in spend)
    total_actual = sum(r["actual"] for r in spend)
    if total_ytd:
        pct = total_actual * 100 // total_ytd
        verdict = "on track" if pct <= 105 else "above plan"
        if past:
            whole = total_ytd == sum(r["annual"] for r in spend)
            of = "year's budget" if whole else "budget for the months the portal kept"
            notes.append(f"Spending in {fy} was {pct}% of the {of}: {verdict}.")
        else:
            notes.append(
                f"Spending so far in {fy} is {pct}% of the budget for the time of year: {verdict}."
            )
        over = [r for r in spend if r["over"]]
        if over:
            biggest = max(over, key=lambda r: r["actual"] - r["budget_ytd"])
            notes.append(
                f"{_plain_name(biggest['label'])} "
                + (
                    "was the category furthest above its budget"
                    if past
                    else "is the category furthest above its budget so far"
                )
                + f" ({_money(biggest['actual'] - biggest['budget_ytd'])} over)."
            )
    if spend:
        top = max(spend, key=lambda r: r["actual"])
        if top["actual"] and total_actual:
            share = top["actual"] * 100 // total_actual
            if past:
                notes.append(
                    f"The largest spending in {fy} was {_plain_name(top['label'])} "
                    f"({share}% of spending)."
                )
            else:
                notes.append(
                    f"The largest spending so far this year is {_plain_name(top['label'])} "
                    f"({share}% of spending)."
                )
    series = ctx["reserve_months"]
    points = [(m.month, m.closing["reserve"]) for m in series if m.closing["reserve"] is not None]
    if len(points) >= 13:
        change = points[-1][1] - points[-13][1]
        word = "grew" if change >= 0 else "fell"
        notes.append(f"The reserve fund {word} by {_money(abs(change))} over the last 12 months.")
    if any(v < 0 for _d, v in points):
        notes.append("The reserve fund was below zero for part of the period shown.")
    c = ctx["collections"]
    if c and c.get("homes_total"):
        notes.append(f"{c['homes_paid']} of {c['homes_total']} homes are paid up.")
    when = f"In {fy}" if past else "So far this year"
    if ctx["surplus"] >= 0:
        notes.append(f"{when} the operating fund has a surplus of {_money(ctx['surplus'])}.")
    else:
        notes.append(f"{when} the operating fund has a deficit of {_money(-ctx['surplus'])}.")
    if ctx["sources"]["historic"]:
        end = ctx["sources"]["historic_end"]
        notes.append(
            f"Figures up to {end:%B %Y} are unaudited, from management company reports; later "
            "figures are from the portal's books."
        )
    return notes


def align_with_progress(ctx: dict, progress: dict) -> dict:
    """Budget and money (0.67.0, WD-HOME-022): when the budget table filled
    months that have neither imported history nor started books from the
    portal ledger (``budget_progress``'s ``ledger_months``), the money part
    below it reads the same figures: the operating surplus tile, "In plain
    words" and the spending bars all use the table's totals and lines, so
    no number on the page contradicts another. ``ctx`` is ``owner_view``'s,
    changed in place and returned."""
    from ledger import charts

    if not progress or not (progress.get("ledger_months") or progress.get("counted_from")):
        return ctx
    if progress.get("fiscal_year") != ctx.get("fiscal_year"):
        return ctx
    totals = progress["totals"]
    income = totals["income"]["actual"]
    expense = totals["expense"]["actual"]
    to_reserve = totals["reserve"]["actual"] + progress.get("other_transfers", 0)
    result = income - expense - to_reserve
    ctx["surplus"] = result
    ctx["working"] = {
        **ctx.get("working", {}),
        "income": income,
        "expense": expense,
        "to_reserve": to_reserve,
        "to_reserve_abs": abs(to_reserve),
        "from_reserve": to_reserve < 0,
        "result": result,
        "word": "Deficit" if result < 0 else "Surplus",
        "label": "Operating after transfers to the reserve" if to_reserve else "Operating",
    }
    keys = ("label", "actual", "budget_ytd", "annual", "over", "status")
    spend = [{k: r[k] for k in keys} for r in progress["expense"] + progress["reserve"]]
    ctx["spend"] = spend
    # The operating group holds operating expenses only: the transfer to the
    # reserve is a bar in the chart, never part of the expenses' subtotal
    # (BUG-003, 0.67.0 review).
    operating = [{k: r[k] for k in keys} for r in progress["expense"]]
    for group in ctx.get("spend_groups") or []:
        if group["fund"] == "operating":
            group["rows"] = operating
            group["subtotal"] = {
                "actual": sum(r["actual"] for r in operating) + group.get("one_off", 0),
                "budget_ytd": sum(r["budget_ytd"] for r in operating),
                "annual": sum(r["annual"] for r in operating),
            }
    fy = ctx["fiscal_year"]
    past = ctx.get("past", False)
    if spend:
        ctx["chart_spend"] = charts.budget_bars(
            spend[:10],
            title=f"Spending by category, {fy}, against the budget"
            if past
            else f"Spending by category, {fy} so far, against the budget",
            desc="Each bar is spending so far this year; the mark is the budget for the "
            "time of year. The Budget and actual table gives the same figures.",
        )
    ctx["notes"] = owner_notes(ctx)
    return ctx


# --- Owners' Budget page: actual so far beside each line --------------------------------------


def _counted_from(left_out: dict[str, int], months: list, n: int) -> list[dict]:
    """[{what, day}]: from which month each group is compared, where that is not the year's
    first (``budget_progress``), those from the same month together."""
    names = {"income": "money in", "expense": "money out", "reserve": "the reserve contribution"}
    by_start: dict[int, list[str]] = defaultdict(list)
    for kind, name in names.items():
        if kind in left_out:
            by_start[left_out[kind]].append(name)
    return [
        {"what": " and ".join(what), "day": months[start] if start < n else None}
        for start, what in sorted(by_start.items())
    ]


def budget_progress(fiscal_year: int, today: datetime.date | None = None) -> dict:
    """Each budget line of ``fiscal_year`` with its budget for the year, its
    budget and actual for the months that have ended (the last complete
    month; a past year: all twelve), and the plain status of
    ``_category_rows`` (``status_for``). The plan is the year's adopted
    portal budget (lines by their chart account, as ``budget``), else the
    historic budget; the actuals are the series of ``months``: the portal's
    books from go-live, the imported history before it (unaudited). Totals
    by category only: never a home."""
    from ledger import chart, reserve_due
    from ledger import go_live as go_live_dates
    from ledger.books import periods, statements
    from ledger.books.statements import _budget_account
    from ledger.historic import budgets as historic_budgets
    from ledger.models import (
        AccountingSetup,
        Budget,
        BudgetStatus,
        IncomeSource,
        LineKind,
        LineRole,
    )

    today = today or timezone.localdate()
    keys = periods.year_months(fiscal_year)
    year_months_ = [pk.parse_month(k) for k in keys]
    last = last_complete_month(today)
    done = [d for d in year_months_ if d <= last]
    # The imported history's months before go-live, and one read of the
    # books for the months after (live_total): a fixed number of queries.
    cut = go_live()
    hist = historic_months()
    by_day = {d: hist[d] for d in done if (cut is None or d < cut) and d in hist}
    live_days = [d for d in done if cut is not None and d >= cut]
    books_month = live_total(live_days[0], live_days[-1]) if live_days else None
    covered = set(by_day) | (set(live_days) if books_month is not None else set())
    # (kind, account) -> (names, twelve planned months)
    plan: dict[tuple[str, str], list] = {}
    source = None
    live = Budget.objects.filter(fiscal_year=fiscal_year, status=BudgetStatus.ADOPTED).first()
    gl = None
    other_income = ("income", "Other income")
    # An income line may read several accounts (Other income: late fees, bank
    # interest...): account -> its line, as ``statements.budget_vs_actual``
    # (a fee's own line before Other income, #713).
    read_by: dict[str, tuple[str, str]] = {}

    def line_key(line):
        if line.role == LineRole.RESERVE_CONTRIBUTION:
            return ("reserve", "reserve")
        if line.kind == LineKind.INCOME and line.income_source == IncomeSource.OTHER:
            return other_income
        return (line.kind, _budget_account(line, gl) or line.name)

    if live is not None:
        source = LIVE
        gl = AccountingSetup.get().accounts()
        lines = list(live.lines.select_related("category").order_by("kind", "name"))
        accounts = statements.income_accounts()
        for line in sorted(lines, key=lambda x: x.income_source == IncomeSource.OTHER):
            if line.kind == LineKind.INCOME:
                for account in accounts.get(line.income_source, []):
                    read_by.setdefault(account, line_key(line))
        for line in lines:
            key = line_key(line)
            names, values = plan.setdefault(key, ([], [0] * 12))
            names.append(line.name)
            for i, v in enumerate(list(line.monthly_cents())[:12]):
                values[i] += v
    else:
        hist = historic_budgets.planned(fiscal_year) if has_history() else {}
        if hist:
            source = HISTORIC
            for (kind, account), values in hist.items():
                # The operating comparison: the reserve fund's own budget rows
                # (reserve interest, a reserve project) are not operating, as
                # the actuals below (``income_op``, ``expense_op``) are not.
                if kind in historic_budgets.RESERVE_FUND_KINDS:
                    continue
                key = ("reserve", "reserve") if kind == "reserve" else (kind, account)
                plan[key] = ([account], list(values))
    actual: dict[tuple[str, str], int] = defaultdict(int)
    other_transfers = 0
    for m in [by_day[d] for d in done if d in by_day] + (
        [books_month] if books_month is not None else []
    ):
        # The operating fund's income and expenses, as the operating tile and
        # the operating budget; the reserve fund's own are on Where our money
        # stands, grouped by fund.
        for account, v in m.income_op.items():
            actual[read_by.get(chart.canonical(account), ("income", account))] += v
        for account, v in m.expense_op.items():
            actual[("expense", account)] += v
        actual[("reserve", "reserve")] += m.to_reserve
    # The contribution line's actual is the contribution set aside, not the
    # November sweep or another transfer (F4): those are a row of their own.
    if books_month is not None and live is not None:
        contribution = reserve_due.contribution_by_month(live_days)
        if contribution is not None:
            others = books_month.to_reserve - sum(contribution)
            actual[("reserve", "reserve")] -= others
            other_transfers = others
    # A month with neither imported history nor the started books (owner,
    # 2026-12-02: never $0 where the ledger has figures): the portal
    # ledger's actuals for the adopted budget's lines (ledger.services.
    # budget_vs_actual, what the owners' summary read), so labelled.
    missing = [i for i, d in enumerate(year_months_) if d in done and d not in covered]
    recorded: dict[int, set] = defaultdict(set)  # month -> the lines with a figure of their own
    if missing and live is not None:
        from ledger import services as ledger_services

        for row in ledger_services.budget_vs_actual(live)["rows"]:
            for i in missing:
                if i < len(row["actual"]) and row["actual"][i]:
                    actual[line_key(row["line"])] += row["actual"][i]
                    recorded[i].add(line_key(row["line"]))
    # The months before the portal's first charge that it holds nothing of are left out of
    # "Budget so far" too (#830): an income line by itself (bank interest says nothing about
    # assessments), the spending and the reserve contribution as a whole.
    first = go_live_dates.first_charge_on()
    early = [d for d in live_days if first is not None and d < first.replace(day=1)]
    for d in early:
        kept = live_total(d, d)
        if kept is None:
            continue
        lines = recorded[year_months_.index(d)]
        lines |= {
            read_by.get(chart.canonical(a), ("income", a)) for a, v in kept.income_op.items() if v
        }
        lines |= {("expense", a) for a, v in kept.expense_op.items() if v}
        lines |= {("reserve", "reserve")} if kept.to_reserve else set()
    n = len(done)

    def begins(key) -> int:
        def empty(i):
            if year_months_[i] in by_day:
                return False
            return not any(k == key if key[0] == "income" else k[0] == key[0] for k in recorded[i])

        return go_live_dates.months_not_kept(done, first, empty)

    left_out: dict[str, int] = {}
    groups: dict[str, list[dict]] = {"income": [], "expense": [], "reserve": []}
    for key in set(plan) | {k for k, v in actual.items() if v}:
        kind, account = key
        names, values = plan.get(key, ([account], [0] * 12))
        start = begins(key)
        annual, ytd, a = sum(values), sum(values[start:n]), actual.get(key, 0)
        if not annual and not a:
            continue
        if start and annual:
            left_out[kind] = max(start, left_out.get(kind, 0))
        status_kind = "income" if kind == "reserve" else kind
        groups[kind].append(
            {
                "label": "Set aside for reserves"
                if kind == "reserve"
                else ", ".join(dict.fromkeys(names)),
                "kind": kind,
                "annual": annual,
                "budget_ytd": ytd,
                "actual": a,
                "status": status_for(status_kind, a, ytd, annual),
                "over": is_over(status_kind, a, ytd, annual),
                "in_budget": key in plan,
            }
        )
    for rows in groups.values():
        rows.sort(key=lambda r: (not r["in_budget"], -max(r["annual"], r["actual"]), r["label"]))
    totals = {
        kind: {
            "annual": sum(r["annual"] for r in rows),
            "budget_ytd": sum(r["budget_ytd"] for r in rows),
            "actual": sum(r["actual"] for r in rows),
        }
        for kind, rows in groups.items()
    }
    reserve_rows = list(groups["reserve"])
    if other_transfers:
        reserve_rows.append(
            {
                "label": statements.RESERVE_OTHER,
                "kind": "reserve",
                "annual": 0,
                "budget_ytd": 0,
                "actual": other_transfers,
                "status": status_for("income", other_transfers, 0, 0),
                "over": False,
                "in_budget": False,
            }
        )
    shown = [by_day[d] for d in done if d in by_day] + (
        [books_month] if books_month is not None else []
    )
    note = source_note(shown)
    return {
        "fiscal_year": fiscal_year,
        "source": source,
        "through": done[-1] if done else None,
        "months_done": n,
        "full_year": n == 12 and not left_out,
        "counted_from": _counted_from(left_out, year_months_, n),
        "income": groups["income"],
        "expense": groups["expense"],
        "reserve": groups["reserve"],
        "totals": totals,
        # Moved to the reserve besides the contribution (the November sweep).
        "other_transfers": other_transfers,
        # For the template: each group with its title and total (the reserve
        # contribution apart, with no total row of its own).
        "groups": [
            {"key": key, "title": title, "rows": rows, "total": totals[key]}
            for key, title, rows in (
                ("income", "Money in", groups["income"]),
                ("expense", "Money out", groups["expense"]),
                ("reserve", "Set aside for reserves", reserve_rows),
            )
            if rows
        ],
        "sources": note,
        "basis_line": basis_line(note),
        "ledger_months": [
            year_months_[i]
            for i in missing
            if live is not None and (recorded.get(i) or i >= min(left_out.values(), default=0))
        ],
        "unaudited": UNAUDITED,
    }


# --- The board's insights page -----------------------------------------------------------------


def board_view(today: datetime.date | None = None, *, fiscal_year: int | None = None) -> dict:
    from ledger import charts

    ctx = owner_view(today, board=True, fiscal_year=fiscal_year)
    today = ctx["today"]
    all_months = ctx["reserve_months"]
    fy, done = ctx["fiscal_year"], ctx["months_done"]
    from ledger.books import periods

    keys = periods.year_months(fy)
    by_day = {m.month: m for m in all_months}
    fy_months = [
        by_day.get(pk.parse_month(k)) or Month(pk.parse_month(k), LIVE) for k in keys[:done]
    ]
    plan = budget(fy)
    one_off = one_off_accounts()
    ctx["fy_labels"] = [f"{pk.parse_month(k):%b}" for k in keys]
    # Grouped by fund, Operating first (owner, 2026-11-30: reserve income
    # read as operating income); each group with its subtotal.
    ctx["expense_groups"] = fund_groups(fy_months, plan, done, "expense")
    ctx["income_groups"] = fund_groups(fy_months, plan, done, "income", one_off=one_off)
    ctx["expense_left_out"] = left_out_note(ctx["expense_groups"])
    ctx["income_left_out"] = left_out_note(ctx["income_groups"])
    ctx["seasonal_expense"] = [r for g in ctx["expense_groups"] for r in g["rows"]]
    ctx["seasonal_income"] = [r for g in ctx["income_groups"] for r in g["rows"]]
    # The tile's operating expenses and the Operating group reconcile:
    # anything the group does not hold is its own row (none while every
    # operating account is a row; kept so a filter can never hide spending).
    op = next((g for g in ctx["expense_groups"] if g["fund"] == "operating"), None)
    in_table = op["subtotal"]["actual"] if op else 0
    ctx["other_operating_expense"] = ctx["working"]["expense"] - in_table
    # Collections over time.
    coll = [
        (m, m.collections) for m in all_months if m.collections and m.collections.get("homes_total")
    ]
    ctx["collection_rows"] = [
        {
            "month": m.month,
            "source": m.source,
            "basis": m.basis_label,
            "paid": c["homes_paid"],
            "total": c["homes_total"],
            "percent": (c["homes_paid"] or 0) * 100 // c["homes_total"],
            "prepaid_total": c.get("prepaid_total"),
            "prepaid_homes": c.get("prepaid_homes"),
            "owed_total": c.get("owed_total"),
        }
        for m, c in coll
    ]
    if coll:
        ctx["chart_collections"] = charts.line_chart(
            [m.label for m, _c in coll],
            [("Homes paid up (%)", "c-line", [r["percent"] for r in ctx["collection_rows"]])],
            title="Homes paid up, as a share of all homes",
            desc="Percent of homes with nothing owed at each month end. The table gives the "
            "counts. " + basis_line(source_note([m for m, _c in coll])),
            percent=True,
            marker_at=_marker([m for m, _c in coll]),
            marker_label="Portal books start",
        )
    # Reserve path, the minimum and a year-end forecast.
    minimum = _reserve_minimum()
    points = [m.closing["reserve"] for m in all_months]
    known = [
        (m.month, m.closing["reserve"]) for m in all_months if m.closing["reserve"] is not None
    ]
    forecast = None
    if len(known) >= 2 and not ctx["past"]:
        recent = known[-7:]
        per_month = (recent[-1][1] - recent[0][1]) // max(1, len(recent) - 1)
        _s, fy_end = periods.year_bounds(fy)
        left = len(pk.months_between(pk.next_month(known[-1][0]), fy_end.replace(day=1)))
        forecast = {
            "per_month": per_month,
            "months_left": left,
            "year_end": known[-1][1] + per_month * left,
            "below_minimum": minimum is not None and known[-1][1] + per_month * left < minimum,
        }
    ctx["reserve_minimum"] = minimum
    ctx["reserve_forecast"] = forecast
    if any(v is not None for v in points):
        ctx["chart_reserve_path"] = charts.line_chart(
            [m.label for m in all_months],
            [("Reserve fund", "c-line", points)],
            title="Reserve fund against the minimum",
            desc="The reserve fund's balance at each month end"
            + (", with the board's minimum as a horizontal line" if minimum is not None else "")
            + ". The table gives the same figures. "
            + ctx["basis_line"],
            marker_at=_marker(all_months),
            marker_label="Portal books start",
            threshold=minimum,
            threshold_label="Minimum" if minimum is not None else "",
        )
    # Year over year by category, regular and one-off income apart.
    yoy: dict[str, dict[str, dict[int, int]]] = {
        "expense": defaultdict(lambda: defaultdict(int)),
        "income": defaultdict(lambda: defaultdict(int)),
        "one_off": defaultdict(lambda: defaultdict(int)),
    }
    for m in all_months:
        year = periods.fiscal_year_of(m.month)
        for account, v in m.expense.items():
            yoy["expense"][account][year] += v
        for account, v in m.income.items():
            yoy["one_off" if account in one_off else "income"][account][year] += v
    year_list = [y["fiscal_year"] for y in ctx["years"]]
    ctx["year_list"] = year_list
    ctx["yoy_sections"] = [
        ("expense", "Spending"),
        ("income", "Regular income"),
        ("one_off", "One-off income"),
    ]
    ctx["yoy"] = {
        kind: [
            {
                "label": a,
                "values": [rows[a].get(y, 0) for y in year_list],
                # (year, amount): the phone layout labels each amount with its year.
                "cells": [(y, rows[a].get(y, 0)) for y in year_list],
            }
            for a in sorted(rows, key=lambda a: -sum(rows[a].values()))
        ]
        for kind, rows in yoy.items()
    }
    # Cost per home per month, by year.
    homes = _homes_total(all_months)
    ctx["homes"] = homes
    ctx["cost_per_home"] = [
        {
            "fiscal_year": y["fiscal_year"],
            "months": y["months"],
            "per_home_month": (y["spending"] // (homes * y["months"]))
            if homes and y["months"]
            else None,
        }
        for y in ctx["years"]
    ]
    # Cash runway: operating cash over the average monthly operating spending
    # of the last six months.
    last6 = all_months[-6:]
    avg_op = sum(m.expense_fund["operating"] for m in last6) // len(last6) if last6 else 0
    funds = ctx["funds"]  # today's, or the shown past year's end
    ctx["runway"] = {
        "cash": funds.operating,
        "avg_spending": avg_op,
        "months": (funds.operating * 10 // avg_op) / 10 if avg_op > 0 else None,
    }
    ctx["one_off"] = sorted(one_off)
    ctx["income_accounts"] = sorted({a for m in all_months for a in m.income})
    ctx["anomalies"] = anomaly_links()
    return ctx


def _homes_total(series: list[Month]) -> int:
    for m in reversed(series):
        if m.collections and m.collections.get("homes_total"):
            return m.collections["homes_total"]
    from community.models import Lot

    with system_access("insights: homes"):
        return Lot.objects.count()
