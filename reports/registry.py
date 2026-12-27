"""Board reports. Each report takes parameters (date range, as-of date or fiscal
year) and returns column headings and rows of plain values. Money columns are
integer cents and formatted for display/CSV by the view."""

from __future__ import annotations

from collections import Counter, defaultdict
from collections.abc import Callable
from dataclasses import dataclass

from django.db.models import Count, Sum
from django.utils import timezone

from core.money import format_cents
from core.scoping import system_access

RANGE, AS_OF, FISCAL_YEAR = "range", "as_of", "fiscal_year"


@dataclass(frozen=True)
class PdfSpec:
    """How a report reads as a PDF (D122). Column numbers count the CSV's
    columns. The PDF is built from the same rows as the CSV, so its totals
    cannot differ from it."""

    summary: Callable | None = None  # (head, rows, params) -> [(label, value)]
    money: tuple = ()  # right-aligned $ columns
    counts: tuple = ()  # right-aligned whole-number columns
    sum_money: tuple = ()  # $ columns that get subtotals and a total
    sum_counts: tuple = ()
    group: int | None = None  # heading and subtotal per value of this column
    group_month: bool = False  # ... or per month of this date column
    drop_group_column: bool = False
    subtotals: bool = True
    drop: tuple = ()  # columns left out (sort keys)
    landscape: bool = False
    financial: bool = False  # prepared by / reviewed by lines at the end


@dataclass(frozen=True)
class Report:
    key: str
    title: str
    description: str
    group: str
    params: str
    build: Callable
    pdf: PdfSpec = PdfSpec()


REPORTS: dict[str, Report] = {}


def report(key, title, description, group, params, pdf=None):
    def decorator(fn):
        REPORTS[key] = Report(key, title, description, group, params, fn, pdf or PdfSpec())
        return fn

    return decorator


def money(cents):
    return format_cents(cents or 0)


def cents(text) -> int:
    """The integer cents of a money cell ("-$1,234.56"), 0 for blank."""
    text = str(text or "").replace("$", "").replace(",", "").strip()
    if not text:
        return 0
    sign = -1 if text.startswith("-") else 1
    whole, _, frac = text.lstrip("-").partition(".")
    return sign * (int(whole or 0) * 100 + int((frac + "00")[:2]))


def _count_by(pairs):
    """[(key, status)] -> one summary line per status, each key counted once."""
    seen = dict(pairs)
    out = defaultdict(int)
    for status in seen.values():
        out[status] += 1
    return [(f"Now {status}", str(n)) for status, n in sorted(out.items())]


def _events_summary(noun, id_col, status_col):
    def summary(head, rows, params):
        items = [
            ("Steps in the period", str(len(rows))),
            (f"{noun} involved", str(len({r[id_col] for r in rows}))),
        ]
        return items + _count_by([(r[id_col], r[status_col]) for r in rows])

    return summary


def _sum(rows, col):
    return sum(cents(r[col]) for r in rows)


def _open_invoices_summary(head, rows, params):
    by_state = defaultdict(int)
    for r in rows:
        by_state[r[4]] += 1
    return [
        ("Open invoices", str(len(rows))),
        ("Vendors", str(len({r[0] for r in rows}))),
        ("Total invoiced", money(_sum(rows, 5))),
        ("Paid so far", money(_sum(rows, 6))),
        ("Remaining to pay", money(_sum(rows, 7))),
        *((f"Status: {state}", str(n)) for state, n in sorted(by_state.items())),
    ]


def _transfers_summary(head, rows, params):
    return [
        ("Ownership changes", str(len(rows))),
        ("Homes", str(len({r[5] for r in rows}))),
    ]


def _paid_summary(head, rows, params):
    return [
        ("Vendors paid", str(len(rows))),
        ("Payments", str(sum(int(r[4]) for r in rows))),
        ("Total paid", money(_sum(rows, 5))),
    ]


