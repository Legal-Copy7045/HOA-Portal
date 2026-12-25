"""The Annual Board Letter facts sheet (D128): figures, not people.

Computed without any AI from the books and records of one fiscal year (the
year in review) and the year after it (the look ahead). Every value is an
aggregate: totals, counts, percentages, dates and titles of public records.
Never a name, an address, an account number, an email, a vendor's contact
person or anything about an executive session. Vendor company names are
allowed for completed projects (owner's decision).

Each collector below is one small function with one source, so the integrator
can point it at the merged models without touching the rest. A collector
returns a list of items (``_item``); ``build`` puts them in sections, and
``redact`` drops any list entry that still names a person, a home or an email
(a resolution title such as "Fence at 12 Oak Lane" is left out, and counted).

Hooks for features merged later are marked ``INTEGRATOR``:

* budget monthly amounts and versions (``_budget_lines``),
* the reserve minimum (``reserve_minimum_cents``),
* the governance calendar's yearly dates (``governance_dates``).

Imported history (D129, owner report 2026-12-04): a year that falls wholly or
partly before the books start takes its money facts from the historic layer
(``ledger.historic``, read-only, through ``ledger.insights.historic_months``
and ``ledger.historic.budgets``), the months before the books' first month
only, and the books from then on, so nothing is counted twice. Such an item's
note says "from imported history" or "imported history and the books", with
the historic basis when it differs from the books' official basis (D138);
a fact the history cannot give (per-home figures) says so instead of
disappearing. A year with no imported months is computed as before.

The sheet is plain JSON (``SHEET_VERSION``): sections of items, each with a
key, a label, a kind and a display ``value`` (a string, or a list of strings
for a list). The draft check (``letter_draft.check_numbers``) reads numbers
from these display values only, so what the board edits is what counts.
"""

from __future__ import annotations

import contextvars
import datetime
import re
from dataclasses import dataclass

from django.utils import timezone

from core import contact_numbers
from core.money import format_cents
from core.scoping import system_access

SHEET_VERSION = 1
MAX_LIST = 8
MAX_VALUE = 300
SECTIONS = (
    ("year", "The year in review"),
    ("finances", "Our finances"),
    ("ahead", "Looking ahead"),
)
KINDS = ("money", "percent", "count", "date", "text", "list")


# --- Formatting --------------------------------------------------------------------------

# A fact the records cannot give says so in words (owner 2026-12-15: such sentences sat in
# money boxes, cut off). The page shows these as a muted note with an "Enter it" box (0.113
# review BUG-001); saved empty, the note stays; leaving one out still works, and a typed value
# is a value again.
UNAVAILABLE = (
    "Not in the imported history",
    "Not kept in the portal",
    "None recorded in the portal",
)


def unavailable(item: dict) -> bool:
    value = item.get("value")
    return isinstance(value, str) and value.startswith(UNAVAILABLE)


def for_page(sheet: dict | None) -> dict | None:
    """The facts sheet as the page lays it out: each item marked ``unavailable``
    when its value is a sentence saying the records cannot give it."""
    if not sheet:
        return sheet
    out = dict(sheet)
    out["sections"] = [
        {
            **section,
            "items": [{**i, "unavailable": unavailable(i)} for i in section.get("items", [])],
        }
        for section in sheet.get("sections", [])
    ]
    return out


def money(cents: int) -> str:
    return format_cents(int(cents))


def percent_bp(bp: int) -> str:
    """Basis points as a percent with one decimal: 9250 -> "92.5%"."""
    sign = "-" if bp < 0 else ""
    bp = abs(int(bp))
    tenths = (bp + 5) // 10
    whole, frac = divmod(tenths, 10)
    return f"{sign}{whole}%" if frac == 0 else f"{sign}{whole}.{frac}%"


