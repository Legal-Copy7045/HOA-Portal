"""The month-end sections of the financial statements (owner 2026-12-12:
"extend the Financial Statements feature to include the missing elements").

Each function reads the books (``ledger.books.journal``) and the records
other pages already show, and writes nothing:

* ``cash_flow``: cash at the start and end of the period by fund, and what
  moved it: operating receipts and payments, reserve replacements, investing
  (investments bought or matured) and financing (transfers and loans between
  funds); with the months of operating spending the operating cash covers.
* ``variance``: each budget line for the period and the year to date against
  its budget, and each income and expense account against the previous
  period and the same period a year earlier; a swing of at least
  ``MATERIAL_CENTS`` and ``MATERIAL_PERCENT`` is flagged material.
* ``payables``: what the association owes vendors by age
  (``ledger.payables.aging``) and what falls due in the next three months
  (approved invoices and active contracts).
* ``roll_forwards``: every balance-sheet account other than cash (prepaid
  expenses, accounts payable, investments, loans between funds, owner
  receivables...) from the period's opening to its closing balance; the
  reserve fund's replacement spending; the loans between funds; the
  adjusting journal entries approved in the period.

All amounts are integer cents. An HOA has no cost of goods sold or gross
margin, and its replacements are reserve fund expenses (no depreciation).
"""

from __future__ import annotations

import calendar
import datetime
from collections import defaultdict

from core.scoping import internal
from ledger.books import funds, journal, periods
from ledger.books.funds import (
    ASSET,
    EXPENSE,
    FUND_LABELS,
    FUNDS,
    INCOME,
    LIABILITY,
    LOAN_PAYABLE_ACCOUNT,
    LOAN_RECEIVABLE_ACCOUNT,
    PETTY_CASH_ACCOUNT,
    TRANSFER_ACCOUNT,
)
from ledger.books.models import Fund, PeriodKind

# A swing is material when it is at least $500 and at least 10% of what it
# is compared with (anything from nothing counts as 100%).
MATERIAL_CENTS = 50000
MATERIAL_PERCENT = 10
UPCOMING_MONTHS = 3


def material(change: int, base: int) -> bool:
    if abs(change) < MATERIAL_CENTS:
        return False
    return base == 0 or abs(change) * 100 >= MATERIAL_PERCENT * abs(base)


def percent(change: int, base: int) -> int | None:
    """The change as a whole percent of ``base`` (None when base is zero)."""
    if not base:
        return None
    return round(change * 100 / abs(base))


def _effective_start(start: datetime.date) -> datetime.date | None:
    """The first day the period's movements are read from: the day after the
    books' start at the earliest (the opening balances are dated the start)."""
    first = funds.books_start()
    if first is None:
        return None
    return max(start, first + datetime.timedelta(days=1))


# --- Periods to compare with ------------------------------------------------------------------


def _shift_year(day: datetime.date, years: int) -> datetime.date:
    year = day.year + years
    return day.replace(year=year, day=min(day.day, calendar.monthrange(year, day.month)[1]))


def comparisons(period: dict) -> list[dict]:
    """The previous period (the month before, or the fiscal year before) and,
    for a month, the same month a year earlier."""
    start, end = period["start"], period["end"]
    out = []
    if period["kind"] == PeriodKind.MONTH:
        prev_end = start - datetime.timedelta(days=1)
        prev_start = prev_end.replace(day=1)
        out.append(
            {
                "key": "previous",
                "label": f"{prev_start:%B %Y}",
                "start": prev_start,
                "end": prev_end,
            }
        )
        ly_start, ly_end = _shift_year(start, -1), _shift_year(end, -1)
        ly_end = ly_end.replace(day=calendar.monthrange(ly_end.year, ly_end.month)[1])
        out.append(
            {"key": "last_year", "label": f"{ly_start:%B %Y}", "start": ly_start, "end": ly_end}
        )
    elif period["kind"] == PeriodKind.YEAR:
        fy = period["fiscal_year"] - 1
        s, e = periods.year_bounds(fy)
        out.append({"key": "previous", "label": f"Fiscal year {fy}", "start": s, "end": e})
    else:  # a range of dates (the audit export): the same length just before
        days = (end - start).days + 1
        prev_end = start - datetime.timedelta(days=1)
        prev_start = prev_end - datetime.timedelta(days=days - 1)
        out.append(
            {
                "key": "previous",
                "label": f"{prev_start:%b %-d, %Y} to {prev_end:%b %-d, %Y}",
                "start": prev_start,
                "end": prev_end,
            }
        )
    first = funds.books_start()
    for c in out:
        # A column heading short enough for the PDF's grid.
        c["short"] = (
            f"FY{period['fiscal_year'] - 1}"
            if period["kind"] == PeriodKind.YEAR
            else f"{c['start']:%b %Y}"
        )
        # Before the books started there is nothing to compare with.
        c["available"] = first is not None and c["end"] > first
    return out


