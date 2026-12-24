"""Expense reimbursements (D77).

A board member or committee member who paid an association
expense out of pocket submits a claim: the amount, the date, who was paid,
the expense category, what it was for and the receipt (one or more files,
through the safe upload path with the malware scan, ``documents.attachments``).

* **Approval**: a board member other than the claimant (own matters, D65;
  the manager never approves money). Two board members at or over rule
  ``reimbursement.second_approval_cents`` (fixed on the claim when
  submitted). A claim is approved only while at least one receipt passes
  the scan rule (``documents.services.scan_allows_download``). Any approver
  may decline it with a reason; the claimant may withdraw it while it waits.
* **Books**: the final approval turns the claim into an ``Invoice`` in the
  claim's category, from the system payee "Expense reimbursements" (number
  ``R-<claim>``), already approved, with the claim's approvals copied as its
  ``InvoiceApproval`` rows. Paying it records an ``InvoicePayment``, so the
  journal books it to the category like any vendor payment; the 1099
  worksheet leaves it out. On the accrual basis the approved claim is the
  expense (or a prepaid cost spread over the months it covers) owed to the
  claimant under ``2150 Due to board and committee members`` until paid
  (D-ADVANCES): what a member is owed is not a vendor bill.
* **Startup costs** (D-ADVANCES, owner 2026-12-17): a claim marked as paid
  before the association had its own bank account. The same approval and
  books; ``owed_to_people`` lists what each person is still owed, so the
  board can pay them back once the account is open.
* **Paying** (D66): by check printed on the association's stock
  (``operations.vendor_checks``) or recorded as paid by bank transfer
  (``pay_by_transfer``, a short reference only, never bank numbers). The
  claimant never takes a step on their own payment, and a payment to a
  board member is processed by another board member, never the manager.
  Or credited to the claimant's homeowner account, when they ask for that
  (D-CLAIM-CREDIT, ``operations.claim_credit``).
"""

from __future__ import annotations

import datetime

from django.db import IntegrityError, transaction
from django.urls import reverse
from django.utils import timezone

import ledger.finance_gaps_audit  # noqa: F401  (registers the audit actions)
from audit.services import record_event
from core import conflicts
from core.locks import lock
from core.money import format_cents
from core.policy import BOARD, SYSTEM, can, require, roles_for
from core.scoping import system_access
from operations.models import (
    ApprovalDecision,
    Invoice,
    InvoiceApproval,
    ReimbursementClaim,
    ReimbursementDecision,
    ReimbursementDecisionKind,
    ReimbursementInvoice,
    Vendor,
)

SECOND_APPROVAL_RULE = "reimbursement.second_approval_cents"
PAYEE_NAME = "Expense reimbursements"
RECEIPT_LABEL = "Receipt"
MAX_CENTS = 10_000_000  # $100,000: anything above is a typing mistake


class ReimbursementError(ValueError):
    """A step the service refuses (shown on the page)."""


def _clean(text: str, limit: int) -> str:
    return " ".join((text or "").split())[:limit]


RULE = "reimbursement.approve"  # its approval rule (D181, core.approval_rules)


def approvals_needed(amount_cents: int) -> int:
    """Its approval rule (D181): by default one, two at or above the amount."""
    from core import approval_rules

    return approval_rules.approvals_needed(RULE, amount_cents)


# --- State -----------------------------------------------------------------------------


def _decisions(claim) -> list[ReimbursementDecision]:
    return list(ReimbursementDecision.objects.filter(claim=claim))


def invoice_for(claim) -> Invoice | None:
    link = ReimbursementInvoice.objects.filter(claim=claim).select_related("invoice").first()
    return link.invoice if link else None


def state(claim) -> dict:
    """status: awaiting, declined, withdrawn, approved (to pay), paid."""
    return _state(claim, _decisions(claim), lambda: invoice_for(claim), lambda i: _paid([i.pk]))


