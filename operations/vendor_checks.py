"""Vendor checks (D77): paying approved invoices, and approved expense
reimbursements, by check on the association's pre-printed check stock.

* **Print** (``checks_pdf``): one check per page at the positions saved for
  the disbursement checks (``ledger.models.CheckPrintSettings``, the same
  stock), drawn by ``ledger.disbursements.check_page`` and
  ``core.pdf.render_positioned``: date, payee, amount in figures and words,
  the payee's address for a window envelope, and a memo with the invoice
  number. The stock carries the bank's numbers; the portal never knows them.
* **Issue** (``issue``): recording the checks as written takes the next
  numbers (unique across every association check, ``ledger.check_numbers``)
  and records, for each invoice, an ``InvoicePayment`` (method check, the
  number as reference) for what is still unpaid, with its ``VendorCheck``.
  The invoice becomes "Paid" as with any payment.
* **Clear** (``mark_cleared``) records the bank date (typed, or from a bank
  feed line of the same amount carrying the number); **void**
  (``void_check``, board only) records a negative ``InvoicePayment`` and
  reopens the invoice for a new payment.
* D66: a reimbursement check is never printed, issued, cleared or voided by
  the claimant, and one to a board member only by another board member
  (``operations.reimbursements.payment_refusal``).

``outstanding_checks(as_of)`` is the list the bank reconciliation needs (a
vendor check is also an ``InvoicePayment``, so the existing "payment" items
of ``ledger.accounting.uncleared`` already include it).
"""

from __future__ import annotations

import datetime
from dataclasses import dataclass

from django.db import IntegrityError, transaction
from django.utils import timezone

import ledger.finance_gaps_audit  # noqa: F401  (registers the audit actions)
from audit.services import record_event
from core import pdf
from core.locks import lock
from core.money import format_cents
from core.policy import SYSTEM, require
from ledger import check_numbers
from operations.models import (
    Invoice,
    InvoicePayment,
    VendorCheck,
    VendorCheckEvent,
    VendorCheckEventKind,
)


class VendorCheckError(ValueError):
    """A step the service refuses (shown on the page)."""


def _clean(text: str, limit: int) -> str:
    return " ".join((text or "").split())[:limit]


# --- What to pay ---------------------------------------------------------------------------


@dataclass
class Payable:
    invoice: Invoice
    remaining_cents: int
    payee: str
    mail_to: str
    memo: str
    claim: object = None
    refusal: str = ""
    # (invoice, still to pay) of the other items of the same request
    # (D-CLAIM-ITEMS): one check pays them all; ``invoice`` stands for them.
    more: tuple = ()

    @property
    def parts(self) -> list[tuple[Invoice, int]]:
        rest = sum(cents for _invoice, cents in self.more)
        return [(self.invoice, self.remaining_cents - rest), *self.more]


def payee_for(invoice: Invoice) -> tuple[str, str, str, object]:
    """(payee, mailing address, memo, reimbursement claim or None)."""
    from operations.reimbursements import claim_for_invoice, payee_and_address

    claim = claim_for_invoice(invoice)
    if claim is not None:
        name, address = payee_and_address(claim)
        if claim.request_id:
            return name, address, f"Reimbursement request #{claim.request_id}", claim
        return name, address, f"Reimbursement claim #{claim.pk}", claim
    vendor = invoice.vendor
    return vendor.name, vendor.address or "", f"Invoice {invoice.number}"[:60], None


OWN_VENDOR = "This vendor's conflict disclosure names you: another board member pays it."


def _refusal(actor, invoice, claim) -> str:
    if claim is None:
        # A board member the vendor's conflict disclosure names takes no
        # step on its invoices (D65; CodeRabbit sweep: also checks).
        from core import conflicts

        return OWN_VENDOR if conflicts.own_matter(actor, invoice) else ""
    from operations.reimbursements import payment_refusal

    return payment_refusal(actor, claim, may_take("check"))


