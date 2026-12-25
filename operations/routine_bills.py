"""Routine bills the board approved in advance (D-ROUTINE-BILLS, owner 2026-12-24:
"auto approve an invoice for a lawn care company if within x% or y$").

A standing approval (``operations.standing``, kind ``bills_routine``) names a
vendor, its expense line, the expected amount of a bill, how far one may be off
(percent, dollars, or both: the smaller counts) and the most for a fiscal year.
An invoice inside all of it is approved when it is submitted: the board's
decision was made once, for all of them (Declaration § 8.6). ``problem`` says why
one isn't, and the board then approves it as usual, seeing that reason.

It never approves what a person should look at: a vendor whose record changed
lately, a possible duplicate, a warning at entry, a cost over the budget or with
no budget line, prices creeping up, a reserve cost, a bill under a contract (the contract's own
pre-approval governs those), or an invoice that needs more approvals than the
standing approval carries. A person still pays it at the bank.
"""

from __future__ import annotations

import datetime

from django.db import transaction
from django.db.models import Sum
from django.urls import reverse
from django.utils import timezone

from accounts.models import User
from audit.services import record_event
from core import conflicts
from core.locks import lock
from core.money import format_cents
from core.policy import SYSTEM
from core.tolerance import Tolerance
from operations import standing
from operations.models import Invoice, RoutineBillApproval, Vendor
from operations.spending import SPENT_STATES

KIND = "bills_routine"
RECENT = 5
CREEP = 3  # after this many bills in a row above the expected amount, a person looks
OLDEST_DAYS, AHEAD_DAYS = 90, 14  # an invoice dated outside these waits for a person


def tolerance(limits: dict) -> Tolerance:
    return Tolerance(limits.get("tolerance_percent"), limits.get("tolerance_cents"))


def _span(limits: dict) -> tuple[int, int]:
    """The smallest and the largest bill approved."""
    expected = limits["expected_cents"]
    room = tolerance(limits).room(expected)
    return expected - room, expected + room


def loosens(old: dict, new: dict) -> bool:
    """Whether ``new`` approves a bill, or a year, that ``old`` didn't."""
    (low, high), (new_low, new_high) = _span(old), _span(new)
    return new_low < low or new_high > high or new["year_cents"] > old["year_cents"]


def check_limits(limits: dict) -> None:
    if limits["year_cents"] < limits["expected_cents"]:
        raise standing.StandingError("The year's limit can't be below one expected bill.")


def refuse_own(actor, action: str, request, *, vendor) -> None:
    """D65, D-OWN-BILL: nobody with an interest in a vendor decides on its bills."""
    from operations.services import own_interest

    bills = Invoice(vendor=vendor)
    conflicts.refuse(
        actor,
        bills,
        area="invoice",
        action=action,
        request=request,
        error=standing.StandingError,
    )
    why = own_interest(actor, bills)
    if why:
        conflicts.audit_refusal(actor, bills, area="invoice", action=action, request=request)
        raise standing.StandingError(f"{why}, so another board member decides on its bills.")


def year_spent(vendor_id: int, day: datetime.date, *, but=None) -> int:
    """All the vendor's approved and paid invoices dated in the fiscal year of
    ``day``, whatever their expense line."""
    from ledger.services import fiscal_months

    first_year, first_month = fiscal_months(day.year)[0]
    start = datetime.date(first_year, first_month, 1)
    if day < start:
        start = start.replace(year=start.year - 1)
    rows = Invoice.objects.filter(
        vendor_id=vendor_id,
        state__in=SPENT_STATES,
        invoice_date__gte=start,
        invoice_date__lt=start.replace(year=start.year + 1),
    )
    if but is not None:
        rows = rows.exclude(pk=but.pk)
    return rows.aggregate(s=Sum("amount_cents"))["s"] or 0


def problem(invoice, st: standing.State) -> str:
    """Why ``st`` doesn't approve ``invoice``, in words for the board, or ""."""
    from core import approval_rules
    from documents.attachments import attachments_for
    from operations import bills, services, spending
    from operations.vendor_onboarding import is_active

    limits, today = st.limits, timezone.localdate()
    expected = limits["expected_cents"]
    if not is_active(invoice.vendor_id):
        return "the vendor isn't active"
    if invoice.contract_id:
        return "it is under a contract, whose own limits count"
    if invoice.category_id != st.approval.category_id or invoice.fund != "operating":
        return "it is on another expense line or fund"
    if not tolerance(limits).allows(expected, invoice.amount_cents):
        low, high = _span(limits)
        between = (
            f"from {format_cents(low)} to {format_cents(high)}" if low < high else "exactly that"
        )
        return f"{format_cents(expected)} is expected, {between}"
    spent = year_spent(invoice.vendor_id, invoice.invoice_date, but=invoice)
    if spent + invoice.amount_cents > limits["year_cents"]:
        return f"it goes over the year's limit of {format_cents(limits['year_cents'])}"
    if _creeping(invoice, st):
        return (
            f"the last {CREEP} bills were above {format_cents(expected)} too: if that is the new "
            "price, change the expected amount on Automations"
        )
    if not -AHEAD_DAYS <= (today - invoice.invoice_date).days <= OLDEST_DAYS:
        return "its date is unusual"
    if not spending.has_clean_file(invoice):
        return "no checked file was attached when it was submitted"
    view = spending.approval_view(invoice)
    if view["warnings"]:
        return "it has a warning"
    if not view["budget"]["found"]:
        return "its expense line has no adopted budget"
    unlike = _unlike_the_bill(invoice)
    if unlike:
        return unlike
    if bills._vendor_changed(invoice.vendor):
        return "the vendor's record was changed lately"
    found = _duplicates(invoice, [a.sha256 for a in attachments_for(invoice)])
    if "booked" in found:
        return "the bank may have paid it already: a line of this amount is an expense in the books"
    if found:
        return "it may be a duplicate"
    # The standing approval stands in for the invoice's own, so it must carry as
    # many board approvals as the invoice would need (as SEC-002 for contracts).
    # Whoever approved it and has a conflict with the vendor by now doesn't count.
    if any(services.own_interest(p, invoice) for p in st.people):
        return "a board member who set it up has a conflict of interest with the vendor"
    mine = services.submitters(invoice)
    if any(services.own_interest(u, invoice) for u in User.objects.filter(pk__in=mine)):
        return "a person who entered or submitted it has a conflict of interest with the vendor"
    # None of them counts, unless they could approve it alone by hand.
    people = {p for p in st.people if p.pk not in mine or services.may_approve_own(p, invoice)}
    if len(people) < services._approvals_by_rule(invoice) and not (
        people
        and st.alone
        and all(approval_rules.could_fall_back(services.INVOICE_RULE, p) for p in people)
    ):
        return "its amount needs more approvals than this list has"
    return ""