def _collections_summary(head, rows, params):
    latest = {r[2]: r for r in rows}
    by_state = defaultdict(int)
    for r in latest.values():
        by_state[r[4]] += 1
    return [
        ("Steps in the period", str(len(rows))),
        ("Cases involved", str(len(latest))),
        ("Balance now across those cases", money(sum(cents(r[5]) for r in latest.values()))),
        *((f"Now {state}", str(n)) for state, n in sorted(by_state.items())),
    ]


def _ar_summary(head, rows, params):
    items = [("Homes with a balance", str(len(rows)))]
    items += [(f"Owed: {head[2 + i]}", money(_sum(rows, 2 + i))) for i in range(5)]
    items += [("Credits", money(_sum(rows, 7))), ("Net balance", money(_sum(rows, 8)))]
    return items


def _budget_summary(head, rows, params):
    from ledger import budget_prep

    budget = _budget(params["fiscal_year"])
    if budget is None:
        return [("Budget", "none for this fiscal year")]
    income = sum(cents(r[2]) for r in rows if r[1] == "Income")
    expense = sum(cents(r[2]) for r in rows if r[1] == "Expense")
    annual, _snapshot = budget_prep.reserve_contribution()
    sharing = budget_prep.per_home(budget)
    return [
        ("Total income", money(income)),
        ("Total expenses", money(expense)),
        ("Income less expenses", money(income - expense)),
        ("Reserve contribution (annual)", money(annual) if annual is not None else "no plan"),
        ("Homes", str(sharing["homes"])),
        ("Monthly assessment per home", money(sharing["monthly_cents"])),
        ("Budget status", budget.get_status_display()),
    ]


def _spread_summary(head, rows, params):
    budget = _budget(params["fiscal_year"])
    if budget is None:
        return [("Budget", "none for this fiscal year")]
    # From the lines themselves, by each line's own kind (CodeRabbit sweep):
    # an income and an expense line may share a name, and actual activity
    # with no budget line counts too.
    totals = defaultdict(int)
    count = 0
    for kind, planned, actual in getattr(rows, "lines", None) or _spread_lines(budget):
        totals[(kind, "Budget")] += sum(planned)
        totals[(kind, "Actual")] += sum(actual)
        count += 1
    return [
        ("Budgeted income", money(totals[("income", "Budget")])),
        ("Actual income", money(totals[("income", "Actual")])),
        ("Budgeted expenses", money(totals[("expense", "Budget")])),
        ("Actual expenses", money(totals[("expense", "Actual")])),
        (
            "Expense variance (actual less budget)",
            money(totals[("expense", "Actual")] - totals[("expense", "Budget")]),
        ),
        ("Lines", str(count)),
    ]


UNBUDGETED = " (not in the budget)"


class SpreadRows(list):
    """The report's rows with the (kind, planned, actual) lines they were made from, so
    the PDF's summary never reads the budget a second time (catch-up #464)."""

    lines: list[tuple]


def _spread_rows(budget):
    """(name, kind, planned by month, actual by month) for every budget line
    and, while the books are in use, every account with activity but no
    line (budget 0)."""
    from ledger.services import budget_vs_actual

    data = budget_vs_actual(budget)
    n = len(data["months"])
    out = [
        (r["line"].name, str(r["line"].kind), list(r["planned"]), list(r["actual"]))
        for r in data["rows"]
    ]
    for r in data.get("unbudgeted", []):
        actual = (list(r.get("months") or []) + [0] * n)[:n]
        out.append((f"{r['name']}{UNBUDGETED}", str(r["kind"]), [0] * n, actual))
    return data["months"], out


def _lines_of(rows):
    return [(kind, planned, actual) for _name, kind, planned, actual in rows]


def _spread_lines(budget):
    _months, rows = _spread_rows(budget)
    return _lines_of(rows)


def _step(workflow: str, action: str) -> str:
    """A workflow step in words ("Send notice"), never its program name (0.110 walk)."""
    from core.workflow import REGISTRY

    flow = REGISTRY.get(workflow)
    t = flow.transitions.get(action) if flow else None
    return t.label if t else action.replace("_", " ").capitalize()


def _state(obj) -> str:
    """A record's status in words, as its own page shows it."""
    shown = getattr(obj, "get_state_display", None)
    return shown() if shown else str(obj.state).replace("_", " ").capitalize()


