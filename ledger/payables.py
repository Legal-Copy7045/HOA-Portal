"""What the association owes, by age (accounts payable aging, 0.55.0).

Read-only, for finance readers (board, manager, auditor: ``finance.view``):

* ``aging(as_of)``: every vendor invoice not yet paid in full on ``as_of``,
  in two groups: **approved, not yet paid** (what the books carry as
  ``2100 Accounts payable`` on the accrual basis) and **entered, not yet
  approved** (drafts and invoices waiting for approval: shown apart, never
  added into what is owed). Each is bucketed by days past its due date (the
  invoice date when no due date is entered) with the same buckets as owner
  balances (``ledger.services.BUCKETS``: Current, 1-30, 31-60, 61-90, over
  90), per vendor with totals and per fund (``Invoice.fund``).
* ``vendor_statement(vendor)``: one vendor's invoices and payments in date
  order with a running balance of what the association owes on approved
  invoices (a paid or voided invoice included, so the history reads whole);
  invoices still waiting for approval are listed but do not add to the
  balance until approved. CSV export (audited, ids and counts only).

An invoice's state and payments are what ``operations`` records; nothing
here writes. Amounts are integer cents.
"""

from __future__ import annotations

import csv
import datetime
import io
from collections import defaultdict
from dataclasses import dataclass, field

from django.db.models import Q, Sum
from django.utils import timezone

from audit.services import record_event
from core.lists import safe_cell
from core.money import format_cents
from core.policy import require
from core.scoping import internal

APPROVED = "approved"
UNAPPROVED = "unapproved"
GROUP_LABELS = {
    APPROVED: "Approved, not yet paid",
    UNAPPROVED: "Entered, not yet approved",
}
UNAPPROVED_STATES = ("draft", "pending_approval")
FUND_LABELS = {"operating": "Operating fund", "reserve": "Reserve fund"}


def _buckets():
    from ledger.services import BUCKETS

    return dict.fromkeys(BUCKETS, 0)


def _bucket(due_on: datetime.date, as_of: datetime.date) -> str:
    from ledger.services import _bucket as owner_bucket

    return owner_bucket((as_of - due_on).days)


@dataclass
class Line:
    invoice: object
    due_on: datetime.date
    due_entered: bool
    open_cents: int
    bucket: str
    days_past_due: int


@dataclass
class VendorRow:
    vendor: object
    buckets: dict = field(default_factory=_buckets)
    lines: list = field(default_factory=list)

    @property
    def total(self) -> int:
        return sum(self.buckets.values())

    @property
    def cells(self) -> list[tuple[str, int]]:
        return _cells(self.buckets)


def _cells(buckets: dict) -> list[tuple[str, int]]:
    from ledger.services import BUCKET_LABELS, BUCKETS

    return [(BUCKET_LABELS[b], buckets[b]) for b in BUCKETS]


@dataclass
class Group:
    key: str
    label: str
    vendors: list
    buckets: dict
    by_fund: dict

    @property
    def total(self) -> int:
        return sum(self.buckets.values())

    @property
    def cells(self) -> list[tuple[str, int]]:
        return _cells(self.buckets)

    @property
    def funds(self) -> list[tuple[str, list, int]]:
        return [
            (FUND_LABELS.get(f, f), _cells(b), sum(b.values())) for f, b in self.by_fund.items()
        ]


def _paid_by_invoice(invoice_ids, as_of) -> dict[int, int]:
    from operations.models import InvoicePayment

    return dict(
        InvoicePayment.objects.filter(invoice_id__in=invoice_ids, paid_on__lte=as_of)
        .values_list("invoice_id")
        .annotate(s=Sum("amount_cents"))
        .values_list("invoice_id", "s")
    )


def _accrued_by_invoice() -> dict[int, tuple[datetime.date, datetime.date | None]]:
    """Invoice id -> (when its approval is in the books, when that was reversed)."""
    from ledger.books.models import AccrualKind, InvoiceAccrual

    return {
        invoice_id: (posted_on, reversed_on)
        for invoice_id, posted_on, reversed_on in InvoiceAccrual.objects.filter(
            kind=AccrualKind.APPROVED
        )
        .order_by("pk")
        .values_list("invoice_id", "posted_on", "reversed_by__posted_on")
    }


