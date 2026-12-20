"""Historic budgets on the Budgets page (owner, 2026-11-30: "The imported
history should update the budget data").

A read-only view over the historic layer (D129): for a fiscal year with
imported ``budgets.csv`` rows, the planned figures are those rows mapped to
the chart with the same mapping the import uses for lines
(``services.account_for``), and the actual figures are the imported income
and expense lines of the year's months, signed as D139 item 7 says (a credit
or reversal nets its own category). Nothing here writes: a historic budget is
never a portal ``Budget``, cannot be edited, adopted or versioned, and always
reads the newest values (``services.current_values``), so a corrected
package that the board accepted shows at once.

The shapes match ``ledger.services.budget_vs_actual`` and
``budget_versions.summary`` so the budget page's grid (``budget_grid``)
renders them unchanged. Integer cents throughout.
"""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass

from ledger.historic import package as pk
from ledger.historic import services

INCOME, EXPENSE, RESERVE = "income", "expense", "reserve"
# The reserve fund's own income and spending (budgets.csv and lines.csv
# ``fund`` reserve: reserve interest, a reserve project): their own group,
# never in the operating figures (0.53.0 full check).
RESERVE_INCOME, RESERVE_EXPENSE = "reserve_income", "reserve_expense"
KIND_LABELS = {
    INCOME: "Income",
    EXPENSE: "Expense",
    RESERVE: "Reserve contribution",
    RESERVE_INCOME: "Reserve fund income",
    RESERVE_EXPENSE: "Reserve fund expense",
}
OPERATING_KINDS = (INCOME, EXPENSE)
RESERVE_FUND_KINDS = (RESERVE_INCOME, RESERVE_EXPENSE)
RESERVE_NAME = "Transfer to the reserve fund"


def _line_kind(v: dict) -> str:
    """A row's kind keyed by fund: an operating (or unstated) fund's income
    and expense as they are, the reserve fund's as its own kinds."""
    kind = v.get("kind")
    if v.get("fund") == "reserve" and kind in OPERATING_KINDS:
        return RESERVE_INCOME if kind == INCOME else RESERVE_EXPENSE
    return kind


@dataclass(frozen=True)
class HistoricLine:
    """One line of a historic budget: a chart account and its side. Has the
    attributes the budget templates read from a ``BudgetLine``."""

    name: str
    kind: str
    annual_cents: int = 0
    pk = None

    def get_kind_display(self) -> str:
        return KIND_LABELS.get(self.kind, self.kind)


def spread(annual: int) -> list[int]:
    """An annual amount over twelve months, the remainder in the last one."""
    base = annual // 12
    out = [base] * 12
    out[-1] += annual - base * 12
    return out


def _fiscal_index(fiscal_year: int) -> dict[tuple[int, int], int]:
    from ledger.services import fiscal_months

    return {ym: i for i, ym in enumerate(fiscal_months(fiscal_year))}


def years() -> list[int]:
    """Every fiscal year with imported budget rows, oldest first."""
    found = set()
    for v in services.current_values("budgets"):
        if v.get("fiscal_year") and v.get("amount") is not None:
            found.add(v["fiscal_year"])
    return sorted(found)


def _reserve_flow(rows: list[tuple[str, str, int]]) -> int:
    """Net transfers into the reserve fund, from (fund, kind, cents). A
    transfer appears once on each side: the reserve side counts when there is
    one, else the operating side (never both)."""
    reserve = [(k, c) for f, k, c in rows if f == "reserve"]
    if reserve:
        return sum(c if k == "transfer_in" else -c for k, c in reserve)
    return sum(c if k == "transfer_out" else -c for f, k, c in rows if f == "operating")


def planned(fiscal_year: int) -> dict[tuple[str, str], list[int]]:
    """(kind, account) -> twelve fiscal months of the year's historic budget;
    kind income or expense (the operating fund), reserve (the planned
    transfer to the reserve), or reserve_income / reserve_expense (the
    reserve fund's own, by the row's ``fund``)."""
    index = {m: i for (_y, m), i in _fiscal_index(fiscal_year).items()}
    maps = services.mapping()
    out: dict[tuple[str, str], list[int]] = defaultdict(lambda: [0] * 12)
    transfers: dict[int | None, list[tuple[str, str, int]]] = defaultdict(list)
    for v in services.current_values("budgets"):
        if v.get("fiscal_year") != fiscal_year or v.get("amount") is None:
            continue
        kind = _line_kind(v)
        if kind in OPERATING_KINDS + RESERVE_FUND_KINDS:
            row = out[(kind, services.account_for(v, maps))]
            if v.get("month"):
                row[index[v["month"]]] += v["amount"]
            else:
                for i, x in enumerate(spread(v["amount"])):
                    row[i] += x
        elif kind in ("transfer_in", "transfer_out"):
            transfers[v.get("month")].append((v.get("fund"), kind, v["amount"]))
    if transfers:
        row = out[(RESERVE, RESERVE_NAME)]
        for month, rows in transfers.items():
            cents = _reserve_flow(rows)
            if month:
                row[index[month]] += cents
            else:
                for i, x in enumerate(spread(cents)):
                    row[i] += x
    return dict(out)


