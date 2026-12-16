"""Financial statements (D71): balance sheet by fund, income and expenses
with budget against actual (monthly and year to date), reserve activity,
unpaid balances by age, the annual accounting figure, and the tax worksheet.

Basis (D138): every statement takes a basis, "accrual" or "modified_cash",
both from the same records; ``None`` means the official basis of the fiscal
year (``ledger.books.basis``), accrual unless the board changed it. On
accrual, approved vendor invoices are expenses against accounts payable and
prepaid invoices are spread over their months; on modified cash, expenses
are recorded when paid. Owner charges are income when charged on both. The
basis is stated on every statement, PDF and CSV, and the one that is not
official is labelled supplementary. All figures are integer cents from the
journal (``ledger.accounting.journal_lines``) and the opening balances.
"""

from __future__ import annotations

import csv
import datetime
import io
from collections import defaultdict

from django.db.models import Sum

from audit.services import record_event
from core import pdf
from core.lists import safe_cell
from core.money import format_cents
from core.policy import SYSTEM, require
from core.scoping import internal, system_access
from ledger.books import basis as basis_mod
from ledger.books import funds, journal, periods
from ledger.books.funds import ASSET, EQUITY, EXPENSE, FUND_LABELS, FUNDS, INCOME, LIABILITY
from ledger.books.models import CategoryKind, Fund, PeriodKind

ACCRUAL, MODIFIED_CASH = basis_mod.ACCRUAL, basis_mod.MODIFIED_CASH


def _basis(basis: str | None, day: datetime.date) -> str:
    """The basis asked for, else the official basis of ``day``'s fiscal year."""
    return basis_mod.clean(basis) or basis_mod.official_for(day)


def _user(actor):
    return None if actor is SYSTEM else actor


def _cents(value: int) -> str:
    return f"{value // 100}.{value % 100:02d}" if value >= 0 else f"-{_cents(-value)}"


# --- Balance sheet --------------------------------------------------------------------------------


def _owner_split(as_of: datetime.date) -> tuple[int, int, int]:
    """(owed by homes, prepaid or credit held for homes, homes owing) at the
    end of ``as_of``."""
    from ledger.models import LedgerEntry

    with system_access("books: owner balances"):
        rows = (
            LedgerEntry.objects.filter(posted_on__lte=as_of)
            .values("lot_id")
            .annotate(s=Sum("amount_cents"))
            .values_list("s", flat=True)
        )
        rows = list(rows)
    owed = sum(s for s in rows if s > 0)
    held = -sum(s for s in rows if s < 0)
    return owed, held, sum(1 for s in rows if s > 0)


def owner_receivables(as_of: datetime.date) -> int:
    """What homes owe at the end of ``as_of`` (the operating receivable)."""
    return _owner_split(as_of)[0]


def owner_credit_held(as_of: datetime.date) -> int:
    """Prepayments and credits held for homes at the end of ``as_of``: money
    in the operating account that is already owed back to owners (the
    November sweep keeps it out of the surplus, 0.109.0)."""
    return _owner_split(as_of)[1]


@internal("books: balance_sheet")
def balance_sheet(as_of: datetime.date, basis: str | None = None) -> dict:
    """Assets, liabilities and the fund balance of each fund. On accrual the
    funds also show accounts payable and prepaid expenses (D138)."""
    from ledger.models import AccountingSetup

    basis = _basis(basis, as_of)
    b = journal.balances_as_of(as_of, basis)
    receivable = AccountingSetup.get().accounts()["receivable"]
    owed, held, owing = _owner_split(as_of)
    out = {}
    for fund in FUNDS:
        assets = {a: v for a, v in b.by_kind(ASSET, fund).items() if v}
        liabilities = {a: -v for a, v in b.by_kind(LIABILITY, fund).items() if v}
        if fund == Fund.OPERATING and (receivable in assets or owed or held):
            total = assets.pop(receivable, 0)
            # Homes that owe are an asset; credit held for homes is owed back.
            assets["Owner receivables (homes that owe)"] = owed + total - (owed - held)
            if held:
                liabilities["Owner prepayments and credits"] = held
        equity = {a: -v for a, v in b.by_kind(EQUITY, fund).items() if v}
        net_income = -(b.total(INCOME, fund) + b.total(EXPENSE, fund))
        fund_balance = sum(equity.values()) + net_income
        out[fund] = {
            "label": FUND_LABELS[fund],
            "assets_rows": sorted(assets.items()),
            "liabilities_rows": sorted(liabilities.items()),
            "equity_rows": sorted(equity.items()),
            "net_income": net_income,
            "assets": sum(assets.values()),
            "liabilities": sum(liabilities.values()),
            "fund_balance": fund_balance,
        }
    # What one fund owes another (the reserve contribution held in operating,
    # loans between funds) is a liability of one fund and an asset of the
    # other: shown in each fund, eliminated from the all-funds totals (fund
    # accounting; owner 2026-12-16). The fund balances are unchanged by it.
    owed_assets = sum(
        v
        for f in out.values()
        for a, v in f["assets_rows"]
        if a in funds.INTERFUND_BALANCE_ACCOUNTS
    )
    owed_liabilities = sum(
        v
        for f in out.values()
        for a, v in f["liabilities_rows"]
        if a in funds.INTERFUND_BALANCE_ACCOUNTS
    )
    return {
        "as_of": as_of,
        "basis": basis,
        "funds": out,
        "total_assets": sum(f["assets"] for f in out.values()) - owed_assets,
        "total_liabilities": sum(f["liabilities"] for f in out.values()) - owed_liabilities,
        "total_fund_balance": sum(f["fund_balance"] for f in out.values()),
        "between_funds_assets": owed_assets,
        "between_funds_liabilities": owed_liabilities,
        "homes_owing": owing,
    }