def may_take(action: str):
    """Whether a login could print and record, clear or void a check."""
    from core.policy import can

    permission = "vendor_check.void" if action == "void" else "vendor_check.issue"
    return lambda user: can(user, permission)


def payables(actor=None) -> list[Payable]:
    """Approved invoices with money still to pay, oldest first. The items of
    one reimbursement request are one payable."""
    from operations.services import paid_cents

    out = []
    requests: dict[int, Payable] = {}
    for invoice in (
        Invoice.objects.filter(state="approved")
        .select_related("vendor")
        .order_by("due_date", "invoice_date", "id")
    ):
        remaining = invoice.amount_cents - paid_cents(invoice)
        if remaining <= 0:
            continue
        payee, mail_to, memo, claim = payee_for(invoice)
        request_id = claim.request_id if claim is not None else None
        if request_id in requests:
            _join(requests[request_id], invoice, remaining)
            continue
        refusal = _refusal(actor, invoice, claim) if actor is not None else ""
        if not refusal and claim is not None:
            # Asked for as a credit on their homeowner account (D-CLAIM-CREDIT).
            from operations.claim_credit import blocks_payout

            refusal = blocks_payout(claim)
        if not refusal:
            # D79: an unapproved or inactive vendor is never paid.
            from operations.services import payment_block_reason

            refusal = payment_block_reason(invoice) or ""
        out.append(
            Payable(
                invoice,
                remaining,
                payee,
                mail_to,
                memo,
                claim,
                refusal,
            )
        )
        if request_id:
            requests[request_id] = out[-1]
    return out


def _join(payable: Payable, invoice, cents: int) -> None:
    """The oldest invoice stands for the request, whatever their dates."""
    parts = sorted([*payable.parts, (invoice, cents)], key=lambda part: part[0].pk)
    payable.invoice, payable.more = parts[0][0], tuple(parts[1:])
    payable.remaining_cents += cents


def _selected(invoice_ids, actor) -> list[Payable]:
    wanted = {int(i) for i in invoice_ids or []}
    rows = [p for p in payables(actor) if p.invoice.pk in wanted]
    if not rows or len(rows) != len(wanted):
        raise VendorCheckError("Choose approved invoices that still have money to pay.")
    for p in rows:
        if p.refusal:
            from core import conflicts
            from operations.reimbursements import CO_OWNER_WORDS, own_claim

            if p.claim is not None:
                if own_claim(actor, p.claim) or p.refusal == CO_OWNER_WORDS:
                    conflicts.audit_refusal(actor, p.claim, area="vendor_check", action="check")
            elif p.refusal == OWN_VENDOR:
                conflicts.audit_refusal(actor, p.invoice, area="invoice", action="check")
            raise VendorCheckError(p.refusal)
    return rows


# --- Print and issue ------------------------------------------------------------------------

PRINTED = "vendor_check.printed"


def _printed_cents(invoice) -> int | None:
    """The amount on the newest check printed for this invoice since its last
    recorded check, or None (none printed: a check written by hand)."""
    from audit.models import AuditEvent

    prints = AuditEvent.objects.filter(action=PRINTED, metadata__invoice_id=invoice.pk)
    last = VendorCheck.objects.filter(invoice=invoice).order_by("-created_at").first()
    if last is not None:
        prints = prints.filter(occurred_at__gt=last.created_at)
    newest = prints.order_by("-occurred_at", "-pk").first()
    return int(newest.metadata["amount_cents"]) if newest is not None else None


def printed_unrecorded(invoice) -> bool:
    """A paper check for this invoice may be on its way: printed, not recorded yet."""
    return _printed_cents(invoice) is not None


def _refuse_changed_since_printing(rows) -> None:
    for p in rows:
        printed = _printed_cents(p.invoice)
        if printed is not None and printed != p.remaining_cents:
            raise VendorCheckError(
                f"The check printed for {p.memo} says {format_cents(printed)}, but "
                f"{format_cents(p.remaining_cents)} is left to pay now. Print a new check and "
                "destroy every one printed before it."
            )