# --- Cash flow ----------------------------------------------------------------------------------

OPERATING_IN = "operating_in"
OPERATING_OUT = "operating_out"
RESERVE_PROJECTS = "reserve_projects"
INVESTING = "investing"
FINANCING = "financing"
OTHER = "other"
FLOW_LABELS = {
    OPERATING_IN: "Received: owner payments and other income",
    OPERATING_OUT: "Paid: operating spending",
    RESERVE_PROJECTS: "Paid: reserve replacements and repairs",
    INVESTING: "Investments bought (-) or matured (+)",
    FINANCING: "Transfers and loans between funds",
    OTHER: "Other cash movements",
}
FLOW_ORDER = [OPERATING_IN, OPERATING_OUT, RESERVE_PROJECTS, INVESTING, FINANCING, OTHER]


def cash_accounts() -> set[str]:
    from ledger.models import AccountingSetup

    names = {s.gl_account for s in funds.accounts()}
    if not names:
        names = {AccountingSetup.get().accounts()["cash"]}
    return names | {PETTY_CASH_ACCOUNT}


def _investment_accounts() -> set[str]:
    from ledger import investments

    # Read only: ``investments.asset_account`` would add the account to the chart.
    return set(investments.ASSET_ACCOUNTS.values())


def _classify(cash_cents: int, fund: str, other, invest: set[str]) -> str:
    """Where one cash movement goes, by the account on its other side."""
    if other is None:
        return OTHER
    account, kind = other.account, other.account_kind
    if account in (TRANSFER_ACCOUNT, LOAN_RECEIVABLE_ACCOUNT, LOAN_PAYABLE_ACCOUNT):
        return FINANCING
    if account in invest:
        return INVESTING
    if fund == Fund.RESERVE and kind == EXPENSE:
        return RESERVE_PROJECTS
    if kind in (INCOME, EXPENSE, ASSET, LIABILITY):
        return OPERATING_IN if cash_cents > 0 else OPERATING_OUT
    return OTHER


def _cash_by_fund(as_of: datetime.date, basis: str, cash: set[str]) -> dict[str, int]:
    b = journal.balances_as_of(as_of, basis)
    return {f: sum(v for a, v in b.by_kind(ASSET, f).items() if a in cash) for f in FUNDS}


@internal("books: cash_flow")
def cash_flow(start: datetime.date, end: datetime.date, basis: str) -> dict:
    """The period's cash flow statement by fund (direct method): opening cash,
    each kind of movement, closing cash; ``adds_up`` checks the arithmetic."""
    cash = cash_accounts()
    rows = {f: dict.fromkeys(FLOW_ORDER, 0) for f in FUNDS}
    invest = _investment_accounts()
    eff = _effective_start(start)
    if eff is None or end < eff:
        opening = closing = _cash_by_fund(end, basis, cash)
    else:
        opening = _cash_by_fund(eff - datetime.timedelta(days=1), basis, cash)
        closing = _cash_by_fund(end, basis, cash)
        by_pair = defaultdict(list)
        for line in journal.journal(eff, end, basis):
            by_pair[line.pair].append(line)
        for lines in by_pair.values():
            others = [ln for ln in lines if ln.account not in cash]
            for ln in lines:
                if ln.account not in cash or ln.fund not in rows:
                    continue
                cents = ln.debit - ln.credit
                if not others:
                    # Between two of the association's own accounts.
                    kind = FINANCING if any(o.fund != ln.fund for o in lines) else OTHER
                else:
                    kind = _classify(cents, ln.fund, others[0], invest)
                rows[ln.fund][kind] += cents
    out = {}
    for f in FUNDS:
        net = sum(rows[f].values())
        out[f] = {
            "label": FUND_LABELS[f],
            "opening": opening.get(f, 0),
            "rows": [(FLOW_LABELS[k], rows[f][k]) for k in FLOW_ORDER if rows[f][k]],
            "net": net,
            "closing": closing.get(f, 0),
            "adds_up": opening.get(f, 0) + net == closing.get(f, 0),
        }
    total_closing = sum(v["closing"] for v in out.values())
    return {
        "funds": out,
        "opening": sum(v["opening"] for v in out.values()),
        "net": sum(v["net"] for v in out.values()),
        "closing": total_closing,
        "runway": runway(end, basis, out[Fund.OPERATING]["closing"]),
    }