def _group_on(inv, accrual, as_of: datetime.date) -> str | None:
    """The group a bill was in on ``as_of``, or None when nothing was owed on it."""
    now = UNAPPROVED if inv.state in UNAPPROVED_STATES else None
    if inv.state in (APPROVED, "paid"):
        now = APPROVED
    if accrual is None:
        return now  # never in the books: only its state now is known
    posted_on, reversed_on = accrual
    if posted_on > as_of:
        return UNAPPROVED
    return now if reversed_on is not None and reversed_on <= as_of else APPROVED


@internal("payables aging")
def aging(as_of: datetime.date | None = None) -> dict:
    """Unpaid vendor invoices on ``as_of`` by age: two groups, per vendor
    (by name) and per fund, with the buckets' labels. A board or committee
    member's expense claim is not a vendor's bill: what the association owes
    them is 2150 Due to board and committee members, listed on
    Reimbursements (D-ADVANCES), so its invoice is left out here.

    A bill stands as the books had it on ``as_of``: one voided later is still
    owed that day, and one approved into a later month was not approved yet."""
    from ledger.services import BUCKET_LABELS, BUCKETS
    from operations.models import Invoice

    as_of = as_of or timezone.localdate()
    accrued = _accrued_by_invoice()
    invoices = list(
        Invoice.objects.filter(invoice_date__lte=as_of)
        .filter(Q(state__in=(APPROVED, *UNAPPROVED_STATES, "paid")) | Q(pk__in=accrued))
        .filter(reimbursement__isnull=True)
        .select_related("vendor")
    )
    paid = _paid_by_invoice([i.pk for i in invoices], as_of)
    groups = {}
    for key in (APPROVED, UNAPPROVED):
        vendors: dict[int, VendorRow] = {}
        totals = _buckets()
        by_fund: dict[str, dict] = defaultdict(_buckets)
        for inv in invoices:
            if _group_on(inv, accrued.get(inv.pk), as_of) != key:
                continue
            open_cents = inv.amount_cents - (paid.get(inv.pk) or 0)
            if open_cents <= 0:
                continue  # paid in full by then
            due_on = inv.due_date or inv.invoice_date
            b = _bucket(due_on, as_of)
            row = vendors.setdefault(inv.vendor_id, VendorRow(inv.vendor))
            row.buckets[b] += open_cents
            row.lines.append(
                Line(inv, due_on, inv.due_date is not None, open_cents, b, (as_of - due_on).days)
            )
            totals[b] += open_cents
            by_fund[inv.fund][b] += open_cents
        for row in vendors.values():
            row.lines.sort(key=lambda line: (line.due_on, line.invoice.pk))
        groups[key] = Group(
            key,
            GROUP_LABELS[key],
            sorted(vendors.values(), key=lambda r: (r.vendor.name.lower(), r.vendor.pk)),
            totals,
            {f: dict(v) for f, v in sorted(by_fund.items())},
        )
    return {
        "as_of": as_of,
        "groups": [groups[APPROVED], groups[UNAPPROVED]],
        "bucket_keys": list(BUCKETS),
        "bucket_labels": [BUCKET_LABELS[b] for b in BUCKETS],
        "fund_labels": FUND_LABELS,
    }


@dataclass
class StatementLine:
    on: datetime.date
    kind: str  # invoice, payment, pending, voided
    text: str
    reference: str
    charge_cents: int
    payment_cents: int
    balance_cents: int
    invoice: object