# --- Income and expenses --------------------------------------------------------------------------


def _months(start: datetime.date, end: datetime.date) -> list[tuple[datetime.date, datetime.date]]:
    out = []
    for key in periods.months_between(start, end):
        s, e = periods.month_bounds(key)
        out.append((max(s, start), min(e, end)))
    return out


@internal("books: income_statement")
def income_statement(
    start: datetime.date,
    end: datetime.date,
    fund: str | None = None,
    basis: str | None = None,
) -> dict:
    """Income and expenses by account for the period, with one column per
    month and the total; transfers between funds shown apart."""
    basis = _basis(basis, end)
    months = _months(start, end)
    per_month = [journal.activity(s, e, basis) for s, e in months]
    rows: dict[str, dict] = {}
    for kind in (INCOME, EXPENSE):
        accounts: dict[str, list[int]] = defaultdict(lambda: [0] * len(months))
        for i, b in enumerate(per_month):
            for account, net in b.by_kind(kind, fund).items():
                accounts[account][i] += -net if kind == INCOME else net
        rows[kind] = [
            {"account": a, "months": vals, "total": sum(vals)}
            for a, vals in sorted(accounts.items())
            if any(vals)
        ]
    transfers = [0] * len(months)
    for i, b in enumerate(per_month):
        for account, net in b.by_kind(EQUITY, fund).items():
            if account == funds.TRANSFER_ACCOUNT:
                transfers[i] += -net
    income = [sum(r["months"][i] for r in rows[INCOME]) for i in range(len(months))]
    expense = [sum(r["months"][i] for r in rows[EXPENSE]) for i in range(len(months))]
    return {
        "start": start,
        "end": end,
        "fund": fund,
        "basis": basis,
        "months": [s for s, _e in months],
        "income_rows": rows[INCOME],
        "expense_rows": rows[EXPENSE],
        "income": income,
        "expense": expense,
        "net": [a - b for a, b in zip(income, expense, strict=True)],
        "transfers": transfers,
        "income_total": sum(income),
        "expense_total": sum(expense),
        "net_total": sum(income) - sum(expense),
        "transfers_total": sum(transfers),
    }


def income_accounts() -> dict[str, list[str]]:
    """Each budget income source and the chart accounts its actual is read
    from: one table for every budget-versus-actual (finance review F6, owner
    2026-12-16). Owner credits and adjustments reduce assessments; bank
    interest, other income, card surcharges and recovered bad debt are other
    income."""
    from ledger.books.models import GLCategory
    from ledger.models import AccountingSetup, IncomeSource

    gl = AccountingSetup.get().accounts()
    cats = dict(
        GLCategory.objects.filter(key__in=["interest_income", "other_income"]).values_list(
            "key", "account"
        )
    )
    table = {
        IncomeSource.ASSESSMENTS: [gl.get("assessment"), gl.get("credit")],
        IncomeSource.RESALE_FEES: [gl.get("resale_fee")],
        IncomeSource.SPECIAL: [gl.get("special_assess")],
        IncomeSource.CAPITAL: [gl.get("capital_contrib")],
        IncomeSource.OTHER: [
            gl.get("other_charge"),
            gl.get("late_fee"),
            gl.get("interest"),
            gl.get("legal_cost"),
            gl.get("card_surcharge"),
            gl.get("bad_debt_recovered"),
            cats.get("interest_income"),
            cats.get("other_income"),
        ],
    }
    from ledger import chart

    return {
        source: list(dict.fromkeys(chart.canonical(a) for a in accounts if a))
        for source, accounts in table.items()
    }


def _budget_account(line, gl: dict) -> str | None:
    """The one account a line is named by (its first, for an income source
    reading several): insights' grouping key."""
    from ledger.models import IncomeSource, LineKind

    if line.kind == LineKind.EXPENSE and line.category_id:
        return f"{line.category.code} {line.category.name}".strip()
    return {
        IncomeSource.ASSESSMENTS: gl["assessment"],
        IncomeSource.RESALE_FEES: gl["resale_fee"],
        # A special assessment line (Balance to Zero, D115; 0.48.0 BUG-009).
        IncomeSource.SPECIAL: gl.get("special_assess"),
        IncomeSource.CAPITAL: gl.get("capital_contrib"),
    }.get(line.income_source)