def runway(end: datetime.date, basis: str, operating_cash: int) -> dict:
    """Months of operating spending the operating cash covers: the average of
    the last three months' operating expenses, else the budget's."""
    from ledger.books import statements

    last_start = (end.replace(day=1) - datetime.timedelta(days=1)).replace(day=1)
    last_start = (last_start - datetime.timedelta(days=1)).replace(day=1)
    first = funds.books_start()
    spent, months, source = 0, 0, "the last three months"
    if first is not None:
        s = max(last_start, first + datetime.timedelta(days=1))
        if s <= end:
            inc = statements.income_statement(s, end, Fund.OPERATING, basis)
            months = len(inc["months"])
            spent = inc["expense_total"]
    if not spent:
        from ledger.budget_versions import monthly_operating_expense

        planned = monthly_operating_expense([periods.next_month(end.replace(day=1))])
        spent, months, source = (
            (planned[0], 1, "the budget") if planned and planned[0] else (0, 0, "")
        )
    monthly = spent // months if months else 0
    return {
        "monthly_spending": monthly,
        "source": source,
        "months": round(max(operating_cash, 0) / monthly, 1) if monthly > 0 else None,
    }


# --- Variance -----------------------------------------------------------------------------------


def _planned_through(planned: list[int], months: list[datetime.date], day: datetime.date) -> int:
    """The budget from the fiscal year's start to the end of ``day``: whole
    months, and the share of ``day``'s month by days."""
    total = 0
    for m, cents in zip(months, planned, strict=False):
        last = m.replace(day=calendar.monthrange(m.year, m.month)[1])
        if last <= day:
            total += cents
        elif m.replace(day=1) <= day:
            total += cents * day.day // last.day
    return total


def _line_totals(fiscal_year: int, through: datetime.date | None, basis: str) -> dict:
    """{line id: (name, kind, planned through, actual through)} for the
    adopted budget (two lines may have the same name)."""
    from ledger.books import statements

    start, _end = periods.year_bounds(fiscal_year)
    if through is not None and through < start:
        return {}
    bva = statements.budget_vs_actual(fiscal_year, through=through, basis=basis)
    month_starts = [m.replace(day=1) for m in bva["months"]]
    out = {}
    for r in bva["rows"]:
        planned = (
            _planned_through(r["planned"], month_starts, through) if through else r["planned_total"]
        )
        out[r["line"].pk] = (r["name"], r["kind"], planned, r["actual_total"])
    return out