def actual(fiscal_year: int) -> dict[tuple[str, str], list[int]]:
    """(kind, account) -> twelve fiscal months of the imported lines of the
    year (income and expense signed per D139, keyed by fund as ``planned``;
    transfers into the reserve)."""
    index = _fiscal_index(fiscal_year)
    maps = services.mapping()
    out: dict[tuple[str, str], list[int]] = defaultdict(lambda: [0] * 12)
    transfers: dict[int, list[tuple[str, str, int]]] = defaultdict(list)
    for v in services.current_values("lines"):
        day = pk.parse_month(v.get("month", ""))
        if day is None or v.get("amount") is None:
            continue
        i = index.get((day.year, day.month))
        if i is None:
            continue
        kind = _line_kind(v)
        if kind in OPERATING_KINDS + RESERVE_FUND_KINDS:
            out[(kind, services.account_for(v, maps))][i] += v["amount"]
        elif kind in ("transfer_in", "transfer_out"):
            transfers[i].append((v.get("fund"), kind, v["amount"]))
    for i, rows in transfers.items():
        out[(RESERVE, RESERVE_NAME)][i] += _reserve_flow(rows)
    return dict(out)


_ORDER = {INCOME: 0, EXPENSE: 1, RESERVE: 2, RESERVE_INCOME: 3, RESERVE_EXPENSE: 4}


def report(fiscal_year: int) -> dict | None:
    """The historic budget of ``fiscal_year`` in the shape of
    ``services.budget_vs_actual`` (``months``, ``rows``), with ``summary``
    in the shape of ``budget_versions.summary``; None without budget rows."""
    from ledger.services import fiscal_months

    plan = planned(fiscal_year)
    if not plan:
        return None
    done = actual(fiscal_year)
    rows = []
    for kind, account in sorted(set(plan) | set(done), key=lambda k: (_ORDER[k[0]], k[1])):
        p = plan.get((kind, account), [0] * 12)
        a = done.get((kind, account), [0] * 12)
        rows.append(
            {
                "line": HistoricLine(account, kind, sum(p)),
                "planned": p,
                "actual": a,
                "planned_total": sum(p),
                "actual_total": sum(a),
                "variance": sum(a) - sum(p),
            }
        )
    return {
        "fiscal_year": fiscal_year,
        "months": fiscal_months(fiscal_year),
        "rows": rows,
        "summary": summary(plan),
    }


def summary(plan: dict[tuple[str, str], list[int]]) -> dict:
    """Operating income, expenses, the reserve transfer and what is left, per
    month and for the year (the keys of ``budget_versions.summary``). The
    reserve fund's own income and expense are not operating: they are
    totalled apart (``reserve_fund_income_total``, ``..._expense_total``)."""
    income, expense, reserve = [0] * 12, [0] * 12, [0] * 12
    reserve_fund = {RESERVE_INCOME: 0, RESERVE_EXPENSE: 0}
    for (kind, _account), values in plan.items():
        if kind in RESERVE_FUND_KINDS:
            reserve_fund[kind] += sum(values)
            continue
        target = {INCOME: income, EXPENSE: expense, RESERVE: reserve}[kind]
        for i, c in enumerate(values):
            target[i] += c
    net = [income[i] - expense[i] - reserve[i] for i in range(12)]
    return {
        "income": income,
        "expense": expense,
        "reserve": reserve,
        "net": net,
        "income_total": sum(income),
        "expense_total": sum(expense),
        "reserve_total": sum(reserve),
        "net_total": sum(net),
        "balanced": sum(net) == 0,
        "month_totals": [income[i] + expense[i] + reserve[i] for i in range(12)],
        "reserve_fund_income_total": reserve_fund[RESERVE_INCOME],
        "reserve_fund_expense_total": reserve_fund[RESERVE_EXPENSE],
    }


def owner_summary(fiscal_year: int) -> dict | None:
    """The owners' budget summary (the keys of ``services.budget_summary``)
    for a historic year: lines with their annual amounts."""
    plan = planned(fiscal_year)
    if not plan:
        return None
    lines = [
        HistoricLine(account, kind, sum(values))
        for (kind, account), values in sorted(
            plan.items(), key=lambda kv: (_ORDER[kv[0][0]], kv[0][1])
        )
        if kind not in RESERVE_FUND_KINDS  # the operating budget and the transfer only
    ]
    s = summary(plan)
    return {
        "lines": lines,
        "income": s["income_total"],
        "expense": s["expense_total"] + s["reserve_total"],
        "reserve": s["reserve_total"],
        "operating_expense": s["expense_total"],
        "net": s["net_total"],
    }


LINE_KINDS = {
    "income": ("income",),
    "expense": ("expense",),
    "transfer": ("transfer_in", "transfer_out"),
}


def lines_for(fiscal_year: int, *, fund: str = "", kind: str = "") -> list[dict]:
    """The imported lines of a fiscal year (the newest values), optionally of
    one fund and one kind (income, expense, or transfer for both transfer
    kinds), each with its chart account: the source behind a Finance insights
    figure. Board pages only (``historic.view``)."""
    index = _fiscal_index(fiscal_year)
    kinds = LINE_KINDS.get(kind)
    maps = services.mapping()
    out = []
    for v in services.current_values("lines"):
        day = pk.parse_month(v.get("month", ""))
        if day is None or (day.year, day.month) not in index or v.get("amount") is None:
            continue
        if fund and v.get("fund") != fund:
            continue
        if kinds and v.get("kind") not in kinds:
            continue
        out.append({**v, "day": day, "account": services.account_for(v, maps)})
    out.sort(key=lambda r: (r["day"], r.get("fund", ""), r.get("kind", ""), r["account"]))
    return out
