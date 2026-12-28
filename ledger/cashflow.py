"""Cash-flow forecast (D81, optional feature "cashflow_forecast").

The next 12 months by month and by fund (operating, reserve). ``project`` is
pure integer-cents arithmetic on ``Inputs`` (unit tested); ``build`` gathers
the inputs from what the portal holds through small adapters:

* opening cash: ``opening_balances``, the one money source
  (``ledger.money``, D147): each fund's cash in the books today, closed
  months and what was posted since (the forecast starts next month, so a
  closed month's end would leave the days between out), and before the
  books start the typed figures, so labelled;
* assessments expected: the monthly {term} x homes billed, times the
  collection rate (rule ``cashflow.collection_rate_percent``, or worked out
  from the last 12 months);
* special assessment installments (D75): ``special_installments``, the
  installments not yet cancelled falling due in each month, all homes'
  shares; reserve-fund levies go to the reserve, operating-fund levies are
  added to the month's operating collections;
* interest on overdue balances (D80): the last three months' average;
* operating outflows: approved invoices by due date and active contracts'
  amounts by their schedule;
* the reserve contribution held in operating as due to the reserve and moved
  in the sweep month (0.111.0, D-RESERVE-DUE: through the month before), the
  reserve plan's interest, and the reserve plan's replacements of each year
  spread over its months;
* warnings: operating closing cash below rule ``cashflow.min_operating_cents``,
  or reserve below the plan's path for that year.

Scenario changes (collection rate, extra monthly spending, a one-off cost)
come from the page's query string and are never saved.

Rounding: each money figure is rounded half up to the cent where it is made
(collections, interest, spreads use largest remainder so a year's total is
exact).
"""

from __future__ import annotations

import datetime
from dataclasses import dataclass, field, replace
from fractions import Fraction

from django.db.models import Sum
from django.utils import timezone

from audit import actions as audit_actions

FEATURE = "cashflow_forecast"
MONTHS = 12

audit_actions.register(
    audit_actions.ActionSpec(
        "cashflow.exported", "Cash-flow forecast downloaded", frozenset({"format", "scenario"})
    )
)


