"""Coded invoices from the outside services' real bills (D-SERVICE-INVOICES, owner 2026-12-22).

Outside service costs reads what Twilio, Amazon and Cloudflare charge
(``core.service_bills``). For each service the board may choose a vendor and an
expense line once (``set_rule``). From then on, when a month's bill can no
longer change (``ServiceBill.final``), the portal enters one invoice for it and
submits it to the normal invoice approval. Nothing is approved or paid here.

* Only a real bill of a closed month: never an estimate or a typed price.
* One a month for each service (``ServiceInvoice``), also when that invoice is
  later rejected or voided.
* Never Stripe (its fees post by themselves) or the mail services (each
  mailing is entered already; PostGrid's bill has its own page).
* A bill that looks already entered, or paid by a member and claimed, is held:
  a board member says whether it is the same bill or enters it.
* Each invoice carries a page the portal makes, "What Twilio reported", with
  the amounts and when they were read: an invoice is never approved without a
  file, and the services' own invoices can't be fetched. The page says it is
  not the service's own invoice.
* Whoever chose the expense line counts as the person who entered the invoice,
  so another board member approves it.
"""

from __future__ import annotations

import datetime
import logging

from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import transaction
from django.db.models import Exists, OuterRef, Q
from django.urls import reverse
from django.utils import timezone

from audit.services import record_event
from core import conflicts
from core.locks import lock
from core.money import format_cents
from core.policy import SYSTEM, can, require
from operations.models import BillReading, ExpenseCategory, Invoice, Vendor
from operations.service_invoice_models import (
    ServiceInvoice,
    ServiceInvoiceRule,
    ServiceInvoiceState,
)

log = logging.getLogger(__name__)

PERMISSION = "invoice.from_service"
VENDORS = {"twilio": "Twilio", "amazon": "Amazon Web Services", "cloudflare": "Cloudflare"}
# Other names a board may have given the vendor.
ALIASES = {"amazon": ("AWS", "Amazon", "Amazon SES"), "twilio": ("Twilio SendGrid",)}
PREFIX = {"twilio": "TWILIO", "amazon": "AWS", "cloudflare": "CLOUDFLARE"}
ALSO = {
    "cloudflare": " It covers use above the free allowance; fixed plan prices are not in it.",
}
MICROS_PER_CENT = 10_000
# A bill typed in by hand is usually dated up to about two weeks after its period.
LATE = datetime.timedelta(days=15)
DEALT_WITH = "This bill is already dealt with."


NO_PERIOD_AFTER = datetime.timedelta(days=10)
NO_PERIOD = "has no billing period"


class ServiceInvoiceError(ValueError):
    """A refusal with a message safe to show."""


