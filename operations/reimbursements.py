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
* **Several items** on one request (D-CLAIM-ITEMS): each is a claim here, but
  every step is taken on the request (``operations.claim_requests``), which
  passes ``whole=True``; a step on one item alone is refused.
* **The expense line** (D-EXPENSE-LINE): whoever approves may put a claim on
  another line before anyone approved it (``change_line``); ``line_of`` is the
  line it is on now.
"""

from __future__ import annotations

import datetime

from django.db import IntegrityError, transaction
from django.urls import reverse
from django.utils import timezone

import ledger.finance_gaps_audit  # noqa: F401  (registers the audit actions)
from audit.services import record_event
from core import conflicts
from core.leftover_files import removed_on_failure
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


def submit(*, actor, request=None, startup: bool = False, **item) -> ReimbursementClaim:
    """Submit a claim with its receipt(s): ``item`` as in ``checked_item``.
    Each file is checked and scanned on upload; a file the scanner flags is
    refused and nothing is kept."""
    from documents.services import DocumentError

    person_id = claimant_of(actor)
    fields, files = checked_item(**item)
    try:
        with removed_on_failure() as written, transaction.atomic():
            transaction.on_commit(written.clear)
            claim = create(
                fields,
                files,
                need=approvals_needed(fields["amount_cents"]),
                person_id=person_id,
                startup=startup,
                actor=actor,
                request=request,
                written=written,
            )
    except DocumentError as exc:
        raise ReimbursementError(f"The receipt was not accepted: {exc}") from exc
    submitted(claim, actor, request)
    return claim


def claimant_of(actor) -> int:
    """The person who claims, when ``actor`` may."""
    from community.services import _refuse_read_only

    require(actor, "reimbursement.submit")
    _refuse_read_only(actor)
    person_id = roles_for(actor).person_id
    if person_id is None:
        raise ReimbursementError("Only someone in the community register can claim.")
    return person_id


def checked_item(
    *,
    amount_cents: int,
    spent_on: datetime.date,
    payee: str,
    category,
    description: str,
    files,
    covers_from: datetime.date | None = None,
    covers_months: int | None = None,
) -> tuple[dict, list]:
    """The claim's own fields and its receipts, or ``ReimbursementError``."""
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
    fields = {
        "amount_cents": amount_cents,
        "spent_on": spent_on,
        "payee": payee,
        "category": category,
        "description": description,
        "covers_from": covers_from,
        "covers_months": covers_months,
    }
    return fields, files


def create(
    fields, files, *, need, person_id, startup, actor, request=None, of=None, written: list
) -> ReimbursementClaim:
    """The claim and its receipts, in the caller's transaction. ``need``:
    the approvals its amount, or its whole request's (``of``), calls for.
    ``written``: gets each stored file, removed when the transaction fails."""
    from documents.attachments import attach

    claim = ReimbursementClaim.objects.create(
        claimant_id=person_id,
        submitted_by=actor,
        required_approvals=need,
        startup=bool(startup),
        request=of,
        **fields,
    )
    for f in files:
        kept = attach(claim, f, actor=actor, label=RECEIPT_LABEL, request=request)
        written.append(kept.file)
    return claim


def submitted(claim, actor, request) -> None:
    record_event(
        "reimbursement.submitted",
        actor=actor,
        request=request,
        target=claim,
        metadata={
            "claim_id": claim.pk,
            "amount_cents": claim.amount_cents,
            "need": claim.required_approvals,
            "startup": claim.startup,
            **({"reimbursement_request_id": claim.request_id} if claim.request_id else {}),
        },
    )


def refuse_item(claim, whole: bool) -> None:
    """One item of a request takes no step alone (D-CLAIM-ITEMS)."""
    if claim.request_id and not whole:
        raise ReimbursementError(
            "This is one item of a request with several: open the request and take the step there."
        )


def _period(covers_from, covers_months):
    """The period a cost covers (prepaid, D138), checked as on an invoice."""
    from operations.services import OperationsError, _books_details

    try:
        _fund, covers_from, covers_months = _books_details("operating", covers_from, covers_months)
    except OperationsError as exc:
        raise ReimbursementError(str(exc)) from exc
    return covers_from, covers_months


def may_withdraw(actor, submitted) -> bool:
    """``submitted``: a claim or a whole request. Its submitter, but not once
    their login is a former owner's, which is read-only."""
    from core.policy import FORMER_OWNER

    return submitted.submitted_by_id == actor.pk and roles_for(actor).groups != {FORMER_OWNER}


