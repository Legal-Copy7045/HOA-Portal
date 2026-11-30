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


def historic_months() -> dict[datetime.date, Month]:
    """The historic layer by month (current versions only), each with the
    basis its package stated."""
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
            m.income[services.account_for(v, maps)] += amount
            m.income_fund[fund] += amount
        elif kind == "expense":
            m.expense[services.account_for(v, maps)] += amount
            m.expense_fund[fund] += amount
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
            elif kind == EXPENSE:
                m.expense[account] += net
                if fund in m.expense_fund:
                    m.expense_fund[fund] += net
            elif kind == EQUITY and account == TRANSFER_ACCOUNT and fund == "reserve":
                m.to_reserve += -net
            if account in cash and fund in running:
                running[fund] += net
        m.closing = dict(running)
        m.collections = collections_at(end)
        out[day] = m
        day = pk.next_month(day)
    return out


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
    return first or go_live()


# --- Budgets ---------------------------------------------------------------------------------


def _spread(annual: int) -> list[int]:
    base = annual // 12
    out = [base] * 12
    out[-1] += annual - base * 12
    return out


def budget(fiscal_year: int) -> dict:
    """The year's budget by account and fiscal month: the portal's adopted
    budget, else the historic layer's budget rows. ``{"source", "income":
    {account: [12]}, "expense": {account: [12]}}``.

    INTEGRATION HOOK (0.48.0 budgets with monthly amounts and versions): the
    monthly figures come from ``BudgetLine.monthly_cents()``, where the
    monthly phasing lands; when budgets gain versions, read the adopted
    version here."""
    from ledger.books import periods
    from ledger.books.statements import _budget_account
    from ledger.historic import services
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
            account = _budget_account(line, gl) or line.name
            monthly = list(line.monthly_cents())[:12]
            row = out[line.kind][account]
            for i, v in enumerate(monthly):
                row[i] += v
        out["source"] = LIVE
        return out
    keys = periods.year_months(fiscal_year)
    index = {int(k[5:7]): i for i, k in enumerate(keys)}
    maps = services.mapping()
    found = False
    for v in services.current_values("budgets"):
        if v.get("fiscal_year") != fiscal_year or v.get("kind") not in ("income", "expense"):
            continue
        found = True
        row = out[v["kind"]][services.account_for(v, maps)]
        if v.get("month"):
            row[index[v["month"]]] += v["amount"]
        else:
            for i, x in enumerate(_spread(v["amount"])):
                row[i] += x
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


def _category_rows(fy_months: list[Month], plan: dict, done: int, kind: str) -> list[dict]:
    actual: dict[str, int] = defaultdict(int)
    by_month: dict[str, list[int]] = defaultdict(lambda: [0] * 12)
    for i, m in enumerate(fy_months):
        for account, v in getattr(m, kind).items():
            actual[account] += v
            by_month[account][i] += v
    rows = []
    for account in sorted(set(actual) | set(plan[kind])):
        planned = plan[kind].get(account, [0] * 12)
        ytd = sum(planned[:done])
        annual = sum(planned)
        a = actual.get(account, 0)
        if not annual and not a:
            continue
        if not annual:
            status = "Not in the budget"
        elif kind == "expense":
            status = (
                "On track for the time of year"
                if a <= ytd + ytd // 20
                else "Above the budget for the time of year"
            )
        else:
            status = (
                "On track for the time of year"
                if a + ytd // 20 >= ytd
                else "Below the budget for the time of year"
            )
        rows.append(
            {
                "label": account,
                "actual": a,
                "budget_ytd": ytd,
                "annual": annual,
                "planned": planned,
                "months": by_month[account],
                "status": status,
                "over": kind == "expense" and annual and a > ytd + ytd // 20,
            }
        )
    rows.sort(key=lambda r: -max(r["actual"], r["annual"]))
    return rows


def _money(cents: int) -> str:
    from core.money import format_cents

    return format_cents(cents)


# --- Owners: "Where our money stands" ---------------------------------------------------------