def states(claims) -> dict[int, dict]:
    """``state`` of many claims (claim id -> state) in three queries, not
    three per claim (My items, 0.54.0)."""
    claims = list(claims)
    ids = [c.pk for c in claims]
    decisions: dict[int, list] = {pk: [] for pk in ids}
    for d in ReimbursementDecision.objects.filter(claim_id__in=ids):
        decisions[d.claim_id].append(d)
    links = ReimbursementInvoice.objects.filter(claim_id__in=ids).select_related("invoice")
    if not links.ordered:
        links = links.order_by("pk")  # as invoice_for's .first()
    invoices: dict[int, Invoice] = {}
    for link in links:
        invoices.setdefault(link.claim_id, link.invoice)
    paid = _paid([i.pk for i in invoices.values()])
    return {
        c.pk: _state(
            c,
            decisions[c.pk],
            lambda c=c: invoices.get(c.pk),
            lambda _invoice: paid,
        )
        for c in claims
    }


def _paid(invoice_ids) -> dict[int, tuple[int, int]]:
    """Invoice id -> (paid back in all, the part credited to a homeowner account)."""
    from django.db.models import Q, Sum

    from operations.models import InvoicePayment, PaymentMethod

    return {
        row["invoice_id"]: (row["s"] or 0, row["credited"] or 0)
        for row in InvoicePayment.objects.filter(invoice_id__in=invoice_ids)
        .values("invoice_id")
        .annotate(
            s=Sum("amount_cents"),
            credited=Sum("amount_cents", filter=Q(method=PaymentMethod.CREDIT)),
        )
    }


def _state(claim, decisions, invoice_of, paid_of) -> dict:
    approvers = [d for d in decisions if d.decision == ReimbursementDecisionKind.APPROVE]
    out = {
        "have": len(approvers),
        "need": claim.required_approvals,
        "approvers": {d.by_id for d in approvers},
        "decisions": decisions,
        "invoice": None,
        "paid_cents": 0,
        "credited_cents": 0,
    }
    if any(d.decision == ReimbursementDecisionKind.WITHDRAW for d in decisions):
        return {**out, "status": "withdrawn"}
    if any(d.decision == ReimbursementDecisionKind.DECLINE for d in decisions):
        return {**out, "status": "declined"}
    invoice = invoice_of()
    if invoice is None:
        return {**out, "status": "awaiting"}
    paid, credited = paid_of(invoice).get(invoice.pk, (0, 0))
    return {
        **out,
        "invoice": invoice,
        "paid_cents": paid,
        "credited_cents": credited,
        "status": "paid" if paid >= claim.amount_cents else "approved",
    }


STATUS_LABELS = {
    "awaiting": "Waiting for approval",
    "declined": "Declined",
    "withdrawn": "Withdrawn",
    "approved": "Approved, to be paid",
    "paid": "Paid",
}
CREDITED_LABEL = "Credited to the homeowner account"
TO_CREDIT_LABEL = "Approved, to be credited"


def label(st: dict, to_credit: bool = False) -> str:
    """The claim's status in words: how it was paid back, when by credit alone.
    ``to_credit``: its claimant asked for a credit instead of being paid."""
    if st["status"] == "paid" and st["credited_cents"] >= st["paid_cents"]:
        return CREDITED_LABEL
    if to_credit and st["status"] == "approved":
        return TO_CREDIT_LABEL
    return STATUS_LABELS[st["status"]]


# --- Receipts ----------------------------------------------------------------------------


def receipts(claim):
    from documents.attachments import attachments_for

    return attachments_for(claim)


def has_clean_receipt(claim) -> bool:
    from documents.attachments import current_scan
    from documents.services import scan_allows_download

    return any(scan_allows_download(current_scan(a)) for a in receipts(claim))


# --- Submit, withdraw --------------------------------------------------------------------