def refuse_withdrawal(actor, submitted) -> None:
    from community.services import _refuse_read_only

    if submitted.submitted_by_id != actor.pk:
        raise ReimbursementError("Only the person who submitted the claim can withdraw it.")
    _refuse_read_only(actor)


def withdraw(claim, *, actor, request=None, whole: bool = False) -> ReimbursementDecision:
    refuse_item(claim, whole)
    refuse_withdrawal(actor, claim)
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


CO_OWNER_WORDS = (
    "You own a home together with the claimant: another board member decides and pays this claim."
)


def _co_owners(actor) -> set[int]:
    """The people on a deed today together with ``actor``."""
    from community.models import Ownership
    from core import request_cache

    person_id = None if actor is SYSTEM or actor is None else roles_for(actor).person_id
    if person_id is None:
        return set()

    def read() -> set[int]:
        with system_access("reimbursements: co-owners of a home"):
            deeds = Ownership.objects.active()
            homes = deeds.filter(person_id=person_id).values("lot_id")  # one read, not two
            people = deeds.filter(lot_id__in=homes).values_list("person_id", flat=True)
            return set(people) - {person_id}

    return request_cache.remember(f"reimbursements.co_owners:{person_id}", read)


def _may_decide(claim, *, approving: bool = True):
    """Whether a login could decide the claim now, judged as the step itself is:
    nobody decides twice, and declining is never open as a second approval is."""
    decisions = ReimbursementDecision.objects.filter(
        **({"claim__request_id": claim.request_id} if claim.request_id else {"claim": claim})
    )
    with system_access("reimbursements: who has decided"):
        by = list(decisions.values_list("by_id", "decision"))
    decided = {user_id for user_id, _ in by}
    second = approving and any(kind == ReimbursementDecisionKind.APPROVE for _, kind in by)

    def may(user) -> bool:
        return user.pk not in decided and can(
            user, RULE, matter=claim, since=claim.created_at, second=second
        )

    return may


def _may_pay(user) -> bool:
    return can(user, "reimbursement.pay")


def _another_can(claim, may) -> bool:
    """Whether a board member who neither made the claim nor owns a home with the
    claimant can take the step: an active login with a second factor that ``may``."""
    from community.models import Person
    from core.policy_mfa import people_with_mfa

    people = _board_person_ids()
    mfa = people_with_mfa()
    if mfa is not None:
        people = people & mfa
    with system_access("reimbursements: who else can decide"):
        seated = list(
            Person.objects.filter(pk__in=people, user__is_active=True).select_related("user")
        )
    return any(
        not own_claim(p.user, claim) and claim.claimant_id not in _co_owners(p.user) and may(p.user)
        for p in seated
    )


def is_co_owner(actor, claim) -> bool:
    return claim.claimant_id in _co_owners(actor)


def co_owner_waits(actor, claim, may=None) -> bool:
    """Whether ``actor`` owns a home together with the claimant, and another
    board member can take the step instead (D-CLAIM-DUTIES, 2026-12-25). With
    nobody else, they take it. ``may``: whether a login could take this very
    step, judged as the step judges it (approving, when left out)."""
    return is_co_owner(actor, claim) and _another_can(claim, may or _may_decide(claim))


def may_decline(actor, claim) -> bool:
    """For the page: whether ``actor`` may decline the claim, also when its approval waits
    for another member (a first approver can't be the one who declines)."""
    may = _may_decide(claim, approving=False)
    return may(actor) and not co_owner_waits(actor, claim, may)


def _refuse_own(actor, claim, action: str, request=None, *, whole: bool = False) -> None:
    """``whole``: one item of a request; who else could decide it was judged for
    the request, before this decision's first item was recorded."""
    if own_claim(actor, claim):
        words = own_claim_words(actor)
    elif not whole and co_owner_waits(
        actor, claim, _may_decide(claim, approving=action == "approve")
    ):
        words = CO_OWNER_WORDS
    else:
        return
    conflicts.audit_refusal(actor, claim, area="reimbursement", action=action, request=request)
    raise ReimbursementError(words)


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


def line_of(claim):
    """The expense line the claim is on now (D-EXPENSE-LINE)."""
    return lines_of([claim])[claim.pk]


def lines_of(claims) -> dict:
    """Claim id -> its expense line now: the approver's last change, or the
    line it was submitted on."""
    from operations.models import ExpenseLineChange

    out = {c.pk: c.category for c in claims}
    for change in (
        ExpenseLineChange.objects.filter(claim_id__in=list(out))
        .select_related("now")
        .order_by("pk")
    ):
        out[change.claim_id] = change.now
    return out