@internal("books: variance")
def variance(period: dict, basis: str, income: dict, budget: dict) -> dict:
    """Budget lines (period and year to date) and income and expense accounts
    (against the previous period and a year earlier), material swings flagged."""
    from ledger.books import statements

    fy = period["fiscal_year"]
    fy_start, _ = periods.year_bounds(fy)
    end = period["end"]
    through_end = _line_totals(fy, end, basis)
    before = (
        _line_totals(fy, period["start"] - datetime.timedelta(days=1), basis)
        if period["start"] > fy_start
        else {}
    )
    lines = []
    for line_id, (name, kind, planned_ytd, actual_ytd) in through_end.items():
        *_name, planned_before, actual_before = before.get(line_id, (name, kind, 0, 0))
        planned, actual = planned_ytd - planned_before, actual_ytd - actual_before
        # Spending over budget and income under budget are unfavourable.
        sign = -1 if kind == "expense" else 1
        lines.append(
            {
                "name": name,
                "kind": kind,
                "planned": planned,
                "actual": actual,
                "change": actual - planned,
                "percent": percent(actual - planned, planned),
                "material": material(actual - planned, planned),
                "favourable": sign * (actual - planned) >= 0,
                "planned_ytd": planned_ytd,
                "actual_ytd": actual_ytd,
                "change_ytd": actual_ytd - planned_ytd,
                "material_ytd": material(actual_ytd - planned_ytd, planned_ytd),
            }
        )
    compares = comparisons(period)
    other = {}
    for c in compares:
        if c["available"]:
            st = statements.income_statement(c["start"], c["end"], basis=basis)
            other[c["key"]] = {
                r["account"]: r["total"] for r in st["income_rows"] + st["expense_rows"]
            }
        else:
            other[c["key"]] = None
    now = {r["account"]: (INCOME, r["total"]) for r in income["income_rows"]}
    now.update({r["account"]: (EXPENSE, r["total"]) for r in income["expense_rows"]})
    names = set(now)
    for values in other.values():
        names |= set(values or {})
    accounts = []
    for account in sorted(names):
        kind, cents = now.get(account, (funds.account_kind(account), 0))
        row = {"account": account, "kind": kind, "amount": cents, "against": []}
        for c in compares:
            values = other[c["key"]]
            if values is None:
                row["against"].append(None)
                continue
            base = values.get(account, 0)
            row["against"].append(
                {
                    "amount": base,
                    "change": cents - base,
                    "percent": percent(cents - base, base),
                    "material": material(cents - base, base),
                }
            )
        accounts.append(row)
    return {
        "material_cents": MATERIAL_CENTS,
        "material_percent": MATERIAL_PERCENT,
        "has_budget": budget.get("budget") is not None,
        "lines": lines,
        "comparisons": compares,
        "accounts": [r for r in accounts if r["kind"] in (INCOME, EXPENSE)],
        "material_count": sum(1 for r in lines if r["material"])
        + sum(1 for r in accounts for a in r["against"] if a and a["material"]),
    }


# --- Payables and commitments -------------------------------------------------------------------


def _months_after(end: datetime.date, n: int) -> list[datetime.date]:
    out, m = [], periods.next_month(end.replace(day=1))
    for _ in range(n):
        out.append(m)
        m = periods.next_month(m)
    return out


@internal("books: payables")
def payables(end: datetime.date) -> dict:
    """What the association owes by age at ``end`` and what falls due in the
    next three months: approved invoices by due date, active contracts."""
    from ledger import cashflow
    from ledger import payables as payables_mod

    a = payables_mod.aging(end)
    approved, waiting = a["groups"]
    months = _months_after(end, UPCOMING_MONTHS)
    upcoming = [0] * len(months)
    for vendor in approved.vendors:
        for line in vendor.lines:
            if line.due_on > end:
                for i, m in enumerate(months):
                    last = m.replace(day=calendar.monthrange(m.year, m.month)[1])
                    if m <= line.due_on <= last:
                        upcoming[i] += line.open_cents
    contracts = [0] * len(months)
    contract_rows: dict[int, list] = {}
    for i, contract, cents in cashflow.contract_payments(months):
        contracts[i] += cents
        row = contract_rows.setdefault(contract.pk, [contract, 0])
        row[1] += cents
    past_due = sum(c for label, c in approved.cells if label != "Current")
    return {
        "as_of": end,
        "bucket_labels": a["bucket_labels"],
        "approved": approved,
        "waiting": waiting,
        "past_due": past_due,
        "vendors": [
            {"name": v.vendor.name, "cells": v.cells, "total": v.total} for v in approved.vendors
        ],
        "months": months,
        "invoices_due": upcoming,
        "contracts_due": contracts,
        "contracts": [
            {"name": f"{c.vendor.name}: {c.title}", "cents": cents}
            for c, cents in sorted(contract_rows.values(), key=lambda r: -r[1])
        ],
        "upcoming_total": sum(upcoming) + sum(contracts),
    }


# --- Roll-forwards ------------------------------------------------------------------------------