def _line_accounts(line, income: dict) -> list[str]:
    from ledger import chart
    from ledger.models import LineKind

    if line.kind == LineKind.EXPENSE:
        if line.category_id:
            return [chart.canonical(f"{line.category.code} {line.category.name}".strip())]
        return []
    return income.get(line.income_source, [])


RESERVE_OTHER = "Other transfers to the reserve fund (the November sweep and others)"


@internal("books: budget_vs_actual")
def budget_vs_actual(
    fiscal_year: int,
    through: datetime.date | None = None,
    basis: str | None = None,
    budget=None,
) -> dict:
    """Each budget line against the year's actuals from the books, monthly
    and to date; actual figures no budget line covers are listed as
    unbudgeted. The one budget-versus-actual (finance review F5, owner
    2026-12-16): every page reads this while the books are in use. The
    official basis of the year unless ``basis`` says otherwise; the adopted
    budget unless ``budget`` names another (a draft's own report).

    Each account counts once, on the first line that reads it. The reserve
    contribution line's actual is the contribution set aside
    (``reserve_due.contribution_by_month``, F4); any other transfer into the
    reserve is its own row."""
    from ledger import reserve_due
    from ledger.models import Budget, BudgetStatus, IncomeSource, LineKind

    basis = basis_mod.clean(basis) or basis_mod.official_basis(fiscal_year)
    start, end = periods.year_bounds(fiscal_year)
    if through is not None:
        end = min(end, through)
    stmt = income_statement(start, end, basis=basis)
    if budget is None:
        budget = Budget.objects.filter(fiscal_year=fiscal_year, status=BudgetStatus.ADOPTED).first()
    actual = {r["account"]: r for r in stmt["income_rows"] + stmt["expense_rows"]}
    # Other income is the operating fund's: interest the reserve earns stays
    # the reserve's and is never operating income against the budget.
    op_income = {
        r["account"]: r for r in income_statement(start, end, Fund.OPERATING, basis)["income_rows"]
    }
    income = income_accounts()
    used: set[str] = set()
    from_operating: set[str] = set()
    rows = []
    n = len(stmt["months"])
    transfers = list(income_statement(start, end, Fund.RESERVE, basis)["transfers"])
    contribution = None
    if budget is not None:
        for line in budget.lines.select_related("category"):
            planned = line.monthly_cents()[:n]
            months = [0] * n
            if line.kind == LineKind.EXPENSE and (
                # The reserve contribution has a role; older budgets name a
                # category with "reserve" in it.
                line.role or (line.category and "reserve" in line.category.name.lower())
            ):
                if contribution is None:
                    found = reserve_due.contribution_by_month(stmt["months"])
                    contribution = found if found is not None else list(transfers)
                    months = list(contribution)
            else:
                other = line.kind == LineKind.INCOME and line.income_source == IncomeSource.OTHER
                read = op_income if other else actual
                for a in _line_accounts(line, income):
                    if a in read and a not in used:
                        used.add(a)
                        if other:
                            from_operating.add(a)
                        months = [x + y for x, y in zip(months, read[a]["months"], strict=True)]
            rows.append(
                {
                    "line": line,
                    "name": line.name,
                    "kind": line.kind,
                    "planned": planned,
                    "actual": months,
                    "planned_total": sum(planned),
                    "actual_total": sum(months),
                    "variance": sum(months) - sum(planned),
                }
            )
    unbudgeted = [
        {"name": r["account"], "actual_total": r["total"], "kind": kind, "months": r["months"]}
        for kind, key in ((LineKind.INCOME, "income_rows"), (LineKind.EXPENSE, "expense_rows"))
        for r in stmt[key]
        if r["account"] not in used
    ]
    # The reserve's share of an account other income reads (its interest).
    for name in sorted(from_operating):
        rest = [
            t - o for t, o in zip(actual[name]["months"], op_income[name]["months"], strict=True)
        ]
        if any(rest):
            unbudgeted.append(
                {
                    "name": f"{name} (reserve fund)",
                    "actual_total": sum(rest),
                    "kind": LineKind.INCOME,
                    "months": rest,
                }
            )
    other = [t - c for t, c in zip(transfers, contribution or [0] * n, strict=True)]
    if contribution is not None and any(other):
        unbudgeted.append(
            {
                "name": RESERVE_OTHER,
                "actual_total": sum(other),
                "kind": LineKind.EXPENSE,
                "months": other,
                "transfer": True,
            }
        )
    return {
        "fiscal_year": fiscal_year,
        "basis": basis,
        "budget": budget,
        "months": stmt["months"],
        "rows": rows,
        "unbudgeted": unbudgeted,
    }


# --- Reserve activity, aging, the annual accounting -----------------------------------------------


def _fund_balance(fund: str, as_of: datetime.date, basis: str = MODIFIED_CASH) -> int:
    first = funds.books_start()
    if first is None or as_of < first:
        return 0
    b = journal.balances_as_of(as_of, basis)
    return b.total(ASSET, fund) + b.total(LIABILITY, fund)