def checks_pdf(invoice_ids, *, on: datetime.date, actor, request=None) -> bytes:
    """The checks for these invoices, one per page, for the check stock."""
    require(actor, "vendor_check.issue")
    rows = _selected(invoice_ids, actor)  # refused here, its audit record is kept
    with transaction.atomic():
        return _print(_held(rows, actor), on=on, actor=actor, request=request)


def _held(rows, actor) -> list[Payable]:
    """``rows`` read again, one person at a time for each invoice until the transaction
    ends: printing its check with the record of what the paper says, and issuing with the
    check of that (#522)."""
    lock(Invoice, *[invoice.pk for p in rows for invoice, _cents in p.parts])
    return _selected([p.invoice.pk for p in rows], actor)


def _lines(p: Payable) -> str:
    names = {str(invoice.category) for invoice, _cents in p.parts}
    return names.pop() if len(names) == 1 else f"{len(names)} expense lines"


def _print(rows, *, on: datetime.date, actor, request) -> bytes:
    from ledger.disbursements import check_page
    from ledger.models import CheckPrintSettings
    from ledger.signers import needs_two, two_signatures_rule

    settings = CheckPrintSettings.get()
    threshold, _cite = two_signatures_rule()
    pages = [
        check_page(
            settings,
            date=on,
            payee=p.payee,
            amount_cents=p.remaining_cents,
            memo=p.memo,
            address=p.mail_to,
            stub=f"{on.isoformat()} · {p.memo} · {_lines(p)}"[:110],
            two_signatures=needs_two(p.remaining_cents, threshold),
        )
        for p in rows
    ]
    with transaction.atomic():
        for p in rows:
            record_event(
                PRINTED,
                actor=actor,
                request=request,
                target=p.invoice,
                # What the paper check says: ``issue`` records that amount or none.
                metadata={
                    "count": len(rows),
                    "invoice_id": p.invoice.pk,
                    "amount_cents": p.remaining_cents,
                },
            )
    return pdf.render_positioned(pages, title="Checks")


def issue(
    invoice_ids,
    *,
    first_number: str,
    issued_on: datetime.date,
    signers=None,
    actor,
    request=None,
) -> list[VendorCheck]:
    """Record the checks written for these invoices, numbered from
    ``first_number`` in the order listed; each records the invoice payment.
    ``signers``: the people who signed (person ids from the bank signers
    register); two are required when a check is at or above the rule
    ``checks.two_signatures_cents`` (0.55.0, ``ledger.signers``)."""
    from ledger import signers as signer_rules
    from operations import services as ops

    require(actor, "vendor_check.issue")
    if issued_on > timezone.localdate():
        raise VendorCheckError("The date on the checks cannot be in the future.")
    rows = _selected(invoice_ids, actor)
    payees = {p.claim.claimant_id for p in rows if p.claim is not None and p.claim.claimant_id}
    try:
        choice = signer_rules.check_signers(
            [p.remaining_cents for p in rows], signers, payee_person_ids=payees
        )
    except signer_rules.SignerError as exc:
        raise VendorCheckError(str(exc)) from exc
    try:
        numbers = check_numbers.numbers_from(first_number, len(rows))
    except ValueError as exc:
        raise VendorCheckError(str(exc)) from exc
    out = []
    with transaction.atomic():
        now = _held(rows, actor)
        if [p.remaining_cents for p in now] != [p.remaining_cents for p in rows]:
            raise VendorCheckError("What is left to pay changed just now. Open the page again.")
        rows = now
        _refuse_changed_since_printing(rows)
        check_numbers.lock()
        taken = check_numbers.taken(numbers)
        if taken:
            raise VendorCheckError(f"Check number {sorted(taken)[0]} is already recorded.")
        for p, number in zip(rows, numbers, strict=True):
            if issued_on < max(invoice.invoice_date for invoice, _cents in p.parts):
                raise VendorCheckError(
                    f"The check for {p.memo} cannot be dated before the invoice."
                )
            try:
                payments = [
                    ops.record_payment(
                        invoice,
                        paid_on=issued_on,
                        method="check",
                        amount_cents=cents,
                        reference=number,
                        note=f"Check #{number}",
                        actor=actor,
                        request=request,
                        from_claim=True,
                    )
                    for invoice, cents in p.parts
                ]
            except ops.OperationsError as exc:
                raise VendorCheckError(str(exc)) from exc
            try:
                with transaction.atomic():
                    check = VendorCheck.objects.create(
                        invoice=p.invoice,
                        payment=payments[0],
                        number=number,
                        issued_on=issued_on,
                        amount_cents=p.remaining_cents,
                        payee_name=p.payee[:120],
                        mail_to=p.mail_to[:300],
                        memo=p.memo[:80],
                        issued_by=actor,
                    )
            except IntegrityError as exc:
                raise VendorCheckError(f"Check number {number} is already recorded.") from exc
            signer_rules.record("vendor", check, choice, actor=actor, request=request)
            record_event(
                "vendor_check.issued",
                actor=actor,
                request=request,
                target=p.invoice,
                metadata={
                    "check_id": check.pk,
                    "invoice_id": p.invoice.pk,
                    "payment_id": payments[0].pk,
                    "amount_cents": check.amount_cents,
                },
            )
            out.append(check)
            if p.claim is not None and p.claim.request_id:
                from operations import claim_requests

                req = p.claim.request
                claim_requests.record_payout(req, payments, actor=actor)
                claim_requests.tell(
                    req,
                    "paid",
                    f"{format_cents(check.amount_cents)} was paid by check #{number}.",
                )
            elif p.claim is not None:
                # 0.89.0: the claimant hears their claim was paid by check, as
                # a transfer tells them (sent after the commit, no bank details).
                from operations.reimbursements import tell_claimant

                tell_claimant(p.claim, "paid", check_number=number, paid_cents=check.amount_cents)
    return out