def submit(
    *,
    amount_cents: int,
    spent_on: datetime.date,
    payee: str,
    category,
    description: str,
    files,
    actor,
    request=None,
    startup: bool = False,
    covers_from: datetime.date | None = None,
    covers_months: int | None = None,
) -> ReimbursementClaim:
    """Submit a claim with its receipt(s). Each file is checked and scanned
    on upload; a file the scanner flags is refused and nothing is kept."""
    from community.services import _refuse_read_only
    from documents.attachments import attach
    from documents.services import DocumentError

    require(actor, "reimbursement.submit")
    _refuse_read_only(actor)
    person_id = roles_for(actor).person_id
    if person_id is None:
        raise ReimbursementError("Only someone in the community register can claim.")
    payee = _clean(payee, 120)
    description = (description or "").strip()[:2000]
    if not payee or not description:
        raise ReimbursementError("Say who was paid and what the expense was for.")
    if not isinstance(amount_cents, int) or not 0 < amount_cents <= MAX_CENTS:
        raise ReimbursementError("Enter the amount paid, more than zero.")
    if spent_on > timezone.localdate():
        raise ReimbursementError("The expense date cannot be in the future.")
    if category is None or not category.active:
        raise ReimbursementError("Choose the expense category.")
    covers_from, covers_months = _period(covers_from, covers_months)
    files = [f for f in (files or []) if f]
    if not files:
        raise ReimbursementError("Attach the receipt (a PDF or a photo).")
    if len(files) > 5:
        raise ReimbursementError("Attach at most 5 files.")
    try:
        with transaction.atomic():
            claim = ReimbursementClaim.objects.create(
                claimant_id=person_id,
                submitted_by=actor,
                amount_cents=amount_cents,
                spent_on=spent_on,
                payee=payee,
                category=category,
                description=description,
                required_approvals=approvals_needed(amount_cents),
                startup=bool(startup),
                covers_from=covers_from,
                covers_months=covers_months,
            )
            for f in files:
                attach(claim, f, actor=actor, label=RECEIPT_LABEL, request=request)
    except DocumentError as exc:
        raise ReimbursementError(f"The receipt was not accepted: {exc}") from exc
    record_event(
        "reimbursement.submitted",
        actor=actor,
        request=request,
        target=claim,
        metadata={
            "claim_id": claim.pk,
            "amount_cents": amount_cents,
            "need": claim.required_approvals,
            "startup": claim.startup,
        },
    )
    return claim


def _period(covers_from, covers_months):
    """The period a cost covers (prepaid, D138), checked as on an invoice."""
    from operations.services import OperationsError, _books_details

    try:
        _fund, covers_from, covers_months = _books_details("operating", covers_from, covers_months)
    except OperationsError as exc:
        raise ReimbursementError(str(exc)) from exc
    return covers_from, covers_months


def withdraw(claim, *, actor, request=None) -> ReimbursementDecision:
    if claim.submitted_by_id != actor.pk:
        raise ReimbursementError("Only the person who submitted the claim can withdraw it.")
    with transaction.atomic():
        # Append-only: an advisory lock, never a row lock (core.locks).
        lock(ReimbursementClaim, claim.pk)
        claim = ReimbursementClaim.objects.unscoped("claim lock").get(pk=claim.pk)
        if state(claim)["status"] != "awaiting":
            raise ReimbursementError("Only a claim waiting for approval can be withdrawn.")
        row = ReimbursementDecision.objects.create(
            claim=claim,
            decision=ReimbursementDecisionKind.WITHDRAW,
            by=actor,
            amount_cents=claim.amount_cents,
        )
    record_event(
        "reimbursement.withdrawn",
        actor=actor,
        request=request,
        target=claim,
        metadata={"claim_id": claim.pk},
    )
    return row


# --- Approve, decline ---------------------------------------------------------------------


def own_claim(actor, claim) -> bool:
    """Whether ``actor`` is the claimant, or entered the claim for them. They
    never approve, decline, credit or pay it, at any setting (D-CLAIM-DUTIES,
    owner 2026-12-24): not in setup mode, and not as the only board member,
    whose claim waits for another one."""
    if actor is SYSTEM or actor is None:
        return False
    if claim.submitted_by_id == actor.pk:
        return True
    person_id = roles_for(actor).person_id  # read once per page, unlike conflicts.is_own
    return person_id is not None and person_id == claim.claimant_id


def own_claim_words(actor) -> str:
    from core import sole_board

    words = "This is your own claim: another board member approves and pays it."
    if sole_board.applies(actor):
        words += " It waits until the portal has a second board member."
    return words


def _refuse_own(actor, claim, action: str, request=None) -> None:
    if not own_claim(actor, claim):
        return
    conflicts.audit_refusal(actor, claim, area="reimbursement", action=action, request=request)
    raise ReimbursementError(own_claim_words(actor))