def budget_of(claim, line=None, memo: dict | None = None, *, cents: int | None = None) -> dict:
    """The budget of the claim's expense line with this claim, as an invoice's
    (``spending.budget_view``), and ``warning`` when it goes over. ``cents``:
    what its request puts on the line together, more than this claim."""
    from operations import spending

    line = line or line_of(claim)
    view = spending.budget_view(
        Invoice(
            category=line, invoice_date=claim.spent_on, amount_cents=cents or claim.amount_cents
        ),
        memo,
    )
    warning = ""
    if view["found"] and view["over"]:
        what = "these items together take" if cents else "this takes"
        warning = (
            f"Over budget: {what} {', '.join(view['lines'])} "
            f"{format_cents(view['over_by_cents'])} over its FY{view['fiscal_year']} budget."
        )
    return {**view, "warning": warning}


def change_line(claim, category_id, *, actor, request=None):
    """Whoever approves puts the claim on another expense line first; the
    budget is then judged on that line. Not once someone approved it: an
    approval is given for the line it saw. Never the claimant."""
    from operations import expense_lines

    require(
        actor,
        "reimbursement.approve",
        matter=claim,
        since=claim.created_at,
        second=False,  # always before the first approval
        request=request,
    )
    _refuse_own(actor, claim, "line", request)
    with transaction.atomic():
        lock(ReimbursementClaim, claim.pk)
        st = state(claim)
        if st["status"] != "awaiting":
            raise ReimbursementError("Only the line of a claim waiting for approval can change.")
        if st["have"]:
            raise ReimbursementError(
                "A board member has already approved this claim on its expense line. To change the "
                "line, decline the claim and ask the claimant to send it again."
            )
        was = line_of(claim)
        now = expense_lines.check(category_id, was.pk, error=ReimbursementError)
        return expense_lines.record(was=was, now=now, claim=claim, actor=actor, request=request)


def approve(
    claim,
    *,
    note: str = "",
    category_id: int | None = None,
    actor,
    request=None,
    whole: bool = False,
) -> dict:
    """One approval; the last one needed turns the claim into an approved
    invoice ready to pay. ``category_id``: the expense line the page showed."""
    from core import approval_rules

    refuse_item(claim, whole)
    require(
        actor,
        "reimbursement.approve",
        matter=claim,
        since=claim.created_at,
        second=bool(set(state(claim)["approvers"]) - {actor.pk}),
        request=request,
    )
    waiting_only = "Only a claim waiting for approval can be approved."
    if state(claim)["status"] != "awaiting":  # before any check that couldn't help (#556)
        raise ReimbursementError(waiting_only)
    _refuse_own(actor, claim, "approve", request, whole=whole)
    alone = approval_rules.fallback(RULE, actor, request, started_at=claim.created_at)
    if not has_clean_receipt(claim):
        raise ReimbursementError(
            "No receipt has passed the malware scan yet; approve once one has."
        )
    warning = budget_of(claim)["warning"]
    if warning and not note.strip():
        raise ReimbursementError(f"{warning} Add a note saying why you approve it anyway.")
    with transaction.atomic():
        # Append-only: an advisory lock, never a row lock (core.locks).
        lock(ReimbursementClaim, claim.pk)
        claim = ReimbursementClaim.objects.unscoped("claim lock").get(pk=claim.pk)
        st = state(claim)
        if st["status"] != "awaiting":
            raise ReimbursementError(waiting_only)
        line = line_of(claim)
        if category_id is not None and line.pk != category_id:
            raise ReimbursementError(
                "Its expense line was changed meanwhile. Check the budget again, then approve."
            )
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
                number=f"Reimbursement claim #{claim.pk}",
                invoice_date=claim.spent_on,
                amount_cents=claim.amount_cents,
                description=f"Reimbursement claim #{claim.pk}: {claim.payee}"[:500],
                category=line,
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


def decline(claim, *, note: str, actor, request=None, whole: bool = False) -> dict:
    refuse_item(claim, whole)
    require(
        actor,
        "reimbursement.approve",
        matter=claim,
        since=claim.created_at,
        second=False,  # D170 (EXP-002)
        request=request,
    )
    waiting_only = "Only a claim waiting for your decision can be declined."
    note = _clean(note, 500)
    if not note:
        raise ReimbursementError("Say why the claim is declined.")
    if state(claim)["status"] != "awaiting":  # before any check that couldn't help (#556)
        raise ReimbursementError(waiting_only)
    _refuse_own(actor, claim, "decline", request, whole=whole)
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


