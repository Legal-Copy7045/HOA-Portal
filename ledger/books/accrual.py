"""Vendor costs in the accrual books (D138).

When a vendor invoice is approved, ``accrue`` records an append-only
``InvoiceAccrual``: the expense (its category, its fund) against accounts
payable, or, for an invoice covering a period, prepaid expenses against
accounts payable. Paying the invoice clears accounts payable against cash
(``ledger.accounting.journal_lines``, accrual only). Voiding or declining it
records a reversing row (``reverse``), never an edit. Payments of invoices
without an accrual in the books (approved before D138 or before the books'
start) are expenses when paid, as on the modified cash view.

A prepaid invoice's expense is spread evenly over its months in integer
cents, the remainder in the last month (``spread``). The spreading is
computed from the accrual row, never posted month by month, so it is
reproducible and nothing is edited; a month's share is dated the first of
its month, or the accrual's own date when that is later, so a share never
lands in a month that was closed before the approval.

Approvals dated in a closed month post in the open month with a reference
(D70 point 4): the database trigger refuses the closed date anyway.

The modified cash view reads none of this.
"""

from __future__ import annotations

import datetime

from django.utils import timezone

from audit.services import record_event
from core.policy import SYSTEM
from ledger.books import funds, periods
from ledger.books.models import AccrualKind, InvoiceAccrual


def _user(actor):
    return None if actor is SYSTEM or actor is None else actor