def reserve_activity(start: datetime.date, end: datetime.date, basis: str | None = None) -> dict:
    basis = _basis(basis, end)
    b = journal.activity(start, end, basis)
    fund = Fund.RESERVE
    equity = b.by_kind(EQUITY, fund)
    opening = _fund_balance(fund, start - datetime.timedelta(days=1), basis)
    transfers = -equity.get(funds.TRANSFER_ACCOUNT, 0)
    interfund = -equity.get(funds.INTERFUND_ACCOUNT, 0)
    income = -b.total(INCOME, fund)
    expense = b.total(EXPENSE, fund)
    other = -sum(
        v for a, v in equity.items() if a not in (funds.TRANSFER_ACCOUNT, funds.INTERFUND_ACCOUNT)
    )
    closing = _fund_balance(fund, end, basis)
    return {
        "basis": basis,
        "opening": opening,
        "transfers_in": transfers,
        "income": income,
        "expenses": expense,
        "interfund": interfund,
        "other": other,
        "closing": closing,
        "adds_up": opening + transfers + income - expense + interfund + other == closing,
    }


@internal("books: aging_totals")
def aging_totals(as_of: datetime.date) -> dict:
    from community.models import Lot
    from ledger.services import BUCKET_LABELS, BUCKETS, aging

    totals = dict.fromkeys(BUCKETS, 0)
    homes = 0
    per_home = []
    with system_access("books: aging"):
        lots = list(Lot.objects.only("pk", "number", "street_address"))
    for lot in lots:
        a = aging(lot.pk, as_of)
        if any(a[k] for k in BUCKETS):
            homes += 1
            # The board's open balances by home (owner 2026-12-12), by address.
            per_home.append(
                {
                    "home": lot.label,
                    "cells": [a[k] for k in BUCKETS],
                    "labelled": [(BUCKET_LABELS[k], a[k]) for k in BUCKETS],
                    "total": sum(a[k] for k in BUCKETS),
                    "oldest": next((BUCKET_LABELS[k] for k in reversed(BUCKETS) if a[k]), ""),
                }
            )
        for k in BUCKETS:
            totals[k] += a[k]
    per_home.sort(key=lambda r: ([-c for c in reversed(r["cells"])], r["home"]))
    return {
        "as_of": as_of,
        "rows": [(BUCKET_LABELS[k], totals[k]) for k in BUCKETS],
        "labels": [BUCKET_LABELS[k] for k in BUCKETS],
        "total": sum(totals.values()),
        "homes": homes,
        "homes_rows": per_home,
    }


@internal("books: annual_accounting")
def annual_accounting(fiscal_year: int, basis: str | None = None) -> dict:
    """The Declaration's annual accounting figure (§8.8 style): the net excess
    or deficit of income over expenditures plus reserves, for the operating
    fund. The surplus candidate for D67; the board decides any distribution.
    On the year's official basis (D138) unless ``basis`` says otherwise."""
    basis = basis_mod.clean(basis) or basis_mod.official_basis(fiscal_year)
    start, end = periods.year_bounds(fiscal_year)
    op = income_statement(start, end, Fund.OPERATING, basis)
    # Reserves set aside: the budget's reserve contribution (accrued less
    # released, F4), not the sweep's surplus moved later; books from before
    # 0.111.0 (no contribution recorded): the money moved out of operating.
    from ledger import reserve_due

    found = reserve_due.contribution_by_month(op["months"])
    reserves = sum(found) if found is not None else -op["transfers_total"]
    net = op["income_total"] - op["expense_total"] - reserves
    return {
        "fiscal_year": fiscal_year,
        "basis": basis,
        "income_cents": op["income_total"],
        "expenditures_cents": op["expense_total"],
        "reserves_cents": reserves,
        "net_cents": net,
        "closed": periods.is_closed_period(periods.year_key(fiscal_year), PeriodKind.YEAR),
    }