# --- Status, clear, void -------------------------------------------------------------------


def status(check: VendorCheck) -> str:
    """issued | cleared | voided. A check whose payment is on a reconciled bank
    statement, or matched to its bank line, is cleared even without its own
    cleared record; undoing the match makes it issued again."""
    event = VendorCheckEvent.objects.filter(check_record=check).last()  # voided after cleared
    if event is not None:
        return event.kind
    return VendorCheckEventKind.CLEARED if _paid_by_bank([check]) else "issued"


def _paid_by_bank(checks) -> set[int]:
    """The payments of ``checks`` on a reconciled statement or matched to a bank line."""
    from ledger.bankfeeds.matching import matched_ids
    from ledger.models import ReconciledItem

    ids = [c.payment_id for c in checks]
    if not ids:
        return set()
    reconciled = ReconciledItem.objects.filter(kind="payment", object_id__in=ids)
    return set(reconciled.values_list("object_id", flat=True)) | matched_ids("payment", ids)


def cleared_by_mistake(checks) -> set[int]:
    """The checks marked cleared by a press and by nothing else: no bank line, and no
    reconciled statement has them. Such a check can still be voided (#830, FL1): the
    press proves nothing, and the bill would stay paid for good."""
    pressed = {
        e.check_record_id
        for e in VendorCheckEvent.objects.filter(
            check_record__in=checks, kind=VendorCheckEventKind.CLEARED, bank_transaction=None
        )
    }
    voided = set(
        VendorCheckEvent.objects.filter(
            check_record__in=checks, kind=VendorCheckEventKind.VOIDED
        ).values_list("check_record_id", flat=True)
    )
    paid = _paid_by_bank(checks)
    return {c.pk for c in checks if c.pk in pressed - voided and c.payment_id not in paid}


def _voidable(check: VendorCheck) -> bool:
    return status(check) == "issued" or bool(cleared_by_mistake([check]))