def round_half_up(value: Fraction) -> int:
    if value < 0:
        return -round_half_up(-value)
    return int((value.numerator * 2 + value.denominator) // (2 * value.denominator))


def spread(total: int, parts: int) -> list[int]:
    """``total`` cents over ``parts`` months, the remainder in the first ones."""
    if parts <= 0:
        return []
    base, extra = divmod(total, parts)
    return [base + (1 if i < extra else 0) for i in range(parts)]


def add_months(day: datetime.date, n: int) -> datetime.date:
    index = day.year * 12 + day.month - 1 + n
    return datetime.date(index // 12, index % 12 + 1, 1)


# --- Pure calculation -----------------------------------------------------------------


@dataclass(frozen=True)
class Inputs:
    start: datetime.date  # first day of the first month
    opening_operating: int
    opening_reserve: int
    billed: tuple[int, ...]  # assessments billed each month
    collection_rate_bp: int  # 10000 = everything billed is collected
    special: tuple[int, ...] = ()  # special assessment installments (to reserve)
    special_operating: tuple[int, ...] = ()  # operating-fund installments (D75)
    interest_income: tuple[int, ...] = ()  # owner interest collected (operating)
    operating_out: tuple[int, ...] = ()
    reserve_out: tuple[int, ...] = ()
    reserve_transfer: tuple[int, ...] = ()  # operating -> reserve
    reserve_interest_bp: int = 0  # yearly, on the month's opening reserve
    # The reserve plan's interest by month, when known (used instead of the
    # rate, so the forecast follows the plan's own arithmetic).
    reserve_interest: tuple[int, ...] = ()
    min_operating: int = 0
    reserve_target: tuple[int | None, ...] = ()
    months: int = MONTHS

    def at(self, values: tuple, i: int, default=0):
        return values[i] if i < len(values) else default


@dataclass(frozen=True)
class Row:
    start: datetime.date
    operating_open: int
    collections: int
    interest_income: int
    operating_out: int
    transfer: int
    operating_close: int
    reserve_open: int
    special: int
    reserve_interest: int
    reserve_out: int
    reserve_close: int
    reserve_target: int | None
    operating_low: bool
    reserve_low: bool

    @property
    def warning(self) -> bool:
        return self.operating_low or self.reserve_low


@dataclass(frozen=True)
class Forecast:
    inputs: Inputs
    rows: tuple[Row, ...]
    notes: tuple[str, ...] = field(default=())

    @property
    def warnings(self) -> list[Row]:
        return [r for r in self.rows if r.warning]


def project(inputs: Inputs) -> list[Row]:
    if not 0 <= inputs.collection_rate_bp <= 10000:
        raise ValueError("The collection rate is between 0 and 100%.")
    rows = []
    op, res = inputs.opening_operating, inputs.opening_reserve
    for i in range(inputs.months):
        start = add_months(inputs.start, i)
        collected = round_half_up(
            Fraction(inputs.at(inputs.billed, i) * inputs.collection_rate_bp, 10000)
        ) + inputs.at(inputs.special_operating, i)
        interest_in = inputs.at(inputs.interest_income, i)
        out = inputs.at(inputs.operating_out, i)
        transfer = inputs.at(inputs.reserve_transfer, i)
        op_close = op + collected + interest_in - out - transfer
        special = inputs.at(inputs.special, i)
        if inputs.reserve_interest:
            res_interest = inputs.at(inputs.reserve_interest, i)
        elif res > 0:
            res_interest = round_half_up(Fraction(res * inputs.reserve_interest_bp, 10000 * 12))
        else:
            res_interest = 0
        res_out = inputs.at(inputs.reserve_out, i)
        res_close = res + transfer + special + res_interest - res_out
        target = inputs.at(inputs.reserve_target, i, None)
        rows.append(
            Row(
                start=start,
                operating_open=op,
                collections=collected,
                interest_income=interest_in,
                operating_out=out,
                transfer=transfer,
                operating_close=op_close,
                reserve_open=res,
                special=special,
                reserve_interest=res_interest,
                reserve_out=res_out,
                reserve_close=res_close,
                reserve_target=target,
                operating_low=op_close < inputs.min_operating,
                reserve_low=target is not None and res_close < target,
            )
        )
        op, res = op_close, res_close
    return rows


@dataclass(frozen=True)
class Scenario:
    """What-if changes from the page, never saved."""

    rate_change_pct: int = 0  # e.g. -10: ten points less collected
    extra_monthly_cents: int = 0  # more operating spending every month
    one_off_cents: int = 0  # a one-off operating cost in the first month

    @property
    def active(self) -> bool:
        return bool(self.rate_change_pct or self.extra_monthly_cents or self.one_off_cents)

    def describe(self) -> str:
        parts = []
        if self.rate_change_pct:
            parts.append(f"rate{self.rate_change_pct:+d}")
        if self.extra_monthly_cents:
            parts.append("extra-monthly")
        if self.one_off_cents:
            parts.append("one-off")
        return ",".join(parts) or "none"


def apply_scenario(inputs: Inputs, scenario: Scenario) -> Inputs:
    rate = min(max(inputs.collection_rate_bp + scenario.rate_change_pct * 100, 0), 10000)
    out = [inputs.at(inputs.operating_out, i) for i in range(inputs.months)]
    out = [v + scenario.extra_monthly_cents for v in out]
    if out:
        out[0] += scenario.one_off_cents
    return replace(inputs, collection_rate_bp=rate, operating_out=tuple(out))


# --- Sources in other areas ------------------------------------------------------------


@dataclass(frozen=True)
class Opening:
    operating: int
    reserve: int
    as_of: datetime.date
    closed: bool  # from a closed month (the books) or today's open figures
    source: str
    label: str = ""  # ledger.money.Position.label: the small source text


def opening_balances(today: datetime.date) -> Opening:
    """Each fund's money from the one money source (``ledger.money.position``,
    D147): the books today, so the money that moved since the last closed
    month is in the forecast's first month's opening; before the books
    start, the typed figures (the cash book for operating, the reserve plan's
    typed balance for reserve), labelled "typed, before the books started"."""
    from ledger import money

    pos = money.position(today)
    if pos.closed and pos.as_of < today:
        # The forecast starts next month: from the closed month's end, what
        # came in and went out since would be in no month of it.
        pos = money.open_position(today)
    if pos.from_books:
        source = "books (last closed month)" if pos.closed else "books (not closed yet)"
    else:
        source = money.TYPED_LABEL
    # Cash moves: the reserve's own cash, not what operating holds for it (F3).
    return Opening(pos.operating, pos.reserve_cash, pos.as_of, pos.closed, source, pos.label)


def _plan_rows() -> dict:
    """The reserve plan's projection by year, while the reserve plan is in use."""
    from core import features
    from ledger import reserve_plan

    if not features.enabled("reserves"):
        return {}
    projection, _balance = reserve_plan.current_projection()
    return {r.year: r for r in projection.rows}


def _plan_parts(row) -> tuple[list[int], list[int], list[int]]:
    """One plan year by month: contribution, interest, minus replacements.
    The plan's first year covers only its months from ``row.first_month``
    (after the starting balance's date): earlier months are zero."""
    first = min(getattr(row, "first_month", 1), 12)

    def by_month(total: int) -> list[int]:
        return [0] * (first - 1) + spread(total, 13 - first)

    return (
        by_month(row.contribution_cents),
        by_month(row.interest_cents),
        [-v for v in by_month(row.expense_cents)],
    )


def special_installments(months: list[datetime.date], fund: str = "reserve") -> list[int]:
    """Special assessment installments (D75) of levies designated to ``fund``
    falling due in each month: every home's share of each installment not
    cancelled (``ledger.special_assessments.due_by_month``)."""
    from ledger import special_assessments

    due = special_assessments.due_by_month(months[0], months[-1])
    return [due.get((m.year, m.month, fund), 0) for m in months]


# --- Gathering the inputs ----------------------------------------------------------------


def collection_rate_bp(today: datetime.date) -> tuple[int, str]:
    """The rule's rate, or the last 12 months' payments over assessments billed."""
    from community.rules import rule
    from core.scoping import system_access
    from ledger.models import EntryKind, LedgerEntry

    typed = rule("cashflow.collection_rate_percent")
    if typed is not None:
        return int(typed) * 100, "rule"
    since = today - datetime.timedelta(days=365)
    with system_access("cash-flow collection rate"):
        window = LedgerEntry.objects.filter(posted_on__gt=since, posted_on__lte=today)
        billed = window.filter(kind=EntryKind.ASSESSMENT).aggregate(s=Sum("amount_cents"))["s"] or 0
        paid = -(window.filter(kind=EntryKind.PAYMENT).aggregate(s=Sum("amount_cents"))["s"] or 0)
    if billed <= 0:
        return 10000, "none billed yet"
    return min(round_half_up(Fraction(paid * 10000, billed)), 10000), "last 12 months"


def _billed_per_month(months: list[datetime.date]) -> list[int]:
    """Each month's assessments billed: the amount in effect that month
    (D149) times the homes with an owner."""
    from community.models import Account
    from core.scoping import system_access
    from ledger.dues import amount_for

    with system_access("cash-flow homes billed"):
        with_owner = (
            Account.objects.filter(closed_on__isnull=True).values("lot_id").distinct().count()
        )
    return [(amount_for(m.year, m.month) or 0) * with_owner for m in months]


def _interest_income(today: datetime.date) -> int:
    from core import features
    from core.scoping import system_access
    from ledger.models import EntryKind, LedgerEntry

    if not features.enabled("overdue_interest"):
        return 0
    since = add_months(today.replace(day=1), -3)
    with system_access("cash-flow interest"):
        total = (
            LedgerEntry.objects.filter(
                kind=EntryKind.INTEREST,
                posted_on__gte=since,
                posted_on__lt=today.replace(day=1),
                reversed_by__isnull=True,
            ).aggregate(s=Sum("amount_cents"))["s"]
            or 0
        )
    return total // 3


def contract_payments(months: list[datetime.date]) -> list[tuple[int, object, int]]:
    """(month index, contract, cents): each active contract's amount in the
    months its schedule falls due (monthly, quarterly, annual from its start).
    Also the financial statements' commitments (``ledger.books.month_end``)."""
    from operations.models import Contract

    out = []
    for contract in Contract.objects.filter(state="active").select_related("vendor"):
        step = {"monthly": 1, "quarterly": 3, "annual": 12}.get(contract.schedule, 1)
        for i, month in enumerate(months):
            last_day = add_months(month, 1) - datetime.timedelta(days=1)
            if not (contract.starts_on <= last_day and (contract.ends_on or last_day) >= month):
                continue
            offset = (month.year - contract.starts_on.year) * 12 + (
                month.month - contract.starts_on.month
            )
            if offset % step == 0:
                out.append((i, contract, contract.amount_cap_cents))
    return out


def unpaid_invoices(
    months: list[datetime.date], today: datetime.date | None = None
) -> dict[str, list[int]]:
    """What is still to pay on invoices approved or waiting for approval, by
    the fund that pays and the month due (overdue ones: the first month). A
    payment dated after ``today`` is not in the opening cash yet: it goes out in
    the month it is dated (0.170.0 review SIR-951)."""
    from ledger.bankfeeds.settle import undone_payment_ids
    from operations.models import Invoice, InvoicePayment

    out = {"operating": [0] * len(months), "reserve": [0] * len(months)}
    first, end = months[0], add_months(months[-1], 1)
    today = today or timezone.localdate()

    def add(fund: str, on: datetime.date, cents: int) -> None:
        if cents > 0 and on < end:
            i = 0 if on < first else (on.year - first.year) * 12 + on.month - first.month
            out["reserve" if fund == "reserve" else "operating"][i] += cents

    states = ["approved", "pending_approval", "paid"]
    for fund, on, cents in (
        InvoicePayment.cash.filter(invoice__state__in=states, paid_on__gt=today)
        .exclude(pk__in=undone_payment_ids())
        .values_list("invoice__fund", "paid_on", "amount_cents")
    ):
        add(fund, on, cents)
    # A paid invoice owes nothing but the payments dated ahead.
    for inv in Invoice.objects.filter(state__in=states[:2]).annotate(
        paid=Sum("payments__amount_cents")
    ):
        add(inv.fund, inv.due_date or inv.invoice_date, inv.amount_cents - (inv.paid or 0))
    return out


def _invoiced_periods() -> tuple[set[tuple[int, str]], dict[tuple[int, str], int]]:
    """The (contract id, period) invoiced in full, and what other invoices of a
    contract (an extra, or one over its amount) billed in a period: that much of
    the period's payment and no more is taken as billed (SIR-6303, SIR-6355)."""
    from operations.models import Invoice

    whole: set[tuple[int, str]] = set()
    part: dict[tuple[int, str], int] = {}
    for inv in Invoice.objects.filter(
        contract__isnull=False, state__in=["pending_approval", "approved", "paid"]
    ).select_related("contract"):
        if inv.contract_period:
            whole.add((inv.contract_id, inv.contract_period))
            continue
        key = (inv.contract_id, inv.contract.period_for(inv.invoice_date))
        part[key] = part.get(key, 0) + inv.amount_cents
    return whole, part


def _operating_out(months: list[datetime.date], unpaid: list[int]) -> list[int]:
    out = list(unpaid)
    invoiced, billed = _invoiced_periods()
    for i, contract, cents in contract_payments(months):
        # A period already invoiced is in the invoices (or paid), never twice.
        day = max(months[i], contract.starts_on)
        key = (contract.pk, contract.period_for(day))
        if key not in invoiced:
            out[i] += max(cents - billed.get(key, 0), 0)
    # D115: the adopted budget's operating expense for each month is the
    # floor (snow removal in winter, not spread over the year).
    from ledger.budget_versions import monthly_operating_expense

    budgeted = monthly_operating_expense(months)
    return [max(known, planned) for known, planned in zip(out, budgeted, strict=True)]


def _reserve_out(months: list[datetime.date], planned: list[int], unpaid: list[int]) -> list[int]:
    """The reserve's spending by month: its unpaid invoices when due, and what
    is left of each year's planned replacements after them (an invoice is
    usually for a replacement in the plan, so it is not counted twice)."""
    out = list(unpaid)
    for year in {m.year for m in months}:
        mine = [i for i, m in enumerate(months) if m.year == year]
        plan = sum(planned[i] for i in mine)
        rest = left = max(plan - sum(unpaid[i] for i in mine), 0)
        if not rest:
            continue
        in_plan = [i for i in mine if planned[i]]
        for i in in_plan[:-1]:
            share = rest * planned[i] // plan
            out[i] += share
            left -= share
        out[in_plan[-1]] += left
    return out


def _reserve_plan_parts(months: list[datetime.date]):
    """(transfer, interest, reserve_out, targets) by month from the reserve
    plan: its contribution is held in operating (due to the reserve) and
    moves in the sweep month, with what is owed already (0.111.0), its
    interest and replacements spread evenly over each year, and the target is
    the lower of the plan's balances at the start and end of that year."""
    from ledger import reserve_due, year_end

    n = len(months)
    by_year = _plan_rows()
    transfer, interest, out, targets = [0] * n, [0] * n, [0] * n, [None] * n
    sweep = year_end.sweep_month()
    carry = reserve_due.owed() if by_year else 0
    for i, month in enumerate(months):
        if month.month == sweep:
            transfer[i], carry = carry, 0
        row = by_year.get(month.year)
        if row is None:
            continue
        contribution, earned, spent = _plan_parts(row)
        carry += contribution[month.month - 1]
        interest[i] = earned[month.month - 1]
        out[i] = -spent[month.month - 1]
        targets[i] = min(row.begin_cents, row.end_cents)
    return transfer, interest, out, targets


def build(today: datetime.date | None = None, scenario: Scenario | None = None) -> Forecast:
    """The forecast, every figure as at one moment: a payment recorded while it
    is worked out is never counted twice, nor missed."""
    from community.models import CommunityProfile
    from core.locks import one_snapshot
    from ledger.models import AccountingSetup, ReservePlanSettings

    # The settings it reads are made the first time anyone reads them. Before the
    # snapshot: inside it, two people opening the first forecast together would each
    # make them, and one would fail (#553).
    for settings_row in (CommunityProfile, AccountingSetup, ReservePlanSettings):
        settings_row.get()
    with one_snapshot():
        return _build(today, scenario)


def _build(today: datetime.date | None, scenario: Scenario | None) -> Forecast:
    from community.rules import rule

    today = today or timezone.localdate()
    start = add_months(today.replace(day=1), 1)
    months = [add_months(start, i) for i in range(MONTHS)]
    opening = opening_balances(today)
    rate, rate_source = collection_rate_bp(today)
    transfer, reserve_interest, planned_out, targets = _reserve_plan_parts(months)
    unpaid = unpaid_invoices(months, today)
    reserve_out = _reserve_out(months, planned_out, unpaid["reserve"])
    billed = _billed_per_month(months)
    interest = _interest_income(today)
    inputs = Inputs(
        start=start,
        opening_operating=opening.operating,
        opening_reserve=opening.reserve,
        billed=tuple(billed),
        collection_rate_bp=rate,
        special=tuple(special_installments(months, "reserve")),
        special_operating=tuple(special_installments(months, "operating")),
        interest_income=tuple([interest] * MONTHS),
        operating_out=tuple(_operating_out(months, unpaid["operating"])),
        reserve_out=tuple(reserve_out),
        reserve_transfer=tuple(transfer),
        reserve_interest=tuple(reserve_interest),
        min_operating=rule("cashflow.min_operating_cents") or 0,
        reserve_target=tuple(targets),
    )
    if scenario is not None and scenario.active:
        inputs = apply_scenario(inputs, scenario)
    notes = (
        (
            f"Opening cash from the {opening.source} on {opening.as_of:%B} {opening.as_of.day}, "
            f"{opening.as_of.year}" + ("." if opening.closed else " (not a closed month).")
        )
        if opening.source.startswith("books")
        else f"Opening cash: {opening.label} (not a closed month).",
        f"Collection rate {inputs.collection_rate_bp / 100:g}% ({rate_source}).",
    )
    return Forecast(inputs, tuple(project(inputs)), notes)


# --- Warnings for My items (computed at most every 10 minutes) ------------------------------

_cache: dict = {}


def warning_months(today: datetime.date | None = None) -> list[Row]:
    import time

    today = today or timezone.localdate()
    key = today.isoformat()
    hit = _cache.get(key)
    if hit and time.monotonic() - hit[0] < 600:
        return hit[1]
    rows = build(today).warnings
    _cache.clear()
    _cache[key] = (time.monotonic(), rows)
    return rows


def my_items(user) -> list:
    from django.urls import reverse

    from core import features
    from core.money import format_cents
    from core.my_items import Item
    from core.policy import can

    if not (features.enabled(FEATURE) and can(user, "finance.view")):
        return []
    rows = warning_months()
    if not rows:
        return []
    first = rows[0]
    what = (
        f"operating cash {format_cents(first.operating_close)}"
        if first.operating_low
        else f"reserve {format_cents(first.reserve_close)}, "
        f"{format_cents(first.reserve_target - first.reserve_close)} below the plan"
    )
    return [
        Item(
            "Finance overview",
            f"Cash-flow forecast: low in {first.start:%B %Y}",
            f"{what}; {len(rows)} month{'s' if len(rows) != 1 else ''} flagged",
            reverse("cashflow"),
            "warning",
            nav="cashflow",
        )
    ]


# --- Exports ----------------------------------------------------------------------------------

HEADER = [
    "Month",
    "Operating opening",
    "Assessments collected",
    "Interest collected",
    "Operating spending",
    "To reserve",
    "Operating closing",
    "Reserve opening",
    "Special assessments",
    "Reserve interest",
    "Reserve spending",
    "Reserve closing",
    "Reserve plan path",
    "Warning",
]


def _dollars(cents: int | None) -> str:
    if cents is None:
        return ""
    sign = "-" if cents < 0 else ""
    cents = abs(cents)
    return f"{sign}{cents // 100}.{cents % 100:02d}"


def table_rows(forecast: Forecast) -> list[list[str]]:
    out = []
    for r in forecast.rows:
        warn = []
        if r.operating_low:
            warn.append("operating low")
        if r.reserve_low:
            warn.append("reserve below plan")
        out.append(
            [
                f"{r.start:%Y-%m}",
                *(
                    _dollars(v)
                    for v in (
                        r.operating_open,
                        r.collections,
                        r.interest_income,
                        r.operating_out,
                        r.transfer,
                        r.operating_close,
                        r.reserve_open,
                        r.special,
                        r.reserve_interest,
                        r.reserve_out,
                        r.reserve_close,
                        r.reserve_target,
                    )
                ),
                "; ".join(warn),
            ]
        )
    return out


def pdf(forecast: Forecast, *, title: str) -> bytes:
    from community.models import CommunityProfile
    from core import pdf as pdf_

    paragraphs = [*pdf_.letterhead(CommunityProfile.get().legal_name), ("title", title)]
    paragraphs += [("small", note) for note in forecast.notes]
    paragraphs.append(("gap", ""))
    # The shared table grid (D180): the amounts right-aligned, the flag last.
    cols = [(8, "<"), (14, ">"), (14, ">"), (14, ">"), (pdf_.FLEX, "<")]
    head = ["Month", "Op. close", "Reserve close", "Plan path", "Flag"]
    paragraphs.append(("rowhead", pdf_.grid(head, cols)))
    for r in forecast.rows:
        flag = ("OP LOW " if r.operating_low else "") + ("RES LOW" if r.reserve_low else "")
        cells = [
            f"{r.start:%Y-%m}",
            _dollars(r.operating_close),
            _dollars(r.reserve_close),
            _dollars(r.reserve_target),
            flag,
        ]
        paragraphs.append(("row", pdf_.grid(cells, cols)))
    return pdf_.render(paragraphs, title=title)