def _events(workflow, start, end):
    from core.models import WorkflowEvent

    return WorkflowEvent.objects.filter(
        workflow=workflow, created_at__date__gte=start, created_at__date__lte=end
    )


# --- Association ------------------------------------------------------------------------


@report(
    "arc",
    "ARC report",
    "Every architectural request action in the date range.",
    "Association",
    RANGE,
    pdf=PdfSpec(summary=_events_summary("Requests", 2, 5), group=1, group_month=True),
)
def arc_report(start, end):
    from arc import shown
    from arc.models import ArcRequest

    with system_access("report"):
        arc_requests = {r.pk: r for r in ArcRequest.objects.select_related("lot")}
    rows = []
    for e in _events("arc", start, end).select_related("actor"):
        r = arc_requests.get(int(e.object_id))
        if r:
            rows.append(
                [
                    r.lot.label,
                    timezone.localdate(e.created_at),
                    r.pk,
                    r.title,
                    _step("arc", e.action),
                    shown.label(r),
                    shown.decision_due(r) or "",
                ]
            )
    return [
        "Address",
        "Date",
        "Request",
        "Project",
        "Action",
        "Current status",
        "Decision due",
    ], rows


@report(
    "collections",
    "Collections report",
    "Collection cases and their latest steps.",
    "Association",
    RANGE,
    pdf=PdfSpec(
        summary=_collections_summary,
        money=(5,),
        group=1,
        group_month=True,
        drop=(6,),
        financial=True,
    ),
)
def collections_report(start, end):
    from ledger.models import CollectionCase
    from ledger.services import balance

    with system_access("report"):
        cases = {c.pk: c for c in CollectionCase.objects.select_related("lot")}
    rows = []
    for e in _events("collection", start, end):
        c = cases.get(int(e.object_id))
        if c:
            rows.append(
                [
                    c.lot.label,
                    timezone.localdate(e.created_at),
                    c.pk,
                    _step("collection", e.action),
                    _state(c),
                    money(balance(c.lot_id)),
                    c.lot.number,
                ]
            )
    return [
        "Address",
        "Date",
        "Case",
        "Step",
        "Current status",
        "Balance now",
        "Lot number",
    ], rows


@report(
    "open_invoices",
    "Open invoices",
    "Invoices entered but not yet paid.",
    "Association",
    AS_OF,
    pdf=PdfSpec(
        summary=_open_invoices_summary,
        money=(5, 6, 7),
        sum_money=(5, 6, 7),
        group=0,
        drop_group_column=True,
        financial=True,
    ),
)
def open_invoices(as_of):
    from django.db.models import Q, Sum

    from core.models import WorkflowEvent
    from operations.models import Invoice, InvoicePayment

    # Voided or rejected only after the date: it was open then (#411 SIR-506). A
    # rejected invoice voided later was closed by the rejection.
    closed_on = {}
    for pk, at in (
        WorkflowEvent.objects.filter(workflow="invoice", to_state__in=["void", "rejected"])
        .order_by("created_at")
        .values_list("object_id", "created_at")
    ):
        closed_on.setdefault(pk, timezone.localdate(at))
    ended_later = [int(pk) for pk, day in closed_on.items() if day > as_of]
    later = {"void": "Voided after this date", "rejected": "Rejected after this date"}
    later["paid"] = "Paid after this date"
    # As of the date chosen (CodeRabbit sweep): an invoice paid in full only
    # after it is still open then, and only payments made by then count.
    rows = []
    for i in Invoice.objects.filter(
        Q(state__in=["draft", "pending_approval", "approved", "paid"])
        | Q(state__in=["void", "rejected"], pk__in=ended_later),
        invoice_date__lte=as_of,
    ).select_related("vendor"):
        paid = (
            InvoicePayment.objects.filter(invoice=i, paid_on__lte=as_of).aggregate(
                s=Sum("amount_cents")
            )["s"]
            or 0
        )
        # Paid in full by then, whatever happened since (a check voided later).
        if paid >= i.amount_cents and (i.state == "paid" or paid > 0):
            continue
        rows.append(
            [
                i.vendor.name,
                i.number,
                i.invoice_date,
                i.due_date or "",
                # Paid in full only after the date: it was open then (SIR-004).
                later.get(i.state) or _state(i),
                money(i.amount_cents),
                money(paid),
                money(i.amount_cents - paid),
            ]
        )
    return ["Vendor", "Invoice", "Date", "Due", "Status", "Amount", "Paid", "Remaining"], rows