@internal("vendor statement")
def vendor_statement(vendor, *, since: datetime.date | None = None) -> dict:
    """The vendor's invoices and payments in date order. The balance is what
    the association owes on approved invoices; an invoice waiting for
    approval is listed without adding to it, a voided or rejected one is
    shown as such."""
    from operations.models import Invoice, InvoicePayment

    invoices = list(Invoice.objects.filter(vendor=vendor).order_by("invoice_date", "id"))
    # A member's approved expense claim is owed to them under 2150, not a
    # vendor's bill: the statement says so (Aikido PR 225, D-ADVANCES).
    claims = set(
        Invoice.objects.filter(vendor=vendor, reimbursement__isnull=False).values_list(
            "pk", flat=True
        )
    )
    payments = list(
        InvoicePayment.objects.filter(invoice__vendor=vendor)
        .select_related("invoice")
        .order_by("paid_on", "id")
    )
    events = []
    for inv in invoices:
        if inv.state in (APPROVED, "paid"):
            kind = "invoice"
        elif inv.state in UNAPPROVED_STATES:
            kind = "pending"
        else:
            kind = "voided"
        events.append((inv.invoice_date, 0, inv.pk, kind, inv))
    for p in payments:
        events.append((p.paid_on, 1, p.pk, "payment", p))
    events.sort(key=lambda e: (e[0], e[1], e[2]))
    balance = 0
    lines = []
    pending_total = 0
    for on, _order, _pk, kind, obj in events:
        if kind == "payment":
            balance -= obj.amount_cents
            what = "Repayment to a member" if obj.invoice_id in claims else "Payment"
            text = (
                f"{what} ({obj.get_method_display()})"
                if obj.amount_cents > 0
                else f"{what} reversed ({obj.get_method_display()})"
            )
            if obj.method == "less":
                text = "Rest not paid" if obj.amount_cents > 0 else "Rest owed again"
            line = StatementLine(
                on,
                kind,
                f"{text}: invoice {obj.invoice.number}",
                obj.reference,
                max(-obj.amount_cents, 0),
                max(obj.amount_cents, 0),
                balance,
                obj.invoice,
            )
        else:
            counted = kind == "invoice"
            if counted:
                balance += obj.amount_cents
            elif kind == "pending":
                pending_total += obj.amount_cents
            noun = (
                "Expense claim owed to a board or committee member"
                if obj.pk in claims
                else "Invoice"
            )
            label = {
                "invoice": noun,
                "pending": f"{noun} waiting for approval (not yet owed)",
                "voided": f"{noun} " + ("rejected" if obj.state == "rejected" else "voided"),
            }[kind]
            line = StatementLine(
                on,
                kind,
                f"{label} {obj.number}",
                "",
                obj.amount_cents if counted else 0,
                0,
                balance,
                obj,
            )
        lines.append(line)
    if since is not None:
        lines = [line for line in lines if line.on >= since]
    return {
        "vendor": vendor,
        "lines": lines,
        "balance_cents": balance,
        "pending_cents": pending_total,
        "invoiced_cents": sum(i.amount_cents for i in invoices if i.state in (APPROVED, "paid")),
        "paid_cents": sum(p.amount_cents for p in payments),
    }


STATEMENT_HEADER = ["Date", "Entry", "Reference", "Fund", "Invoiced", "Paid", "Balance owed"]


def statement_csv(vendor, *, actor, request=None) -> bytes:
    require(actor, "finance.view")
    st = vendor_statement(vendor)
    out = io.StringIO()
    w = csv.writer(out)
    w.writerow([safe_cell(f"Statement for {vendor.name}")])
    w.writerow(STATEMENT_HEADER)
    for line in st["lines"]:
        w.writerow(
            [
                line.on.isoformat(),
                safe_cell(line.text),
                safe_cell(line.reference),
                FUND_LABELS.get(getattr(line.invoice, "fund", ""), ""),
                _c(line.charge_cents) if line.charge_cents else "",
                _c(line.payment_cents) if line.payment_cents else "",
                _c(line.balance_cents),
            ]
        )
    w.writerow(["", "Balance owed", "", "", "", "", _c(st["balance_cents"])])
    if st["pending_cents"]:
        w.writerow(
            ["", "Waiting for approval (not in the balance)"] + [""] * 4 + [_c(st["pending_cents"])]
        )
    record_event(
        "payables.statement_exported",
        actor=actor,
        request=request,
        metadata={"vendor_id": vendor.pk, "rows": len(st["lines"])},
    )
    return out.getvalue().encode()


def _c(cents: int) -> str:
    return f"{cents // 100}.{cents % 100:02d}" if cents >= 0 else f"-{_c(-cents)}"


def money(cents: int) -> str:
    return format_cents(cents)