def add_months(day: datetime.date, months: int) -> datetime.date:
    index = day.year * 12 + day.month - 1 + months
    return datetime.date(index // 12, index % 12 + 1, 1)


def spread(total_cents: int, months: int) -> list[int]:
    """Even shares in integer cents; the remainder goes in the last month."""
    if months < 1:
        raise ValueError("months must be at least 1")
    share = total_cents // months
    return [share] * (months - 1) + [total_cents - share * (months - 1)]


def schedule(row: InvoiceAccrual) -> list[tuple[datetime.date, int]]:
    """(date, cents) of each month's share of a prepaid invoice."""
    if not row.covers_months:
        return []
    out = []
    for i, cents in enumerate(spread(row.amount_cents, row.covers_months)):
        out.append((max(add_months(row.covers_from, i), row.posted_on), cents))
    return out


def approved_row(invoice_id: int) -> InvoiceAccrual | None:
    return InvoiceAccrual.objects.filter(invoice_id=invoice_id, kind=AccrualKind.APPROVED).first()


def _expense_account(invoice) -> str:
    return f"{invoice.category.code} {invoice.category.name}".strip()


def _payable_account(invoice) -> str:
    """Owed to a vendor (2100, stored empty) or, for an expense a board or
    committee member paid themselves, to that person (2150, D-ADVANCES)."""
    from operations.models import ReimbursementInvoice

    if ReimbursementInvoice.objects.filter(invoice_id=invoice.pk).exists():
        return funds.DUE_TO_MEMBERS_ACCOUNT
    return ""


def payable_of(row: InvoiceAccrual) -> str:
    return row.payable_account or funds.PAYABLE_ACCOUNT


def accrue(invoice, *, actor=SYSTEM) -> InvoiceAccrual:
    """Post the approved invoice to the accrual books (once per invoice)."""
    existing = approved_row(invoice.pk)
    if existing is not None:
        return existing
    day = invoice.invoice_date
    reference = ""
    start = funds.books_start()
    if start is not None and day <= start:
        day = timezone.localdate()
        reference = (
            f"Invoice dated {invoice.invoice_date:%Y-%m-%d}, before the books' start: "
            "posted when approved"
        )
    if periods.is_closed(day):
        reference = (
            f"Invoice dated {invoice.invoice_date:%Y-%m-%d}: {day:%B %Y} is closed, "
            "posted in the open month"
        )
        day = periods.open_date(day)
    months = invoice.covers_months if invoice.covers_from and invoice.covers_months else None
    row = InvoiceAccrual.objects.create(
        invoice=invoice,
        kind=AccrualKind.APPROVED,
        posted_on=day,
        incurred_on=invoice.invoice_date,
        amount_cents=invoice.amount_cents,
        expense_account=_expense_account(invoice),
        fund=invoice.fund or "operating",
        payable_account=_payable_account(invoice),
        covers_from=invoice.covers_from.replace(day=1) if months else None,
        covers_months=months,
        reference=reference,
        recorded_by=_user(actor),
    )
    record_event(
        "books.invoice_accrued",
        actor=_user(actor),
        target=row,
        metadata={
            "invoice_id": invoice.pk,
            "amount_cents": invoice.amount_cents,
            "fund": row.fund,
            "months": months or 0,
            "moved": bool(reference),
        },
    )
    return row


def reverse(invoice, *, actor=SYSTEM, why: str = "voided") -> InvoiceAccrual | None:
    """A voided or declined invoice: reverse its accrual (if it has one), in
    the open month."""
    original = approved_row(invoice.pk)
    if original is None or InvoiceAccrual.objects.filter(reverses=original).exists():
        return None
    day = periods.open_date(timezone.localdate())
    row = InvoiceAccrual.objects.create(
        invoice=invoice,
        kind=AccrualKind.REVERSED,
        posted_on=day,
        incurred_on=original.incurred_on,
        amount_cents=original.amount_cents,
        expense_account=original.expense_account,
        fund=original.fund,
        payable_account=original.payable_account,
        covers_from=original.covers_from,
        covers_months=original.covers_months,
        reverses=original,
        reference=f"Reverses the accrual of {original.posted_on:%Y-%m-%d}: invoice {why}"[:160],
        recorded_by=_user(actor),
    )
    record_event(
        "books.invoice_accrual_reversed",
        actor=_user(actor),
        target=row,
        metadata={"invoice_id": invoice.pk, "amount_cents": row.amount_cents, "why": why[:20]},
    )
    return row


# --- In the journal -----------------------------------------------------------------------------


def _in_books(rows, start) -> list[InvoiceAccrual]:
    if start is None:
        return []
    out = [r for r in rows if r.kind == AccrualKind.APPROVED and r.posted_on > start]
    out += _owed_to_members_at_start(rows, start)
    return sorted(out, key=lambda r: (r.posted_on, r.pk))


def _owed_to_members_at_start(rows, start) -> list[InvoiceAccrual]:
    """A member's claim approved before the books had a start (D-ADVANCES:
    the usual startup cost) and still owed to them on the start: it enters
    the books on the first day after the start, as a claim dated before the
    start and approved after it does, so 2150 carries it until it is paid
    back and the repayment is never a second expense. A claim paid back or
    reversed by the start stays out of the books, as its cash does. The rows
    are moved in memory only (accrual rows are append-only)."""
    early = [
        r
        for r in rows
        if r.kind == AccrualKind.APPROVED
        and r.posted_on <= start
        and r.payable_account == funds.DUE_TO_MEMBERS_ACCOUNT
    ]
    if not early:
        return []
    from django.db.models import Sum

    from operations.models import InvoicePayment

    paid = dict(
        InvoicePayment.objects.filter(
            invoice_id__in=[r.invoice_id for r in early], paid_on__lte=start
        )
        .values("invoice_id")
        .annotate(total=Sum("amount_cents"))
        .values_list("invoice_id", "total")
    )
    first = start + datetime.timedelta(days=1)
    out = []
    for r in early:
        rev = getattr(r, "reversed_by", None)
        if rev is not None and rev.posted_on <= start:
            continue
        if (paid.get(r.invoice_id) or 0) >= r.amount_cents:
            continue
        r.reference = (
            f"Claim approved {r.posted_on:%Y-%m-%d}, before the books' start: "
            "owed to the member when the books start"
        )[:160]
        r.posted_on = first
        out.append(r)
    return out


def _rows():
    return list(
        InvoiceAccrual.objects.select_related("invoice__vendor", "reversed_by").order_by(
            "posted_on", "id"
        )
    )


def payables_of_invoices() -> dict[int, tuple[str, str]]:
    """Invoice id -> (fund, the liability its payment clears) for invoices
    whose accrual is in the books (2100, or 2150 for a member's claim)."""
    return {r.invoice_id: (r.fund, payable_of(r)) for r in _in_books(_rows(), funds.books_start())}


def _closed_for_less() -> dict[int, list]:
    """Invoice id -> what closed the rest of it unpaid, and took that back (D-BILL-LESS)."""
    from operations.models import InvoicePayment, PaymentMethod

    out: dict[int, list] = {}
    for p in InvoicePayment.objects.filter(method=PaymentMethod.LESS).order_by("paid_on", "id"):
        out.setdefault(p.invoice_id, []).append(p)
    return out


def journal_items(start: datetime.date, end: datetime.date) -> list[tuple]:
    """(date, journal, ref, debit, credit, cents, memo, fund, debit kind,
    credit kind) for the accrual lines dated ``start`` to ``end``."""
    out: list[tuple] = []
    prepaid = funds.PREPAID_ACCOUNT

    def add(day, journal, ref, debit, credit, cents, memo, fund, dkind, ckind):
        if cents and start <= day <= end:
            out.append((day, journal, ref, debit, credit, cents, memo, fund, dkind, ckind))

    closed = _closed_for_less()
    for a in _in_books(_rows(), funds.books_start()):
        memo = f"{a.invoice.vendor.name} invoice {a.invoice.number}"[:120]
        rev = getattr(a, "reversed_by", None)
        expense, fund, total = a.expense_account, a.fund, a.amount_cents
        payable = payable_of(a)
        ref = f"A{a.pk}"
        if a.covers_months:
            add(
                a.posted_on,
                "Vendor invoices",
                ref,
                prepaid,
                payable,
                total,
                memo,
                fund,
                "asset",
                "liability",
            )
            spent = 0
            for i, (day, cents) in enumerate(schedule(a), start=1):
                if rev is not None and day >= rev.posted_on:
                    continue
                if rev is not None:
                    spent += cents
                add(
                    day,
                    "Prepaid expenses",
                    f"{ref}M{i}",
                    expense,
                    prepaid,
                    cents,
                    f"{memo} ({i} of {a.covers_months})"[:120],
                    fund,
                    "expense",
                    "asset",
                )
            if rev is not None:
                add(
                    rev.posted_on,
                    "Vendor invoices",
                    f"{ref}R",
                    payable,
                    prepaid,
                    total - spent,
                    memo,
                    fund,
                    "liability",
                    "asset",
                )
                add(
                    rev.posted_on,
                    "Vendor invoices",
                    f"{ref}R",
                    payable,
                    expense,
                    spent,
                    memo,
                    fund,
                    "liability",
                    "expense",
                )
        else:
            add(
                a.posted_on,
                "Vendor invoices",
                ref,
                expense,
                payable,
                total,
                memo,
                fund,
                "expense",
                "liability",
            )
            if rev is not None:
                add(
                    rev.posted_on,
                    "Vendor invoices",
                    f"{ref}R",
                    payable,
                    expense,
                    total,
                    memo,
                    fund,
                    "liability",
                    "expense",
                )
        for p in closed.get(a.invoice_id, ()):
            # The rest of a bill closed for less (D-BILL-LESS): owed no longer, and that
            # much less of the cost; of a prepaid bill, less of each of its months.
            less = f"{memo} closed for less"[:120]
            shares = spread(abs(p.amount_cents), a.covers_months) if a.covers_months else []
            if p.amount_cents < 0:  # taken back: the same shares, to the cent
                shares = [-cents for cents in shares]
            add(
                p.paid_on,
                "Vendor invoices",
                f"P{p.pk}",
                payable,
                prepaid if shares else expense,
                p.amount_cents,
                less,
                fund,
                "liability",
                "asset" if shares else "expense",
            )
            months = [day for day, _cents in schedule(a)]
            for i, (day, cents) in enumerate(zip(months, shares, strict=True), start=1):
                add(
                    max(day, p.paid_on),
                    "Prepaid expenses",
                    f"P{p.pk}M{i}",
                    prepaid,
                    expense,
                    cents,
                    less,
                    fund,
                    "asset",
                    "expense",
                )
    return out


# --- A hint for the invoice's fund (owner, 2026-11-29) -------------------------------------------


def reserve_category_ids() -> set[int]:
    """Expense categories that are reserve spending: those whose code or name
    says reserve."""
    from operations.models import ExpenseCategory

    return {
        pk
        for pk, code, name in ExpenseCategory.objects.values_list("pk", "code", "name")
        if "reserve" in f"{code} {name}".lower()
    }


def vendor_usual_fund(vendor_id: int) -> str | None:
    """The fund most of the vendor's approved invoices were in the books
    under (none until it has some)."""
    funds_ = list(
        InvoiceAccrual.objects.filter(
            invoice__vendor_id=vendor_id, kind=AccrualKind.APPROVED, reversed_by__isnull=True
        ).values_list("fund", flat=True)
    )
    if not funds_:
        return None
    reserve = funds_.count("reserve")
    return "reserve" if reserve * 2 > len(funds_) else "operating"


def fund_hint(*, fund: str, category_id: int | None, vendor_id: int | None) -> str:
    """A suggestion only, never applied: the invoice is set to the Operating
    fund but its category, or the vendor's usual fund, is the reserve."""
    if fund != "operating":
        return ""
    if category_id and category_id in reserve_category_ids():
        return (
            "This invoice's category is reserve spending, but its fund is set to Operating "
            "fund: consider Reserve fund."
        )
    if vendor_id and vendor_usual_fund(vendor_id) == "reserve":
        return (
            "This vendor's approved invoices are usually in the reserve fund, but this one is "
            "set to Operating fund: consider Reserve fund."
        )
    return ""