@internal("books: roll_forwards")
def roll_forwards(period: dict, basis: str, ytd_reserve: dict, reserve: dict) -> dict:
    """Opening, added, taken off and closing for each balance-sheet account
    that is not cash; reserve replacements; loans between funds; adjusting
    journal entries approved in the period."""
    start, end = period["start"], period["end"]
    cash = cash_accounts()
    accounts = []
    eff = _effective_start(start)
    if eff is not None and end >= eff:
        opening = journal.balances_as_of(eff - datetime.timedelta(days=1), basis)
        closing = journal.balances_as_of(end, basis)
        moved: dict = defaultdict(lambda: [0, 0])
        for ln in journal.with_interfund(journal.journal(eff, end, basis)):
            moved[(ln.fund, ln.account)][0] += ln.debit
            moved[(ln.fund, ln.account)][1] += ln.credit
        keys = {
            k
            for k in set(opening.net) | set(closing.net) | set(moved)
            if k[1] not in cash
            and closing.kinds.get(k[1], opening.kinds.get(k[1])) in (ASSET, LIABILITY)
        }
        for fund, account in sorted(
            keys, key=lambda k: (FUNDS.index(k[0]) if k[0] in FUNDS else 9, k[1])
        ):
            kind = closing.kinds.get(account) or opening.kinds.get(account)
            sign = 1 if kind == ASSET else -1
            debit, credit = moved.get((fund, account), (0, 0))
            added, taken = (debit, credit) if kind == ASSET else (credit, debit)
            o = sign * opening.net.get((fund, account), 0)
            c = sign * closing.net.get((fund, account), 0)
            if not (o or c or added or taken):
                continue
            accounts.append(
                {
                    "account": account,
                    "fund": FUND_LABELS.get(fund, fund),
                    "kind": kind,
                    "opening": o,
                    "added": added,
                    "taken": taken,
                    "closing": c,
                    "adds_up": o + added - taken == c,
                }
            )
    reserve_rows = [
        {"account": r["account"], "period": r["total"], "ytd": 0} for r in reserve["expense_rows"]
    ]
    by_name = {r["account"]: r for r in reserve_rows}
    for r in ytd_reserve["expense_rows"]:
        by_name.setdefault(r["account"], {"account": r["account"], "period": 0, "ytd": 0})
        by_name[r["account"]]["ytd"] = r["total"]
    return {
        "accounts": accounts,
        "reserve_spending": sorted(by_name.values(), key=lambda r: r["account"]),
        "reserve_period_total": reserve["expense_total"],
        "reserve_ytd_total": ytd_reserve["expense_total"],
        "loans": _loans(start, end),
        "adjustments": _adjustments(start, end, basis),
    }


def _loans(start: datetime.date, end: datetime.date) -> list[dict]:
    from ledger import interfund
    from ledger.models_finextras import InterfundLoanMovement

    out = []
    for loan in interfund.approved_loans():
        moves = interfund.standing_movements(loan, end)
        before = [m for m in moves if m.on < start]
        during = [m for m in moves if m.on >= start]

        def total(ms, kind):
            return sum(m.amount_cents for m in ms if m.kind == kind)

        opening = total(before, InterfundLoanMovement.ADVANCE) - total(
            before, InterfundLoanMovement.REPAYMENT
        )
        advanced = total(during, InterfundLoanMovement.ADVANCE)
        repaid = total(during, InterfundLoanMovement.REPAYMENT)
        closing = opening + advanced - repaid
        if not (opening or advanced or repaid):
            continue
        nd = interfund.next_due(loan)
        out.append(
            {
                "name": f"Loan {loan.number}: {FUND_LABELS[loan.borrower_fund]} owes the "
                f"{FUND_LABELS[loan.lender_fund].lower()}",
                "opening": opening,
                "advanced": advanced,
                "repaid": repaid,
                "closing": closing,
                "next_due": nd,
            }
        )
    return out


def _adjustments(start: datetime.date, end: datetime.date, basis: str) -> list[dict]:
    from ledger.books import adjustments
    from ledger.models_adjustments import JournalBasis

    out = []
    for entry in adjustments.approved_between(start, end):
        if entry.basis == JournalBasis.ACCRUAL and basis != "accrual":
            continue
        out.append(
            {
                "ref": entry.number,
                "on": entry.decision.posted_on,
                "cents": entry.total_cents,
                "reason": " ".join(entry.reason.split())[:120],
            }
        )
    return sorted(out, key=lambda r: (r["on"], r["ref"]))


def sections(period: dict, basis: str, s: dict) -> dict:
    """Every month-end section for one statement set ``s``."""
    from ledger.books import statements

    fy_start, _ = periods.year_bounds(period["fiscal_year"])
    ytd_reserve = statements.income_statement(fy_start, period["end"], Fund.RESERVE, basis)
    return {
        "cash_flow": cash_flow(period["start"], period["end"], basis),
        "variance": variance(period, basis, s["income"], s["budget"]),
        "payables": payables(period["end"]),
        "roll_forwards": roll_forwards(
            period, basis, ytd_reserve, s["income_by_fund"][Fund.RESERVE]
        ),
    }