@internal("books: tax_worksheet")
def tax_worksheet(fiscal_year: int, basis: str | None = None) -> dict:
    """Totals for the tax preparer: exempt-function income (from members as
    members: assessments, special assessments, owner fees, interest and
    collection costs charged to owners) against other income (bank
    interest...).
    Homeowners associations commonly file Form 1120-H (IRC § 528); the
    preparer confirms the form."""
    from ledger.books.models import GLCategory
    from ledger.models import AccountingSetup

    basis = basis_mod.clean(basis) or basis_mod.official_basis(fiscal_year)
    start, end = periods.year_bounds(fiscal_year)
    stmt = income_statement(start, end, basis=basis)
    gl = AccountingSetup.get().accounts()
    member = {
        gl[k]
        for k in (
            "assessment",
            "late_fee",
            "resale_fee",
            "other_charge",
            "credit",
            "card_surcharge",
            # Charged to members as members (D75, D80, D82): special
            # assessments, interest on their overdue balances and collection
            # costs recovered. Bank interest (a bank category) is not.
            "special_assess",
            "capital_contrib",  # the buyer's capital contribution (0.55.0)
            "interest",
            "legal_cost",
            # A recovery of member charges written off in an earlier year
            # (0.55.0) is those charges' income, late.
            "bad_debt_recovered",
        )
        if k in gl
    }
    member |= set(
        GLCategory.objects.filter(exempt_function=True, kind=CategoryKind.INCOME).values_list(
            "account", flat=True
        )
    )
    exempt = sum(r["total"] for r in stmt["income_rows"] if r["account"] in member)
    other_rows = [r for r in stmt["income_rows"] if r["account"] not in member]
    other = sum(r["total"] for r in other_rows)
    gross = exempt + other
    return {
        "fiscal_year": fiscal_year,
        "basis": basis,
        "basis_note": tax_basis_note(basis),
        "exempt_function_cents": exempt,
        "other_income_rows": [(r["account"], r["total"]) for r in other_rows],
        "other_income_cents": other,
        "gross_income_cents": gross,
        "exempt_share_percent": round(exempt * 100 / gross) if gross else None,
        "passes_60_percent": gross == 0 or exempt * 100 >= 60 * gross,
        "expenses_cents": stmt["expense_total"],
        "note": (
            "Homeowners associations commonly file Form 1120-H (Internal Revenue Code § 528): "
            "at least 60% of gross income must be exempt-function income and at least 90% of "
            "spending must be on the association's property. Other income (such as interest) "
            "is taxed after a $100 specific deduction. Have the tax preparer confirm the form "
            "(1120-H or 1120) and the figures."
        ),
    }


def tax_basis_note(basis: str) -> str:
    return (
        f"These figures are on the {basis_mod.LABELS[basis].lower()}. A change of the tax "
        "return's accounting method may need the IRS's consent (Form 3115): confirm with "
        "your preparer."
    )


# --- One set of statements ------------------------------------------------------------------------


def period_for(*, month: str = "", year: int | None = None) -> dict:
    """The period a statements page shows: a month or a fiscal year, and
    whether it is closed."""
    if month:
        start, end = periods.month_bounds(month)
        return {
            "kind": PeriodKind.MONTH,
            "key": month,
            "label": f"{start:%B %Y}",
            "start": start,
            "end": end,
            "closed": periods.is_closed_period(month),
            "fiscal_year": periods.fiscal_year_of(start),
        }
    start, end = periods.year_bounds(year)
    return {
        "kind": PeriodKind.YEAR,
        "key": periods.year_key(year),
        "label": f"Fiscal year {year}",
        "start": start,
        "end": end,
        "closed": periods.is_closed_period(periods.year_key(year), PeriodKind.YEAR),
        "fiscal_year": year,
    }


@internal("books: statement_set")
def statement_set(period: dict, basis: str | None = None, *, month_end: bool = True) -> dict:
    """One set of statements on ``basis`` (default: the fiscal year's
    official basis, D138). ``month_end`` adds the board's month-end sections
    (``ledger.books.month_end``: cash flow, variance, payables and
    commitments, roll-forwards); the owners' summaries leave them out."""
    fy = period["fiscal_year"]
    fy_start, _fy_end = periods.year_bounds(fy)
    end = period["end"]
    official = basis_mod.official_basis(fy)
    basis = basis_mod.clean(basis) or official
    year = period["kind"] == PeriodKind.YEAR
    out = {
        "period": period,
        "basis": basis_mod.statement_text(basis, official),
        "basis_key": basis,
        "basis_label": basis_mod.LABELS[basis],
        "official_basis": official,
        "supplementary": basis != official,
        "balance_sheet": balance_sheet(end, basis),
        "loans": _loans(end),
        "income": income_statement(period["start"], end, basis=basis),
        "income_by_fund": {f: income_statement(period["start"], end, f, basis) for f in FUNDS},
        "year_to_date": income_statement(fy_start, end, basis=basis),
        "budget": budget_vs_actual(fy, through=end, basis=basis),
        "reserve": reserve_activity(period["start"], end, basis),
        "aging": aging_totals(end),
        "reconciling": accrual_to_bank(end) if basis == ACCRUAL else None,
        "annual": annual_accounting(fy, basis) if year else None,
        "tax": tax_worksheet(fy, basis) if year else None,
        "month_end": None,
    }
    if month_end:
        from ledger.books import month_end as month_end_mod

        out["month_end"] = month_end_mod.sections(period, basis, out)
    return out


def _loans(as_of: datetime.date) -> list[str]:
    """The disclosure of loans between funds (0.55): "The reserve fund is
    owed $X by the operating fund (...)", one line per loan with a balance."""
    from ledger import interfund

    return [d["text"] for d in interfund.disclosure(as_of)]


# --- From the accrual balance sheet to the bank ---------------------------------------------------