def voided_payment_ids() -> set[int]:
    """The payments of voided checks (every item's, for a request's check) and what
    voiding wrote to take them back: neither waits for the bank. If the bank pays
    one after all, its line is for a person to look at."""
    from operations.models import RequestPayoutItem

    paid = set(
        VendorCheckEvent.objects.filter(kind=VendorCheckEventKind.VOIDED).values_list(
            "check_record__payment_id", flat=True
        )
    )
    payouts = RequestPayoutItem.objects.filter(payment_id__in=paid).values("payout_id")
    items = RequestPayoutItem.objects.filter(payout_id__in=payouts)
    paid |= set(items.values_list("payment_id", flat=True))
    written = InvoicePayment.objects.filter(pk__in=paid).values_list("invoice_id", "reference")
    back = InvoicePayment.objects.filter(
        method="check", amount_cents__lt=0, invoice_id__in={i for i, _ in written}
    ).values_list("pk", "invoice_id", "reference")
    return paid | {pk for pk, invoice_id, number in back if (invoice_id, number) in set(written)}


def cleared_by_hand(by: datetime.date) -> set[int]:
    """The payments (every item's) of checks marked cleared on or before ``by``."""
    from operations.models import RequestPayoutItem

    paid = set(
        VendorCheckEvent.objects.filter(kind=VendorCheckEventKind.CLEARED, on__lte=by)
        .exclude(check_record__events__kind=VendorCheckEventKind.VOIDED)
        .values_list("check_record__payment_id", flat=True)
    )
    payouts = RequestPayoutItem.objects.filter(payment_id__in=paid).values("payout_id")
    items = RequestPayoutItem.objects.filter(payout_id__in=payouts)
    return paid | set(items.values_list("payment_id", flat=True))


NOT_CLEARABLE = "Only an issued check can be marked cleared."
LINE_USED = "That bank line already cleared another check."
NOT_VOIDABLE = (
    "Only a check that has not cleared can be voided. One marked cleared by mistake can be, as "
    "long as no bank line or reconciled statement shows it was paid."
)


def _claim_refusal(actor, check: VendorCheck, action: str, request=None) -> None:
    from operations.reimbursements import claim_for_invoice, refuse_payment

    claim = claim_for_invoice(check.invoice)
    if claim is None:
        from core import conflicts

        conflicts.refuse(
            actor,
            check.invoice,
            area="invoice",
            action=action,
            request=request,
            error=VendorCheckError,
            message=OWN_VENDOR,
        )
    else:
        try:
            refuse_payment(actor, claim, action, request, may_take(action))
        except ValueError as exc:
            raise VendorCheckError(str(exc)) from exc


def _refused_own(actor, check: VendorCheck, action: str, request=None) -> None:
    """A step on a check that is no longer open: refused as an own matter first, so the
    attempt is in the audit log (#514). The sole board member's step is not taken, and so
    not recorded as approved alone."""
    from core import conflicts, sole_board
    from operations.reimbursements import claim_for_invoice, own_claim

    claim = claim_for_invoice(check.invoice)
    if claim is not None:  # not even the only board member (D-CLAIM-DUTIES)
        if own_claim(actor, claim):
            _claim_refusal(actor, check, action, request)
        return
    if sole_board.applies(actor):
        return
    if conflicts.own_matter(actor, check.invoice):
        _claim_refusal(actor, check, action, request)


def _event_date(on, check: VendorCheck, what: str) -> datetime.date:
    on = on or timezone.localdate()
    if on > timezone.localdate():
        raise VendorCheckError(f"The {what} date cannot be in the future.")
    if on < check.issued_on:
        raise VendorCheckError(f"The {what} date cannot be before the check was issued.")
    return on