# --- PDF and CSV --------------------------------------------------------------------------------


def _money(cents: int | None) -> str:
    from core.money import format_cents

    return format_cents(cents) if cents is not None else "n/a"


def _pct(value: int | None) -> str:
    return f"{value:+d}%" if value is not None else "new"


def _flag(is_material: bool) -> str:
    return "*" if is_material else ""


def _row(label: str, *values: str, value_w: int = 13) -> str:
    from core import pdf

    return pdf.label_values(pdf.plain(label), *values, value_w=value_w)


def pdf_paragraphs(s: dict) -> list[tuple[str, str]]:
    """The month-end sections of statement set ``s`` as PDF paragraphs."""
    me, p = s["month_end"], s["period"]
    out: list[tuple[str, str]] = []
    cf = me["cash_flow"]
    out += [("normal", ""), ("subheading", "Cash flow")]
    out.append(
        ("rowhead", _row("", *[f["label"].replace(" fund", "") for f in cf["funds"].values()]))
    )
    fs = list(cf["funds"].values())
    out.append(("row", _row("Cash at the start", *[_money(f["opening"]) for f in fs])))
    labels = [k for k in FLOW_ORDER if any(dict(f["rows"]).get(FLOW_LABELS[k]) for f in fs)]
    for k in labels:
        out.append(
            (
                "row",
                _row(
                    f"  {FLOW_LABELS[k]}",
                    *[_money(dict(f["rows"]).get(FLOW_LABELS[k], 0)) for f in fs],
                ),
            )
        )
    out.append(("row", _row("Net change in cash", *[_money(f["net"]) for f in fs])))
    out.append(("rowhead", _row("Cash at the end", *[_money(f["closing"]) for f in fs])))
    rw = cf["runway"]
    if rw["months"] is not None:
        out.append(
            (
                "small",
                f"Operating cash covers about {rw['months']} months of operating spending "
                f"({_money(rw['monthly_spending'])} a month, from {rw['source']}).",
            )
        )
    v = me["variance"]
    out += [("normal", ""), ("subheading", "Variance against the budget")]
    if not v["has_budget"]:
        out.append(("small", "No adopted budget for this year."))
    else:
        out.append(("rowhead", _row("", "Budget", "Actual", "Variance", "%", value_w=11)))
        for r in v["lines"]:
            out.append(
                (
                    "row",
                    _row(
                        f"{_flag(r['material'])}{r['name']}",
                        _money(r["planned"]),
                        _money(r["actual"]),
                        _money(r["change"]),
                        _pct(r["percent"]),
                        value_w=11,
                    ),
                )
            )
        if p["kind"] != PeriodKind.YEAR:
            out.append(
                ("rowhead", _row("Year to date", "Budget", "Actual", "Variance", value_w=11))
            )
            for r in v["lines"]:
                out.append(
                    (
                        "row",
                        _row(
                            f"{_flag(r['material_ytd'])}{r['name']}",
                            _money(r["planned_ytd"]),
                            _money(r["actual_ytd"]),
                            _money(r["change_ytd"]),
                            value_w=11,
                        ),
                    )
                )
    out += [("normal", ""), ("subheading", "Variance against earlier periods")]
    heads = []
    for c in v["comparisons"]:
        heads += [c["short"], "Change"]
    out.append(("rowhead", _row("Account", "This period", *heads, value_w=11)))
    for r in v["accounts"]:
        cells = [_money(r["amount"])]
        flagged = False
        for a in r["against"]:
            if a is None:
                cells += ["n/a", ""]
            else:
                cells += [_money(a["amount"]), _money(a["change"])]
                flagged = flagged or a["material"]
        out.append(("row", _row(f"{_flag(flagged)}{r['account']}", *cells, value_w=11)))
    out.append(
        (
            "small",
            f"* material: a change of at least {_money(v['material_cents'])} and at least "
            f"{v['material_percent']}%. n/a: before the books started.",
        )
    )
    ag = s["aging"]
    if ag.get("homes_rows"):
        out += [("normal", ""), ("subheading", "Owner balances by home")]
        out.append(
            (
                "rowhead",
                _row("Home", *[x.replace(" days", "") for x in ag["labels"]], "Total", value_w=10),
            )
        )
        for r in ag["homes_rows"]:
            out.append(
                (
                    "row",
                    _row(
                        r["home"], *[_money(c) for c in r["cells"]], _money(r["total"]), value_w=10
                    ),
                )
            )
    pa = me["payables"]
    out += [("normal", ""), ("subheading", "What the association owes vendors, by age")]
    out.append(
        (
            "rowhead",
            _row(
                "Vendor",
                *[x.replace(" days", "") for x in pa["bucket_labels"]],
                "Total",
                value_w=10,
            ),
        )
    )
    for r in pa["vendors"]:
        out.append(
            (
                "row",
                _row(
                    r["name"], *[_money(c) for _l, c in r["cells"]], _money(r["total"]), value_w=10
                ),
            )
        )
    out.append(
        (
            "rowhead",
            _row(
                "Approved, not yet paid",
                *[_money(c) for _l, c in pa["approved"].cells],
                _money(pa["approved"].total),
                value_w=10,
            ),
        )
    )
    if pa["waiting"].total:
        out.append(
            (
                "small",
                f"Entered, not yet approved (not counted as owed): {_money(pa['waiting'].total)}.",
            )
        )
    out += [("normal", ""), ("subheading", "Coming up in the next three months")]
    out.append(("rowhead", _row("", *[f"{m:%b %Y}" for m in pa["months"]], "Total")))
    out.append(
        (
            "row",
            _row(
                "Approved invoices falling due",
                *[_money(c) for c in pa["invoices_due"]],
                _money(sum(pa["invoices_due"])),
            ),
        )
    )
    out.append(
        (
            "row",
            _row(
                "Contracts (at their cap)",
                *[_money(c) for c in pa["contracts_due"]],
                _money(sum(pa["contracts_due"])),
            ),
        )
    )
    out.append(("rowhead", _row("Committed", "", "", "", _money(pa["upcoming_total"]))))
    rf = me["roll_forwards"]
    out += [
        ("normal", ""),
        ("subheading", "Roll-forwards: prepaid, accrued, investments, loans and receivables"),
    ]
    if rf["accounts"]:
        out.append(("rowhead", _row("Account", "Start", "Added", "Taken off", "End", value_w=12)))
        for r in rf["accounts"]:
            out.append(
                (
                    "row",
                    _row(
                        f"{r['account']} ({r['fund'].replace(' fund', '')})",
                        _money(r["opening"]),
                        _money(r["added"]),
                        _money(r["taken"]),
                        _money(r["closing"]),
                        value_w=12,
                    ),
                )
            )
    else:
        out.append(("small", "No balances other than cash in this period."))
    out.append(
        (
            "small",
            "Prepaid expenses are taken off as each month's share is expensed; accounts "
            "payable are added when an invoice is approved and taken off when it is paid.",
        )
    )
    out.append(("rowhead", _row("Reserve replacements and repairs", "Period", "Year to date")))
    for r in rf["reserve_spending"]:
        out.append(("row", _row(f"  {r['account']}", _money(r["period"]), _money(r["ytd"]))))
    out.append(
        (
            "row",
            _row(
                "Total from the reserve fund",
                _money(rf["reserve_period_total"]),
                _money(rf["reserve_ytd_total"]),
            ),
        )
    )
    out.append(
        (
            "small",
            "Replacements are expenses of the reserve fund; the books record no depreciation.",
        )
    )
    if rf["loans"]:
        out.append(
            ("rowhead", _row("Loans between funds", "Start", "Lent", "Repaid", "End", value_w=12))
        )
        for r in rf["loans"]:
            out.append(
                (
                    "row",
                    _row(
                        r["name"],
                        _money(r["opening"]),
                        _money(r["advanced"]),
                        _money(r["repaid"]),
                        _money(r["closing"]),
                        value_w=12,
                    ),
                )
            )
    else:
        out.append(("small", "No loans between funds in this period."))
    if rf["adjustments"]:
        out.append(("rowhead", _row("Adjusting journal entries approved", "Amount")))
        for r in rf["adjustments"]:
            out.append(
                ("row", _row(f"{r['ref']} {r['on']:%b %-d}: {r['reason']}", _money(r["cents"])))
            )
    else:
        out.append(("small", "No adjusting journal entries were approved in this period."))
    return out