@report(
    "owner_transfers",
    "Owner transfer report",
    "Ownerships that started in the date range and who they replaced.",
    "Association",
    RANGE,
    pdf=PdfSpec(summary=_transfers_summary, group=1, group_month=True, drop=(5,), landscape=True),
)
def owner_transfers(start, end):
    from community.models import Ownership

    rows = []
    with system_access("report"):
        for o in Ownership.objects.filter(
            start_date__gte=start, start_date__lte=end
        ).select_related("lot", "person"):
            previous = Ownership.objects.filter(lot=o.lot, end_date=o.start_date).select_related(
                "person"
            )
            rows.append(
                [
                    o.lot.label,
                    o.start_date,
                    o.person.display_name,
                    "; ".join(p.person.display_name for p in previous),
                    o.get_ownership_type_display(),
                    o.lot.number,
                ]
            )
    return ["Address", "Date", "New owner", "Previous owner(s)", "Type", "Lot number"], rows


@report(
    "paid_by_vendor",
    "Paid invoices by vendor",
    "Vendor contact details and amounts paid in the date range.",
    "Association",
    RANGE,
    pdf=PdfSpec(
        summary=_paid_summary,
        money=(5,),
        counts=(4,),
        sum_money=(5,),
        sum_counts=(4,),
        landscape=True,
        financial=True,
    ),
)
def paid_by_vendor(start, end):
    from operations.models import InvoicePayment

    totals = (
        InvoicePayment.objects.filter(paid_on__gte=start, paid_on__lte=end)
        .values(
            "invoice__vendor__name",
            "invoice__vendor__contact_name",
            "invoice__vendor__email",
            "invoice__vendor__phone",
        )
        .annotate(total=Sum("amount_cents"), payments=Count("id"))
        .order_by("invoice__vendor__name")
    )
    rows = [
        [
            t["invoice__vendor__name"],
            t["invoice__vendor__contact_name"],
            t["invoice__vendor__email"],
            t["invoice__vendor__phone"],
            t["payments"],
            money(t["total"]),
        ]
        for t in totals
    ]
    return ["Vendor", "Contact", "Email", "Phone", "Payments", "Total paid"], rows


def _violation_rows(start, end, photos: bool):
    from compliance.models import Violation
    from documents.attachments import attachments_for

    with system_access("report"):
        violations = {v.pk: v for v in Violation.objects.select_related("lot")}
    rows = []
    for e in _events("violation", start, end):
        v = violations.get(int(e.object_id))
        if not v:
            continue
        row = [
            v.lot.label,
            timezone.localdate(e.created_at),
            v.pk,
            v.get_category_display(),
            _step("violation", e.action),
            v.get_state_display(),
            v.cure_by or "",
        ]
        if photos:
            row.append("; ".join(a.original_filename for a in attachments_for(v)))
        rows.append(row)
    return rows


@report(
    "violations",
    "Violations report",
    "Every violation step in the date range.",
    "Association",
    RANGE,
    pdf=PdfSpec(summary=_events_summary("Violations", 2, 5), group=1, group_month=True),
)
def violations_report(start, end):
    return (
        ["Address", "Date", "Violation", "Category", "Step", "Current status", "Cure by"],
        _violation_rows(start, end, photos=False),
    )


@report(
    "violations_photos",
    "Violations report with photos",
    "As above, listing the photos on file for each violation.",
    "Association",
    RANGE,
    pdf=PdfSpec(
        summary=_events_summary("Violations", 2, 5), group=1, group_month=True, landscape=True
    ),
)
def violations_photos(start, end):
    return (
        [
            "Address",
            "Date",
            "Violation",
            "Category",
            "Step",
            "Current status",
            "Cure by",
            "Photos",
        ],
        _violation_rows(start, end, photos=True),
    )