def mark_cleared(check: VendorCheck, *, on=None, bank_transaction=None, actor, request=None):
    require(actor, "vendor_check.issue")
    day = on
    on = _event_date(on, check, "cleared")
    if bank_transaction is not None and bank_transaction.amount_cents != -check.amount_cents:
        raise VendorCheckError("That bank line is not this check's amount.")
    from ledger.bankfeeds import settle

    if bank_transaction is not None:
        # The same rules as an owner's refund check (ledger.disbursements).
        from ledger.bankfeeds import services as bank_services

        if bank_services.is_voided(bank_transaction.pk):
            raise VendorCheckError(bank_services.VOIDED_LINE)
        if bank_transaction.posted_on < check.issued_on:
            raise VendorCheckError("That bank line is from before the check was issued.")
        if check_numbers.bank_line_used(bank_transaction):
            raise VendorCheckError(LINE_USED)
        if settle.pays_bills(bank_transaction):
            raise VendorCheckError(settle.PAYS_BILL)
        if day is None:
            on = _event_date(bank_transaction.posted_on, check, "cleared")
    if status(check) != "issued":
        _refused_own(actor, check, "clear", request)
        raise VendorCheckError(NOT_CLEARABLE)
    # Last: a sole board member's step on their own matter is recorded here,
    # so a step refused above leaves no record (#456).
    _claim_refusal(actor, check, "clear", request)
    from ledger.bankfeeds import matching
    from ledger.models import AccountingSetup

    with transaction.atomic():
        # The matching lock first, as when a check is voided.
        AccountingSetup.objects.select_for_update().get(pk=AccountingSetup.get().pk)
        check_numbers.lock()
        if status(check) != "issued":
            raise VendorCheckError(NOT_CLEARABLE)
        if bank_transaction is not None:
            try:
                matching.refuse_taken(bank_transaction)
            except matching.BankFeedError as exc:
                raise VendorCheckError(str(exc)) from exc
            if check_numbers.bank_line_used(bank_transaction):
                raise VendorCheckError(LINE_USED)
            if settle.pays_bills(bank_transaction):
                raise VendorCheckError(settle.PAYS_BILL)
        event = VendorCheckEvent.objects.create(
            check_record=check,
            kind=VendorCheckEventKind.CLEARED,
            on=on,
            bank_transaction=bank_transaction,
            recorded_by=actor,
        )
    record_event(
        "vendor_check.cleared",
        actor=actor,
        request=request,
        target=check.invoice,
        metadata={
            "check_id": check.pk,
            "amount_cents": check.amount_cents,
            "bank_line": bank_transaction.pk if bank_transaction is not None else None,
        },
    )
    return event


def void_check(check: VendorCheck, *, reason: str, actor, request=None):
    """Void an uncleared check, or one marked cleared by mistake (board only):
    a negative payment reverses it and the invoice waits for payment again (a request's check:
    each item's)."""
    from operations.claim_requests import payments_with
    from operations.services import INVOICE

    require(actor, "vendor_check.void")
    reason = _clean(reason, 150)
    if not reason:
        raise VendorCheckError("Give the reason for voiding the check.")
    if not _voidable(check):
        _refused_own(actor, check, "void", request)
        raise VendorCheckError(NOT_VOIDABLE)
    _claim_refusal(actor, check, "void", request)  # last, as above
    today = timezone.localdate()
    from ledger.models import AccountingSetup

    with transaction.atomic():
        # The matching lock first: a bank line can't be matched to the check meanwhile.
        AccountingSetup.objects.select_for_update().get(pk=AccountingSetup.get().pk)
        check_numbers.lock()
        if not _voidable(check):
            raise VendorCheckError(NOT_VOIDABLE)
        reversals = [
            InvoicePayment.objects.create(
                invoice_id=paid.invoice_id,
                paid_on=today,
                method="check",
                reference=check.number,
                amount_cents=-paid.amount_cents,
                note=f"Check #{check.number} voided: {reason}"[:200],
                recorded_by=actor,
            )
            for paid in payments_with(check.payment)
        ]
        event = VendorCheckEvent.objects.create(
            check_record=check,
            kind=VendorCheckEventKind.VOIDED,
            on=today,
            reason=reason,
            reversal=reversals[0],
            recorded_by=actor,
        )
        for back in reversals:
            invoice = Invoice.objects.get(pk=back.invoice_id)
            if invoice.state == "paid":
                INVOICE.apply(
                    invoice, "payment_voided", actor=SYSTEM, note=f"Check #{check.number} voided"
                )
        _tell_voided(check, reason)  # kept with the void, or neither (#759)
    record_event(
        "vendor_check.voided",
        actor=actor,
        request=request,
        target=check.invoice,
        metadata={
            "check_id": check.pk,
            "amount_cents": check.amount_cents,
            "reversal_id": reversals[0].pk,
        },
    )
    return event