def _payee_vendor() -> Vendor:
    vendor = Vendor.objects.filter(name=PAYEE_NAME, services="reimbursements").first()
    if vendor is None:
        vendor = Vendor.objects.create(
            name=PAYEE_NAME,
            services="reimbursements",
            active=False,
            notes="System payee for expense reimbursements (D77). Not a 1099 vendor.",
        )
    return vendor


def approve(claim, *, note: str = "", actor, request=None) -> dict:
    """One approval; the last one needed turns the claim into an approved
    invoice ready to pay."""
    from core import approval_rules

    require(
        actor,
        "reimbursement.approve",
        matter=claim,
        second=bool(set(state(claim)["approvers"]) - {actor.pk}),
        request=request,
    )
    waiting_only = "Only a claim waiting for approval can be approved."
    if state(claim)["status"] != "awaiting":  # before any check that couldn't help (#556)
        raise ReimbursementError(waiting_only)
    _refuse_own(actor, claim, "approve", request)
    alone = approval_rules.fallback(RULE, actor, request, started_at=claim.created_at)
    if not has_clean_receipt(claim):
        raise ReimbursementError(
            "No receipt has passed the malware scan yet; approve once one has."
        )
    with transaction.atomic():
        # Append-only: an advisory lock, never a row lock (core.locks).
        lock(ReimbursementClaim, claim.pk)
        claim = ReimbursementClaim.objects.unscoped("claim lock").get(pk=claim.pk)
        st = state(claim)
        if st["status"] != "awaiting":
            raise ReimbursementError(waiting_only)
        if actor.pk in st["approvers"]:
            raise ReimbursementError(
                approval_rules.refusal(
                    RULE,
                    "You have already approved this claim; a different board member gives the "
                    "second approval.",
                )
            )
        try:
            with transaction.atomic():
                ReimbursementDecision.objects.create(
                    claim=claim,
                    decision=ReimbursementDecisionKind.APPROVE,
                    by=actor,
                    amount_cents=claim.amount_cents,
                    note=_clean(note, 500),
                )
        except IntegrityError as exc:
            raise ReimbursementError("You have already decided this claim.") from exc
        have = st["have"] + 1
        record_event(
            "reimbursement.approval_given",
            actor=actor,
            request=request,
            target=claim,
            metadata={"claim_id": claim.pk, "have": have, "need": claim.required_approvals},
        )
        if alone and have < claim.required_approvals:
            approval_rules.record_alone(
                RULE, actor, request, "reimbursement.approve", claim, basis=alone
            )
        if have >= claim.required_approvals or alone:
            invoice = Invoice.objects.create(
                vendor=_payee_vendor(),
                number=f"R-{claim.pk}",
                invoice_date=claim.spent_on,
                amount_cents=claim.amount_cents,
                description=f"Reimbursement claim #{claim.pk}: {claim.payee}"[:500],
                category=claim.category,
                covers_from=claim.covers_from,
                covers_months=claim.covers_months,
                state="approved",
                required_approvals=claim.required_approvals,
                entered_by=claim.submitted_by,
            )
            for d in ReimbursementDecision.objects.filter(
                claim=claim, decision=ReimbursementDecisionKind.APPROVE
            ):
                InvoiceApproval.objects.create(
                    invoice=invoice,
                    approver_id=d.by_id,
                    decision=ApprovalDecision.APPROVE,
                    amount_cents=claim.amount_cents,
                    note=f"Reimbursement claim #{claim.pk} approved",
                )
            ReimbursementInvoice.objects.create(claim=claim, invoice=invoice)
            # D138: the approved claim is in the accrual books from its date.
            from ledger import services as ledger_services

            ledger_services.accrue_invoice(invoice, actor=actor)
            record_event(
                "reimbursement.approved",
                actor=actor,
                request=request,
                target=claim,
                metadata={"claim_id": claim.pk, "invoice_id": invoice.pk},
            )
            tell_claimant(claim, "approved")
    return state(claim)