@report(
    "work_orders",
    "Work order summary",
    "Every work order step in the date range.",
    "Association",
    RANGE,
    pdf=PdfSpec(summary=_events_summary("Work orders", 1, 6), group=0, group_month=True),
)
def work_orders_report(start, end):
    from operations.models import WorkOrder

    orders = {w.pk: w for w in WorkOrder.objects.select_related("vendor", "common_area")}
    rows = []
    for e in _events("work_order", start, end):
        w = orders.get(int(e.object_id))
        if w:
            rows.append(
                [
                    timezone.localdate(e.created_at),
                    f"WO-{w.pk}",
                    w.title,
                    w.common_area.name if w.common_area else "",
                    w.vendor.name if w.vendor else "",
                    _step("work_order", e.action),
                    _state(w),
                ]
            )
    return ["Date", "Work order", "Work", "Area", "Vendor", "Step", "Current status"], rows


# --- Financials ------------------------------------------------------------------------------


@report(
    "ar_aging",
    "Unpaid balances by age",
    "Owners with a balance, by how long charges have been open.",
    "Financials",
    AS_OF,
    pdf=PdfSpec(
        summary=_ar_summary,
        money=tuple(range(2, 9)),
        sum_money=tuple(range(2, 9)),
        drop=(9,),
        landscape=True,
        financial=True,
    ),
)
def ar_aging(as_of):
    from community.models import Lot, Ownership
    from ledger.services import BUCKET_LABELS, BUCKETS, aging, balance

    rows = []
    with system_access("report"):
        for lot in sorted(Lot.objects.all(), key=lambda lot: lot.sort_key):
            bal = balance(lot.pk, as_of)
            if bal == 0:
                continue
            a = aging(lot.pk, as_of)
            owners = "; ".join(
                o.person.display_name
                for o in Ownership.objects.filter(lot=lot).active(as_of).select_related("person")
            )
            rows.append(
                [
                    lot.label,
                    owners,
                    *(money(a[b]) for b in BUCKETS),
                    money(-a["credit"]),
                    money(bal),
                    lot.number,
                ]
            )
    labels = [BUCKET_LABELS[b] for b in BUCKETS]
    return ["Address", "Owner(s)", *labels, "Credit", "Balance", "Lot number"], rows


def _ap_summary(head, rows, params):
    approved = [r for r in rows if r[0] == "Approved, not yet paid"]
    waiting = [r for r in rows if r[0] != "Approved, not yet paid"]
    return [
        ("Owed on approved invoices", money(sum(cents(r[10]) for r in approved))),
        ("Over 90 days past due", money(sum(cents(r[9]) for r in approved))),
        ("Waiting for approval (not yet owed)", money(sum(cents(r[10]) for r in waiting))),
        ("Vendors", str(len({r[1] for r in rows}))),
    ]


@report(
    "ap_aging",
    "What the association owes, by age",
    "Unpaid vendor invoices by days past due, per vendor and fund: approved ones (owed) "
    "and ones still waiting for approval.",
    "Financials",
    AS_OF,
    pdf=PdfSpec(
        summary=_ap_summary,
        money=tuple(range(5, 11)),
        sum_money=tuple(range(5, 11)),
        group=0,
        drop_group_column=True,
        landscape=True,
        financial=True,
    ),
)
def ap_aging(as_of):
    from ledger import payables
    from ledger.services import BUCKET_LABELS, BUCKETS

    rows = []
    data = payables.aging(as_of)
    for g in data["groups"]:
        for v in g.vendors:
            for line in v.lines:
                inv = line.invoice
                rows.append(
                    [
                        g.label,
                        v.vendor.name,
                        inv.number,
                        line.due_on,
                        payables.FUND_LABELS.get(inv.fund, inv.fund),
                        *(money(line.open_cents if line.bucket == b else 0) for b in BUCKETS),
                        money(line.open_cents),
                    ]
                )
    labels = [BUCKET_LABELS[b] for b in BUCKETS]
    return ["Group", "Vendor", "Invoice", "Due", "Fund", *labels, "Unpaid"], rows


