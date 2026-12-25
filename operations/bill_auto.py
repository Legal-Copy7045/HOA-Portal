"""The portal enters and submits a clear bill by itself (D-BILL-AUTO, owner
2026-12-24), while the automation ``bills_enter`` is on (``operations.standing``).

A bill read from an upload or an email becomes an invoice waiting for approval
only when nothing about it needs a person: the vendor is on the list by that
very name and was paid before, every value was read
clearly, no warning of ``operations.bills.warnings`` applies, and the amount is
not far above that vendor's usual. Anything else waits on Invoices as before, with
the reason (``BillReading.held``).

It saves typing, not approval: the invoice is then approved like any other. Who
uploaded the bill, or sent it on by email, is kept as the person who entered it,
so they never approve it. The portal keeps no account number, so a bill printing
bank or payment app details always waits for a person to compare them.
"""

from __future__ import annotations

import logging

from django.db import transaction
from django.urls import reverse
from django.utils import timezone

from core.money import format_cents
from core.policy import SYSTEM
from core.workflow import WorkflowError
from operations import standing
from operations.bill_models import BillReading, BillState
from operations.models import Invoice

log = logging.getLogger(__name__)

KIND = "bills_enter"
LAST = 5  # the vendor's approved invoices its usual line and amount come from
RECENT = 5
OLDEST_DAYS, AHEAD_DAYS = 90, 14  # a bill dated outside these waits for a person


def not_ready() -> str:
    from operations import bills

    if not bills.ai_ready():
        return "AI reading must be on first: a bill the portal can't read is typed in by a person."
    return ""


def on() -> bool:
    return standing.in_force(KIND) is not None


def enter_if_clear(reading: BillReading) -> BillReading:
    """Enter and submit ``reading`` when nothing about it needs a person; else
    keep why not. Never raises: the bill is kept and waits either way."""
    st = standing.in_force(KIND)
    if st is None or reading.invoice_id or reading.set_aside_at:
        return reading
    from documents.services import DocumentError
    from operations import bills, services

    sender = reading.created_by
    why, fields = _check(reading, st.limits, sender)
    if not why:
        try:
            with transaction.atomic():
                if not standing.hold(st):
                    raise bills.BillError("The board turned this off or changed it meanwhile.")
                invoice = bills.confirm(
                    reading, confirmed={}, actor=SYSTEM, sender=sender, **fields
                )
                services.INVOICE.apply(invoice, "submit", actor=SYSTEM)
                now = standing.in_force(KIND)
                if now is None or now.limits != st.limits:  # changed while this one waited
                    raise bills.BillError("The automation was changed meanwhile.")
        except (bills.BillError, services.OperationsError, WorkflowError, DocumentError) as exc:
            why = str(exc)
        except Exception as exc:  # the bill must still open for a person
            log.warning("bill not entered by itself", extra={"exc_type": type(exc).__name__})
            why = "Something went wrong while entering it."
    if why:
        bills.open_bills().filter(pk=reading.pk).update(held=why[:200])
    reading.refresh_from_db()
    return reading