def owner_view(today: datetime.date | None = None, *, board: bool = False) -> dict:
    """The owners' page. How many homes are paid up is the board's to know,
    never on the owners' page or in its notes (owner, 2026-11-29); the
    board's view passes ``board=True``."""
    from ledger import charts, owner_finance

    today = today or timezone.localdate()
    last = last_complete_month(today)
    first_data = first_month_with_data()
    fy, done = _fiscal(today)
    all_months = months(first_data, last) if first_data else []
    by_day = {m.month: m for m in all_months}
    fy_months = [by_day.get(d) or Month(d, LIVE) for d in done]
    funds = owner_finance.fund_balances(today)
    surplus = sum(
        m.income_fund["operating"] - m.expense_fund["operating"] - m.to_reserve for m in fy_months
    )
    latest_collections = (
        next((m.collections for m in reversed(all_months) if m.collections), None)
        if board
        else None
    )
    recent = all_months[-12:]
    plan = budget(fy)
    spend = _category_rows(fy_months, plan, len(done), "expense")
    reserve_points = [m.closing["reserve"] for m in all_months]
    years = _years(all_months)
    ctx = {
        "today": today,
        "through": last,
        "fiscal_year": fy,
        "months_done": len(done),
        "funds": funds,
        "surplus": surplus,
        "collections": latest_collections,
        "recent": recent,
        "spend": spend,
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
                ("Money in", "c-in", [m.total_income for m in recent]),
                ("Money out", "c-out", [m.total_expense for m in recent]),
            ],
            title="Money in and money out, last 12 months",
            desc="Bars for each month; the table below gives the same figures. "
            + basis_line(source_note(recent)),
        )
    if spend:
        ctx["chart_spend"] = charts.budget_bars(
            spend[:10],
            title=f"Spending by category, {fy} so far, against the budget",
            desc="Each bar is spending so far this year; the mark is the budget for the "
            "time of year. The table below gives the same figures.",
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


def owner_notes(ctx: dict) -> list[str]:
    """Plain-English notes made from the figures (no AI): each sentence names
    a total the page shows."""
    notes = []
    spend = ctx["spend"]
    total_ytd = sum(r["budget_ytd"] for r in spend)
    total_actual = sum(r["actual"] for r in spend)
    if total_ytd:
        pct = total_actual * 100 // total_ytd
        if pct <= 105:
            notes.append(
                f"Spending so far in {ctx['fiscal_year']} is {pct}% of the budget for the time of "
                "year: on track."
            )
        else:
            notes.append(
                f"Spending so far in {ctx['fiscal_year']} is {pct}% of the budget for the time of "
                "year: above plan."
            )
        over = [r for r in spend if r["over"]]
        if over:
            biggest = max(over, key=lambda r: r["actual"] - r["budget_ytd"])
            notes.append(
                f"{biggest['label']} is the category furthest above its budget so far "
                f"({_money(biggest['actual'] - biggest['budget_ytd'])} over)."
            )
    if spend:
        top = max(spend, key=lambda r: r["actual"])
        if top["actual"] and total_actual:
            notes.append(
                f"The largest spending so far this year is {top['label']} "
                f"({top['actual'] * 100 // total_actual}% of spending)."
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
    if ctx["surplus"] >= 0:
        notes.append(
            f"So far this year the operating fund has a surplus of {_money(ctx['surplus'])}."
        )
    else:
        notes.append(
            f"So far this year the operating fund has a deficit of {_money(-ctx['surplus'])}."
        )
    if ctx["sources"]["historic"]:
        end = ctx["sources"]["historic_end"]
        notes.append(
            f"Figures up to {end:%B %Y} are unaudited, from management company reports; later "
            "figures are from the portal's books."
        )
    return notes


# --- The board's insights page -----------------------------------------------------------------


def board_view(today: datetime.date | None = None) -> dict:
    from ledger import charts, owner_finance

    ctx = owner_view(today, board=True)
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
    ctx["seasonal_expense"] = _category_rows(fy_months, plan, done, "expense")
    ctx["seasonal_income"] = [
        r for r in _category_rows(fy_months, plan, done, "income") if r["label"] not in one_off
    ]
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
    if len(known) >= 2:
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
    ctx["yoy"] = {
        kind: [
            {"label": a, "values": [rows[a].get(y, 0) for y in year_list]}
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
    funds = owner_finance.fund_balances(today)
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