def _tell_voided(check: VendorCheck, reason: str) -> None:
    """The claimant may hold the check: they hear it is void and still owed."""
    from operations import claim_requests
    from operations.reimbursements import claim_for_invoice, tell_claimant

    claim = claim_for_invoice(check.invoice)
    if claim is None:
        return
    if claim.request_id:
        claim_requests.tell(
            claim.request,
            "check_voided",
            f"check #{check.number} of {format_cents(check.amount_cents)} was voided, so please "
            f"don't cash it. That amount is owed to you again. The reason: {reason}",
        )
    else:
        tell_claimant(
            claim,
            "check_voided",
            reason,
            check_number=check.number,
            paid_cents=check.amount_cents,
        )


# --- Register, reconciliation, bank feed ----------------------------------------------------


def register(limit: int = 300) -> list[dict]:
    events = {e.check_record_id: e for e in VendorCheckEvent.objects.all()}
    out = []
    checks = list(
        VendorCheck.objects.select_related("invoice__vendor", "invoice__category")[:limit]
    )
    paid = _paid_by_bank(checks)
    mistakes = cleared_by_mistake(checks)
    for check in checks:
        event = events.get(check.pk)
        settled = VendorCheckEventKind.CLEARED if check.payment_id in paid else "issued"
        out.append(
            {
                "check": check,
                "status": event.kind if event else settled,
                "event": event,
                "can_void": check.pk in mistakes or (event.kind if event else settled) == "issued",
                "refusal": "",
            }
        )
    return out


@dataclass(frozen=True)
class OutstandingCheck:
    """A vendor check as a cash-book payment, for bank reconciliation."""

    pk: int
    payment_id: int
    number: str
    issued_on: datetime.date
    amount_cents: int
    payee: str
    cleared_on: datetime.date | None


def outstanding_checks(
    as_of: datetime.date, since: datetime.date | None = None
) -> list[OutstandingCheck]:
    """Vendor checks issued through ``as_of`` (after ``since``), not voided by
    then and not paid by the bank (their ``InvoicePayment`` not on a statement
    nor matched to a bank line). For the Checks page; the books count
    vendor checks through their ``InvoicePayment`` (do not add these again)."""
    events = {e.check_record_id: e for e in VendorCheckEvent.objects.filter(on__lte=as_of)}
    rows = VendorCheck.objects.filter(issued_on__lte=as_of)
    if since is not None:
        rows = rows.filter(issued_on__gt=since)
    checks = list(rows.order_by("issued_on", "id"))
    paid = _paid_by_bank(checks)
    out = []
    for c in checks:
        event = events.get(c.pk)
        if c.payment_id in paid or (event and event.kind == "voided"):
            continue
        cleared = event.on if event and event.kind == "cleared" else None
        out.append(
            OutstandingCheck(
                c.pk, c.payment_id, c.number, c.issued_on, c.amount_cents, c.payee_name, cleared
            )
        )
    return out


def clearing_suggestions(checks) -> dict[int, object]:
    """For each issued check, an unmatched outgoing bank feed line of the same
    amount whose description carries the number (bank-feed hook, kind
    "check" as for disbursement checks)."""
    from core.scoping import system_access
    from ledger.bankfeeds.matching import unmatched_lines
    from ledger.disbursements import bank_line_fits

    open_checks = [c for c in checks if status(c) == "issued"]
    if not open_checks:
        return {}
    with system_access("bank feed for vendor checks"):
        lines = [line for line in unmatched_lines(limit=500) if line.amount_cents < 0]
    out, used = {}, set()
    for check in open_checks:
        for line in lines:
            if line.pk not in used and bank_line_fits(line, check):
                out[check.pk] = line
                used.add(line.pk)
                break
    return out