def _c(cents: int | None) -> str:
    if cents is None:
        return ""
    return f"{cents // 100}.{cents % 100:02d}" if cents >= 0 else f"-{_c(-cents)}"


def csv_rows(s: dict) -> list[list[str]]:
    """The month-end sections of statement set ``s`` as CSV rows."""
    me = s["month_end"]
    rows: list[list[str]] = []
    cf = me["cash_flow"]
    rows += [[], ["Cash flow", "Fund", "Amount"]]
    for f in cf["funds"].values():
        rows.append(["Cash at the start", f["label"], _c(f["opening"])])
        for label, cents in f["rows"]:
            rows.append([label, f["label"], _c(cents)])
        rows.append(["Cash at the end", f["label"], _c(f["closing"])])
    rw = cf["runway"]
    if rw["months"] is not None:
        rows.append(["Months of operating spending covered", "", str(rw["months"])])
    v = me["variance"]
    rows += [
        [],
        [
            "Variance against the budget",
            "Budget",
            "Actual",
            "Variance",
            "Percent",
            "Material",
            "Budget year to date",
            "Actual year to date",
            "Variance year to date",
            "Material year to date",
        ],
    ]
    for r in v["lines"]:
        rows.append(
            [
                r["name"],
                _c(r["planned"]),
                _c(r["actual"]),
                _c(r["change"]),
                "" if r["percent"] is None else str(r["percent"]),
                "yes" if r["material"] else "",
                _c(r["planned_ytd"]),
                _c(r["actual_ytd"]),
                _c(r["change_ytd"]),
                "yes" if r["material_ytd"] else "",
            ]
        )
    head = ["Variance against earlier periods", "This period"]
    for c in v["comparisons"]:
        head += [c["label"], "Change", "Material"]
    rows += [[], head]
    for r in v["accounts"]:
        row = [r["account"], _c(r["amount"])]
        for a in r["against"]:
            row += (
                ["", "", ""]
                if a is None
                else [_c(a["amount"]), _c(a["change"]), "yes" if a["material"] else ""]
            )
        rows.append(row)
    ag = s["aging"]
    if ag.get("homes_rows"):
        rows += [[], ["Owner balances by home", *ag["labels"], "Total"]]
        for r in ag["homes_rows"]:
            rows.append([r["home"], *[_c(c) for c in r["cells"]], _c(r["total"])])
    pa = me["payables"]
    rows += [[], ["Owed to vendors by age", *pa["bucket_labels"], "Total"]]
    for r in pa["vendors"]:
        rows.append([r["name"], *[_c(c) for _l, c in r["cells"]], _c(r["total"])])
    rows.append(
        [
            "Approved, not yet paid",
            *[_c(c) for _l, c in pa["approved"].cells],
            _c(pa["approved"].total),
        ]
    )
    rows.append(
        [
            "Entered, not yet approved",
            *[_c(c) for _l, c in pa["waiting"].cells],
            _c(pa["waiting"].total),
        ]
    )
    rows += [[], ["Coming up", *[f"{m:%Y-%m}" for m in pa["months"]], "Total"]]
    rows.append(
        [
            "Approved invoices falling due",
            *[_c(c) for c in pa["invoices_due"]],
            _c(sum(pa["invoices_due"])),
        ]
    )
    rows.append(["Contracts", *[_c(c) for c in pa["contracts_due"]], _c(sum(pa["contracts_due"]))])
    rf = me["roll_forwards"]
    rows += [[], ["Roll-forward", "Fund", "Start", "Added", "Taken off", "End"]]
    for r in rf["accounts"]:
        rows.append(
            [
                r["account"],
                r["fund"],
                _c(r["opening"]),
                _c(r["added"]),
                _c(r["taken"]),
                _c(r["closing"]),
            ]
        )
    rows += [[], ["Reserve replacements and repairs", "Period", "Year to date"]]
    for r in rf["reserve_spending"]:
        rows.append([r["account"], _c(r["period"]), _c(r["ytd"])])
    rows.append(["Total", _c(rf["reserve_period_total"]), _c(rf["reserve_ytd_total"])])
    rows += [[], ["Loans between funds", "Start", "Lent", "Repaid", "End"]]
    for r in rf["loans"]:
        rows.append(
            [r["name"], _c(r["opening"]), _c(r["advanced"]), _c(r["repaid"]), _c(r["closing"])]
        )
    rows += [[], ["Adjusting journal entries approved", "Date", "Amount", "Reason"]]
    for r in rf["adjustments"]:
        rows.append([r["ref"], r["on"].isoformat(), _c(r["cents"]), r["reason"]])
    return rows