def payment_refusal(actor, claim, may=_may_pay) -> str:
    """Why ``actor`` may not pay this claim ("" when they may): never one's
    own claim; a claim of a board member only by another board member,
    never the manager (D66); a co-owner's only when no other board member
    ``may`` take the step (``co_owner_waits``; None: judged already)."""
    if actor is SYSTEM:
        return ""
    roles = roles_for(actor)
    if own_claim(actor, claim):
        return own_claim_words(actor)
    if claim.claimant_id in _board_person_ids() and BOARD not in roles.groups:
        return "This claim pays a board member; another board member processes it."
    if may is not None and co_owner_waits(actor, claim, may):
        return CO_OWNER_WORDS
    return ""


def refuse_payment(actor, claim, action: str, request=None, may=_may_pay) -> None:
    reason = payment_refusal(actor, claim, may)
    if reason:
        if own_claim(actor, claim) or reason == CO_OWNER_WORDS:
            conflicts.audit_refusal(
                actor, claim, area="reimbursement", action=action, request=request
            )
        raise ReimbursementError(reason)


PRINTED = (
    "A check was printed for this claim, so a bank transfer could pay it twice. If the check was "
    "destroyed, a board member records it on Checks and voids it there; then the transfer can be "
    "recorded."
)


def transfer_waits(st: dict) -> str:
    """Why the page offers no bank transfer: a printed check may be on its way."""
    from operations import vendor_checks

    if st["status"] != "approved" or st["invoice"] is None:
        return ""
    return PRINTED if vendor_checks.printed_unrecorded(st["invoice"]) else ""


def pay_by_transfer(claim, *, paid_on: datetime.date, reference: str, actor, request=None):
    """Record that the claim was paid by bank transfer (reference only)."""
    refuse_item(claim, False)
    reference = check_transfer(claim, paid_on, reference, actor, request)
    with transaction.atomic():
        return _transfer(claim, paid_on, reference, actor, request)