def _unlike_the_bill(invoice) -> str:
    """Nobody looks at the bill before it is approved here, so the portal must have read
    it itself and found what was entered: one typed in, or corrected, waits."""
    from operations import bills

    bill = (bills.bill_view(invoice) or {}).get("bill")
    if bill is None:
        return "the portal didn't read its bill itself"
    if bill.document_kind != "bill" or bill.already_paid:
        return "it may be a quote, a statement or a bill already paid"
    if bill.total_cents != invoice.amount_cents:
        return "the amount entered isn't the one read on the bill"
    number = (bill.invoice_number or "").strip().casefold()
    if bill.invoice_date != invoice.invoice_date or number != invoice.number.strip().casefold():
        return "the number or date entered isn't the one read on the bill"
    if not any(bills.same_name(bill.vendor_name, n) for n in bills._vendor_names(invoice.vendor)):
        return "the name on the bill isn't the vendor's"
    if bill.bank_details:
        return "the bill prints bank or payment app details"
    return ""


def _creeping(invoice, st: standing.State) -> bool:
    """The expected amount is a person's and never moves by itself. Whether this
    bill and the vendor's ``CREEP`` before it, all approved here, were above it."""
    expected = st.limits["expected_cents"]
    before = (
        Invoice.objects.filter(vendor_id=invoice.vendor_id, state__in=SPENT_STATES)
        .exclude(pk=invoice.pk)
        .order_by("-invoice_date", "-pk")
        .values_list("amount_cents", "routine_approval__approval_id")[:CREEP]
    )
    return (
        invoice.amount_cents > expected
        and len(before) == CREEP
        and all(cents > expected and used in st.chain for cents, used in before)
    )


def _duplicates(invoice, hashes: list[str]) -> set[str]:
    """The kinds of what already looks like it (``operations.bills.Duplicate``)."""
    from operations import bills

    return {
        dup.kind
        for sha in hashes or [""]
        for dup in bills.possible_duplicates(
            vendor=invoice.vendor,
            number=invoice.number,
            amount_cents=invoice.amount_cents,
            invoice_date=invoice.invoice_date,
            sha256=sha,
            exclude_invoice_id=invoice.pk,
        )
    }


def approve_if_routine(invoice) -> bool:
    """On submit (``operations.services``): approve ``invoice`` under the board's
    standing approval for its vendor, when it is inside all of it."""
    from operations import services

    with transaction.atomic():
        # One bill of a vendor at a time: two at once would each read the year
        # without the other.
        lock(Vendor, invoice.vendor_id)
        st = standing.in_force(KIND, invoice.vendor_id)
        if st is None or not standing.hold(st) or problem(invoice, st):
            return False
        Invoice.objects.filter(pk=invoice.pk).update(required_approvals=0)
        invoice.required_approvals = 0
        RoutineBillApproval.objects.create(invoice=invoice, approval=st.approval)
        services.INVOICE.apply(
            invoice, "approve", actor=SYSTEM, note="Approved under the board's routine bills"
        )
        record_event(
            "invoice.routine_approved",
            actor=None,
            target=invoice,
            metadata={"approval_id": st.approval.pk, "amount_cents": invoice.amount_cents},
        )
    return True


def shown(invoice) -> dict | None:
    """For the invoice's page: the standing approval that approved it, or why the
    vendor's one doesn't."""
    used = (
        RoutineBillApproval.objects.filter(invoice=invoice)
        .select_related("approval__vendor", "approval__category", "approval__proposed_by")
        .first()
    )
    if used is not None:
        return {"used": standing.state(used.approval), "why": ""}
    if invoice.state != "pending_approval":
        return None
    st = standing.in_force(KIND, invoice.vendor_id)
    if st is None:
        return None
    why = problem(invoice, st)
    return {"used": None, "why": why} if why else None


def recent() -> list[tuple]:
    """(when, words, url) of the bills it approved lately, newest first."""
    rows = RoutineBillApproval.objects.select_related("invoice__vendor")[:RECENT]
    return [
        (
            r.at,
            f"{r.invoice.vendor.name}: invoice {r.invoice.number}, "
            f"{format_cents(r.invoice.amount_cents)}, approved",
            reverse("invoice_detail", args=[r.invoice_id]),
        )
        for r in rows
    ]