@internal("books: accrual_to_bank")
def accrual_to_bank(as_of: datetime.date) -> dict:
    """The reconciling lines between each fund's accrual balance and its
    bank balances (D138): the bank, uncleared items (and any unexplained
    difference) give the cash in the books; then receivables and credits
    held for homes, prepaid expenses, accounts payable and anything else
    (Stripe clearing) give the fund balance. Reconciliation to the bank
    itself stays on cash (``journal.reconcile_account``)."""
    from django.utils import timezone

    bs = balance_sheet(as_of, ACCRUAL)
    items = journal.cash_items(max(timezone.localdate(), as_of))
    recs = {f: [] for f in FUNDS}
    for setup in funds.accounts():
        recs.setdefault(setup.fund, []).append(journal.reconcile_account(setup, as_of, items))
    b = journal.balances_as_of(as_of, ACCRUAL)
    cash_accounts = {s.gl_account for s in funds.accounts()}
    out = {}
    for fund in FUNDS:
        f = bs["funds"][fund]
        assets, liabilities = dict(f["assets_rows"]), dict(f["liabilities_rows"])
        cash = sum(v for a, v in b.by_kind(ASSET, fund).items() if a in cash_accounts)
        known = [r for r in recs[fund] if r.bank_cents is not None]
        bank = sum(r.bank_cents for r in known) if known else None
        uncleared = sum(r.outstanding_in + r.outstanding_out - r.bank_ahead for r in known)
        book_known = sum(r.book_cents for r in known)
        unexplained = book_known - (bank or 0) - uncleared if known else 0
        unknown = cash - book_known  # accounts with no bank balance yet
        receivable = assets.get("Owner receivables (homes that owe)", 0)
        held = liabilities.get("Owner prepayments and credits", 0)
        prepaid = assets.get(funds.PREPAID_ACCOUNT, 0)
        payable = liabilities.get(funds.PAYABLE_ACCOUNT, 0)
        other = (f["assets"] - f["liabilities"]) - cash - receivable + held - prepaid + payable
        lines = [
            ("Bank balances at the period end", bank if bank is not None else 0),
            ("Uncleared items (deposits and payments not yet at the bank)", uncleared),
        ]
        if unexplained:
            lines.append(("Not yet explained (see the month's reconciliation)", unexplained))
        if unknown:
            lines.append(("Cash in accounts with no bank balance yet", unknown))
        lines += [
            ("Owner receivables (homes that owe)", receivable),
            ("Less credit held for homes", -held),
            ("Prepaid expenses", prepaid),
            ("Less accounts payable", -payable),
        ]
        if other:
            lines.append(("Other assets and liabilities (such as Stripe clearing)", other))
        out[fund] = {
            "label": FUND_LABELS[fund],
            "bank_known": bank is not None,
            "lines": lines,
            "fund_balance": f["fund_balance"],
            "adds_up": sum(c for _l, c in lines) == f["fund_balance"],
        }
    return {"as_of": as_of, "funds": out}


# --- CSV and PDF ----------------------------------------------------------------------------------


def csv_rows(s: dict) -> list[list[str]]:
    p = s["period"]
    status = "closed" if p["closed"] else "not closed"
    rows: list[list[str]] = [
        ["Financial statements", p["label"], status],
        ["Basis", s["basis_label"], "supplementary" if s["supplementary"] else "official"],
        [s["basis"]],
        [],
        ["Balance sheet", f"at {p['end']:%Y-%m-%d}", "Fund", "Amount"],
    ]
    for f in s["balance_sheet"]["funds"].values():
        for heading, key in (("Assets", "assets_rows"), ("Liabilities", "liabilities_rows")):
            for account, cents in f[key]:
                rows.append([heading, account, f["label"], _cents(cents)])
        rows.append(["Fund balance", "", f["label"], _cents(f["fund_balance"])])
    for text in s.get("loans") or []:
        rows.append(["Loan between funds", safe_cell(text)])
    if s.get("reconciling"):
        rows += [[], ["From the accrual balance sheet to the bank", f"at {p['end']:%Y-%m-%d}"]]
        for f in s["reconciling"]["funds"].values():
            for label, cents in f["lines"]:
                rows.append(["Reconciling", label, f["label"], _cents(cents)])
            rows.append(["Reconciling", "Fund balance", f["label"], _cents(f["fund_balance"])])
    rows += [[], ["Income and expenses", f"{p['start']:%Y-%m-%d} to {p['end']:%Y-%m-%d}"]]
    inc = s["income"]
    rows.append(["Account", *[f"{m:%b %Y}" for m in inc["months"]], "Total"])
    for label, key in (("Income", "income_rows"), ("Expenses", "expense_rows")):
        rows.append([label])
        for r in inc[key]:
            rows.append([r["account"], *[_cents(v) for v in r["months"]], _cents(r["total"])])
    rows.append(["Net income", *[_cents(v) for v in inc["net"]], _cents(inc["net_total"])])
    rows += [[], ["Budget against actual", f"fiscal year {s['budget']['fiscal_year']}"]]
    rows.append(["Line", "Budget to date", "Actual to date", "Variance"])
    for r in s["budget"]["rows"]:
        rows.append(
            [
                r["name"],
                _cents(r["planned_total"]),
                _cents(r["actual_total"]),
                _cents(r["variance"]),
            ]
        )
    for r in s["budget"]["unbudgeted"]:
        rows.append([f"{r['name']} (not budgeted)", "", _cents(r["actual_total"]), ""])
    rs = s["reserve"]
    rows += [[], ["Reserve fund activity"]]
    for label, key in (
        ("Opening balance", "opening"),
        ("Transfers in", "transfers_in"),
        ("Interest and other income", "income"),
        ("Spent from reserves", "expenses"),
        ("Between funds", "interfund"),
        ("Distributions and other", "other"),
        ("Closing balance", "closing"),
    ):
        rows.append([label, _cents(rs[key])])
    rows += [[], ["Unpaid balances by age", f"at {p['end']:%Y-%m-%d}"]]
    for label, cents in s["aging"]["rows"]:
        rows.append([label, _cents(cents)])
    if s["annual"]:
        a = s["annual"]
        rows += [
            [],
            ["Annual accounting (operating fund)"],
            ["Income", _cents(a["income_cents"])],
            ["Expenditures", _cents(a["expenditures_cents"])],
            ["Reserves set aside", _cents(a["reserves_cents"])],
            [
                "Net excess (deficit) of income over expenditures plus reserves",
                _cents(a["net_cents"]),
            ],
        ]
    if s["tax"]:
        t = s["tax"]
        rows += [
            [],
            ["Tax worksheet"],
            ["Exempt-function income", _cents(t["exempt_function_cents"])],
            *[[f"Other income: {a}", _cents(c)] for a, c in t["other_income_rows"]],
            ["Other income", _cents(t["other_income_cents"])],
            ["Gross income", _cents(t["gross_income_cents"])],
            [
                "Exempt share",
                f"{t['exempt_share_percent']}%" if t["exempt_share_percent"] is not None else "",
            ],
            [t["note"]],
            [t["basis_note"]],
        ]
    if s.get("month_end"):
        from ledger.books import month_end

        rows += month_end.csv_rows(s)
    return rows