def _write_off_summary(head, rows, params):
    off = sum(cents(r[6]) for r in rows if cents(r[6]) > 0)
    back = -sum(cents(r[6]) for r in rows if cents(r[6]) < 0)
    return [
        ("Written off", money(off)),
        ("Recovered", money(back)),
        ("Net bad debt", money(off - back)),
        ("Homes", str(len({r[0] for r in rows}))),
    ]


@report(
    "write_offs",
    "Write-offs",
    "Owner charges the board wrote off as uncollectible in the fiscal year, with reason, "
    "citation and fund, and money recovered on written-off charges (negative).",
    "Financials",
    FISCAL_YEAR,
    pdf=PdfSpec(
        summary=_write_off_summary,
        money=(6,),
        sum_money=(6,),
        drop=(8,),
        landscape=True,
        financial=True,
    ),
)
def write_offs(fiscal_year):
    from ledger import writeoffs

    rows = [
        [
            r["lot"].label,
            r["on"],
            r["what"],
            r["charge"],
            r["reason"],
            r["fund"],
            money(r["cents"]),
            r["citation"],
            r["lot"].number,
        ]
        for r in writeoffs.year_rows(fiscal_year)
    ]
    return [
        "Address",
        "Date",
        "Entry",
        "Charge",
        "Reason",
        "Fund",
        "Amount",
        "Citation",
        "Lot number",
    ], rows


def _budget(fiscal_year):
    from ledger.models import Budget

    return Budget.objects.filter(fiscal_year=fiscal_year).first()


@report(
    "budget",
    "Budget lines",
    "Each line of the fiscal year's budget with its annual amount.",
    "Financials",
    FISCAL_YEAR,
    pdf=PdfSpec(
        summary=_budget_summary,
        money=(2,),
        sum_money=(2,),
        group=1,
        drop_group_column=True,
        financial=True,
    ),
)
def budget_report(fiscal_year):
    budget = _budget(fiscal_year)
    if budget is None:
        return ["Line", "Type", "Annual"], []
    rows = [
        [line.name, line.get_kind_display(), money(line.annual_cents)]
        for line in budget.lines.all()
    ]
    return ["Line", "Type", "Annual budget"], rows


@report(
    "budget_spread",
    "Budget vs actual by month",
    "Monthly budget, actual and variance for the fiscal year.",
    "Financials",
    FISCAL_YEAR,
    pdf=PdfSpec(
        summary=_spread_summary,
        money=tuple(range(2, 15)),
        group=0,
        subtotals=False,
        drop_group_column=True,
        landscape=True,
        financial=True,
    ),
)
def budget_spread(fiscal_year):
    budget = _budget(fiscal_year)
    if budget is None:
        return ["Line"], []
    from ledger.models import LineKind

    found, lines = _spread_rows(budget)
    months = [f"{m:02d}/{y}" for y, m in found]
    head = ["Line", "Measure", *months, "Total"]
    rows = SpreadRows()
    rows.lines = _lines_of(lines)
    names = Counter(name for name, *_rest in lines)
    kinds = dict(LineKind.choices)
    taken = set(names)
    for name, kind, planned, actual in lines:
        if names[name] > 1:  # the PDF groups by name: say which line it is
            base = name = f"{name} ({kinds.get(kind, kind)})"
            number = 1
            while name in taken:  # the same kind too, or another line's own name: number it
                number += 1
                name = f"{base} {number}"
            taken.add(name)
        variance = [a - p for a, p in zip(actual, planned, strict=True)]
        for label, values in (
            ("Budget", planned),
            ("Actual", actual),
            ("Variance", variance),
        ):
            rows.append([name, label, *[money(v) for v in values], money(sum(values))])
    return head, rows


def grouped():
    groups = defaultdict(list)
    for r in REPORTS.values():
        groups[r.group].append(r)
    return dict(groups)


def default_range():
    today = timezone.localdate()
    return today.replace(month=1, day=1), today