def _check(reading: BillReading, limits: dict, sender) -> tuple[str, dict]:
    """``(why a person must look, the invoice's values)``."""
    from ledger.books import accrual
    from operations import bills
    from operations.vendor_onboarding import invoice_block_reason, person_conflicted

    if reading.state != BillState.READ:
        return "It could not be read.", {}
    bill = bills.bill_of(reading)
    if bill.unclear or bill.warnings:
        return "Something on it could not be read clearly.", {}
    if bill.document_kind != "bill" or bill.already_paid:
        return "It may not be a bill.", {}
    if not (bill.invoice_number and bill.invoice_date and bill.total_cents):
        return "Its number, date or total is missing.", {}
    vendor, exact = bills.match_vendor(bill.vendor_name)
    if vendor is None or not exact:
        return "The vendor isn't on the vendor list by this name.", {}
    if invoice_block_reason(vendor):
        return "The vendor isn't active.", {}
    if sender is not None and person_conflicted(sender, vendor.pk):
        return "Its sender has a conflict of interest with the vendor.", {}
    age = (timezone.localdate() - bill.invoice_date).days
    if not -AHEAD_DAYS <= age <= OLDEST_DAYS:
        return "Its date is unusual.", {}
    if bills._months_ahead(bill):
        return "It covers several months.", {}

    contracts = bills._contracts(vendor, bill.invoice_date)
    if len(contracts) > 1:
        return "The vendor has more than one contract.", {}
    contract = contracts[0] if contracts else None
    before = list(
        Invoice.objects.filter(vendor=vendor, state__in=("approved", "paid"))
        .select_related("category")
        .order_by("-invoice_date", "-pk")[:LAST]
    )
    if not before:
        return "It is this vendor's first bill.", {}
    books = {(i.category, i.fund) for i in before}
    category, fund = next(iter(books))
    if len(books) > 1 or not category.active:
        return "The vendor's bills go to more than one expense line.", {}
    if fund != "operating" or category.pk in accrual.reserve_category_ids():
        return "It may be a reserve cost.", {}
    if contract is not None and bill.total_cents > contract.amount_cap_cents:
        return "It is above the contract's cap.", {}
    usual = max(i.amount_cents for i in before)
    if bill.total_cents > usual + usual * limits["over_percent"] // 100:
        return f"It is well above the vendor's usual bills ({format_cents(usual)}).", {}

    fields = {
        "vendor": vendor,
        "number": bill.invoice_number,
        "invoice_date": bill.invoice_date,
        "due_date": bill.due_date,
        "amount_cents": bill.total_cents,
        "category": category,
        "description": bill.summary,
        "contract": contract,
        "fund": fund,
    }
    if bills.same_number(vendor, bill.invoice_number):
        return "An invoice with this number is already entered.", {}
    found = bills.warnings(
        reading,
        vendor=vendor,
        number=bill.invoice_number,
        amount_cents=bill.total_cents,
        invoice_date=bill.invoice_date,
        user=None,
    )
    if found:
        return _why(found[0]), {}
    return "", fields


def _why(caution) -> str:
    """A warning in a few words; the check page shows it in full."""
    from operations import bills

    if caution.key == "bank_compare":
        return "It prints bank or payment app details: compare them with the vendor's last bill."
    return bills.APPROVER_WORDS[caution.key]


def recent() -> list[tuple]:
    """(when, words, url) of the bills it entered lately, newest first."""
    rows = (
        BillReading.objects.filter(confirmed_at__isnull=False, confirmed_by__isnull=True)
        .select_related("invoice__vendor")
        .order_by("-confirmed_at")[:RECENT]
    )
    return [
        (
            r.confirmed_at,
            f"{r.invoice.vendor.name}: invoice {r.invoice.number}, "
            f"{format_cents(r.invoice.amount_cents)}, entered and submitted",
            reverse("invoice_detail", args=[r.invoice_id]),
        )
        for r in rows
    ]


# --- Bills that come by email ----------------------------------------------------------------


def known_sender(email) -> tuple[bool, object]:
    """(whether its bills may be taken in without a person, the member who sent
    it on). Only mail whose sender the mail server checked: a board member or
    the manager, or an address a vendor's record or approved bills carry."""
    from comms import inbox_documents
    from operations.models import ApprovalDecision, Vendor

    said = inbox_documents.notice(email.pk)
    if said is None or said.reasons:
        return False, None
    if said.forwarded_by:
        return True, inbox_documents.staff_user(email)
    address = said.address.strip().casefold()
    checked = inbox_documents.senders([email.pk])
    if not address or address not in checked:
        return False, None
    if Vendor.objects.filter(active=True, email__iexact=address).exists():
        return True, None
    approved = BillReading.objects.filter(
        invoice__state__in=("approved", "paid"),
        invoice__approvals__decision=ApprovalDecision.APPROVE,
        email_id__isnull=False,
        email_sent_on=False,
    ).values_list("email_id", flat=True)
    return address in inbox_documents.senders(approved), None


def take_from_email(email, attachment, *, reader=None) -> BillReading | None:
    """A file of an email that was read as a bill goes to Bills to check, and from
    there to an invoice when it is clear. None when a person has it already."""
    from comms import inbox_documents
    from documents import add_document
    from operations import bills

    if not on():
        return None
    known, member = known_sender(email)
    if not known:
        return None
    try:
        reading = add_document.take_from_email(
            email,
            attachment,
            place="bill",
            start=lambda file, made: bills.upload(
                file, actor=SYSTEM, sender=member, reader=reader, email_id=email.pk, made=made
            ),
        )
    except (add_document.AddError, inbox_documents.DocumentsError) as exc:
        log.info("emailed bill left in the inbox", extra={"exc_type": type(exc).__name__})
        return None
    return reading