def ratio_bp(part: int, whole: int) -> int | None:
    if not whole:
        return None
    return (part * 10_000 + whole // 2) // whole


def day(d: datetime.date) -> str:
    return f"{d:%B} {d.day}, {d.year}"


def _item(key: str, label: str, value, kind: str, note: str = "") -> dict:
    if kind == "list":
        value = [str(v)[:MAX_VALUE] for v in value][:MAX_LIST]
    else:
        value = str(value)[:MAX_VALUE]
    out = {"key": key, "label": label, "value": value, "kind": kind}
    if note:
        out["note"] = note
    return out


@dataclass(frozen=True)
class Years:
    fiscal_year: int
    start: datetime.date
    end: datetime.date
    next_year: int
    next_start: datetime.date
    next_end: datetime.date

    @classmethod
    def of(cls, fiscal_year: int) -> Years:
        from ledger.books import periods

        start, end = periods.year_bounds(fiscal_year)
        n_start, n_end = periods.year_bounds(fiscal_year + 1)
        return cls(fiscal_year, start, end, fiscal_year + 1, n_start, n_end)

    def in_year(self, d) -> bool:
        if isinstance(d, datetime.datetime):
            d = timezone.localdate(d)
        return d is not None and self.start <= d <= self.end

    def aware_bounds(self) -> tuple[datetime.datetime, datetime.datetime]:
        tz = timezone.get_current_timezone()
        lo = datetime.datetime.combine(self.start, datetime.time.min, tzinfo=tz)
        hi = datetime.datetime.combine(
            self.end + datetime.timedelta(days=1), datetime.time.min, tzinfo=tz
        )
        return lo, hi


# --- The year in review ------------------------------------------------------------------


def projects(y: Years) -> list[dict]:
    """Capital projects completed in the year (title and the vendor
    company), and capital spending paid in the year."""
    from django.db.models import Sum

    from operations import capital_projects
    from operations.models import InvoicePayment
    from operations.models_options import CapitalProject, LinkKind, ProjectState

    lo, hi = y.aware_bounds()
    done = []
    invoice_ids: set[int] = set()
    for project in CapitalProject.objects.exclude(state=ProjectState.CANCELLED).order_by("pk"):
        links = capital_projects.active_links(project)
        invoice_ids |= {lk.invoice_id for lk in links if lk.kind == LinkKind.INVOICE}
        if project.state == ProjectState.COMPLETED and lo <= project.state_changed_at < hi:
            vendors = sorted(
                {
                    (lk.vendor.name if lk.vendor_id else lk.contract.vendor.name)
                    for lk in links
                    if lk.vendor_id or (lk.contract_id and lk.contract.vendor_id)
                }
            )
            done.append(f"{project.title} ({', '.join(vendors)})" if vendors else project.title)
    spent = (
        InvoicePayment.objects.filter(
            invoice_id__in=invoice_ids, paid_on__gte=y.start, paid_on__lte=y.end
        ).aggregate(s=Sum("amount_cents"))["s"]
        or 0
    )
    out = [_item("projects_completed", "Capital projects completed", len(done), "count")]
    if done:
        out.append(_item("projects_list", "Projects completed (vendor)", done, "list"))
    out.append(_item("capital_spent", "Spent on capital projects", money(spent), "money"))
    return out


def work_orders(y: Years) -> list[dict]:
    from operations.models import WorkOrder

    lo, hi = y.aware_bounds()
    n = WorkOrder.objects.filter(
        state="closed", state_changed_at__gte=lo, state_changed_at__lt=hi
    ).count()
    return [_item("work_orders_completed", "Maintenance work orders completed", n, "count")]


def arc(y: Years) -> list[dict]:
    """Architectural requests decided in the year: counts only."""
    from arc.models import ArcState, Decision

    lo, hi = y.aware_bounds()
    rows = list(
        Decision.objects.filter(is_appeal=False, decided_at__gte=lo, decided_at__lt=hi).values_list(
            "request_id", "outcome"
        )
    )
    latest: dict[int, str] = {}
    for request_id, outcome in rows:
        latest[request_id] = outcome
    approved = sum(
        1 for o in latest.values() if o in (ArcState.APPROVED, ArcState.APPROVED_WITH_CONDITIONS)
    )
    denied = sum(1 for o in latest.values() if o == ArcState.DENIED)
    return [
        _item("arc_decided", "Architectural requests decided", len(latest), "count"),
        _item("arc_approved", "Architectural requests approved", approved, "count"),
        _item("arc_denied", "Architectural requests denied", denied, "count"),
    ]


def violations(y: Years) -> list[dict]:
    """Counts only: never a home, a category or a description."""
    from compliance.models import Violation, ViolationState

    lo, hi = y.aware_bounds()
    opened = Violation.objects.filter(observed_on__gte=y.start, observed_on__lte=y.end).count()
    resolved = Violation.objects.filter(
        state__in=[
            ViolationState.CURED,
            ViolationState.UPHELD,
            ViolationState.DISMISSED,
            ViolationState.CLOSED,
        ],
        state_changed_at__gte=lo,
        state_changed_at__lt=hi,
    ).count()
    return [
        _item("violations_opened", "Violation reports received", opened, "count"),
        _item("violations_resolved", "Violation matters resolved", resolved, "count"),
    ]


def meetings(y: Years) -> list[dict]:
    """Meetings held (executive sessions are not counted or named)."""
    from governance.models import Meeting, MeetingKind, MeetingStatus

    lo, hi = y.aware_bounds()
    held = list(
        Meeting.objects.filter(status=MeetingStatus.HELD, starts_at__gte=lo, starts_at__lt=hi)
        .exclude(kind=MeetingKind.EXECUTIVE)
        .values_list("kind", "starts_at")
    )
    board = sum(1 for k, _ in held if k == MeetingKind.BOARD)
    annual = [s for k, s in held if k == MeetingKind.ANNUAL]
    out = [
        _item("meetings_held", "Open meetings held", len(held), "count"),
        _item("board_meetings_held", "Open board meetings held", board, "count"),
    ]
    if annual:
        when = timezone.localdate(min(annual))
        out.append(_item("annual_meeting_held", "Annual owners' meeting held", day(when), "date"))
    return out


def resolutions(y: Years) -> list[dict]:
    """Resolutions and policies adopted in the year: public ones only (never
    one recorded at an executive session), titles only."""
    from governance.models import MeetingKind, Resolution

    rows = list(
        Resolution.objects.filter(adopted_on__gte=y.start, adopted_on__lte=y.end)
        .exclude(meeting__kind=MeetingKind.EXECUTIVE)
        .order_by("adopted_on", "pk")
        .values_list("title", flat=True)
    )
    out = [_item("resolutions_adopted", "Resolutions and policies adopted", len(rows), "count")]
    if rows:
        out.append(
            _item("resolutions_list", "Resolutions and policies adopted (titles)", rows, "list")
        )
    return out


def elections(y: Years) -> list[dict]:
    from governance.models import Election, ElectionState

    lo, hi = y.aware_bounds()
    rows = list(
        Election.objects.filter(
            state__in=[ElectionState.CLOSED, ElectionState.CERTIFIED],
            voting_closed_at__gte=lo,
            voting_closed_at__lt=hi,
        ).values_list("seats", flat=True)
    )
    return [
        _item("elections_held", "Board elections held", len(rows), "count"),
        _item("seats_filled", "Board seats filled by election", sum(rows), "count"),
    ]


# --- Our finances ------------------------------------------------------------------------


def _books_in_use() -> bool:
    from ledger.books import close

    return close.books_in_use()


# --- Imported history (D129) -------------------------------------------------------------

FROM_HISTORY = "from imported history"
HISTORY_AND_BOOKS = "imported history and the books"
NOT_IN_HISTORY = "Not in the imported history (it has no home-by-home figures)"

# The historic months, read once per facts sheet (``build`` sets it).
_HISTORY: contextvars.ContextVar[dict | None] = contextvars.ContextVar(
    "letter_history", default=None
)


def _historic_months() -> dict:
    cached = _HISTORY.get()
    if cached is not None:
        return cached
    from ledger import insights

    return insights.historic_months()


@dataclass(frozen=True)
class Span:
    """Where a period's money figures come from: the imported months used
    (each an ``insights.Month``, only those before the books' first month)
    and, when the books cover the rest of it, the first day they count.
    No imported months: the books alone, computed as before."""

    months: tuple
    books_from: datetime.date | None
    note: str = ""

    @property
    def history(self) -> bool:
        return bool(self.months)

    @property
    def combined(self) -> bool:
        return bool(self.months) and self.books_from is not None

    @property
    def mode(self) -> str:
        return "" if not self.months else ("combined" if self.books_from else "history")

    def total(self, attr: str, fund: str | None = None) -> int:
        """The imported months' sum of a ``Month`` figure, in cents."""
        out = 0
        for m in self.months:
            value = getattr(m, attr)
            if isinstance(value, dict):
                value = value.get(fund, 0) if fund else sum(value.values())
            out += int(value or 0)
        return out


def span(start: datetime.date, end: datetime.date, fiscal_year: int) -> Span:
    """The imported months of ``start``..``end`` before the books' first
    month, and the books' part (from that month) when it falls in the range.
    History up to the day before the books start, the books from then on:
    an imported month the books also cover is never used."""
    from ledger import insights
    from ledger.books import basis as books_basis
    from ledger.historic import package as pk

    hist = _historic_months()
    if not hist:
        return Span((), start)
    cut = insights.go_live()
    used = tuple(
        m for d, m in sorted(hist.items()) if start <= d <= end and (cut is None or d < cut)
    )
    if not used:
        return Span((), start)
    books_from = cut if cut is not None and cut <= end else None
    note = HISTORY_AND_BOOKS if books_from else FROM_HISTORY
    official = books_basis.official_basis(fiscal_year)
    bases = sorted({m.basis for m in used})
    extra = []
    if any(b != official for b in bases):
        hist_label = " and ".join(pk.BASIS_LABELS.get(b, b).lower() for b in bases)
        extra.append(
            f"imported months: {hist_label}; the books' official basis: "
            f"{pk.BASIS_LABELS.get(official, official).lower()}"
        )
    whole = len(pk.months_between(start, end))
    covered = len(used) + (len(pk.months_between(books_from, end)) if books_from else 0)
    if covered < whole:
        extra.append(f"{covered} of {whole} months")
    if extra:
        note = f"{note} ({'; '.join(extra)})"
    return Span(used, books_from, note)


def _year_span(y: Years) -> Span:
    return span(y.start, y.end, y.fiscal_year)


def _noted(items: list[dict], note: str) -> list[dict]:
    for item in items:
        item.setdefault("note", note)
    return items


def _budget_result_history(y: Years, s: Span) -> list[dict]:
    """``budget_result`` for a year (partly) in the imported history: the
    adopted portal budget, else the imported budget, against the imported
    months plus the books' part."""
    from ledger.books import statements
    from ledger.books.models import Fund
    from ledger.historic import budgets as historic_budgets
    from ledger.models import Budget, BudgetStatus, LineKind

    portal = Budget.objects.filter(fiscal_year=y.fiscal_year, status=BudgetStatus.ADOPTED).first()
    plan = None if portal is not None else historic_budgets.report(y.fiscal_year)
    h_income = s.total("income")
    h_spend = s.total("expense")
    h_reserve = s.total("to_reserve")
    if portal is None and plan is None:
        b_income = b_spend = 0
        if s.combined:
            stmt = statements.income_statement(s.books_from, y.end)
            b_income, b_spend = stmt["income_total"], stmt["expense_total"]
        return _noted(
            [
                _item("budget_adopted", "Budget adopted for the year", "No", "text"),
                _item("income_actual", "Income for the year", money(h_income + b_income), "money"),
                _item(
                    "spending_actual",
                    "Spending for the year",
                    money(h_spend + b_spend),
                    "money",
                ),
            ],
            s.note,
        )
    b_income = b_spend = 0
    if s.combined and portal is not None:
        # The books' part exactly as a year wholly in the books (the books
        # hold nothing before their start, so the year's figures are theirs).
        bva = statements.budget_vs_actual(y.fiscal_year)
        both = bva["rows"] + bva["unbudgeted"]
        b_income = sum(r["actual_total"] for r in both if r["kind"] == LineKind.INCOME)
        b_spend = sum(r["actual_total"] for r in both if r["kind"] == LineKind.EXPENSE)
    elif s.combined:
        stmt = statements.income_statement(s.books_from, y.end)
        moved = statements.income_statement(s.books_from, y.end, Fund.RESERVE)
        b_income = stmt["income_total"]
        b_spend = stmt["expense_total"] + moved["transfers_total"]
    variances: list[str] | None = None
    if portal is not None:
        lines = list(portal.lines.all())
        income_plan = sum(ln.annual_cents for ln in lines if ln.kind == LineKind.INCOME)
        spend_plan = sum(ln.annual_cents for ln in lines if ln.kind == LineKind.EXPENSE)
        plan_note = ""
    else:
        sm = plan["summary"]
        income_plan = sm["income_total"] + sm["reserve_fund_income_total"]
        spend_plan = sm["expense_total"] + sm["reserve_total"] + sm["reserve_fund_expense_total"]
        plan_note = "budget " + FROM_HISTORY
        if not s.combined:
            rows = [
                r
                for r in plan["rows"]
                if r["line"].kind in (historic_budgets.EXPENSE, historic_budgets.RESERVE)
                and r["variance"]
            ]
            rows.sort(key=lambda r: (-abs(r["variance"]), r["line"].name))
            variances = []
            for r in rows[:3]:
                word = "over" if r["variance"] > 0 else "under"
                variances.append(
                    f"{r['line'].name}: {money(r['actual_total'])} against a budget of "
                    f"{money(r['planned_total'])} ({money(abs(r['variance']))} {word})"
                )
    income_item = _item("income_budget", "Income budgeted", money(income_plan), "money", plan_note)
    spend_item = _item(
        "spending_budget", "Spending budgeted", money(spend_plan), "money", plan_note
    )
    out = [
        income_item,
        _item("income_actual", "Income received", money(h_income + b_income), "money", s.note),
        spend_item,
        _item(
            "spending_actual",
            "Spending",
            money(h_spend + h_reserve + b_spend),
            "money",
            s.note,
        ),
    ]
    if variances is None:
        out.append(
            _item(
                "largest_variances",
                "Largest differences from the budget",
                "Not shown: the imported history's categories are not the budget's lines",
                "text",
                s.note,
            )
        )
    elif variances:
        out.append(
            _item(
                "largest_variances",
                "Largest differences from the budget",
                variances,
                "list",
                s.note,
            )
        )
    return out


def budget_result(y: Years) -> list[dict]:
    """Income and spending against the adopted budget, and the largest
    differences line by line (the books' budget against actual)."""
    from ledger.books import statements
    from ledger.models import LineKind

    s = _year_span(y)
    if s.history:
        return _budget_result_history(y, s)
    bva = statements.budget_vs_actual(y.fiscal_year)
    if bva["budget"] is None:
        stmt = statements.income_statement(y.start, y.end)
        return [
            _item("budget_adopted", "Budget adopted for the year", "No", "text"),
            _item("income_actual", "Income for the year", money(stmt["income_total"]), "money"),
            _item(
                "spending_actual", "Spending for the year", money(stmt["expense_total"]), "money"
            ),
        ]
    rows = bva["rows"]
    extra = bva["unbudgeted"]
    income_plan = sum(r["planned_total"] for r in rows if r["kind"] == LineKind.INCOME)
    income_actual = sum(r["actual_total"] for r in rows if r["kind"] == LineKind.INCOME) + sum(
        r["actual_total"] for r in extra if r["kind"] == LineKind.INCOME
    )
    spend_plan = sum(r["planned_total"] for r in rows if r["kind"] == LineKind.EXPENSE)
    spend_actual = sum(r["actual_total"] for r in rows if r["kind"] == LineKind.EXPENSE) + sum(
        r["actual_total"] for r in extra if r["kind"] == LineKind.EXPENSE
    )
    out = [
        _item("income_budget", "Income budgeted", money(income_plan), "money"),
        _item("income_actual", "Income received", money(income_actual), "money"),
        _item("spending_budget", "Spending budgeted", money(spend_plan), "money"),
        _item("spending_actual", "Spending", money(spend_actual), "money"),
    ]
    lines = [r for r in rows if r["kind"] == LineKind.EXPENSE and r["variance"]]
    lines.sort(key=lambda r: (-abs(r["variance"]), r["name"]))
    variances = []
    for r in lines[:3]:
        word = "over" if r["variance"] > 0 else "under"
        variances.append(
            f"{r['name']}: {money(r['actual_total'])} against a budget of "
            f"{money(r['planned_total'])} ({money(abs(r['variance']))} {word})"
        )
    if variances:
        out.append(
            _item("largest_variances", "Largest differences from the budget", variances, "list")
        )
    return out


def operating_result(y: Years) -> list[dict]:
    """The Declaration's annual accounting figure for the operating fund."""
    from ledger.books import statements

    s = _year_span(y)
    if s.history and not s.combined:
        a = {"income_cents": 0, "expenditures_cents": 0, "reserves_cents": 0, "closed": None}
    else:
        a = statements.annual_accounting(y.fiscal_year)
    # The imported months of the operating fund (none for a year wholly in
    # the books); the books hold nothing before their start.
    income = a["income_cents"] + s.total("income_fund", "operating")
    spending = a["expenditures_cents"] + s.total("expense_fund", "operating")
    reserves = a["reserves_cents"] + s.total("to_reserve")
    net = income - spending - reserves
    note = s.note
    if a["closed"] is None:
        closed = _item(
            "year_closed", "Books closed for the year", "Not kept in the portal", "text", note
        )
    else:
        closed = _item(
            "year_closed", "Books closed for the year", "Yes" if a["closed"] else "No", "text"
        )
    return [
        _item("operating_income", "Operating fund income", money(income), "money", note),
        _item("operating_spending", "Operating fund spending", money(spending), "money", note),
        _item("reserve_contributions", "Set aside for reserves", money(reserves), "money", note),
        _item(
            "operating_result",
            "Operating result (surplus)" if net >= 0 else "Operating result (shortfall)",
            money(abs(net)),
            "money",
            note,
        ),
        closed,
    ]


def reserve_minimum_cents() -> int | None:
    """INTEGRATOR: the reserve minimum (the board's floor for the reserve
    fund) arrives with the budgets branch; point this at it. Until then no
    minimum is known and the item is left out."""
    return None


RESERVE_START = "Reserve fund at the start of the year"


def _reserve_brought_in(y: Years, r: dict, imported: bool = False) -> list[dict]:
    """What the reserve held when the books started inside the year, nothing included.
    ``imported``: months before that are listed too, and are in this figure already."""
    from ledger.books import funds

    start = funds.books_start()
    if start is None or not y.start <= start <= y.end:
        return []
    label = f"Reserve fund when the books started, {day(start)}"
    if imported:
        label += " (what came in and went out in the year before that day is already in it)"
    return [_item("reserve_brought_in", label, money(r["brought_in"]), "money")]


def _before_the_books(y: Years) -> bool:
    """The year ended before the portal's books started."""
    from ledger import insights

    start = insights.go_live()  # the first month they cover
    return start is not None and start > y.end


def reserves(y: Years) -> list[dict]:
    from ledger.books import funds, statements

    s = _year_span(y)
    if s.history:
        out, closing = _reserves_history(y, s)
    elif _before_the_books(y):
        # Nothing says what the fund held: never "$0.00" (#520 SIR-703).
        # The balance they opened with can be this year's last day's.
        opened = funds.books_start()
        closing = None
        if opened is not None and opened <= y.end:
            closing = statements.reserve_activity(y.start, y.end)["closing"]
        out = [
            _item(key, label, money(closing), "money")
            if key == "reserve_end" and closing is not None
            else _item(key, label, "Not kept in the portal", "text")
            for key, label in (
                ("reserve_start", "Reserve fund at the start of the year"),
                ("reserve_end", "Reserve fund at the end of the year"),
                ("reserve_added", "Added to reserves (transfers)"),
                ("reserve_interest", "Reserve interest and other income"),
                ("reserve_spent", "Spent from reserves"),
            )
        ]
    else:
        r = statements.reserve_activity(y.start, y.end)
        closing = r["closing"]
        brought_in = _reserve_brought_in(y, r)
        out = [
            # Before the books started the portal kept no balance: never $0.00 as the
            # start, but what the reserve held when they started (0.170.0 review BUG-002).
            _item("reserve_start", RESERVE_START, "Not kept in the portal", "text")
            if brought_in
            else _item("reserve_start", RESERVE_START, money(r["opening"]), "money"),
            *brought_in,
            _item(
                "reserve_end", "Reserve fund at the end of the year", money(r["closing"]), "money"
            ),
            _item(
                "reserve_added", "Added to reserves (transfers)", money(r["transfers_in"]), "money"
            ),
            _item(
                "reserve_interest",
                "Reserve interest and other income",
                money(r["income"]),
                "money",
            ),
            _item("reserve_spent", "Spent from reserves", money(r["expenses"]), "money"),
        ]
    minimum = reserve_minimum_cents()
    if minimum is not None and closing is not None:
        out.append(
            _item("reserve_minimum", "Reserve target set by the board", money(minimum), "money")
        )
        out.append(
            _item(
                "reserve_above_minimum",
                "Reserve fund at year end compared with the minimum",
                "above the minimum" if closing >= minimum else "below the minimum",
                "text",
            )
        )
    return out


def _reserves_history(y: Years, s: Span) -> tuple[list[dict], int | None]:
    """The reserve fund for a year (partly) in the imported history: the
    opening from the imported month before the year (its bank balance), the
    closing from the books when they cover the year end, else the last
    imported month; the flows of the imported months plus the books'."""
    from ledger.books import statements

    hist = _historic_months()
    before = hist.get((y.start - datetime.timedelta(days=1)).replace(day=1))
    opening = before.closing.get("reserve") if before is not None else None
    brought_in: list[dict] = []
    if s.combined:
        r = statements.reserve_activity(y.start, y.end)
        closing = r["closing"]
        flows = (r["transfers_in"], r["income"], r["expenses"])
        if opening is None:
            brought_in = _reserve_brought_in(y, r, imported=bool(s.months))
            if s.books_from == y.start and not brought_in:
                opening = r["opening"]
    else:
        closing = s.months[-1].closing.get("reserve")
        flows = (0, 0, 0)
    added = flows[0] + s.total("to_reserve")
    income = flows[1] + s.total("income_fund", "reserve")
    spent = flows[2] + s.total("expense_fund", "reserve")
    note = s.note

    def balance(key, label, cents, which):
        if cents is None:
            return _item(
                key,
                label,
                f"Not in the imported history (no {which} balance)",
                "text",
                note,
            )
        return _item(key, label, money(cents), "money", note)

    out = [
        balance("reserve_start", RESERVE_START, opening, "opening"),
        *brought_in,
        (
            _item("reserve_end", "Reserve fund at the end of the year", money(closing), "money")
            if s.combined
            else balance("reserve_end", "Reserve fund at the end of the year", closing, "closing")
        ),
        _item("reserve_added", "Added to reserves (transfers)", money(added), "money", note),
        _item(
            "reserve_interest", "Reserve interest and other income", money(income), "money", note
        ),
        _item("reserve_spent", "Spent from reserves", money(spent), "money", note),
    ]
    return out, closing


def _portal_home_entries(y: Years) -> bool:
    """Whether the homes' accounts in the portal hold anything in the year."""
    from ledger.models import LedgerEntry

    return LedgerEntry.objects.filter(posted_on__gte=y.start, posted_on__lte=y.end).exists()


PORTAL_HOMES_NOTE = (
    "from the homes' accounts in the portal; the imported history has no home-by-home figures"
)


def collections(y: Years) -> list[dict]:
    """Homes current at year end and the share of the year's assessments
    collected by then. A year (partly) in the imported history: the homes'
    accounts in the portal when they hold the year, else the imported
    month-end count of homes paid up, and a plain line that the history has
    no assessment-by-assessment figures."""
    s = _year_span(y)
    if not s.history:
        return _collections_books(y)
    if _portal_home_entries(y):
        out = _collections_books(y)
        for item in out:
            if item["key"] in ("assessments_charged", "assessments_collected", "collection_rate"):
                item["note"] = PORTAL_HOMES_NOTE
        return out
    from community.models import Lot

    out = [_item("homes", "Homes in the community", Lot.objects.count(), "count")]
    last = next((m for m in reversed(s.months) if m.collections), None)
    if s.combined:
        out += [i for i in _collections_books(y) if i["key"] == "homes_current"]
    elif last is not None and last.collections.get("homes_paid") is not None:
        out.append(
            _item(
                "homes_current",
                "Homes with nothing overdue at year end",
                last.collections["homes_paid"],
                "count",
                f"{s.note}: homes paid up at the end of {last.month:%B %Y}",
            )
        )
    else:
        out.append(
            _item(
                "homes_current",
                "Homes with nothing overdue at year end",
                NOT_IN_HISTORY,
                "text",
                s.note,
            )
        )
    out.append(
        _item(
            "assessments_collected",
            "Assessments charged and collected",
            NOT_IN_HISTORY,
            "text",
            s.note,
        )
    )
    return out


def _collections_books(y: Years) -> list[dict]:
    """Homes current at year end and the share of the year's assessments
    collected by then (open-item accounting; counts and totals only)."""
    from community.models import Lot
    from ledger import allocation
    from ledger.models import EntryKind

    lot_ids = list(Lot.objects.values_list("pk", flat=True))
    as_of = y.end
    current = 0
    charged = collected = 0
    for lot_id in lot_ids:
        state = allocation.state_as_of(lot_id, as_of)
        reversed_ids = {e.reverses_id for e in state.entries.values() if e.reverses_id}
        overdue = sum(
            cents
            for pk, cents in state.open.items()
            if cents > 0 and state.entries[pk].posted_on <= as_of and pk not in reversed_ids
        )
        if overdue <= 0:
            current += 1
        for pk, e in state.entries.items():
            if (
                e.kind == EntryKind.ASSESSMENT
                and e.amount_cents > 0
                and y.start <= e.posted_on <= y.end
                and pk not in reversed_ids
            ):
                charged += e.amount_cents
                collected += e.amount_cents - state.open.get(pk, 0)
    out = [
        _item("homes", "Homes in the community", len(lot_ids), "count"),
        _item("homes_current", "Homes with nothing overdue at year end", current, "count"),
        _item("assessments_charged", "Assessments charged for the year", money(charged), "money"),
        _item(
            "assessments_collected", "Assessments collected by year end", money(collected), "money"
        ),
    ]
    bp = ratio_bp(collected, charged)
    if bp is not None:
        out.append(
            _item(
                "collection_rate",
                "Share of the year's assessments collected",
                percent_bp(bp),
                "percent",
            )
        )
    return out


def credits_and_special(y: Years) -> list[dict]:
    """Credits given to owners' accounts (total only) and special
    assessments levied in the year (titles and totals). An expense claim paid
    back as a credit was owed, not given, and a credit taken back within the
    year doesn't count."""
    from django.db.models import Sum

    from ledger.models import EntryKind, LedgerEntry, SpecialAssessment
    from operations import claim_credit

    credited = -(
        LedgerEntry.objects.filter(
            kind=EntryKind.CREDIT, posted_on__gte=y.start, posted_on__lte=y.end, amount_cents__lt=0
        )
        .exclude(reversed_by__posted_on__lte=y.end)
        .exclude(pk__in=claim_credit.entry_ids())
        .aggregate(s=Sum("amount_cents"))["s"]
        or 0
    )
    lo, hi = y.aware_bounds()
    levies = list(
        SpecialAssessment.objects.filter(created_at__gte=lo, created_at__lt=hi)
        .order_by("created_at", "pk")
        .values_list("title", "total_cents")
    )
    out = [
        _item("owner_credits", "Credits to owners' accounts", money(credited), "money"),
        _item("special_assessments", "Special assessments levied", len(levies), "count"),
    ]
    s = _year_span(y)
    if s.history and not _portal_home_entries(y):
        # Neither figure is in the imported history: say so, never "$0.00".
        out[0] = _item(
            "owner_credits", "Credits to owners' accounts", NOT_IN_HISTORY, "text", s.note
        )
        if not levies:
            out[1] = _item(
                "special_assessments",
                "Special assessments levied",
                "None recorded in the portal; the imported history does not list them",
                "text",
                s.note,
            )
    elif s.history:
        out[0]["note"] = PORTAL_HOMES_NOTE
    if levies:
        out.append(
            _item(
                "special_assessments_list",
                "Special assessments levied (title and total)",
                [f"{title}: {money(total)}" for title, total in levies],
                "list",
            )
        )
    return out


# --- Looking ahead -----------------------------------------------------------------------


def _budget_lines(budget) -> list:
    """INTEGRATOR: budgets gain monthly amounts and versions on another
    branch; read the adopted (else latest proposed) version's lines here.
    Until then: the budget's annual lines."""
    return list(budget.lines.select_related("category"))


def next_budget(y: Years) -> list[dict]:
    """The coming year's budget: adopted, else the proposed draft, with the
    monthly assessment per home it needs and the change from today's."""
    from ledger import budget_prep
    from ledger.models import Budget, BudgetStatus, LineKind

    budget = Budget.objects.filter(fiscal_year=y.next_year).first()
    if budget is None:
        historic = _next_budget_history(y)
        if historic:
            return historic
        return [
            _item("next_budget_status", f"Budget for {y.next_year}", "Not prepared yet", "text")
        ]
    lines = _budget_lines(budget)
    status = "Adopted" if budget.status == BudgetStatus.ADOPTED else "Proposed (not adopted yet)"
    income = sum(line.annual_cents for line in lines if line.kind == LineKind.INCOME)
    spending = sum(line.annual_cents for line in lines if line.kind == LineKind.EXPENSE)
    out = [
        _item("next_budget_status", f"Budget for {y.next_year}", status, "text"),
        _item("next_budget_income", f"Income budgeted for {y.next_year}", money(income), "money"),
        _item(
            "next_budget_spending", f"Spending budgeted for {y.next_year}", money(spending), "money"
        ),
    ]
    if budget.adopted_on:
        out.append(
            _item("next_budget_adopted_on", "Budget adopted on", day(budget.adopted_on), "date")
        )
    ph = budget_prep.per_home(budget, lines=lines)
    if ph["homes"]:
        out.append(
            _item(
                "next_assessment",
                "Monthly assessment per home",
                money(ph["monthly_cents"]),
                "money",
            )
        )
        if ph["current_cents"] is not None:
            out.append(
                _item(
                    "current_assessment",
                    "Monthly assessment per home now",
                    money(ph["current_cents"]),
                    "money",
                )
            )
            change = ph["change_cents"]
            out.append(
                _item(
                    "assessment_change",
                    "Change in the monthly assessment",
                    ("no change" if not change else money(change)),
                    "money" if change else "text",
                )
            )
            if ph["change_bp"]:
                out.append(
                    _item(
                        "assessment_change_percent",
                        "Change in the monthly assessment (percent)",
                        percent_bp(ph["change_bp"]),
                        "percent",
                    )
                )
    reserve_lines = [
        line for line in lines if line.kind == LineKind.EXPENSE and "reserve" in line.name.lower()
    ]
    if reserve_lines:
        out.append(
            _item(
                "next_reserve_contribution",
                f"Reserve contribution in the {y.next_year} budget",
                money(sum(line.annual_cents for line in reserve_lines)),
                "money",
            )
        )
    return out


def _next_budget_history(y: Years) -> list[dict]:
    """The coming year's budget from the imported history (a year before the
    portal's budgets): its totals; the per-home amount is not in it."""
    from ledger import insights
    from ledger.historic import budgets as historic_budgets

    if not insights.has_history():
        return []
    summary = historic_budgets.owner_summary(y.next_year)
    if summary is None:
        return []
    note = "budget " + FROM_HISTORY
    return [
        _item(
            "next_budget_status",
            f"Budget for {y.next_year}",
            "From the imported history",
            "text",
            note,
        ),
        _item(
            "next_budget_income",
            f"Income budgeted for {y.next_year}",
            money(summary["income"]),
            "money",
            note,
        ),
        _item(
            "next_budget_spending",
            f"Spending budgeted for {y.next_year}",
            money(summary["expense"]),
            "money",
            note,
        ),
        _item(
            "next_reserve_contribution",
            f"Reserve contribution in the {y.next_year} budget",
            money(summary["reserve"]),
            "money",
            note,
        ),
        _item(
            "next_assessment",
            "Monthly assessment per home",
            "Not in the imported history (it has no per-home amounts)",
            "text",
            note,
        ),
    ]


def reserve_plan(y: Years) -> list[dict]:
    """The adopted reserve plan: yearly contribution and the components it
    expects to replace in the coming year."""
    from ledger import reserve_plan as plan

    snapshot = plan.latest_snapshot()
    if snapshot is None:
        s = _year_span(y)
        if not s.history:
            return []
        return [
            _item(
                "plan_contribution",
                "Yearly reserve contribution in the adopted reserve plan",
                "No reserve plan in the portal; the imported history has none",
                "text",
                s.note,
            )
        ]
    out = [
        _item(
            "plan_contribution",
            "Yearly reserve contribution in the adopted reserve plan",
            money(snapshot.annual_contribution_cents),
            "money",
        )
    ]
    if snapshot.percent_funded is not None:
        out.append(
            _item(
                "percent_funded",
                "Reserve plan: percent funded",
                f"{snapshot.percent_funded}%",
                "percent",
            )
        )
    due = [i for i in snapshot.next_items or [] if i.get("year") == y.next_start.year]
    if due:
        out.append(
            _item(
                "reserve_items_due",
                f"Reserve work planned for {y.next_start.year}",
                [f"{i['name']}: {money(i['cents'])}" for i in due],
                "list",
            )
        )
        out.append(
            _item(
                "reserve_spending_planned",
                f"Reserve spending planned for {y.next_start.year}",
                money(sum(int(i["cents"]) for i in due)),
                "money",
            )
        )
    return out


def planned_projects(y: Years) -> list[dict]:
    from operations.models_options import CapitalProject, ProjectState

    rows = list(
        CapitalProject.objects.filter(
            state__in=[ProjectState.PLANNED, ProjectState.APPROVED, ProjectState.IN_PROGRESS]
        )
        .order_by("pk")
        .values_list("title", "budget_cents")
    )
    if not rows:
        return []
    return [
        _item(
            "projects_planned",
            "Capital projects planned or under way (budget)",
            [f"{title}: {money(cents)}" for title, cents in rows],
            "list",
        ),
        _item(
            "projects_planned_total",
            "Budget of planned and current capital projects",
            money(sum(c for _t, c in rows)),
            "money",
        ),
    ]


def governance_dates(y: Years) -> list[dict]:
    """Owners' meetings and elections scheduled in the coming year.

    INTEGRATOR: the governance calendar (14 yearly topics) adds the board's
    planned dates (annual meeting, election, budget adoption); add them here
    as more "date" entries of the same list."""
    from governance.models import Election, ElectionState, Meeting, MeetingKind, MeetingStatus

    tz = timezone.get_current_timezone()
    lo = datetime.datetime.combine(y.next_start, datetime.time.min, tzinfo=tz)
    hi = datetime.datetime.combine(
        y.next_end + datetime.timedelta(days=1), datetime.time.min, tzinfo=tz
    )
    lo = max(lo, timezone.now())
    entries = []
    for kind, starts in (
        Meeting.objects.filter(
            status=MeetingStatus.SCHEDULED,
            kind__in=[MeetingKind.ANNUAL, MeetingKind.SPECIAL],
            starts_at__gte=lo,
            starts_at__lt=hi,
        )
        .order_by("starts_at")
        .values_list("kind", "starts_at")
    ):
        label = (
            "Annual owners' meeting" if kind == MeetingKind.ANNUAL else "Special owners' meeting"
        )
        entries.append(f"{label}: {day(timezone.localdate(starts))}")
    for closes in (
        Election.objects.filter(
            state__in=[ElectionState.NOMINATIONS, ElectionState.VOTING],
            voting_closes_at__gte=lo,
            voting_closes_at__lt=hi,
        )
        .order_by("voting_closes_at")
        .values_list("voting_closes_at", flat=True)
    ):
        entries.append(f"Board election voting closes: {day(timezone.localdate(closes))}")
    if not entries:
        return []
    return [_item("governance_dates", "Coming governance dates", entries, "list")]


def renewals(y: Years) -> list[dict]:
    """Insurance policies and contracts that end in the coming year (the
    kind of policy and the contract's title; no policy numbers)."""
    from documents.renewal_models import InsurancePolicy
    from operations.models import Contract

    policies = list(
        InsurancePolicy.objects.filter(
            renewed_by__isnull=True, ends_on__gte=y.next_start, ends_on__lte=y.next_end
        ).order_by("ends_on", "pk")
    )
    contracts = list(
        Contract.objects.filter(
            state="active", ends_on__gte=y.next_start, ends_on__lte=y.next_end
        ).order_by("ends_on", "pk")
    )
    out = []
    if policies:
        out.append(
            _item(
                "insurance_renewals",
                "Insurance policies up for renewal",
                [f"{p.get_kind_display()}: {day(p.ends_on)}" for p in policies],
                "list",
            )
        )
    if contracts:
        out.append(
            _item(
                "contract_renewals",
                "Contracts ending",
                [f"{c.title}: {day(c.ends_on)}" for c in contracts],
                "list",
            )
        )
    return out


# Section -> collectors, in order. The integrator points a collector at a
# merged model by replacing one function; the sheet's shape stays the same.
COLLECTORS = {
    "year": (projects, work_orders, arc, violations, meetings, resolutions, elections),
    "finances": (budget_result, operating_result, reserves, collections, credits_and_special),
    "ahead": (next_budget, reserve_plan, planned_projects, governance_dates, renewals),
}


# --- Privacy guard -----------------------------------------------------------------------

_EMAIL = re.compile(r"[\w.+-]+@[\w-]+(\.[\w-]+)+")
_LONG_DIGITS = re.compile(r"\d{7,}")
# A phone number written with spaces, dots, dashes or brackets ((610) 555-1234, (610)555-1234,
# 610.555.1234, +1 610 555 1234), which a digit run alone misses (CodeRabbit sweep). A US area
# code and exchange start with 2 to 9, so figures ("125 000 1234") are no phone number.
# Other numbers from abroad, cards and accounts: core.contact_numbers (#514).
_PHONE = re.compile(
    r"(?<![\d$])(?:\+?1[\s.-]?)?"
    r"(?:\([2-9]\d{2}\)|\(?[2-9]\d{2}\)?(?:\s?[\u2010-\u2015-]|[\s.]))\s?"
    r"[2-9]\d{2}(?:\s?[\u2010-\u2015-]\s?|[\s.])\d{4}(?!\d)"
)
# A phone number from abroad says so with its plus sign and country code (+44 20 7946 0958).
_PHONE_ABROAD = re.compile(r"(?<![\w+])\+\s?[1-9]\d{0,2}(?:[\s().-]{0,3}\d){6,12}(?!\d)")
# Digits in groups count as an account number only after a word that says so: figures are
# written in groups too. The number is on one line, the word above it or before it. A dollar sign
# in between, or a figure's comma or decimals, means money.
_ACCOUNT = re.compile(
    r"\b(?:accounts?|accts?|a/c|routing|aba|iban|cards?)\b[^\d$]{0,30}"
    r"(?P<number>\d{2,}(?:(?:[^\S\r\n]?[-\u2010-\u2015][^\S\r\n]?|[^\S\r\n])\d{2,})+)(?!\d|[.,]\d|%)",
    re.I,
)
_YEAR = r"(?:19|20)\d{2}"
_DASH = r"\s?[-\u2010-\u2015]\s?"
_WHEN = (
    rf"(?:{_YEAR}{_DASH}\d{{2}}{_DASH}\d{{2}}|\d{{2}}{_DASH}\d{{2}}{_DASH}{_YEAR}"
    rf"|{_YEAR}{_DASH}\d{{2}}|{_YEAR})"
)
_YEARS_OR_DATE = re.compile(rf"{_WHEN}(?:\D+{_WHEN})*")


def personal_terms() -> dict[str, set[str]]:
    """What must never appear in the sheet: people's names, homes' street
    addresses and every email address on file (lower case)."""
    from community.models import Lot, Person

    with system_access("letter: privacy guard"):
        # Every display name and legal name, one-word names too, matched on
        # whole words (Aikido #62, owner 2026-12-16; a surname alone is not
        # matched: too many false alarms).
        names = {
            " ".join(n.split()).casefold()
            for pair in Person.objects.values_list("display_name", "legal_name")
            for n in pair
            if n and len(n.strip()) >= 2
        }
        emails = {
            e.casefold() for e in Person.objects.exclude(email="").values_list("email", flat=True)
        }
        addresses = {
            " ".join(a.strip().splitlines()[0].split()).casefold()
            for a in Lot.objects.values_list("street_address", flat=True)
            if a and a.strip()
        }
    from accounts.models import User

    with system_access("letter: privacy guard"):
        emails |= {e.casefold() for e in User.objects.values_list("email", flat=True) if e}
    return {"names": names, "addresses": addresses, "emails": emails}


def _words(text: str) -> str:
    return " " + " ".join(re.sub(r"[^\w@.+-]+", " ", text.casefold()).split()) + " "


def find_personal(text: str, terms: dict[str, set[str]] | None = None) -> list[str]:
    """Kinds of personal data in ``text``: "an email address", "a person's
    name", "a home's address", "an account or phone number"."""
    terms = personal_terms() if terms is None else terms
    found = []
    folded = _words(text)
    if _EMAIL.search(text) or any(e in text.casefold() for e in terms["emails"]):
        found.append("an email address")
    if any(f" {_words(n).strip()} " in folded for n in terms["names"]):
        found.append("a person's name")
    if any(f" {_words(a).strip()} " in folded for a in terms["addresses"]):
        found.append("a home's address")
    if (
        _LONG_DIGITS.search(text.replace(",", "").replace(".", " ")) and not _money_only(text)
    ) or any(
        (
            _PHONE.search(text),
            _PHONE_ABROAD.search(text),
            _grouped_account(text),  # a refusal only, so it may be the wider reading of the two
            contact_numbers.spans(text),
        )
    ):
        found.append("an account or phone number")
    return found


def _grouped_account(text: str) -> bool:
    """An account, routing or card number written in groups ("Account 1234 5678"); years and
    dates after such a word ("reserve account 2026-2027") are not one."""
    return any(
        sum(c.isdigit() for c in m["number"]) >= 7 and not _YEARS_OR_DATE.fullmatch(m["number"])
        for m in _ACCOUNT.finditer(text)
    )


def _money_only(text: str) -> bool:
    """Long digit runs that are only money amounts ($1,234,567.00) are fine."""
    stripped = re.sub(r"\$\d{1,3}(,\d{3})*(\.\d{2})?", "", text)
    return not _LONG_DIGITS.search(stripped.replace(",", ""))


def all_text(sheet: dict) -> list[str]:
    out = []
    for section in sheet.get("sections", []):
        for item in section.get("items", []):
            out.append(str(item.get("label", "")))
            value = item.get("value")
            out.extend(str(v) for v in value) if isinstance(value, list) else out.append(str(value))
    return out


def redact(sheet: dict, terms: dict[str, set[str]] | None = None) -> int:
    """Drop list entries (and items) that name a person, a home or an email;
    returns how many were left out. Changes ``sheet`` in place."""
    terms = personal_terms() if terms is None else terms
    removed = 0
    for section in sheet.get("sections", []):
        keep = []
        for item in section.get("items", []):
            value = item.get("value")
            if isinstance(value, list):
                clean = [v for v in value if not find_personal(str(v), terms)]
                removed += len(value) - len(clean)
                item["value"] = clean
                if clean:
                    keep.append(item)
            elif find_personal(f"{item.get('label', '')} {value}", terms):
                removed += 1
            else:
                keep.append(item)
        section["items"] = keep
    return removed


# --- The sheet ---------------------------------------------------------------------------


def build(fiscal_year: int) -> dict:
    """The facts sheet for ``fiscal_year`` (internal: the caller checks
    ``letter.manage``). Aggregates only; redacted before it is returned."""
    from community.models import CommunityProfile
    from ledger import insights
    from ledger.books import periods
    from ledger.books.models import PeriodKind

    y = Years.of(fiscal_year)
    with system_access("letter: facts sheet"):
        token = _HISTORY.set(insights.historic_months())
        try:
            sections = []
            for key, title in SECTIONS:
                items: list[dict] = []
                for collector in COLLECTORS[key]:
                    items.extend(collector(y))
                sections.append({"key": key, "title": title, "items": items})
            history = _year_span(y).mode
        finally:
            _HISTORY.reset(token)
        closed = periods.is_closed_period(periods.year_key(fiscal_year), PeriodKind.YEAR)
        books = _books_in_use()
        name = CommunityProfile.get().legal_name
    sheet = {
        "version": SHEET_VERSION,
        "fiscal_year": fiscal_year,
        "next_year": y.next_year,
        "year_start": day(y.start),
        "year_end": day(y.end),
        "association": name,
        "books_closed": closed,
        "books_in_portal": books,
        # "" (the books alone), "history" or "combined": where the money
        # facts of the year come from (imported history, D129).
        "history": history,
        "sections": sections,
    }
    sheet["left_out"] = redact(sheet)
    return sheet


def for_ai(sheet: dict) -> dict:
    """What the drafting service sees: the association, the years and each
    item's label and value. No keys, notes or bookkeeping flags."""
    return {
        "association": sheet.get("association", ""),
        "fiscal_year": sheet.get("fiscal_year"),
        "next_year": sheet.get("next_year"),
        "year_start": sheet.get("year_start", ""),
        "year_end": sheet.get("year_end", ""),
        "sections": [
            {
                "title": s.get("title", ""),
                "facts": [{"label": i["label"], "value": i["value"]} for i in s.get("items", [])],
            }
            for s in sheet.get("sections", [])
        ],
    }


def latest_closed_year() -> int | None:
    """The most recent fiscal year whose year close stands, else the last
    fiscal year that has ended (portals that do not keep their books here)."""
    from ledger.books import periods
    from ledger.books.models import PeriodKind

    with system_access("letter: closed years"):
        closed = [int(k[2:]) for k in periods.own_closes(PeriodKind.YEAR) if k.startswith("FY")]
    if closed:
        return max(closed)
    return periods.fiscal_year_of(timezone.localdate()) - 1


def year_choices() -> list[int]:
    """Fiscal years a letter may be written for: years that have ended, the
    latest first (five at most)."""
    from ledger.books import periods

    last = periods.fiscal_year_of(timezone.localdate()) - 1
    return [last - i for i in range(5)]