def check_transfer(claim, paid_on, reference: str, actor, request) -> str:
    require(actor, "reimbursement.pay")
    refuse_payment(actor, claim, "pay", request)
    reference = _clean(reference, 40)
    if not reference:
        raise ReimbursementError("Give the transfer's reference (never an account number).")
    if paid_on > timezone.localdate():
        raise ReimbursementError("The payment date cannot be in the future.")
    return reference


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
    claim_credit.refuse_printed(invoice, PRINTED)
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
    after any earlier partial payment), never the claim's total as paid. An
    item of a request with several is told of with its request."""
    if claim.request_id:
        return
    amount = format_cents(claim.amount_cents)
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
        + line_words(claim)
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
    lines["check_voided"] = (
        f"Check #{check_number} of {paid} for your reimbursement claim of {amount} was voided, so "
        f"please don't cash it. The claim is owed to you again. The reason: {note}"
    )
    if what == "paid" and check_number:
        lines["paid"] = (
            f"Your reimbursement claim of {amount} was paid by check #{check_number}"
            + (f" for {paid}." if paid else ".")
        )
    elif what == "paid" and paid and paid_cents != claim.amount_cents:
        lines["paid"] = f"Your reimbursement claim of {amount} was paid: {paid} by transfer."
    mail_claimant(
        claim.claimant_id, what, lines[what], reverse("reimbursement_detail", args=[claim.pk])
    )


def line_words(claim) -> str:
    """The approver changed its expense line: the claimant is told which."""
    from operations import expense_lines

    changes = expense_lines.changes(claim=claim)
    if not changes or changes[0].was_id == changes[-1].now_id:  # none, or moved back
        return ""
    return (
        f" The board member who approves it moved it from {changes[0].was.name} to "
        f"{changes[-1].now.name}; the amount is the same."
    )


def mail_claimant(person_id: int, what: str, text: str, path: str) -> None:
    from django.conf import settings

    from comms.notify import send_now
    from community.models import Person
    from core.site_name import short_name

    with system_access("reimbursement: claimant email"):
        person = Person.objects.select_related("user").filter(pk=person_id).first()
    user = person.user if person is not None else None
    if user is None or not user.is_active or not user.email:
        return
    send_now(
        [user.email],
        subject=f"[{short_name()}] Reimbursement {what.replace('_', ' ')}"[:200],
        body=f"{text}\n\n{settings.PORTAL_BASE_URL}{path}\n\n-- \n{settings.SITE_NAME}",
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
    lines = lines_of(claims)
    return [{"claim": claim, "state": by_id[claim.pk], "line": lines[claim.pk]} for claim in claims]


def _whole(queryset, newest: int) -> list:
    """The newest claims, with every item of a request that has one of them."""
    claims = list(queryset[:newest])
    requests = {c.request_id for c in claims if c.request_id}
    if requests:
        rest = queryset.filter(request_id__in=requests)
        claims += rest.exclude(pk__in=[c.pk for c in claims])
    return claims


def units(claims, all_states: dict) -> list[dict]:
    """What a list shows as one: a claim, or a request with its items
    (D-CLAIM-ITEMS), in the order of ``claims``."""
    from operations import claim_requests

    grouped: dict = {}
    for claim in claims:
        grouped.setdefault(claim.request_id or f"claim {claim.pk}", []).append(claim)
    out = []
    for members in grouped.values():
        members = sorted(members, key=lambda c: c.pk)
        first = members[0]
        st = all_states[first.pk]
        unit = {
            "claim": first,
            "claims": members,
            "amount_cents": first.amount_cents,
            "state": {**st, "owed_cents": first.amount_cents - st["paid_cents"]},
            "what": f"{first.payee} · {first.spent_on:%B %-d}",
            "url": reverse("reimbursement_detail", args=[first.pk]),
        }
        if first.request_id:
            together = claim_requests.together(members, all_states)
            unit.update(
                # What the status is about: never the items declined beside it.
                amount_cents=sum(
                    c.amount_cents
                    for c in members
                    if all_states[c.pk]["status"] == together["status"]
                    or (together["status"], all_states[c.pk]["status"]) == ("approved", "paid")
                ),
                asked_cents=sum(c.amount_cents for c in members),
                state=together,
                what=claim_requests.title(members),
                url=reverse("reimbursement_request", args=[first.request_id]),
            )
        out.append(unit)
    return out


def _asked_credit(unit: dict, to_credit: dict):
    """The credit its claimant waits for, or None."""
    return next((to_credit[c.pk] for c in unit["claims"] if c.pk in to_credit), None)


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
        claims = _whole(ReimbursementClaim.objects.select_related("claimant"), 200)
        all_states = states(claims)
    from operations import claim_credit

    to_credit = claim_credit.waiting(
        [c for c in claims if all_states[c.pk]["status"] == "approved"] if payer else []
    )
    lines = lines_of([c for c in claims if all_states[c.pk]["status"] == "awaiting"])
    for unit in units(claims, all_states):
        claim, st, url = unit["claim"], unit["state"], unit["url"]
        if own_claim(user, claim):
            continue
        asked = _asked_credit(unit, to_credit)
        if st["status"] == "awaiting" and approver and user.pk not in st["approvers"]:
            if co_owner_waits(user, claim):
                continue
            items.append(
                Item(
                    "Finance overview",
                    f"Approve a reimbursement of {format_cents(unit['amount_cents'])}",
                    unit["what"]
                    + ("" if claim.request_id else f" · {lines[claim.pk]}")
                    + (f" · {st['have']} of {st['need']} approvals" if st["need"] > 1 else ""),
                    url,
                    "warning",
                    nav="reimbursements",
                    # Several items are decided on the request, one by one.
                    decision=() if claim.request_id else ("reimbursement", claim.pk),
                    seen="" if claim.request_id else str(lines[claim.pk].pk),
                )
            )
        elif asked is not None:
            # Not the manager, nor an owner of the same home (D-CLAIM-CREDIT).
            if not claim_credit.refusal(user, claim, asked.account, asked.created_at):
                items.append(
                    Item(
                        "Finance overview",
                        f"Credit an approved reimbursement of {format_cents(st['owed_cents'])}",
                        "The claimant asked for it on their homeowner account.",
                        url,
                        "info",
                        nav="reimbursements",
                    )
                )
        elif st["status"] == "approved" and payer and not payment_refusal(user, claim):
            cents = st["owed_cents"] if claim.request_id else claim.amount_cents
            items.append(
                Item(
                    "Finance overview",
                    f"Pay an approved reimbursement of {format_cents(cents)}",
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
    claims = _whole(ReimbursementClaim.objects.for_user(user).filter(claimant_id=person_id), 50)
    all_states = states(claims)
    from operations import claim_credit

    to_credit = claim_credit.waiting(
        [c for c in claims if all_states[c.pk]["status"] == "approved"]
    )
    for unit in units(claims, all_states):
        if unit["state"]["status"] not in ("awaiting", "approved"):
            continue
        items.append(
            Item(
                "My home",
                f"Your reimbursement of {format_cents(unit['amount_cents'])}: "
                + label(unit["state"], _asked_credit(unit, to_credit) is not None).lower(),
                unit["what"],
                unit["url"],
                "info",
                # No menu entry since 0.43.0 (D95): counted in My items only.
                nav="",
            )
        )
    return items