def csv_bytes(s: dict) -> bytes:
    """The statements as CSV, every text cell escaped against spreadsheet
    formulas (also the year-end package's copy, BUG-007)."""
    buf = io.StringIO()
    writer = csv.writer(buf)
    for row in csv_rows(s):
        writer.writerow([safe_cell(c) if not _numeric(c) else c for c in row])
    return buf.getvalue().encode()


def statements_csv(s: dict, *, actor, request=None) -> bytes:
    require(actor, "statements.view")
    data = csv_bytes(s)
    _audit("csv", s, actor, request)
    return data


def _numeric(value: str) -> bool:
    v = value[1:] if value.startswith("-") else value
    return v.replace(".", "", 1).isdigit()


def _row(label: str, *values: str) -> str:
    """A label and its amounts on the shared table grid (D180): the full text
    width, amounts right-aligned to the same edge, a long label ending with
    an ellipsis."""
    return pdf.label_values(pdf.plain(label), *values)


def pdf_paragraphs(
    s: dict, *, letterhead: bool = True, totals_only: bool = False
) -> list[tuple[str, str]]:
    """The statement set as PDF paragraphs. ``letterhead=False`` for a set
    appended to another document (the meeting packet, the resale
    certificate: ``ledger.money.statement_paragraphs``); ``totals_only``
    leaves out the unpaid balances by age (homes owing), for owners and
    buyers."""
    from community.models import CommunityProfile

    p = s["period"]
    out: list[tuple[str, str]] = [
        *(pdf.letterhead(CommunityProfile.get().legal_name) if letterhead else []),
        ("heading", f"Financial statements: {p['label']}"),
        ("normal", "Closed" if p["closed"] else "NOT CLOSED: figures may still change."),
        (
            "normal",
            s["basis_label"] + (f": {basis_mod.SUPPLEMENTARY}" if s["supplementary"] else ""),
        ),
        ("small", s["basis"]),
        ("normal", ""),
        ("subheading", f"Balance sheet at {p['end']:%B %-d, %Y}"),
    ]
    for _fund, f in s["balance_sheet"]["funds"].items():
        out.append(("rowhead", _row(f["label"], "")))
        for account, cents in f["assets_rows"]:
            out.append(("row", _row(f"  {account}", format_cents(cents))))
        for account, cents in f["liabilities_rows"]:
            out.append(("row", _row(f"  Less {account}", format_cents(cents))))
        out.append(("row", _row("  Fund balance", format_cents(f["fund_balance"]))))
    bs = s["balance_sheet"]
    out.append(("rowhead", _row("All funds", "")))
    out.append(("row", _row("  Assets", format_cents(bs["total_assets"]))))
    out.append(("row", _row("  Less liabilities", format_cents(bs["total_liabilities"]))))
    out.append(("row", _row("  Fund balances", format_cents(bs["total_fund_balance"]))))
    if bs.get("between_funds_liabilities") or bs.get("between_funds_assets"):
        out.append(
            (
                "small",
                f"{format_cents(bs['between_funds_liabilities'])} owed between the funds is "
                "shown in each fund and left out of the all-funds totals.",
            )
        )
    for text in s.get("loans") or []:
        out.append(("small", f"Loan between funds: {text}"))
    if s.get("reconciling"):
        out += [("normal", ""), ("subheading", "From the accrual balance sheet to the bank")]
        for f in s["reconciling"]["funds"].values():
            out.append(("rowhead", _row(f["label"], "")))
            for label, cents in f["lines"]:
                out.append(("row", _row(f"  {label}", format_cents(cents))))
            out.append(("row", _row("  Fund balance", format_cents(f["fund_balance"]))))
    inc = s["income"]
    out += [("normal", ""), ("subheading", "Income and expenses")]
    out.append(("rowhead", _row("", "Period", "Year to date")))
    ytd = {
        r["account"]: r["total"]
        for r in s["year_to_date"]["income_rows"] + s["year_to_date"]["expense_rows"]
    }
    for label, key in (("Income", "income_rows"), ("Expenses", "expense_rows")):
        out.append(("rowhead", _row(label, "")))
        for r in inc[key]:
            out.append(
                (
                    "row",
                    _row(
                        f"  {r['account']}",
                        format_cents(r["total"]),
                        format_cents(ytd.get(r["account"], 0)),
                    ),
                )
            )
    out.append(
        (
            "rowhead",
            _row(
                "Net income",
                format_cents(inc["net_total"]),
                format_cents(s["year_to_date"]["net_total"]),
            ),
        )
    )
    if inc["transfers_total"]:
        out.append(
            ("row", _row("Transfers between funds (net)", format_cents(inc["transfers_total"])))
        )
    b = s["budget"]
    out += [
        ("normal", ""),
        ("subheading", f"Budget against actual, fiscal year {b['fiscal_year']}"),
    ]
    if b["budget"] is None:
        out.append(("small", "No adopted budget for this year: actual figures only."))
    out.append(("rowhead", _row("", "Budget", "Actual", "Variance")))
    for r in b["rows"]:
        out.append(
            (
                "row",
                _row(
                    r["name"],
                    format_cents(r["planned_total"]),
                    format_cents(r["actual_total"]),
                    format_cents(r["variance"]),
                ),
            )
        )
    for r in b["unbudgeted"]:
        out.append(
            ("row", _row(f"{r['name']} (not budgeted)", "", format_cents(r["actual_total"])))
        )
    rs = s["reserve"]
    out += [("normal", ""), ("subheading", "Reserve fund activity")]
    for label, key in (
        ("Opening balance", "opening"),
        ("Transfers in", "transfers_in"),
        ("Interest and other income", "income"),
        ("Spent from reserves", "expenses"),
        ("Between funds", "interfund"),
        ("Distributions and other", "other"),
        ("Closing balance", "closing"),
    ):
        out.append(("row", _row(label, format_cents(rs[key]))))
    ag = s["aging"]
    if not totals_only:
        out += [("normal", ""), ("subheading", "Unpaid balances by age")]
        for label, cents in ag["rows"]:
            out.append(("row", _row(label, format_cents(cents))))
        out.append(
            ("row", _row(f"Homes with a balance due: {ag['homes']}", format_cents(ag["total"])))
        )
        if s.get("month_end"):
            from ledger.books import month_end

            out += month_end.pdf_paragraphs(s)
    if s["annual"]:
        a = s["annual"]
        out += [
            ("normal", ""),
            ("subheading", "Annual accounting"),
            ("row", _row("Income", format_cents(a["income_cents"]))),
            ("row", _row("Expenditures", format_cents(a["expenditures_cents"]))),
            ("row", _row("Reserves set aside", format_cents(a["reserves_cents"]))),
            ("rowhead", _row("Net excess (deficit)", format_cents(a["net_cents"]))),
            (
                "small",
                "The net excess or deficit of income over expenditures plus reserves. "
                "Any surplus distribution is the board's decision (Declaration; "
                "68 Pa.C.S. § 5313).",
            ),
        ]
    if s["tax"]:
        t = s["tax"]
        out += [
            ("normal", ""),
            ("subheading", "Tax worksheet for the preparer"),
            ("row", _row("Exempt-function income", format_cents(t["exempt_function_cents"]))),
            ("row", _row("Other income", format_cents(t["other_income_cents"]))),
            ("row", _row("Gross income", format_cents(t["gross_income_cents"]))),
            ("small", t["note"]),
            ("small", t["basis_note"]),
        ]
    return out


def statements_pdf(s: dict, *, actor, request=None) -> bytes:
    require(actor, "statements.view")
    data = pdf.render(pdf_paragraphs(s), title=f"Financial statements {s['period']['label']}")
    _audit("pdf", s, actor, request)
    return data


def _audit(fmt: str, s: dict, actor, request) -> None:
    record_event(
        "books.statements_exported",
        actor=_user(actor),
        request=request,
        metadata={
            "period": s["period"]["key"],
            "format": fmt,
            "closed": s["period"]["closed"],
            "basis": s["basis_key"],
        },
    )


def owner_annual_accounting() -> list[dict]:
    """For owners (Budget and money): the annual accounting of each closed
    fiscal year, the figures §8.8 has owners receive. Nothing per home."""
    out = []
    for key in sorted(periods.own_closes(PeriodKind.YEAR), reverse=True)[:3]:
        out.append(annual_accounting(int(key[2:])))
    return out