def decline(claim, *, note: str, actor, request=None) -> dict:
    require(actor, "reimbursement.approve", second=False)  # D170 (EXP-002)
    waiting_only = "Only a claim waiting for your decision can be declined."
    note = _clean(note, 500)
    if not note:
        raise ReimbursementError("Say why the claim is declined.")
    if state(claim)["status"] != "awaiting":  # before any check that couldn't help (#556)
        raise ReimbursementError(waiting_only)
    _refuse_own(actor, claim, "decline", request)
    with transaction.atomic():
        # Append-only: an advisory lock, never a row lock (core.locks).
        lock(ReimbursementClaim, claim.pk)
        claim = ReimbursementClaim.objects.unscoped("claim lock").get(pk=claim.pk)
        st = state(claim)
        if st["status"] != "awaiting" or actor.pk in st["approvers"]:
            raise ReimbursementError(waiting_only)
        ReimbursementDecision.objects.create(
            claim=claim,
            decision=ReimbursementDecisionKind.DECLINE,
            by=actor,
            amount_cents=claim.amount_cents,
            note=note,
        )
    record_event(
        "reimbursement.declined",
        actor=actor,
        request=request,
        target=claim,
        metadata={"claim_id": claim.pk},
    )
    tell_claimant(claim, "declined", note)
    return state(claim)


# --- Paying ----------------------------------------------------------------------------


def claim_for_invoice(invoice) -> ReimbursementClaim | None:
    link = ReimbursementInvoice.objects.filter(invoice=invoice).first()
    if link is None:
        return None
    with system_access("claim of an invoice"):
        return ReimbursementClaim.objects.select_related("claimant").get(pk=link.claim_id)


def _board_person_ids() -> set[int]:
    from community.models import BoardSeat
    from core import request_cache

    def read() -> set[int]:
        with system_access("board people"):
            return set(BoardSeat.objects.active().values_list("person_id", flat=True))

    return request_cache.remember("reimbursements.board_people", read)  # asked for every claim


def payment_refusal(actor, claim) -> str:
    """Why ``actor`` may not pay this claim ("" when they may): never one's
    own claim; a claim of a board member only by another board member,
    never the manager (D66)."""
    if actor is SYSTEM:
        return ""
    roles = roles_for(actor)
    if own_claim(actor, claim):
        return own_claim_words(actor)
    if claim.claimant_id in _board_person_ids() and BOARD not in roles.groups:
        return "This claim pays a board member; another board member processes it."
    return ""


def refuse_payment(actor, claim, action: str, request=None) -> None:
    reason = payment_refusal(actor, claim)
    if reason:
        if own_claim(actor, claim):
            conflicts.audit_refusal(
                actor, claim, area="reimbursement", action=action, request=request
            )
        raise ReimbursementError(reason)


def pay_by_transfer(claim, *, paid_on: datetime.date, reference: str, actor, request=None):
    """Record that the claim was paid by bank transfer (reference only)."""
    require(actor, "reimbursement.pay")
    refuse_payment(actor, claim, "pay", request)
    reference = _clean(reference, 40)
    if not reference:
        raise ReimbursementError("Give the transfer's reference (never an account number).")
    if paid_on > timezone.localdate():
        raise ReimbursementError("The payment date cannot be in the future.")
    with transaction.atomic():
        return _transfer(claim, paid_on, reference, actor, request)


def _transfer(claim, paid_on, reference, actor, request):
    from operations import claim_credit
    from operations import services as ops

    # Under the claim's lock, as when its claimant asks for a credit.
    lock(ReimbursementClaim, claim.pk)
    st = state(claim)
    if st["status"] != "approved":
        raise ReimbursementError("Only an approved, unpaid claim can be paid.")
    waits = claim_credit.blocks_payout(claim)
    if waits:
        raise ReimbursementError(waits)
    invoice = st["invoice"]
    try:
        payment = ops.record_payment(
            invoice,
            paid_on=paid_on,
            method="ach",
            amount_cents=claim.amount_cents - st["paid_cents"],
            reference=reference,
            note=f"Reimbursement claim #{claim.pk}",
            actor=actor,
            request=request,
            from_claim=True,
        )
    except ops.OperationsError as exc:
        raise ReimbursementError(str(exc)) from exc
    record_event(
        "reimbursement.paid_by_transfer",
        actor=actor,
        request=request,
        target=claim,
        metadata={
            "claim_id": claim.pk,
            "payment_id": payment.pk,
            "amount_cents": payment.amount_cents,
        },
    )
    tell_claimant(claim, "paid", paid_cents=payment.amount_cents)
    return payment