def _cents(bill) -> int:
    """The bill in cents; half a cent rounds up."""
    return (bill.amount_micros + MICROS_PER_CENT // 2) // MICROS_PER_CENT


def _last_day(month: datetime.date) -> datetime.date:
    from core.service_costs import add_months

    return add_months(month, 1) - datetime.timedelta(days=1)


def period(bill) -> tuple[datetime.date, datetime.date]:
    """The first and last day the bill is for: Cloudflare's own billing
    period, else the calendar month."""
    return bill.starts_on or bill.month, bill.ends_on or _last_day(bill.month)


def _for_words(bill) -> str:
    first, last = period(bill)
    if (first, last) == (bill.month, _last_day(bill.month)):
        return f"{bill.month:%B %Y}"
    return f"{first:%B} {first.day}, {first.year} to {last:%B} {last.day}, {last.year}"


def number_for(service: str, month: datetime.date) -> str:
    return f"{PREFIX[service]}-{month:%Y-%m}"


# --- The board's choice -------------------------------------------------------------------


def categories():
    return ExpenseCategory.objects.filter(active=True)


def vendor_choices():
    return Vendor.objects.filter(active=True).order_by("name", "pk")


def _names(service: str) -> tuple[str, ...]:
    return (VENDORS[service], *ALIASES.get(service, ()))


def _named(service: str, vendors) -> list[Vendor]:
    from operations.bills import same_name

    return [v for v in vendors if any(same_name(v.name, n) for n in _names(service))]


def suggested_vendor(service: str) -> Vendor | None:
    """The one vendor on the list with this service's name, or a known other
    name for it; None when there is none or more than one."""
    found = _named(service, vendor_choices())
    return found[0] if len(found) == 1 else None


def _refuse_own(actor, vendor, action: str, request) -> None:
    """D65: a board member the vendor's conflict disclosure names takes no step
    on its invoices. Called before a transaction, so the audit record stays."""
    conflicts.refuse(
        actor,
        Invoice(vendor=vendor),
        area="invoice",
        action=action,
        request=request,
        error=ServiceInvoiceError,
    )


def set_rule(
    service: str, *, category_id, actor, vendor_id=None, add_vendor=False, request=None
) -> ServiceInvoiceRule:
    """Start, or change, entering a service's bills, from the first month the
    association pays.
    ``add_vendor``: put the service on the vendor list first (refused while a
    vendor of its name is there, in use or not)."""
    from operations.models import ServiceBilling
    from operations.service_topups import SERVICES

    require(actor, PERMISSION)
    if service not in VENDORS:
        raise ServiceInvoiceError("Choose a service from the list.")
    if reason := _not_billed(service):
        raise ServiceInvoiceError(reason)
    category = categories().filter(pk=category_id).first() if category_id else None
    if category is None:
        raise ServiceInvoiceError("Choose the expense line.")
    vendor = None
    if not add_vendor:
        vendor = vendor_choices().filter(pk=vendor_id).first() if vendor_id else None
        if vendor is None and vendor_id:
            # The one it has, still waiting for the board: the line can be changed.
            mine = _rules().filter(service=service, vendor_id=vendor_id).first()
            vendor = mine.vendor if mine and waiting_for_approval(mine.vendor) else None
        if vendor is None:
            raise ServiceInvoiceError("Choose the vendor.")
        _refuse_own(actor, vendor, "service_rule", request)
    with transaction.atomic():
        # One at a time, so two people starting together add one vendor.
        lock(ServiceInvoiceRule, list(VENDORS).index(service))
        if vendor is None:
            vendor = _add_vendor(service, actor, request)
        rule = ServiceInvoiceRule.objects.select_for_update().filter(service=service).first()
        # Read again under the lock of whoever says how it is paid, in the same order.
        lock(ServiceBilling, list(SERVICES).index(service))
        if reason := _not_billed(service):
            raise ServiceInvoiceError(reason)
        # From the first month the association pays, however long ago it was chosen, and
        # never a month somebody else paid (D-SERVICE-TOPUPS).
        first = _paid_from(service)
        if rule is None:
            rule = ServiceInvoiceRule(service=service, first_month=first)
        elif not rule.active:
            rule.first_month = first
        rule.active, rule.vendor, rule.category = True, vendor, category
        rule.set_by, rule.set_at, rule.trouble = actor, timezone.now(), ""
        rule.save()
        record_event(
            "invoice.service_rule_set",
            actor=actor,
            request=request,
            target=rule,
            metadata={
                "service": service,
                "on": True,
                "vendor_id": vendor.pk,
                "category_id": category.pk,
            },
        )
        _enter_waiting(rule)
    return rule


def _add_vendor(service: str, actor, request) -> Vendor:
    from core import features
    from operations import services, vendor_onboarding
    from operations.onboarding_models import VendorType

    there = _named(service, Vendor.objects.order_by("-active", "pk"))
    if there and waiting_for_approval(there[0]):
        raise ServiceInvoiceError(
            f"{there[0].name} is already added and waits for the board's approval as a vendor."
        )
    if there:
        raise ServiceInvoiceError(
            f"{there[0].name} is already on the vendor list. "
            + ("Choose it." if there[0].active else "Make it active again, then choose it.")
        )
    fields = {
        "name": VENDORS[service],
        "notes": "Added by the portal to enter this service's monthly bills.",
    }
    if not features.enabled(vendor_onboarding.FEATURE, request):
        return services.save_vendor(actor=actor, request=request, **fields)
    # D-VENDOR-APPROVAL: a vendor added here waits for the board like any other.
    try:
        return vendor_onboarding.add_vendor_without_form(
            fields=fields, vendor_type=VendorType.ONLINE, actor=actor, request=request
        )
    except vendor_onboarding.OnboardingError as exc:
        raise ServiceInvoiceError(str(exc)) from exc


def stop_rule(service: str, *, actor, request=None) -> None:
    require(actor, PERMISSION)
    with transaction.atomic():
        rule = ServiceInvoiceRule.objects.select_for_update().filter(service=service).first()
        if rule is None or not rule.active:
            raise ServiceInvoiceError("The portal isn't entering this service's bills.")
        rule.active = False
        rule.save(update_fields=["active"])
        record_event(
            "invoice.service_rule_set",
            actor=actor,
            request=request,
            target=rule,
            metadata={"service": service, "on": False},
        )


def waiting_for_approval(vendor) -> bool:
    """Added, and the board hasn't said yes or no yet."""
    from operations.onboarding_models import OPEN_ROUND_STATES, OnboardingRound

    return (
        not vendor.active
        and OnboardingRound.objects.filter(vendor=vendor, status__in=OPEN_ROUND_STATES).exists()
    )


def _not_billed(service: str) -> str:
    """Why the service's bills are not the association's to pay, or "": the
    board says first how it is paid (D-SERVICE-TOPUPS)."""
    from operations import service_topups as topups

    how = topups.paid_how(service)
    if not how:
        return (
            f"Say under How each service is paid whether {VENDORS[service]} bills the "
            "association afterward. No bill is entered until then."
        )
    if how == topups.PaidHow.PREPAID:
        return f"{VENDORS[service]} is topped up in advance: its top-ups are the expense."
    if how == topups.PaidHow.NOT_OURS:
        return f"{VENDORS[service]} is not on the association's account yet."
    return ""


def _paid_from(service: str) -> datetime.date:
    from operations.models import ServiceBilling

    return ServiceBilling.objects.get(service=service).first_month


def _blocked(rule: ServiceInvoiceRule) -> str:
    """Why this service's bills can't be entered as chosen, or ""."""
    from operations.vendor_onboarding import person_conflicted

    if reason := _not_billed(rule.service):
        return reason
    if not rule.category.active:
        return "Its expense line is no longer used. Choose another one."
    if not rule.vendor.active:
        if waiting_for_approval(rule.vendor):
            return (
                f"{rule.vendor.name} waits for the board's approval as a vendor. The portal enters "
                "the bills once it is approved."
            )
        return "Its vendor is no longer active. Choose another one."
    if not can(rule.set_by, PERMISSION):
        return "Whoever chose it is no longer on the board. A board member needs to save it again."
    if person_conflicted(rule.set_by, rule.vendor_id):
        # D65: they may not advance this vendor's invoices, so the portal
        # doesn't in their name either.
        return (
            "Whoever chose it is now named in the vendor's conflict-of-interest disclosure. "
            "Another board member needs to save it again."
        )
    return ""


def problem(rule: ServiceInvoiceRule) -> str:
    """What the board needs to put right, or ""."""
    return _blocked(rule) or rule.trouble


def _rules():
    return ServiceInvoiceRule.objects.select_related("vendor", "category", "set_by")


def _entering(rule: ServiceInvoiceRule) -> bool:
    """One month without its period holds up no other month."""
    return not _blocked(rule) and (not rule.trouble or NO_PERIOD in rule.trouble)


def working() -> set[str]:
    """The services whose monthly bills the portal is entering."""
    return {r.service for r in _rules().filter(active=True) if _entering(r)}


def entered_by_portal(vendor) -> bool:
    """Whether the portal enters this vendor's monthly bill by itself."""
    return any(_entering(r) for r in _rules().filter(active=True, vendor=vendor))


# --- Entering ----------------------------------------------------------------------------------


def _key(dup) -> str:
    return f"{dup.kind}:{dup.pk}"


def look_alikes(bill, vendors, user=None) -> list:
    """What already looks like this bill (``operations.bills.Duplicate``): the
    shared check for each of ``vendors``; any other invoice of theirs from the
    billing period or the two weeks after it, whatever its amount; and one of
    the same amount under another vendor of a similar name. What a person
    already matched to another month's bill is left out."""
    from operations import bills

    cents, (first, last) = _cents(bill), period(bill)
    found = {}
    for vendor in vendors:
        for dup in bills.possible_duplicates(
            vendor=vendor,
            number=number_for(bill.service, bill.month),
            amount_cents=cents,
            invoice_date=last,
            user=user,
        ):
            found.setdefault(_key(dup), dup)
    ours = {v.pk for v in vendors}
    similar = [
        v.pk
        for v in Vendor.objects.exclude(pk__in=ours)
        if any(bills.similar_name(v.name, n) for n in _names(bill.service))
    ]
    others = (
        Invoice.objects.filter(
            Q(vendor__in=ours) | Q(vendor__in=similar, amount_cents=cents),
            invoice_date__range=(first, last + LATE),
        )
        .exclude(state__in=("void", "rejected"))
        # The portal's own invoice for another month is not this bill.
        .filter(service_bill__isnull=True)
        .select_related("vendor")
        .order_by("invoice_date", "pk")
    )
    for inv in others[:20]:
        dup = bills.Duplicate(
            "invoice",
            inv.pk,
            f"Invoice {inv.number} from {inv.vendor.name}, {format_cents(inv.amount_cents)}, "
            f"dated {inv.invoice_date:%b} {inv.invoice_date.day}, {inv.invoice_date.year}.",
            reverse("invoice_detail", args=[inv.pk]),
            False,
        )
        found.setdefault(_key(dup), dup)
    answered = {
        key
        for row in ServiceInvoice.objects.filter(state=ServiceInvoiceState.SAME).exclude(
            service=bill.service, month=bill.month
        )
        for key in row.matched
    }
    return [dup for key, dup in found.items() if key not in answered]


def bill_page(bill) -> bytes:
    """The invoice's file: what the service reported, plainly not its own invoice."""
    from core import pdf
    from core.report_pdf import Col, ReportDoc, Row
    from core.service_costs import dollars

    name, at = VENDORS[bill.service], timezone.localtime(bill.read_at)
    doc = ReportDoc(
        title=f"What {name} reported for {_for_words(bill)}",
        org=pdf.house_lines()[0],
        generated_on=timezone.localdate(),
        description=(
            f"Made by the portal from the amounts {name}'s billing service gave it on "
            f"{at:%B} {at.day}, {at.year}. This is not {name}'s own invoice: compare it with "
            f"the card or bank statement.{ALSO.get(bill.service, '')}"
        ),
    )
    rows = [Row([str(label), dollars(int(micros))]) for label, micros in bill.lines]
    rest = bill.amount_micros - sum(int(micros) for _label, micros in bill.lines)
    if rows and rest:
        rows.append(Row(["Other", dollars(rest)]))
    # The invoice's own amount, to the cent.
    rows.append(Row(["Total", format_cents(_cents(bill))], kind="total"))
    doc.table([Col("Charge"), Col("Amount", right=True)], rows)
    return doc.render()


def _free_number(vendor, bill) -> str:
    """The month's number, or the next one when a voided invoice has it."""
    number = number_for(bill.service, bill.month)
    taken = set(
        Invoice.objects.filter(vendor=vendor, number__startswith=number).values_list(
            "number", flat=True
        )
    )
    tries = [number, *(f"{number}-{n}" for n in range(2, len(taken) + 2))]
    return next(t for t in tries if t not in taken)


def _create(rule, bill, *, sender, actor, request=None) -> Invoice:
    from core.workflow import WorkflowError
    from documents.attachments import attach
    from documents.services import DocumentError
    from operations import services

    name, number = VENDORS[bill.service], _free_number(rule.vendor, bill)
    try:
        invoice = services.create_invoice(
            vendor=rule.vendor,
            number=number,
            invoice_date=period(bill)[1],
            amount_cents=_cents(bill),
            category=rule.category,
            description=(
                f"{name}'s charges for {_for_words(bill)}, entered by the portal from {name}'s "
                f"own figures.{ALSO.get(bill.service, '')} Compare it with the card or bank "
                "statement."
            ),
            actor=actor,
            request=request,
            sender=sender,
        )
        attach(
            invoice,
            SimpleUploadedFile(f"{number}.pdf", bill_page(bill), content_type="application/pdf"),
            # The page is the portal's own unless a person pressed the button.
            actor=None if actor is SYSTEM else actor,
            label=f"What {name} reported",
            allowed={"pdf"},
            request=request,
        )
        return services.INVOICE.apply(invoice, "submit", actor=actor, request=request)
    except (services.OperationsError, WorkflowError, DocumentError) as exc:
        raise ServiceInvoiceError(str(exc)) from exc


def _enter_waiting(rule: ServiceInvoiceRule) -> int:
    """Enter this service's final bills not dealt with yet. The caller holds
    the rule's row, so two runs never take the same month. A bill that can't
    be entered is kept on the rule and never stops a later month."""
    from core.models import ServiceBill

    if not rule.active or _blocked(rule):
        return 0
    dealt = ServiceInvoice.objects.filter(service=rule.service).values("month")
    waiting = (
        ServiceBill.objects.filter(service=rule.service, final=True, month__gte=rule.first_month)
        .exclude(month__in=dealt)
        .order_by("month")
    )
    # The lock an uploaded bill is entered under: neither misses the other.
    lock(BillReading, 0)
    entered, trouble, no_period = 0, "", ""
    typed = set()  # invoices that already answer for an earlier month
    for bill in waiting:
        if _cents(bill) <= 0:
            continue  # nothing charged, or credits covered it
        if bill.service == "cloudflare" and not (bill.starts_on and bill.ends_on):
            # Stored before its own billing period was kept: the next reading fills it in.
            # One that still has none after that is said, never skipped in silence (#617).
            # Entered by hand since, as it asks: nothing more to say.
            late = timezone.localdate() > _last_day(bill.month) + NO_PERIOD_AFTER
            mine = [k for k in map(_key, look_alikes(bill, [rule.vendor])) if k not in typed]
            typed.update(mine[:1])
            if late and not no_period and not mine:
                no_period = (
                    f"Cloudflare's {bill.month:%B %Y} bill {NO_PERIOD}, so it can't be "
                    "entered by itself. Enter it by hand on Invoices."
                )
            continue
        try:
            with transaction.atomic():
                entered += _enter(rule, bill)
        except ServiceInvoiceError as exc:
            trouble = f"The {bill.month:%B %Y} bill could not be entered. {exc}"[:300]
            log.warning("service_invoices.refused", extra={"service": rule.service})
    trouble = trouble or no_period
    if trouble != rule.trouble:
        rule.trouble = trouble
        rule.save(update_fields=["trouble"])
    return entered


def _enter(rule: ServiceInvoiceRule, bill) -> bool:
    alike = look_alikes(bill, [rule.vendor])
    invoice = None if alike else _create(rule, bill, sender=rule.set_by, actor=SYSTEM)
    row = ServiceInvoice.objects.create(
        service=rule.service,
        month=bill.month,
        amount_cents=_cents(bill),
        state=ServiceInvoiceState.HELD if alike else ServiceInvoiceState.ENTERED,
        invoice=invoice,
        vendor=rule.vendor,
        matched=[_key(d) for d in alike],
    )
    _audit(row, actor=None)
    return not alike


def _audit(row: ServiceInvoice, *, actor, request=None) -> None:
    record_event(
        "invoice.service_bill",
        actor=actor,
        request=request,
        target=row,
        metadata={
            "service": row.service,
            "month": f"{row.month:%Y-%m}",
            "amount_cents": row.amount_cents,
            "state": row.state,
            "invoice_id": row.invoice_id,
        },
    )


def enter_all() -> int:
    """The worker, after it read the bills. One service's trouble never stops
    another's; it is tried again after the next read."""
    entered = 0
    for service in ServiceInvoiceRule.objects.filter(active=True).values_list("service", flat=True):
        try:
            with transaction.atomic():
                rule = ServiceInvoiceRule.objects.select_for_update().get(service=service)
                entered += _enter_waiting(rule)
        except Exception as exc:  # nothing expected; the next service still runs
            log.warning(
                "service_invoices.failed",
                extra={"service": service, "exc_type": type(exc).__name__},
            )
    return entered


# --- A held bill ----------------------------------------------------------------------------


def _bill(row: ServiceInvoice):
    from core.models import ServiceBill

    return ServiceBill.objects.get(service=row.service, month=row.month)


def _vendors(row: ServiceInvoice, rule: ServiceInvoiceRule) -> list[Vendor]:
    """The vendor it was held for, and the one chosen since."""
    return list({v.pk: v for v in (row.vendor, rule.vendor)}.values())


def decide(
    pk, *, actor, same_as: str | None = None, cents: int | None = None, request=None
) -> ServiceInvoice:
    """A held bill: it is ``same_as`` (the ``key`` of one it looks like), or
    enter it. ``cents``: the amount the person was shown."""
    from operations import bills

    require(actor, PERMISSION)
    row = ServiceInvoice.objects.filter(pk=pk, state=ServiceInvoiceState.HELD).first()
    if row is None:
        raise ServiceInvoiceError(DEALT_WITH)
    rule = _rules().get(service=row.service)
    _refuse_own(actor, rule.vendor, "service_bill", request)
    vendor_id, changed = rule.vendor_id, False
    with transaction.atomic():
        # The rule first, as when the worker enters bills; read again, because
        # its vendor and expense line can have changed since.
        rule = ServiceInvoiceRule.objects.select_for_update().get(pk=rule.pk)
        if rule.vendor_id != vendor_id:
            raise ServiceInvoiceError("Its vendor was just changed. Look at it again.")
        lock(BillReading, 0)
        row = ServiceInvoice.objects.select_for_update(of=("self",)).get(pk=row.pk)
        if row.state != ServiceInvoiceState.HELD:
            raise ServiceInvoiceError(DEALT_WITH)
        bill = _bill(row)
        now = max(_cents(bill), 0)
        if not cents == row.amount_cents == now:
            # The service changed it since: kept, shown, and asked again.
            row.amount_cents, changed = now, True
            row.save(update_fields=["amount_cents"])
        else:
            alike = [_key(d) for d in look_alikes(bill, _vendors(row, rule))]
            if same_as is not None:
                if same_as not in alike:
                    raise ServiceInvoiceError("Choose which one it is from the list.")
                row.state, row.matched = ServiceInvoiceState.SAME, [same_as]
            else:
                if not bill.final:
                    raise ServiceInvoiceError(
                        "This bill can still change. Enter it once it is final."
                    )
                if reason := _not_billed(rule.service):
                    raise ServiceInvoiceError(reason)
                if row.month < _paid_from(rule.service):
                    raise ServiceInvoiceError(
                        "The association didn't pay this service's bill yet in that month."
                    )
                if not now:  # credits covered it: closed, with no invoice (#617)
                    row.state = ServiceInvoiceState.NOTHING
                elif not rule.category.active or not rule.vendor.active:
                    raise ServiceInvoiceError(_blocked(rule))
                else:
                    row.invoice = _create(rule, bill, sender=actor, actor=actor, request=request)
                    if alike:
                        # Whoever approves it is told, as for a bill entered by hand.
                        bills.note_warnings(
                            row.invoice, {"duplicate"}, actor=actor, request=request
                        )
                    row.state = ServiceInvoiceState.ENTERED
            row.decided_by, row.decided_at = actor, timezone.now()
            row.save(update_fields=["state", "matched", "invoice", "decided_by", "decided_at"])
            _audit(row, actor=actor, request=request)
    if changed:
        raise ServiceInvoiceError(
            f"{VENDORS[row.service]} changed this bill to {format_cents(row.amount_cents)}. "
            "Check it, then press the button again."
        )
    return row


# --- Shown on Outside service costs --------------------------------------------------------


def _held_rows():
    """Not those of a service the association doesn't pay afterward, or of a
    month before it did: nothing is entered for them."""
    from operations.service_topup_models import PaidHow, ServiceBilling

    others = ServiceBilling.objects.exclude(how=PaidHow.AFTER).values("service")
    return (
        ServiceInvoice.objects.filter(state=ServiceInvoiceState.HELD)
        .exclude(service__in=others)
        .exclude(
            Exists(
                ServiceBilling.objects.filter(
                    service=OuterRef("service"), first_month__gt=OuterRef("month")
                )
            )
        )
        .select_related("vendor")
    )


def held(user) -> list[dict]:
    """The bills waiting for an answer, with what each one looks like."""
    if not can(user, PERMISSION):
        return []
    rules = {r.service: r for r in _rules()}
    return [
        {
            "row": row,
            "name": VENDORS[row.service],
            "amount": format_cents(row.amount_cents),
            "vendor": rules[row.service].vendor.name,
            "category": rules[row.service].category.name,
            "alike": [
                {"key": _key(d), "text": d.text, "url": d.url}
                for d in look_alikes(_bill(row), _vendors(row, rules[row.service]), user)
            ],
        }
        for row in _held_rows()
    ]


def page(user) -> dict:
    """For the board: each service whose bill the portal reads, the choice
    made for it and what became of its last bills."""
    from core import service_bills

    if not can(user, PERMISSION):
        return {}
    rules = {r.service: r for r in _rules()}
    done: dict[str, list] = {}
    dealt = ServiceInvoice.objects.exclude(state=ServiceInvoiceState.HELD)
    for row in dealt.select_related("invoice"):
        if len(done.setdefault(row.service, [])) < 3:
            done[row.service].append(row)
    everyone = list(Vendor.objects.all())
    rows = []
    for service, name in VENDORS.items():
        rule = rules.get(service)
        if rule is None and service not in service_bills.wanted():
            continue
        if _not_billed(service) and not (rule and rule.active):
            continue
        on = rule is not None and rule.active
        # Never another vendor's name shown as if it had been chosen.
        waits = rule is not None and waiting_for_approval(rule.vendor)
        chosen = (
            rule.vendor if waits or (rule and rule.vendor.active) else suggested_vendor(service)
        )
        rows.append(
            {
                "service": service,
                "name": name,
                "rule": rule,
                "on": on,
                "unanswered": bool(_not_billed(service)),
                "problem": problem(rule) if on else "",
                "vendor": chosen,
                "waits": waits,
                "can_add": not _named(service, everyone),
                "done": done.get(service, []),
            }
        )
    return {
        "invoice_services": rows,
        "held_bills": held(user),
        "invoice_categories": categories(),
        "invoice_vendors": vendor_choices(),
    }


def my_items(user) -> list:
    from core.my_items import Item

    if not can(user, PERMISSION):
        return []
    rules = list(_rules())
    if not rules:  # nothing chosen yet: one query on every page
        return []
    url = reverse("service_costs")
    found = [
        (
            f"{VENDORS[row.service]}'s bill for {row.month:%B %Y} looks already entered",
            "Say whether it is the same bill, or enter it for approval.",
            f"{url}#held-bills",
        )
        for row in _held_rows()
    ] + [
        (
            f"{VENDORS[rule.service]}'s bills aren't being entered",
            problem(rule),
            f"{url}#service-invoices",
        )
        for rule in rules
        if rule.active and problem(rule)
    ]
    return [
        Item("Invoices", title, words, link, "warning", nav="invoices", icon="receipt")
        for title, words, link in found
    ]