def tell_claimant(
    claim, what: str, note: str = "", *, check_number: str = "", paid_cents: int | None = None
) -> None:
    """0.88.0 (owner 2026-12-08, end-to-end hand-offs): the claimant learns
    their claim was approved (and waits to be paid), declined (with the
    reason) or paid. Sent after the step commits; nothing about bank details.
    0.89.0: a payment by check (``operations.vendor_checks.issue``) says so,
    with the check's number when one is recorded, and (security review B-12)
    the amount this payment carried (``paid_cents``: what was left to pay,
    after any earlier partial payment), never the claim's total as paid."""
    from django.conf import settings

    from comms.notify import send_now
    from community.models import Person
    from core.site_name import short_name

    with system_access("reimbursement: claimant email"):
        person = Person.objects.select_related("user").filter(pk=claim.claimant_id).first()
    user = person.user if person is not None else None
    if user is None or not user.is_active or not user.email:
        return
    amount = format_cents(claim.amount_cents)
    url = f"{settings.PORTAL_BASE_URL}{reverse('reimbursement_detail', args=[claim.pk])}"
    can_credit = ""
    if what == "approved":
        from operations import claim_credit

        if claim_credit.homes(claim):
            can_credit = (
                " If you would rather have it as a credit, open the claim and choose "
                f'"{claim_credit.option_words()}".'
            )
    lines = {
        "approved": f"Your reimbursement claim of {amount} was approved; it will be paid next."
        + can_credit,
        "declined": f"Your reimbursement claim of {amount} was declined. The reason: {note}",
        "paid": f"Your reimbursement claim of {amount} was paid.",
    }
    paid = format_cents(paid_cents) if paid_cents is not None else ""
    lines["credited"] = (
        f"{paid} of your reimbursement claim of {amount} is now a credit on your homeowner "
        "account, as you asked. You see it on My account."
    )
    lines["credit_undone"] = (
        f"The credit of {paid} for your reimbursement claim of {amount} was taken back from your "
        f"homeowner account. The claim is owed to you again. The reason: {note}"
    )
    if what == "paid" and check_number:
        lines["paid"] = (
            f"Your reimbursement claim of {amount} was paid by check #{check_number}"
            + (f" for {paid}." if paid else ".")
        )
    elif what == "paid" and paid and paid_cents != claim.amount_cents:
        lines["paid"] = f"Your reimbursement claim of {amount} was paid: {paid} by transfer."
    send_now(
        [user.email],
        subject=f"[{short_name()}] Reimbursement {what.replace('_', ' ')}"[:200],
        body=f"{lines[what]}\n\n{url}\n\n-- \n{settings.SITE_NAME}",
    )


def payee_and_address(claim) -> tuple[str, str]:
    """Who the check is made out to and where it is mailed: the claimant,
    at their postal address (``community.services.postal_address``)."""
    from community.services import postal_address

    with system_access("reimbursement payee"):
        person = claim.claimant
        address, _source = postal_address(person)
    return person.display_name, address


# --- Lists and My items -------------------------------------------------------------------


def owed_to_people(rows_: list[dict]) -> dict:
    """From ``rows``: approved claims not yet fully paid, added up per
    person, largest first; and the startup costs (claims marked as paid
    before the association had a bank account) in all, paid and still owed.
    What the association owes the board and committee members who paid for
    it (D-ADVANCES): 2150 on the accrual balance sheet."""
    people: dict[int, dict] = {}
    startup = {"claims": 0, "cents": 0, "paid_cents": 0, "owed_cents": 0, "waiting": 0}
    for r in rows_:
        claim, st = r["claim"], r["state"]
        owed = claim.amount_cents - st["paid_cents"] if st["status"] == "approved" else 0
        if claim.startup and st["status"] in ("awaiting", "approved", "paid"):
            startup["claims"] += 1
            startup["cents"] += claim.amount_cents
            startup["paid_cents"] += st["paid_cents"]
            startup["owed_cents"] += owed
            startup["waiting"] += st["status"] == "awaiting"
        if owed > 0:
            p = people.setdefault(
                claim.claimant_id,
                {"name": claim.claimant.display_name, "cents": 0, "claims": 0, "startup": 0},
            )
            p["cents"] += owed
            p["claims"] += 1
            p["startup"] += owed if claim.startup else 0
    owed_rows = sorted(people.values(), key=lambda p: (-p["cents"], p["name"]))
    return {
        "people": owed_rows,
        "total_cents": sum(p["cents"] for p in owed_rows),
        "startup": startup,
    }


def rows(queryset) -> list[dict]:
    claims = list(queryset.select_related("claimant", "category"))
    by_id = states(claims)
    return [{"claim": claim, "state": by_id[claim.pk]} for claim in claims]


def board_items(user) -> list:
    """Claims waiting for this board member's approval; approved claims this
    person may pay."""
    from core.my_items import Item

    items = []
    approver = can(user, "reimbursement.approve")
    payer = can(user, "reimbursement.pay")
    if not (approver or payer):
        return items
    with system_access("reimbursement items"):
        claims = list(ReimbursementClaim.objects.select_related("claimant")[:200])
        all_states = states(claims)
    from operations import claim_credit

    to_credit = claim_credit.waiting(
        [c for c in claims if all_states[c.pk]["status"] == "approved"] if payer else []
    )
    for claim in claims:
        if own_claim(user, claim):
            continue
        st = all_states[claim.pk]
        url = reverse("reimbursement_detail", args=[claim.pk])
        if st["status"] == "awaiting" and approver and user.pk not in st["approvers"]:
            items.append(
                Item(
                    "Finance overview",
                    f"Approve a reimbursement of {format_cents(claim.amount_cents)}",
                    f"{claim.payee} · {claim.spent_on:%B %-d}"
                    + (f" · {st['have']} of {st['need']} approvals" if st["need"] > 1 else ""),
                    url,
                    "warning",
                    nav="reimbursements",
                    decision=("reimbursement", claim.pk),
                )
            )
        elif claim.pk in to_credit:
            # Not the manager, nor an owner of the same home (D-CLAIM-CREDIT).
            if not claim_credit.refusal(user, claim, to_credit[claim.pk].account):
                left = claim.amount_cents - st["paid_cents"]
                items.append(
                    Item(
                        "Finance overview",
                        f"Credit an approved reimbursement of {format_cents(left)}",
                        "The claimant asked for it on their homeowner account.",
                        url,
                        "info",
                        nav="reimbursements",
                    )
                )
        elif st["status"] == "approved" and payer and not payment_refusal(user, claim):
            items.append(
                Item(
                    "Finance overview",
                    f"Pay an approved reimbursement of {format_cents(claim.amount_cents)}",
                    "By check from Checks, or record a bank transfer.",
                    url,
                    "info",
                    nav="reimbursements",
                )
            )
    return items


def claimant_items(user) -> list:
    """The claimant's own claims that are waiting or approved but unpaid."""
    from core.my_items import Item

    person_id = roles_for(user).person_id
    if person_id is None or not can(user, "reimbursement.submit"):
        return []
    items = []
    claims = list(ReimbursementClaim.objects.for_user(user).filter(claimant_id=person_id)[:50])
    all_states = states(claims)
    from operations import claim_credit

    to_credit = claim_credit.waiting(
        [c for c in claims if all_states[c.pk]["status"] == "approved"]
    )
    for claim in claims:
        st = all_states[claim.pk]
        if st["status"] not in ("awaiting", "approved"):
            continue
        items.append(
            Item(
                "My home",
                f"Your reimbursement of {format_cents(claim.amount_cents)}: "
                + label(st, claim.pk in to_credit).lower(),
                f"{claim.payee} · {claim.spent_on:%B %-d}",
                reverse("reimbursement_detail", args=[claim.pk]),
                "info",
                # No menu entry since 0.43.0 (D95): counted in My items only.
                nav="",
            )
        )
    return items
