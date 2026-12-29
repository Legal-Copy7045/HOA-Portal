from __future__ import annotations

from django.utils import timezone

from audit.services import record_event
from core import conflicts
from core.policy import can, require
from operations.models import BoardTask, TaskStatus


class OperationsError(ValueError):
    pass


def create_task(
    *, title: str, description: str = "", assignee=None, due_date=None, actor, request=None
) -> BoardTask:
    require(actor, "task.manage")
    if not title.strip():
        raise OperationsError("A task needs a title.")
    task = BoardTask.objects.unscoped("create task: board tasks").create(
        title=title.strip()[:200],
        description=description,
        assignee=assignee,
        due_date=due_date,
        created_by=actor,
    )
    record_event("task.created", actor=actor, request=request, target=task)
    return task


def close_task(task: BoardTask, *, status: str, actor, request=None) -> BoardTask:
    require(actor, "task.manage")
    if status not in (TaskStatus.DONE, TaskStatus.DROPPED) or task.status != TaskStatus.OPEN:
        raise OperationsError("Only open tasks can be closed.")
    task.status, task.closed_at = status, timezone.now()
    task.save(update_fields=["status", "closed_at"])
    record_event(
        "task.closed", actor=actor, request=request, target=task, metadata={"status": status}
    )
    return task


# --- Vendors, work orders, invoices ------------------------------------------------------

import re  # noqa: E402

from django.db import IntegrityError, transaction  # noqa: E402
from django.db.models import Sum  # noqa: E402

from core.policy import SYSTEM  # noqa: E402
from core.workflow import (  # noqa: E402
    NotForYou,
    Stages,
    Transition,
    Workflow,
    WorkflowError,
    outcome,
    stage,
    you_or,
)
from operations.models import (  # noqa: E402
    ApprovalDecision,
    ExpenseCategory,
    Invoice,
    InvoiceApproval,
    InvoicePayment,
    PaymentMethod,
    SpendAuthorization,
    Vendor,
    WorkOrder,
)

PAYEE_FIELDS = ("name", "address", "email")


def save_vendor(*, vendor=None, actor, request=None, **fields) -> Vendor:
    require(actor, "vendor.manage")
    if not (fields.get("name") or "").strip():
        raise OperationsError("A vendor needs a name.")
    if fields.get("phone"):
        from core import phones

        try:
            fields["phone"] = phones.normalize(fields["phone"])
        except phones.PhoneError as exc:
            raise OperationsError(str(exc)) from exc
    vendor = vendor or Vendor()
    # D106: a change to where money goes (name, address, email) is marked in
    # the audit event, so the anomaly checks can flag a payment soon after.
    before = {k: getattr(vendor, k) for k in PAYEE_FIELDS} if vendor.pk else None
    for key, value in fields.items():
        setattr(vendor, key, value)
    changed = before is not None and any(
        (before[k] or "").strip() != (getattr(vendor, k) or "").strip() for k in PAYEE_FIELDS
    )
    with transaction.atomic():  # never a new address without its record
        vendor.save()
        record_event(
            "vendor.saved",
            actor=None if actor is SYSTEM else actor,
            request=request,
            target=vendor,
            metadata={"payee_changed": changed},
        )
    return vendor


def save_category(*, code: str, name: str, actor, request=None) -> ExpenseCategory:
    require(actor, "budget.manage")
    if not code.strip() or not name.strip():
        raise OperationsError("A category needs a code and a name.")
    code, name = code.strip()[:20], name.strip()[:120]
    from ledger import services as ledger_services

    # One chart of accounts (0.54.0): a code another account already has is
    # refused here, so no path makes two accounts with one number.
    problem = ledger_services.chart_claim(
        f"{code} {name}", kind="expense", actor=actor, request=request
    )
    if problem:
        raise OperationsError(problem)
    try:
        with transaction.atomic():
            category = ExpenseCategory.objects.create(code=code, name=name)
    except IntegrityError as exc:
        raise OperationsError("That code is already used.") from exc
    record_event("category.created", actor=actor, request=request, target=category)
    return category


def update_category(category: ExpenseCategory, *, name: str, active: bool, actor, request=None):
    """Rename or deactivate an expense line of the chart (D115): the one list
    the budget, invoices and the accounting setup all use. A new name renames
    its account in the chart of accounts too (0.54.0), wherever it is used."""
    require(actor, "budget.manage")
    if not (name or "").strip():
        raise OperationsError("A category needs a name.")
    from ledger import services as ledger_services

    old = f"{category.code} {category.name}"
    new_name = name.strip()[:120]
    if new_name != category.name:
        problem = ledger_services.chart_claim(
            f"{category.code} {new_name}",
            kind="expense",
            previous=old,
            actor=actor,
            request=request,
        )
        if problem:
            raise OperationsError(problem)
        category.refresh_from_db()
    category.name, category.active = new_name, bool(active)
    category.save()
    record_event(
        "category.saved",
        actor=actor,
        request=request,
        target=category,
        metadata={"active": category.active},
    )
    return category


def apply_chart_change(
    category: ExpenseCategory, *, code=None, name=None, active=None, actor, request=None
) -> ExpenseCategory:
    """The chart of accounts renumbered, renamed, retired or brought back the
    account this expense line is (ledger.chart, books.manage): the line
    follows, and so do the invoices and budget lines that use it."""
    require(actor, "books.manage")
    if code is not None:
        code = code.strip()[:20]
        if ExpenseCategory.objects.filter(code=code).exclude(pk=category.pk).exists():
            raise OperationsError(f"Another expense line already has the code {code}.")
        category.code = code
    if name is not None:
        category.name = name.strip()[:120]
    if active is not None:
        category.active = bool(active)
    category.save()
    record_event(
        "category.saved",
        actor=actor,
        request=request,
        target=category,
        metadata={"active": category.active},
    )
    return category


def _has_vendor(obj, actor):
    return None if obj.vendor_id else "Assign a vendor first."


def _findings_fixed(obj, actor) -> None:
    """D-INSPECT: completing a work order made from inspection findings fixes them."""
    from operations.inspections import work_order_done

    work_order_done(obj, actor)


def _findings_reopened(obj, actor) -> None:
    from operations.inspections import work_order_cancelled

    work_order_cancelled(obj, actor)


WORK_ORDER = Workflow(
    "work_order",
    [
        Transition(
            "assign",
            {"open"},
            "assigned",
            "workorder.manage",
            "Assigned to vendor",
            guard=_has_vendor,
        ),
        Transition("start", {"assigned"}, "in_progress", "workorder.manage", "Work started"),
        Transition(
            "complete",
            {"assigned", "in_progress"},
            "completed",
            "workorder.manage",
            "Work completed",
            note_required=True,
            after=_findings_fixed,
        ),
        Transition("close", {"completed"}, "closed", "workorder.manage", "Close"),
        Transition(
            "cancel",
            {"open", "assigned", "in_progress"},
            "cancelled",
            "workorder.manage",
            "Cancel",
            note_required=True,
            after=_findings_reopened,
        ),
    ],
    # The stage tracker (D99).
    stages=Stages(
        "operations.workorder",
        [
            stage("Open", "open", who="The manager: assign a vendor"),
            stage("Assigned", "assigned", who="The vendor: start the work"),
            stage("In progress", "in_progress", who="The vendor: finish the work"),
            stage("Completed", "completed", who="The manager: close it"),
            stage("Closed", "closed"),
        ],
        [outcome("Canceled", "cancelled")],
        due=lambda obj: obj.due_on,
    ),
)


def create_work_order(
    *,
    title: str,
    description: str = "",
    common_area=None,
    vendor=None,
    priority: str = "normal",
    due_on=None,
    actor,
    request=None,
) -> WorkOrder:
    require(actor, "workorder.manage")
    if not title.strip():
        raise OperationsError("A work order needs a title.")
    wo = WorkOrder.objects.create(
        title=title.strip()[:200],
        description=description,
        common_area=common_area,
        vendor=vendor,
        priority=priority,
        due_on=due_on,
        requested_by=actor,
    )
    record_event(
        "work_order.created",
        actor=actor,
        request=request,
        target=wo,
        metadata={"priority": priority},
    )
    return wo


def set_work_order_vendor(wo: WorkOrder, vendor: Vendor, *, actor, request=None) -> WorkOrder:
    """Not once the board approved the present vendor's estimate: the approval
    is of that vendor's price and quote, never another's."""
    require(actor, "workorder.manage")
    from core.locks import lock
    from operations.spending import approved_estimate

    with transaction.atomic():
        lock(WorkOrder, wo.pk)  # the estimate's approval takes it too
        locked = WorkOrder.objects.select_for_update().get(pk=wo.pk)
        if (
            locked.vendor_id is not None
            and locked.vendor_id != vendor.pk
            and approved_estimate(locked) is not None
        ):
            raise OperationsError(
                "The board approved this vendor's estimate for the work. To use another "
                "vendor, cancel this work order and make a new one."
            )
        WorkOrder.objects.filter(pk=wo.pk).update(vendor=vendor)
        wo.vendor = vendor
        record_event("work_order.vendor_set", actor=actor, request=request, target=wo)
    return wo


# Invoices: entered (board or manager), approved by board members who did not
# enter it - one approval under the threshold, two different approvers at or
# above it (rule invoice.dual_approval_cents, default $500).


INVOICE_RULE = "invoice.approve"  # approval rules (D181, core.approval_rules)
CONTRACT_RULE = "contract.approve"


def _approvals_by_rule(invoice: Invoice) -> int:
    from core import approval_rules

    return approval_rules.approvals_needed(INVOICE_RULE, invoice.amount_cents)


def _starter_may_approve(key: str, amount_cents) -> bool:
    from core import approval_rules

    return approval_rules.starter_may_approve(key, amount_cents)


def _own_amount_allows(invoice) -> bool:
    """Whether one may approve this bill of one's own: the board's amount covers it, and
    it is not the vendor's first (``first_bill``)."""
    return _within_own_amount(invoice) and not first_bill(invoice)


def _within_own_amount(invoice) -> bool:
    """Whether the board's amount for one's own bills covers ``invoice``. Never one
    fixed at two approvals when it was submitted, whatever the rule says today."""
    return approvals_required(invoice) < 2 and _starter_may_approve(
        INVOICE_RULE, invoice.amount_cents
    )


FIRST_BILL = (
    "This is the first bill from this vendor and you entered or sent it in: another board "
    "member approves it. After that, the approval rule for invoices applies."
)
# An invoice in one of these states was never approved (a voided one may have been).
_NEVER_APPROVED = ("draft", "pending_approval", "rejected", "void")


def first_bill(invoice: Invoice) -> bool:
    """No other bill of this vendor was ever approved. Such a bill always needs
    a second person, whatever its amount or the approval rule (D-SIMPLER, owner
    2026-12-25): one board member may add a vendor alone, so nobody else has
    looked at it yet. A bill one member approved and another rejected never got
    through; a voided one counts if it was approved first."""
    from core.models import WorkflowEvent

    others = Invoice.objects.filter(vendor_id=invoice.vendor_id).exclude(pk=invoice.pk)
    if others.exclude(state__in=_NEVER_APPROVED).exists():
        return False
    void = [str(pk) for pk in others.filter(state="void").values_list("pk", flat=True)]
    return not (
        void
        and WorkflowEvent.objects.filter(
            workflow="invoice", action="approve", object_id__in=void
        ).exists()
    )


def _first_bill_only(invoice: Invoice) -> bool:
    """The board's amount covers it: only the vendor's first bill rule asks for someone else."""
    return _within_own_amount(invoice) and first_bill(invoice)


def approvals_required(invoice: Invoice) -> int:
    if invoice.required_approvals is not None:
        if invoice.required_approvals == 0 and invoice.state == "pending_approval":
            from operations import authorize

            if authorize.no_longer(invoice):  # its cost was authorized once (#786)
                return _approvals_by_rule(invoice)
        return invoice.required_approvals
    return _approvals_by_rule(invoice)


def _fix_required_approvals(obj, actor) -> None:
    """On submit: fix the approvals the invoice needs. An invoice under an
    active contract, within its cap and the first for its period, needs none:
    the board approved it in advance (recorded, and audited as such)."""
    if SpendAuthorization.objects.filter(invoice=obj).exists():  # D-SEND-AUTHORIZES
        Invoice.objects.filter(pk=obj.pk).update(required_approvals=0)
        return  # ``authorize`` approves it, once its vendor is approved
    period = _contract_period(obj, sender=actor)
    if period:
        Invoice.objects.filter(pk=obj.pk).update(required_approvals=0, contract_period=period)
        obj.required_approvals, obj.contract_period = 0, period
        INVOICE.apply(
            obj, "approve", actor=SYSTEM, note=f"Pre-approved under contract #{obj.contract_id}"
        )
        record_event(
            "invoice.contract_preapproved",
            actor=None,
            target=obj,
            metadata={"contract_id": obj.contract_id, "period": period},
        )
        return
    from operations import routine_bills

    if routine_bills.approve_if_routine(obj):  # D-ROUTINE-BILLS
        return
    if actor is not SYSTEM and actor.pk != obj.entered_by_id:
        _leaves_enough(obj, actor)
    Invoice.objects.filter(pk=obj.pk).update(required_approvals=_approvals_by_rule(obj))


def _contract_period(invoice, sender=None) -> str:
    """The contract period this invoice is pre-approved for, or "" if it is not.
    ``sender`` submits it now."""
    if not invoice.contract_id:
        return ""
    from core.locks import lock
    from operations.vendor_onboarding import is_active as vendor_is_active

    # One invoice of a contract at a time: two at once would each read the total cap
    # (and the period) without the other.
    lock(Contract, invoice.contract_id)
    contract = Contract.objects.get(pk=invoice.contract_id)

    if not vendor_is_active(invoice.vendor_id):
        return ""  # D79: an unapproved vendor's invoice is never pre-approved
    if (
        contract.state != "active"
        or contract.vendor_id != invoice.vendor_id
        or invoice.amount_cents > contract.amount_cap_cents
        or not contract.covers(invoice.invoice_date)
    ):
        return ""
    # Pre-approval stands in for the invoice's own approvals, so the contract
    # must carry as many board approvals as this invoice would need (review
    # SEC-002). Contracts approved by one member before that rule keep
    # pre-approving only invoices below the two-approver threshold.
    # Whoever has an interest in the vendor doesn't count (D-OWN-BILL).
    from accounts.models import User

    gave = User.objects.filter(pk__in=contract_approvers(contract))
    if sum(not own_interest(u, invoice) for u in gave) < _approvals_by_rule(invoice):
        return ""
    # The second person a vendor's first bill needs: a contract stands in for them only
    # when someone who neither entered it nor sent in this bill approved it.
    if first_bill(invoice):
        same = {contract.entered_by_id, getattr(sender, "pk", None)} | submitters(invoice)
        if not {u.pk for u in gave if not own_interest(u, invoice)} - same:
            return ""
    # Never past the contract's total (not to exceed): such an invoice needs
    # the usual approvals, with the warning on its page (0.55).
    if contract.total_cap_cents is not None:
        from operations.spending import contract_spent_cents

        spent = contract_spent_cents(contract, exclude_invoice_id=invoice.pk)
        if spent + invoice.amount_cents > contract.total_cap_cents:
            return ""
    # An invoice over the budget, or over the approved estimate by more than the
    # rule's percent, needs a person's reason,
    # so a person approves it.
    from operations.spending import approval_view

    if approval_view(invoice)["warnings"]:
        return ""
    period = contract.period_for(invoice.invoice_date)
    others = Invoice.objects.filter(contract=contract).exclude(pk=invoice.pk)
    others = others.exclude(state__in=["void", "rejected"])
    # Also one the board has, or approved, itself (a confirmed warning, over the
    # budget): it holds no contract_period, and its month is still billed.
    sent = others.filter(contract_period="").exclude(state="draft")
    taken = others.filter(contract_period=period).exists() or any(
        contract.period_for(day) == period for day in sent.values_list("invoice_date", flat=True)
    )
    return "" if taken else period


def approvers(invoice: Invoice) -> set[int]:
    return set(
        InvoiceApproval.objects.filter(
            invoice=invoice, decision=ApprovalDecision.APPROVE
        ).values_list("approver_id", flat=True)
    )


def _alone(obj, action: str) -> bool:
    """Approved by one board member alone: in initial setup mode (D112), as
    the sole board member, or as its approval rule allows (D181)."""
    from core import approval_rules

    return approval_rules.approved_alone(obj, action)


def submitters(invoice: Invoice) -> set[int]:
    """Who entered the invoice, sent it in or sent it for approval: none of them
    approves it (owner 2026-12-24: "a submitter can't approve their own")."""
    from operations.bill_models import BillReading

    sent = INVOICE.history(invoice).filter(action="submit", actor__isnull=False)
    out = {invoice.entered_by_id, *sent.values_list("actor_id", flat=True)}
    # Uploaded or forwarded by one, confirmed by another (D-BILL-READ).
    out.update(BillReading.objects.filter(invoice=invoice).values_list("created_by_id", flat=True))
    return out - {None}


def sent_by(user):
    """The same for a list, in its own query: the invoices ``user`` submitted, or
    whose bill they uploaded or forwarded."""
    from django.db.models import BigIntegerField, Q
    from django.db.models.functions import Cast

    from core.models import WorkflowEvent

    events = WorkflowEvent.objects.filter(workflow="invoice", action="submit", actor=user)
    return Q(
        pk__in=events.annotate(n=Cast("object_id", BigIntegerField())).order_by().values("n")
    ) | Q(bill_reading__created_by=user)


def _own_since(invoice):
    """When the row's waiting days began for one's own bill: never for a vendor's
    first, which only a sole board member finishes alone."""
    return None if first_bill(invoice) else invoice.created_at


def _own_alone_may(user, invoice) -> bool:
    """For a page: the only board member, or the row's waiting days have passed."""
    from core import approval_rules

    return approval_rules.could_fall_back(
        INVOICE_RULE, user, started_at=_own_since(invoice), setup=False
    )


def may_approve_own(user, invoice) -> bool:
    """Whether ``user`` may approve a bill they entered or submitted (D-OWN-BILL, owner
    2026-12-24): up to the amount on Approval rules, or as the only board member. Not
    by setup mode, and never a vendor of their own."""
    allowed = _own_amount_allows(invoice)
    return (allowed or _own_alone_may(user, invoice)) and not own_interest(user, invoice)


def own_interest(user, invoice) -> str:
    """Why ``user`` never approves this bill, at any amount and also as the only board
    member (owner 2026-12-24: "As long as they aren't the vendor and there's no
    conflict of interest"), or ""."""
    if user is None or user is SYSTEM:
        return ""
    if conflicts.is_own(user, invoice):
        return "You are named in this vendor's conflict-of-interest disclosure"
    from operations.bills import _vendor_names
    from operations.reimbursements import claim_for_invoice

    claim = claim_for_invoice(invoice) if invoice.pk else None  # one not saved: a vendor's bills
    if claim is not None and conflicts.is_own(user, claim):
        return "This bill pays your own expense claim"
    if is_vendor(user, invoice.vendor, _vendor_names(invoice.vendor)):
        return "This vendor has your name or email address"
    return ""


def is_vendor(user, vendor, names=None) -> bool:
    """The vendor has ``user``'s own name or email address. ``names``: its legal and
    trade names too, where the caller has them."""
    from core.people import display_name
    from operations.bills import same_name

    email = (user.email or "").strip().casefold()
    if email and (vendor.email or "").strip().casefold() == email:
        return True
    mine = display_name(user)
    return any(same_name(mine, n) for n in names or [vendor.name])


def _refuse_own_interest(actor, invoice, action: str, request) -> None:
    """Before any transaction, so the audit record stays (D65)."""
    why = own_interest(actor, invoice)
    if why:
        conflicts.audit_refusal(actor, invoice, area="invoice", action=action, request=request)
        raise OperationsError(f"{why}, so another board member approves it.")


def who_can_approve(invoice) -> list:
    """The board members who can approve a waiting invoice now, by login."""
    from accounts.models import User
    from core.sole_board import board_people_now

    given, mine = approvers(invoice), submitters(invoice)
    board = User.objects.filter(person__in=board_people_now(), is_active=True).order_by("pk")
    return [
        u
        for u in board
        if u.pk not in given
        and (u.pk not in mine or may_approve_own(u, invoice))
        and can(u, "invoice.approve", second=bool(given))
        and not own_interest(u, invoice)
    ]


def _own_alone(actor, invoice, request) -> str:
    """The basis on which ``actor`` decides their own bill alone, with a fresh check: the
    only board member, or after the row's waiting days; or ""."""
    from core import approval_rules

    return approval_rules.fallback(
        INVOICE_RULE, actor, request, started_at=_own_since(invoice), setup=False
    )


def _own_refusal(actor, invoice, words: str, request) -> str:
    """``words``, with the check when only that is missing."""
    from core import fresh_resume, sole_board

    if not _own_alone_may(actor, invoice):
        return words
    if sole_board.applies(actor):
        return f"{words} {fresh_resume.offer(sole_board.fresh_needed_words(), request=request)}"
    return fresh_resume.offer(
        f"{words.rstrip('.')}, or confirm it's you (passkey or authenticator app) to complete "
        "it alone.",
        request=request,
    )


def _leaves_enough(invoice, actor) -> None:
    """Whoever submits an invoice can't approve it. Refused when that alone would
    leave too few board members to approve it."""
    from accounts.models import User
    from core.sole_board import board_people_now
    from operations.bill_models import BillReading

    if BillReading.objects.filter(invoice=invoice, created_by=actor).exists():
        return  # barred already, whoever submits it
    board = {
        u.pk
        for u in User.objects.filter(person__in=board_people_now())
        if u.pk == actor.pk or not own_interest(u, invoice)
    }
    left = board - submitters(invoice)
    need = _approvals_by_rule(invoice)
    enough_without = actor.pk in board and (not left or len(left) + 1 >= need)
    if len(left) < need and enough_without and not may_approve_own(actor, invoice):
        raise OperationsError(
            f"This invoice needs {need} approval{'s' if need > 1 else ''}, and whoever submits it "
            "can't approve it. Too few board members would be left: ask the person who entered it "
            "to submit it."
        )


def _their_step(invoice: Invoice, actor) -> str:
    from operations.bill_models import BillReading

    if invoice.entered_by_id == actor.pk:
        return "entered"
    sent = BillReading.objects.filter(invoice=invoice, created_by=actor).exists()
    return "sent in the bill for" if sent else "submitted"


def _not_entrant(obj, actor):
    if (
        actor is not SYSTEM
        and actor.pk in submitters(obj)
        and not _own_amount_allows(obj)
        and not _alone(obj, "invoice.approve")
    ):
        if _first_bill_only(obj):
            return FIRST_BILL
        return f"You {_their_step(obj, actor)} this invoice; other board members must approve it."
    return None


def _enough_approvals(obj, actor):
    have, need = len(approvers(obj)), approvals_required(obj)
    if have >= need or (have and _alone(obj, "invoice.approve")):
        return None
    return f"{need - have} more approval(s) needed."


def _fully_paid(obj, actor):
    return None if paid_cents(obj) >= obj.amount_cents else "Not fully paid yet."


def _accrue(obj, actor) -> None:
    """D138: an approved invoice goes into the accrual books."""
    from ledger import services as ledger_services

    ledger_services.accrue_invoice(obj, actor=actor)


def _reverse_accrual(why):
    def after(obj, actor) -> None:
        from ledger import services as ledger_services

        ledger_services.reverse_invoice_accrual(obj, actor=actor, why=why)

    return after


def void_own_matter(invoice: Invoice, actor) -> str | None:
    """D138, D65: why voiding this approved invoice is the actor's own
    matter, or None. Own: the vendor's conflict disclosure names them
    (``Invoice.conflict_of_interest``), they entered (submitted) it, or it
    pays an expense reimbursement they claimed."""
    if actor is SYSTEM or actor is None:
        return None
    if conflicts.own_matter(actor, invoice):
        return conflicts.note_for(invoice, actor)
    if invoice.entered_by_id == actor.pk:
        return "You entered this invoice: another board member voids it."
    from operations.reimbursements import claim_for_invoice

    claim = claim_for_invoice(invoice)
    if claim is not None and conflicts.own_matter(actor, claim):
        return "This invoice pays your own expense claim: another board member voids it."
    return None


def _nothing_paid(obj, actor):
    """D138: an approved invoice is voided only while nothing is paid on it,
    an expense reimbursement only from its claim, and never by a board
    member whose own matter it is (D65)."""
    from operations.models import ReimbursementInvoice

    own = void_own_matter(obj, actor)
    if own:
        return conflicts.OwnMatter(own)
    if ReimbursementInvoice.objects.filter(invoice_id=obj.pk).exists():
        return NotForYou("An expense reimbursement is handled from its claim.")
    if paid_cents(obj):
        return "Part of this invoice is paid: undo the payment first."
    return None


def void_approved(invoice: Invoice, *, note: str, actor, request=None) -> Invoice:
    """D138: one board member voids an approved, unpaid invoice with a note
    (never their own matter, refused and audited); the accrual is reversed
    and every board member is told who voided which invoice, the amount and
    the note."""
    from core.delayed import name, tell_board
    from core.money import format_cents

    require(actor, "invoice.approve", matter=invoice, second=False)
    own = void_own_matter(invoice, actor)
    if own:
        conflicts.audit_refusal(
            actor, invoice, area="invoice", action="void_approved", request=request
        )
        raise OperationsError(own)
    with transaction.atomic():
        invoice = INVOICE.apply(invoice, "void_approved", actor=actor, note=note, request=request)
        tell_board(
            "Approved invoice voided",
            f"{name(actor)} voided approved invoice {invoice.number} from "
            f"{invoice.vendor.name} for {format_cents(invoice.amount_cents)}.\n\n"
            f"Note: {note.strip()[:500]}\n\nThe books reverse its cost in the open month.",
            reverse_url("invoice_detail", invoice.pk),
        )
    return invoice


def reverse_url(name: str, pk: int) -> str:
    from django.urls import reverse

    return reverse(name, args=[pk])


INVOICE = Workflow(
    "invoice",
    [
        Transition(
            "submit",
            {"draft"},
            "pending_approval",
            "invoice.enter",
            "Submit for approval",
            confirm="Submit this invoice? Board members other than you are asked to approve it.",
            after=_fix_required_approvals,
        ),
        Transition(
            "approve",
            {"pending_approval"},
            "approved",
            "invoice.approve",
            "Approved",
            confirm="Approve this invoice for payment?",
            guard=_enough_approvals,
            after=_accrue,
        ),
        Transition(
            "reject",
            {"pending_approval"},
            "rejected",
            "invoice.approve",
            "Reject",
            confirm="Reject this invoice? It will not be paid.",
            guard=_not_entrant,
            note_required=True,
            after=_reverse_accrual("declined"),
        ),
        Transition(
            "mark_paid",
            {"approved"},
            "paid",
            "invoice.record_payment",
            "Paid in full",
            confirm="Record this invoice as paid in full?",
            guard=_fully_paid,
        ),
        # D77: a voided vendor check, or an undone bank match (D-BILL-SETTLE),
        # reopens a paid invoice for a new payment. Taken only by
        # operations/vendor_checks.py and reverse_payment (as SYSTEM).
        Transition(
            "payment_voided",
            {"paid"},
            "approved",
            "invoice.record_payment",
            "Payment voided: awaiting payment again",
            guard=lambda obj, actor: (
                None if actor is SYSTEM else NotForYou("Recorded when a payment is voided.")
            ),
        ),
        Transition(
            "void",
            {"draft", "pending_approval", "rejected"},
            "void",
            "invoice.enter",
            "Void",
            confirm="Void this invoice? It stays on record but can't be paid.",
            note_required=True,
            after=_reverse_accrual("voided"),
        ),
        # D138: an approved invoice not yet paid can be voided by a board
        # member; its accrual is reversed in the open month.
        Transition(
            "void_approved",
            {"approved"},
            "void",
            "invoice.approve",
            "Void the approved invoice",
            confirm="Void this approved invoice? It will not be paid; the books reverse its cost.",
            guard=_nothing_paid,
            note_required=True,
            after=_reverse_accrual("voided"),
        ),
    ],
    # The stage tracker (D99).
    stages=Stages(
        "operations.invoice",
        [
            stage("Entered", "draft", who="The person who entered it: submit it"),
            stage("Waiting for approval", "pending_approval", who="The board: approve or reject"),
            stage("Approved", "approved", who="The board or manager: record the payment"),
            stage("Paid", "paid"),
        ],
        [outcome("Rejected", "rejected"), outcome("Void", "void")],
    ),
)


def create_invoice(
    *,
    vendor: Vendor,
    number: str,
    invoice_date,
    amount_cents: int,
    category,
    due_date=None,
    description: str = "",
    work_order=None,
    contract=None,
    fund: str = "operating",
    covers_from=None,
    covers_months: int | None = None,
    actor,
    request=None,
    sender=None,
) -> Invoice:
    """``sender``: whose step caused the bill, kept as the person who entered
    it (so they never approve it) when the portal itself (SYSTEM) records it."""
    require(actor, "invoice.enter")
    if amount_cents <= 0 or not number.strip():
        raise OperationsError("An invoice needs a number and a positive amount.")
    fund, covers_from, covers_months = _books_details(fund, covers_from, covers_months)
    if contract is not None and contract.vendor_id != vendor.pk:
        raise OperationsError("That contract is with a different vendor.")
    try:
        with transaction.atomic():
            invoice = Invoice.objects.create(
                vendor=vendor,
                number=number.strip()[:60],
                invoice_date=invoice_date,
                amount_cents=amount_cents,
                category=category,
                due_date=due_date,
                description=description,
                work_order=work_order,
                contract=contract,
                fund=fund,
                covers_from=covers_from,
                covers_months=covers_months,
                entered_by=sender or (None if actor is SYSTEM else actor),
            )
    except IntegrityError as exc:
        raise OperationsError("This vendor already has an invoice with that number.") from exc
    record_event(
        "invoice.entered",
        actor=None if actor is SYSTEM else actor,
        request=request,
        target=invoice,
        metadata={"amount_cents": amount_cents},
    )
    return invoice


INVOICE_FUNDS = ("operating", "reserve")


def _books_details(fund, covers_from, covers_months):
    """D138: the fund and the period a cost covers, checked."""
    fund = fund or "operating"
    if fund not in INVOICE_FUNDS:
        raise OperationsError("Choose the operating or the reserve fund.")
    if covers_months in (None, "", 0) and covers_from is None:
        return fund, None, None
    if covers_from is None or not covers_months:
        raise OperationsError(
            "For a cost covering a period, give both its first month and the number of months."
        )
    try:
        covers_months = int(covers_months)
    except (TypeError, ValueError) as exc:
        raise OperationsError("The number of months is a whole number.") from exc
    if not 1 <= covers_months <= 60:
        raise OperationsError("A cost can cover 1 to 60 months.")
    return fund, covers_from.replace(day=1), covers_months


def approval_given(invoice: Invoice) -> bool:
    """A board member approved it as it is: here, or by the send that made it, unless that
    doesn't stand any more and people approve it (``authorize.no_longer``)."""
    from operations import authorize

    if invoice.approvals.exists():
        return True
    if not SpendAuthorization.objects.filter(invoice=invoice).exists():
        return False
    return invoice.state != "pending_approval" or not authorize.no_longer(invoice)


def set_books_details(
    invoice: Invoice,
    *,
    fund: str,
    covers_from=None,
    covers_months: int | None = None,
    actor,
    request=None,
) -> Invoice:
    """The fund and the period covered, while the invoice is a draft or
    awaiting approval and no approval is recorded yet (BUG-002; frozen into
    the accrual books on approval, D138)."""
    require(actor, "invoice.enter")
    fund, covers_from, covers_months = _books_details(fund, covers_from, covers_months)
    with transaction.atomic():
        invoice = Invoice.objects.select_for_update().get(pk=invoice.pk)
        if invoice.state not in ("draft", "pending_approval"):
            raise OperationsError(
                "The fund and period are fixed once the invoice is approved: void it and enter "
                "it again to change them."
            )
        if approval_given(invoice):
            # BUG-002: an approval is given for the fund and period it saw.
            raise OperationsError(
                "A board member has already approved this invoice, so its fund and period can "
                "no longer change: reject it and enter it again to change them."
            )
        invoice.fund, invoice.covers_from, invoice.covers_months = fund, covers_from, covers_months
        invoice.save(update_fields=["fund", "covers_from", "covers_months"])
    record_event(
        "invoice.books_details_set",
        actor=actor,
        request=request,
        target=invoice,
        metadata={"fund": fund, "months": covers_months or 0},
    )
    return invoice


def _vendor_may_be_paid(invoice: Invoice, actor, request=None) -> None:
    """D79: an unapproved or inactive vendor's invoices are neither approved
    nor paid (older vendors are grandfathered as active), and a board member
    the vendor's conflict disclosure names takes no step on them (D65)."""
    problem = payment_block_reason(invoice)
    if problem:
        raise OperationsError(problem)
    conflicts.refuse(actor, invoice, area="invoice", request=request, error=OperationsError)


def _claim_may_be_paid(invoice: Invoice, actor, request=None, *, from_claim: bool) -> None:
    """D66, D77 (BUG-001): an expense reimbursement is paid only from its
    claim (bank transfer or vendor check), never with the generic invoice Pay
    action, and every path applies the claim's payment rule: the claimant
    never pays their own claim, and a board member's claim is paid only by
    another board member, never the manager."""
    from operations.reimbursements import ReimbursementError, claim_for_invoice, refuse_payment

    claim = claim_for_invoice(invoice)
    if claim is None:
        return
    try:
        # Who else could pay it was judged by the claim's own step (a check, a credit).
        refuse_payment(actor, claim, "pay", request, may=None)
    except ReimbursementError as exc:
        raise OperationsError(str(exc)) from exc
    if not from_claim:
        raise OperationsError(
            f"This invoice pays expense reimbursement claim #{claim.pk}: "
            "pay it from the claim's page (bank transfer or vendor check)."
        )


def payment_block_reason(invoice: Invoice) -> str | None:
    """Why the invoice's vendor may not be paid (D79), or None. An expense
    reimbursement (D77) is paid to the system payee "Expense reimbursements",
    which is kept inactive so it is never picked as a vendor: the claim's own
    approvals govern it instead."""
    from operations.models import ReimbursementInvoice
    from operations.vendor_onboarding import invoice_block_reason

    if ReimbursementInvoice.objects.filter(invoice_id=invoice.pk).exists():
        return None
    return invoice_block_reason(invoice.vendor)


def change_expense_line(invoice: Invoice, category_id, *, actor, request=None) -> Invoice:
    """Whoever approves the invoice puts it on another expense line first. The
    budget is then judged on that line. Not once a board member approved it: an
    approval is given for the line it saw (as the fund and period, BUG-002)."""
    from operations import expense_lines

    require(
        actor,
        "invoice.approve",
        matter=invoice,
        since=invoice.created_at,
        second=False,  # always before the first approval, so the board's narrowing applies
        request=request,
    )
    _refuse_own_interest(actor, invoice, "line", request)
    conflicts.refuse(
        actor, invoice, area="invoice", action="line", request=request, error=OperationsError
    )
    with transaction.atomic():
        invoice = Invoice.objects.select_for_update().get(pk=invoice.pk)
        if invoice.state != "pending_approval":
            raise OperationsError("Only the line of an invoice awaiting approval can be changed.")
        if approval_given(invoice):
            raise OperationsError(
                "A board member has already approved this invoice on its expense line. To change "
                "the line, reject it and enter it again with a changed number, for example "
                f"{invoice.number}-corrected."
            )
        if (
            actor.pk in submitters(invoice)
            and not _own_amount_allows(invoice)
            and not _own_alone(actor, invoice, request)
        ):
            raise OperationsError(
                _own_refusal(
                    actor,
                    invoice,
                    f"You {_their_step(invoice, actor)} this invoice; whoever approves it "
                    "changes its line.",
                    request,
                )
            )
        was = invoice.category
        now = expense_lines.check(category_id, was.pk, error=OperationsError)
        invoice.category = now
        invoice.save(update_fields=["category"])
        expense_lines.record(was=was, now=now, invoice=invoice, actor=actor, request=request)
    return invoice


def approve(
    invoice: Invoice, *, note: str = "", category_id: int | None = None, actor, request=None
) -> Invoice:
    from operations import spending

    # Board permissions (D170): a narrowing applies to the first approval;
    # the second may come from any board member.
    require(
        actor,
        "invoice.approve",
        matter=invoice,
        since=invoice.created_at,
        second=bool(approvers(invoice) - {actor.pk}),
        request=request,
    )
    _refuse_own_interest(actor, invoice, "approve", request)
    _vendor_may_be_paid(invoice, actor, request)
    # The row's fresh check, when the board switched it on, for every
    # approver, not only one completing it alone (CodeRabbit sweep).
    from core import approval_rules as _rules

    _rules.require_fresh(INVOICE_RULE, request, error=OperationsError)
    # 0.55 (invoice UX): the invoice file is checked before approval, and an
    # approval over budget, over the contract's total or over the work
    # order's approved estimate says why in its note.
    problem = spending.approval_problem(invoice, note)
    if problem:
        raise OperationsError(problem)
    with transaction.atomic():
        from core import approval_rules

        invoice = Invoice.objects.select_for_update().get(pk=invoice.pk)
        if invoice.state != "pending_approval":
            raise OperationsError("Only invoices awaiting approval can be approved.")
        # What the approver saw on the page, when it says so (D-EXPENSE-LINE).
        if category_id is not None and invoice.category_id != category_id:
            raise OperationsError(
                "Its expense line was changed meanwhile. Check the budget again, then approve."
            )
        started = actor.pk in submitters(invoice)
        if started:  # up to the amount on Approval rules (below), or the only board member
            alone = _own_alone(actor, invoice, request)
            if not alone and not _own_amount_allows(invoice):
                raise OperationsError(
                    _own_refusal(
                        actor,
                        invoice,
                        FIRST_BILL
                        if _first_bill_only(invoice)
                        else f"You {_their_step(invoice, actor)} this invoice; other board "
                        "members must approve it.",
                        request,
                    )
                )
        else:
            short = len(approvers(invoice)) + 1 < approvals_required(invoice)
            alone = short and approval_rules.fallback(
                INVOICE_RULE, actor, request, started_at=invoice.created_at
            )
        if actor.pk in approvers(invoice):
            raise OperationsError(
                approval_rules.refusal(
                    INVOICE_RULE,
                    "You have already approved this invoice; a different board "
                    "member must give the second approval.",
                )
            )
        # The row set to one board member: its entrant approves alone, with a
        # fresh check, recorded by name and emailed (B4).
        by_rule = approval_rules.starter_alone(
            INVOICE_RULE,
            actor,
            request,
            is_starter=started and not alone,
            amount_cents=invoice.amount_cents,
            error=OperationsError,
            words=f"You {_their_step(invoice, actor)} this invoice; a different board member must "
            "approve it.",
        )
        if alone or by_rule:
            approval_rules.record_alone(
                INVOICE_RULE, actor, request, "invoice.approve", invoice, basis=alone or by_rule
            )
        InvoiceApproval.objects.create(
            invoice=invoice,
            approver=actor,
            decision=ApprovalDecision.APPROVE,
            amount_cents=invoice.amount_cents,
            note=note,
        )
        record_event(
            "invoice.approval_given",
            actor=actor,
            request=request,
            target=invoice,
            metadata={
                "have": len(approvers(invoice)),
                "need": approvals_required(invoice),
                # 0.55: over_budget, over_contract, over_estimate (keys only).
                "warnings": ",".join(spending.warning_keys(invoice)),
            },
        )
        if _enough_approvals(invoice, actor) is None:
            invoice = INVOICE.apply(
                invoice, "approve", actor=actor, request=request, note="Required approvals received"
            )
    return invoice


def reject(invoice: Invoice, *, note: str, actor, request=None) -> Invoice:
    from core.workflow import waiting_since

    # D170 (0.60.1 review BUG-001): rejecting is one board member's decision,
    # never a second approval, so a narrowing of invoice.approve applies.
    require(
        actor,
        "invoice.approve",
        matter=invoice,
        since=waiting_since(invoice),
        second=False,
        request=request,
    )
    with transaction.atomic():
        InvoiceApproval.objects.create(
            invoice=invoice,
            approver=actor,
            decision=ApprovalDecision.REJECT,
            amount_cents=invoice.amount_cents,
            note=note,
        )
        return INVOICE.apply(invoice, "reject", actor=actor, note=note, request=request)


def paid_cents(invoice: Invoice) -> int:
    return InvoicePayment.objects.filter(invoice=invoice).aggregate(s=Sum("amount_cents"))["s"] or 0


_ACCOUNT_NUMBER = re.compile(r"\d{9,}")


def record_payment(
    invoice: Invoice,
    *,
    paid_on,
    method: str,
    amount_cents: int,
    reference: str = "",
    note: str = "",
    actor,
    request=None,
    from_claim: bool = False,
) -> InvoicePayment:
    require(actor, "invoice.record_payment")
    _claim_may_be_paid(invoice, actor, request, from_claim=from_claim)
    if (
        method not in PaymentMethod.values
        or method == PaymentMethod.LESS  # ``close_rest`` only
        or (method == PaymentMethod.CREDIT and not from_claim)
    ):
        raise OperationsError("Choose a payment method.")
    if _ACCOUNT_NUMBER.search(reference.replace(" ", "").replace("-", "")):
        raise OperationsError("Enter a check number or short reference, never an account number.")
    from ledger.books.periods import refuse_closed  # no posting into a closed month (D70)

    refuse_closed(paid_on, error=OperationsError, what="The payment date")
    _vendor_may_be_paid(invoice, actor, request)
    with transaction.atomic():
        invoice = Invoice.objects.select_for_update().get(pk=invoice.pk)
        if invoice.state != "approved":
            raise OperationsError("Only approved invoices can be paid.")
        remaining = invoice.amount_cents - paid_cents(invoice)
        if not isinstance(amount_cents, int) or amount_cents <= 0 or amount_cents > remaining:
            raise OperationsError(
                f"Amount must be between 1 cent and the remaining {remaining} cents."
            )
        payment = InvoicePayment.objects.create(
            invoice=invoice,
            paid_on=paid_on,
            method=method,
            reference=reference[:40],
            note=note[:200],
            amount_cents=amount_cents,
            recorded_by=None if actor is SYSTEM else actor,
        )
        record_event(
            "invoice.payment_recorded",
            actor=None if actor is SYSTEM else actor,
            request=request,
            target=invoice,
            metadata={"amount_cents": amount_cents, "method": method},
        )
        if paid_cents(invoice) >= invoice.amount_cents:
            INVOICE.apply(invoice, "mark_paid", actor=actor, request=request)
    return payment


def reverse_payment(payment: InvoicePayment, *, note: str, actor, request=None) -> InvoicePayment:
    """Take back a payment that was not this invoice's (``ledger.bankfeeds.settle.undo``
    and ``undo_payment``, the only callers): the same day's negative payment, and the
    invoice waits for its payment again. Month still open; the rest of an invoice
    closed for less is no payment, so in a closed month it is taken back today."""
    require(actor, "invoice.record_payment")
    from ledger.books.periods import open_date, refuse_closed

    day = payment.paid_on
    if payment.method == PaymentMethod.LESS:
        day = open_date(day)
    refuse_closed(day, error=OperationsError, what="The payment date")
    with transaction.atomic():
        invoice = Invoice.objects.select_for_update().get(pk=payment.invoice_id)
        if InvoicePayment.objects.filter(takes_back=payment).exists():
            raise OperationsError(PAYMENT_UNDONE)
        reversal = InvoicePayment.objects.create(
            invoice=invoice,
            takes_back=payment,
            paid_on=day,
            method=payment.method,
            reference=payment.reference,
            note=note[:200],
            amount_cents=-payment.amount_cents,
            recorded_by=None if actor is SYSTEM else actor,
        )
        record_event(
            "invoice.payment_reversed",
            actor=None if actor is SYSTEM else actor,
            request=request,
            target=invoice,
            metadata={"amount_cents": payment.amount_cents, "payment_id": payment.pk},
        )
        if invoice.state == "paid":
            INVOICE.apply(invoice, "payment_voided", actor=SYSTEM, note=note)
    return reversal


PAYMENT_UNDONE = "This payment is already undone."


def why_payment_stays(payment: InvoicePayment, *, undone=None) -> str:
    """Why nobody can take this payment back on the invoice, or "" (D-PAYMENT-UNDO).
    ``undone``: ``settle.undone_payment_ids()``, where the caller has it."""
    from ledger.bankfeeds import settle
    from ledger.books.periods import is_closed
    from ledger.models import ReconciledItem
    from operations.models import ReimbursementInvoice, RequestPayoutItem, VendorCheck

    if undone is None:
        undone = settle.undone_payment_ids()
    if payment.amount_cents <= 0 or payment.pk in undone:
        return PAYMENT_UNDONE
    if ReimbursementInvoice.objects.filter(invoice_id=payment.invoice_id).exists():
        return "An expense reimbursement is handled from its claim."
    if payment.method == PaymentMethod.LESS:
        return ""
    if (
        VendorCheck.objects.filter(payment=payment).exists()
        or RequestPayoutItem.objects.filter(payment=payment).exists()
    ):
        return "Paid by a check written in the portal: void the check on Vendor checks."
    if settle.standing().filter(items__payment=payment).exists():
        return "The bank line recorded this payment: undo it there."
    if ReconciledItem.objects.filter(kind="payment", object_id=payment.pk).exists():
        return "This payment is on a reconciled statement, so it stays."
    if is_closed(payment.paid_on):
        return f"{payment.paid_on:%B %Y} is closed, so this payment stays."
    return ""


def undo_payment(payment: InvoicePayment, *, actor, request=None) -> InvoicePayment:
    """Take back a payment somebody typed on an invoice by mistake (D-PAYMENT-UNDO):
    its reversal on the same day, and the invoice waits for its payment again. A bank
    line matched to it is free again, for the bill it did pay. Every board member is
    told; never for a bill of one's own."""
    from core.delayed import name, tell_board
    from core.money import format_cents
    from ledger.bankfeeds import matching
    from ledger.bankfeeds.base import BankFeedError
    from ledger.models import AccountingSetup

    invoice = payment.invoice
    less = payment.method == PaymentMethod.LESS

    require(actor, "invoice.record_payment")
    if less:  # owed again: whoever may close it (``close_rest``)
        require(actor, "invoice.approve", matter=invoice, second=False, request=request)
    own = own_interest(actor, invoice)
    if own:  # before the transaction, so the audit record stays (D65)
        conflicts.audit_refusal(
            actor, invoice, area="invoice", action="payment_undo", request=request
        )
        raise OperationsError(f"{own}, so somebody else undoes it.")
    with transaction.atomic():
        # The lock of matching, reconciling and closing: none of them happens meanwhile.
        AccountingSetup.objects.select_for_update().get(pk=AccountingSetup.get().pk)
        why = why_payment_stays(payment)
        if why:
            raise OperationsError(why)
        for match in matching.active_matches().filter(kind="payment", object_id=payment.pk):
            try:
                matching.undo(match, actor=actor, request=request)
            except BankFeedError as exc:
                raise OperationsError(str(exc)) from exc
        reversal = reverse_payment(
            payment, note="Recorded by mistake", actor=actor, request=request
        )
        cents, day = (
            format_cents(payment.amount_cents),
            f"{payment.paid_on:%B} {payment.paid_on.day}",
        )
        what = (
            f"the closing of {cents} that would not be paid"
            if less
            else f"the payment of {cents} recorded for {day}"
        )
        tell_board(
            "Invoice is owed again" if less else "Invoice payment undone",
            f"{name(actor)} undid {what} on invoice {invoice.number} from "
            f"{invoice.vendor.name}. That amount is owed again. No money moved.",
            reverse_url("invoice_detail", invoice.pk),
        )
    return reversal


def why_not_closed(invoice: Invoice, actor) -> str:
    """Why ``actor`` can't close the rest of this invoice, or "" (D-BILL-LESS)."""
    from operations.models import ReimbursementInvoice

    if ReimbursementInvoice.objects.filter(invoice_id=invoice.pk).exists():
        return "An expense reimbursement is handled from its claim."
    own = own_interest(actor, invoice)
    if own:
        return f"{own}, so another board member decides."
    if invoice.state != "approved":
        return "Only an approved invoice that is not paid in full has a rest to close."
    made = InvoicePayment.made.filter(invoice=invoice).aggregate(s=Sum("amount_cents"))["s"]
    if not made or made <= 0:
        return "Nothing is paid on this invoice yet: void it instead."
    return ""


def close_rest(invoice: Invoice, *, rest_cents, note: str, actor, request=None) -> InvoicePayment:
    """D-BILL-LESS: the vendor takes less than a part-paid invoice asks (a credit, a
    discount, a corrected bill). A board member closes the rest with a note: it is owed
    no longer and its cost comes off today, in the open month. ``rest_cents``: the rest
    they saw. ``undo_payment`` takes it back. Every board member is told."""
    from core.delayed import name, tell_board
    from core.money import format_cents

    require(actor, "invoice.approve", matter=invoice, second=False, request=request)
    note = " ".join((note or "").replace("\x00", "").split())[:200]
    if own_interest(actor, invoice):
        conflicts.audit_refusal(
            actor, invoice, area="invoice", action="close_rest", request=request
        )
    with transaction.atomic():
        invoice = Invoice.objects.select_for_update().get(pk=invoice.pk)
        why = why_not_closed(invoice, actor)
        if why:
            raise OperationsError(why)
        if len(note) < 3:
            raise OperationsError("Add a note saying why the rest will not be paid.")
        rest = invoice.amount_cents - paid_cents(invoice)
        if rest_cents != rest:
            raise OperationsError(
                f"{format_cents(rest)} is open now, not what this page showed. Nothing was closed: "
                "check the payments and try again."
            )
        closed = InvoicePayment.objects.create(
            invoice=invoice,
            paid_on=timezone.localdate(),
            method=PaymentMethod.LESS,
            note=note,
            amount_cents=rest,
            recorded_by=actor,
        )
        record_event(
            "invoice.rest_closed",
            actor=actor,
            request=request,
            target=invoice,
            metadata={"amount_cents": rest, "payment_id": closed.pk},
        )
        INVOICE.apply(invoice, "mark_paid", actor=actor, note=note, request=request)
        tell_board(
            "Invoice closed for less",
            f"{name(actor)} closed invoice {invoice.number} from {invoice.vendor.name}: "
            f"{format_cents(rest)} of its {format_cents(invoice.amount_cents)} will not be paid."
            f"\n\nNote: {note}\n\nIt is no longer owed and doesn't count as spent. A board member "
            "can undo this on the invoice.",
            reverse_url("invoice_detail", invoice.pk),
        )
    return closed


def ensure_workflow_error_is_operations_error(exc: WorkflowError) -> OperationsError:
    return OperationsError(str(exc))


# --- Owner requests (Milestone 3) ------------------------------------------------------

from community.rules import rule_with_citation  # noqa: E402
from core.dates import add_business_days  # noqa: E402
from operations.models import (  # noqa: E402
    OwnerRequest,
    RequestState,
    RequestType,
)

MAX_OPEN_REQUESTS = 20


def _raise_lot_ids(actor) -> frozenset[int]:
    """Lots this person may raise requests (and add photos) for: owned lots,
    household-member lots and tenancies. Never a view-only contact's lot,
    even when they own another home (review R2-009)."""
    from core.policy import roles_for

    roles = roles_for(actor)
    return roles.owned_lot_ids | roles.authorized_lot_ids | roles.tenant_lot_ids


def _may_raise_for(actor, lot_id: int) -> bool:
    return lot_id in _raise_lot_ids(actor)


def request_lots(actor):
    """Lots this person may raise a request for (owned, household member or
    tenancy)."""
    from community.services import lots_by_ids

    return lots_by_ids(_raise_lot_ids(actor))


def submit_request(
    *,
    lot,
    request_type: str,
    subject: str,
    description: str,
    common_area=None,
    share_with_household: bool = False,
    actor,
    request=None,
) -> OwnerRequest:
    require(actor, "request.submit")
    if not _may_raise_for(actor, lot.pk):
        raise OperationsError("You can raise requests only for your own home.")
    if share_with_household and not _may_share(actor, lot.pk):
        raise OperationsError("Only owners and household members share a request with the home.")
    if request_type not in RequestType.values:
        raise OperationsError("Choose what type of request this is.")
    subject = " ".join((subject or "").split())[:200]
    if not subject or not (description or "").strip():
        raise OperationsError("Add a subject and a description.")
    if len(description) > 10_000:
        raise OperationsError("Please keep the description under 10,000 characters.")
    open_count = OwnerRequest.objects.unscoped("open request cap").filter(
        requested_by=actor, state__in=[s.value for s in OPEN_STATES]
    )
    if open_count.count() >= MAX_OPEN_REQUESTS:
        raise OperationsError("You have many open requests; please wait for some to be answered.")
    days, citation = rule_with_citation(f"request.sla_days.{request_type}")
    today = timezone.localdate()
    with transaction.atomic():
        req = OwnerRequest.objects.create(
            lot=lot,
            requested_by=actor,
            request_type=request_type,
            subject=subject,
            description=description.strip(),
            common_area=common_area,
            respond_by=add_business_days(today, days) if days else None,
            sla_citation=citation or "",
            shared_with_household=bool(share_with_household),
        )
        record_event(
            "request.submitted",
            actor=actor,
            request=request,
            target=req,
            metadata={
                "type": request_type,
                "lot_id": lot.pk,
                "shared": bool(share_with_household),
            },
        )
    from comms.threads import notify_staff

    notify_staff("request", req, event="submitted")
    from governance import routine_answers

    routine_answers.received(req)  # once the board turned it on (D-ROUTINE-ANSWERS)
    return req


def refuse_own_household(actor, person, error, *, what="email", request=None) -> None:
    """Staff never make an item for themselves or their own household with
    staff powers (D65): they use the owner paths. A caller with a transaction
    open around the item calls it before, so the audit record stays."""
    from core.policy import roles_for

    if roles_for(actor).person_id == person.pk or conflicts.shares_a_home(actor, person):
        conflicts.audit_refusal(actor, person, area="Inbox", action="new_item", request=request)
        words = (
            "This email is about your own home, so you can't make it into an item. "
            "Another board member will need to do it."
        )
        raise error(words.replace("email", what, 1))


def submit_request_for_person(
    *, person, lot, request_type: str, subject: str, description: str, actor, request=None
) -> OwnerRequest:
    """The board or the manager makes an owner request from an email to the
    association (Inbox, "Make it a new item", 0.70.0): in the name of the
    person who wrote, for a home they may raise requests for, exactly as if
    they had asked on the portal. Only from the Inbox's Save button and Add a
    document's letter form, which marks it as filed from a paper letter."""
    from community.models import Person

    require(actor, "request.manage")
    require(actor, "inbox.act")
    if not person.user_id:
        raise OperationsError(
            "This person has no login yet, so a request cannot be made in their name. "
            "File the email, or invite them first."
        )
    from core.scoping import system_access

    with system_access("request for person"):
        person = Person.objects.select_related("user").get(pk=person.pk)
    user = person.user
    if not _may_raise_for(user, lot.pk):
        raise OperationsError("That person cannot raise requests for this home.")
    refuse_own_household(actor, person, OperationsError, request=request)
    conflicts.record_own_step(actor, person, area="Inbox", action="new_item", household=True)
    if request_type not in RequestType.values:
        raise OperationsError("Choose what type of request this is.")
    subject = " ".join((subject or "").split())[:200]
    if not subject or not (description or "").strip():
        raise OperationsError("Add a subject and a description.")
    if len(description) > 10_000:
        raise OperationsError("Please keep the description under 10,000 characters.")
    days, citation = rule_with_citation(f"request.sla_days.{request_type}")
    today = timezone.localdate()
    with transaction.atomic():
        req = OwnerRequest.objects.create(
            lot=lot,
            requested_by=user,
            request_type=request_type,
            subject=subject,
            description=description.strip(),
            respond_by=add_business_days(today, days) if days else None,
            sla_citation=citation or "",
        )
        record_event(
            "request.submitted",
            actor=actor,
            request=request,
            target=req,
            metadata={"type": request_type, "lot_id": lot.pk},
        )
    from governance import routine_answers

    transaction.on_commit(lambda: routine_answers.received(req))  # D-ROUTINE-ANSWERS
    return req


def _may_share(actor, lot_id: int) -> bool:
    """Only an owner or household member of the home shares with its
    household (D184); a tenant's request stays theirs alone."""
    from core.policy import roles_for

    roles = roles_for(actor)
    return lot_id in (roles.owned_lot_ids | roles.authorized_lot_ids)


def asker_name(req: OwnerRequest) -> str:
    """Who asked, for the board side (owner 2026-12-08), or "" while the
    request's thread is in Anonymous mode: then the new places (staff
    emails, the page header, the reply box) show what they showed before."""
    from comms import thread_anonymity
    from core.people import display_name

    if thread_anonymity.is_on("request", req.pk):
        return ""
    return display_name(req.requested_by)


def asker_names(requests) -> dict[int, str]:
    """``asker_name`` for many requests at once (one query for the Anonymous
    mode switches, one for the names): request id -> name, "" while its thread
    is in Anonymous mode (0.86.0 release review, B6: the CSV export, My items
    and the Inbox list hide the raiser exactly as the page does)."""
    from comms import thread_anonymity
    from community.models import Person
    from core.scoping import system_access

    requests = list(requests)
    hidden = thread_anonymity.on_for("request", [r.pk for r in requests])
    users = {r.requested_by_id for r in requests if r.pk not in hidden and r.requested_by_id}
    with system_access("who asked"):
        names = dict(
            Person.objects.filter(user_id__in=users).values_list("user_id", "display_name")
        )
    return {r.pk: ("" if r.pk in hidden else names.get(r.requested_by_id, "")) for r in requests}


def may_change_sharing(actor, req: OwnerRequest) -> bool:
    """D184 follow-up (owner 2026-12-08): the person who raised it, while they
    are still an owner or household member of that home, and nobody else
    (never the board, never another household member)."""
    if actor is SYSTEM or getattr(actor, "pk", None) != req.requested_by_id:
        return False
    return _may_share(actor, req.lot_id)


def set_request_sharing(req: OwnerRequest, *, shared: bool, actor, request=None) -> OwnerRequest:
    """Turn "Share with my household" on or off after sending, for a request
    made on the portal or from the raiser's own email. Off hides it from the
    household again (404) from then on; their earlier replies stay on it."""
    if not may_change_sharing(actor, req):
        raise OperationsError("Only the person who asked can change who sees this request.")
    shared = bool(shared)
    with transaction.atomic():
        row = OwnerRequest.objects.unscoped("request sharing").select_for_update().get(pk=req.pk)
        if row.shared_with_household == shared:
            return row
        row.shared_with_household = shared
        row.save(update_fields=["shared_with_household"])
        record_event(
            "request.sharing_changed",
            actor=actor,
            request=request,
            target=row,
            metadata={"shared": shared},
        )
    return row


OPEN_STATES = (RequestState.SUBMITTED, RequestState.IN_PROGRESS, RequestState.WAITING)


def _is_requester(obj, actor):
    if actor is SYSTEM:
        return None
    if obj.requested_by_id != actor.pk:
        return "Only the person who raised this request can do that."
    if not _may_raise_for(actor, obj.lot_id):
        # Now view-only on that account, or a former owner: read-only.
        return "You can read this request but no longer act on it."
    return None


def mark_request_responded(req: OwnerRequest) -> None:
    """The first staff reply or step stops the response clock."""
    OwnerRequest.objects.unscoped("first response").filter(
        pk=req.pk, first_response_at__isnull=True
    ).update(first_response_at=timezone.now())


def _mark_responded(obj, actor) -> None:
    mark_request_responded(obj)


def start_on_staff_reply(req: OwnerRequest, actor, request=None) -> None:
    """Owner 2026-12-08: the moment a board or staff member's public reply is
    on the thread (typed on the page, or an emailed staff reply posted under
    D185), a Submitted request (or one left "waiting") moves to In progress,
    recorded in its history and the audit log as the "start" step by that
    person. In progress stays; a Resolved or Closed request is not reopened
    by a reply (only its owner reopens it). An internal note never gets here."""
    current = OwnerRequest.objects.unscoped("reply moves to in progress").get(pk=req.pk)
    if current.state not in (RequestState.SUBMITTED, RequestState.WAITING):
        return
    try:
        OWNER_REQUEST.apply(current, "start", actor=actor, request=request)
    except WorkflowError:
        return  # e.g. their own matter: the step is another board member's
    req.state = current.state


OWNER_REQUEST = Workflow(
    "request",
    [
        # Owner 2026-12-08: one place for messages. A board or staff public
        # reply on the thread moves a Submitted request here by itself
        # (``start_on_staff_reply``); a work order does too. Not a button.
        Transition(
            "start",
            {RequestState.SUBMITTED, RequestState.WAITING},
            RequestState.IN_PROGRESS,
            "request.manage",
            "In progress",
            after=_mark_responded,
            sends="The owner sees it is in progress; no email.",
        ),
        # "Ask the owner for more" is gone (owner 2026-12-08): the board asks
        # in the thread. Requests left "waiting" read as In progress.
        Transition(
            "resolve",
            set(OPEN_STATES),
            RequestState.RESOLVED,
            "request.manage",
            "Mark as resolved",
            after=_mark_responded,
            sends=(
                "Emails the owner that it is resolved, with a link to the conversation; "
                "they can reopen it. To say something, reply in the thread first."
            ),
        ),
        Transition(
            "reopen",
            {RequestState.RESOLVED},
            RequestState.IN_PROGRESS,
            "request.submit",
            "Not resolved: reopen",
            guard=_is_requester,
            note_required=True,
        ),
        Transition(
            "close",
            {RequestState.RESOLVED},
            RequestState.CLOSED,
            "request.manage",
            "Close",
            sends="Closes it for good; no email.",
        ),
        Transition(
            "withdraw",
            set(OPEN_STATES),
            RequestState.WITHDRAWN,
            "request.submit",
            "Withdraw",
            guard=_is_requester,
        ),
    ],
    # The stage tracker (D99).
    stages=Stages(
        "operations.ownerrequest",
        [
            # The board's turn for everyone: the owner is never told to act
            # on a question they are waiting on (0.86.0 CI fix).
            stage("Submitted", RequestState.SUBMITTED, who="The board or manager: reply"),
            # "waiting" (the old "Ask the owner for more") reads as In progress.
            stage(
                "In progress",
                RequestState.IN_PROGRESS,
                RequestState.WAITING,
                who="The board or manager: reply or mark it resolved",
            ),
            stage(
                "Resolved",
                RequestState.RESOLVED,
                who=you_or(
                    "request.manage",
                    "The owner: reopen it if not resolved",
                    "You: reopen it if not resolved",
                ),
            ),
            stage("Closed", RequestState.CLOSED),
        ],
        [outcome("Withdrawn", RequestState.WITHDRAWN)],
        due=lambda obj: obj.respond_by if obj.first_response_at is None else None,
        labels=dict(RequestState.choices),
    ),
)


# --- The requester's view of where a request stands (WD-HOME-020/021, WP-HOME-020/021) ---


def manager_serving() -> bool:
    """Whether a community manager with a login is serving (they answer
    requests first; else the board). Wording only, never a permission
    (core.manager_routing, 0.88.0)."""
    from core.manager_routing import manager_serving as serving

    return serving()


def answerer() -> str:
    return "the manager" if manager_serving() else "the board"


def _owner_spoke_last(reqs) -> set[int]:
    """The requests whose newest message the owner side can read was written
    by the person who raised it (one query for a list)."""
    from comms.models import ThreadMessage
    from core.scoping import system_access

    by_pk = {r.pk: r for r in reqs}
    if not by_pk:
        return set()
    last: dict[int, int] = {}
    with system_access("requests: who spoke last"):
        for subject_id, author_id, as_board in (
            ThreadMessage.objects.filter(
                subject_kind="request",
                subject_id__in=list(by_pk),
                internal=False,
                # 0.73.0 (review F10): an outside writer or someone the board
                # added is neither the board answering nor the owner.
                outside_code__isnull=True,
            )
            .order_by("created_at", "id")
            .values_list("subject_id", "author_id", "as_board")
        ):
            if as_board is False and author_id != by_pk[subject_id].requested_by_id:
                continue
            last[subject_id] = author_id
    return {pk for pk, author in last.items() if author == by_pk[pk].requested_by_id}


def owner_statuses(reqs) -> dict[int, str]:
    """One plain status per request for the people who raised it: "Waiting
    for you", "Answered Dec 5, waiting for you" (the board or manager spoke
    last), "Waiting for the board" (nothing answered yet, or the owner
    replied last), else the state's own label (Resolved, Closed...)."""
    from core.dates import short_date

    reqs = list(reqs)
    replied = _owner_spoke_last([r for r in reqs if r.is_open and r.first_response_at])
    who = answerer()
    out = {}
    for r in reqs:
        if not r.is_open:
            text = r.get_state_display()
        elif r.first_response_at and r.pk not in replied:
            answered = short_date(r.first_response_at)
            text = f"Answered {answered}, waiting for you"
            if r.state in (RequestState.IN_PROGRESS, RequestState.WAITING):
                text = f"Answered {answered}, being worked on"
        else:
            text = f"Waiting for {who}"
        out[r.pk] = text
    return out


def requester_next(req: OwnerRequest) -> str:
    """The requester's "what happens next" sentence (WD-HOME-020), never a
    staff note."""
    from core.dates import short_date

    who = answerer()
    if req.state == RequestState.RESOLVED:
        return "Marked resolved. If it isn't, reopen it below."
    if not req.is_open:
        return ""
    if req.first_response_at:
        return f"{who.capitalize()} has answered below. Reply if you need anything more."
    by = f" by {short_date(req.respond_by)}" if req.respond_by else ""
    return f"We have your request. {who.capitalize()} answers{by}, and you will get an email."


def assign_request(req: OwnerRequest, person, *, actor, request=None) -> OwnerRequest:
    """Assign to a board member or manager (``person`` None clears it)."""
    require(actor, "request.manage")
    conflicts.refuse(
        actor, req, area="request", action="assign", request=request, error=OperationsError
    )
    if person is not None:
        from core.policy import can

        if not (person.user_id and can(person.user, "request.manage")):
            raise OperationsError("Assign requests to a board member or the manager.")
    OwnerRequest.objects.unscoped("assign").filter(pk=req.pk).update(assignee=person)
    req.assignee = person
    record_event(
        "request.assigned",
        actor=actor,
        request=request,
        target=req,
        metadata={"person_id": person.pk if person else None},
    )
    return req


def can_add_request_photos(actor, req: OwnerRequest) -> bool:
    """The person who raised an open request may add photos, while they may
    still raise requests for that home (not view-only, not a former owner);
    staff who work requests may too."""
    from core.policy import can

    if actor is SYSTEM or not getattr(actor, "is_authenticated", False):
        return False
    if can(actor, "request.manage") and not conflicts.own_matter(actor, req):
        return req.state not in (RequestState.WITHDRAWN, RequestState.CLOSED)
    return (
        req.is_open
        and req.requested_by_id == actor.pk
        and can(actor, "request.submit")
        and _may_raise_for(actor, req.lot_id)
    )


def request_to_work_order(req: OwnerRequest, *, actor, request=None) -> WorkOrder:
    """A maintenance or common-area report becomes a work order (once)."""
    require(actor, "workorder.manage")
    conflicts.refuse(
        actor, req, area="request", action="work_order", request=request, error=OperationsError
    )
    if req.request_type not in (RequestType.MAINTENANCE, RequestType.COMMON_AREA):
        raise OperationsError("Only maintenance and common area reports become work orders.")
    with transaction.atomic():
        locked = OwnerRequest.objects.unscoped("to work order").select_for_update().get(pk=req.pk)
        if locked.work_order_id:
            raise OperationsError("This request already has a work order.")
        wo = create_work_order(
            title=req.subject,
            description=f"From owner request #{req.pk}.\n\n{req.description}",
            common_area=req.common_area,
            actor=actor,
            request=request,
        )
        OwnerRequest.objects.unscoped("to work order").filter(pk=req.pk).update(work_order=wo)
        record_event(
            "request.work_order_created",
            actor=actor,
            request=request,
            target=req,
            metadata={"work_order_id": wo.pk},
        )
        # With the work order, or neither: read under the lock, so a request someone
        # resolved meanwhile is not started again.
        if locked.state == RequestState.SUBMITTED:
            OWNER_REQUEST.apply(locked, "start", actor=actor, request=request)
    req.refresh_from_db()
    return wo


def set_work_order_follow_up(wo: WorkOrder, on, *, actor, request=None) -> WorkOrder:
    require(actor, "workorder.manage")
    WorkOrder.objects.filter(pk=wo.pk).update(follow_up_on=on)
    wo.follow_up_on = on
    record_event(
        "followup.set",
        actor=actor,
        request=request,
        target=wo,
        metadata={"kind": "work_order", "object_id": wo.pk, "on": on.isoformat() if on else None},
    )
    return wo


# --- Committee tasks (authorization by governance.services) ---------------------------


def create_committee_task(
    *, committee_id: int, title: str, due_date=None, assignee=None, actor, request=None
) -> BoardTask:
    """Called only by governance.services after its membership check."""
    from governance.models import Committee
    from governance.services import require_committee_member

    require_committee_member(actor, Committee.objects.get(pk=committee_id))
    if not title.strip():
        raise OperationsError("A task needs a title.")
    task = BoardTask.objects.unscoped("create committee task: board tasks").create(
        title=title.strip()[:200],
        assignee=assignee,
        due_date=due_date,
        committee_id=committee_id,
        created_by=actor,
    )
    record_event("task.created", actor=actor, request=request, target=task)
    return task


def close_committee_task(
    task: BoardTask, *, committee_id: int, status: str, actor, request=None
) -> BoardTask:
    from governance.models import Committee
    from governance.services import require_committee_member

    require_committee_member(actor, Committee.objects.get(pk=committee_id))
    if task.committee_id != committee_id:
        raise OperationsError("That task belongs to another committee.")
    if status not in (TaskStatus.DONE, TaskStatus.DROPPED) or task.status != TaskStatus.OPEN:
        raise OperationsError("Only open tasks can be closed.")
    BoardTask.objects.unscoped("close committee task: board tasks").filter(pk=task.pk).update(
        status=status, closed_at=timezone.now()
    )
    task.status = status
    record_event(
        "task.closed", actor=actor, request=request, target=task, metadata={"status": status}
    )
    return task


# --- Contracts (recurring invoices, Milestone 3) -------------------------------------

from operations.models import Contract, ContractApproval, Schedule  # noqa: E402


def _contract_approvals_by_rule(cap_cents: int) -> int:
    """The invoice amount applied to a contract's cap: its approval rule
    (D181; by default two different board approvals at or above
    invoice.dual_approval_cents, otherwise one)."""
    from core import approval_rules

    return approval_rules.approvals_needed(CONTRACT_RULE, cap_cents)


def contract_approvals_required(contract) -> int:
    if contract.required_approvals is not None:
        return contract.required_approvals
    return _contract_approvals_by_rule(contract.amount_cap_cents)


def contract_approvers(contract) -> set[int]:
    """Board members who approved it, never counting the person who entered
    it (unless its approval rule lets the one who entered it approve)."""
    rows = ContractApproval.objects.filter(contract=contract)
    if not _starter_may_approve(CONTRACT_RULE, contract.amount_cap_cents):
        rows = rows.exclude(approver_id=contract.entered_by_id)
    return set(rows.values_list("approver_id", flat=True))


def _not_contract_entrant(obj, actor):
    if (
        actor is not SYSTEM
        and obj.entered_by_id == actor.pk
        and not _starter_may_approve(CONTRACT_RULE, obj.amount_cap_cents)
        and not _alone(obj, "contract.approve")
    ):
        return "You entered this contract; another board member must approve it."
    return None


def _contract_ready(obj, actor):
    problem = _not_contract_entrant(obj, actor)
    if problem:
        return problem
    if _alone(obj, "contract.approve"):
        return None
    have, need = len(contract_approvers(obj)), contract_approvals_required(obj)
    return None if have >= need else f"{need - have} more approval(s) needed."


CONTRACT = Workflow(
    "contract",
    [
        # Applied only by approve_contract once enough approvals are recorded.
        Transition(
            "approve",
            {"draft"},
            "active",
            "invoice.approve",
            "Approved by the board",
            guard=_contract_ready,
            note_required=True,
        ),
        Transition("discard", {"draft"}, "discarded", "contract.manage", "Discard"),
    ],
    # The stage tracker (D99).
    stages=Stages(
        "operations.contract",
        [
            stage("Entered", "draft", who="The board: approve it"),
            stage("Approved", "active"),
        ],
        [outcome("Discarded", "discarded")],
    ),
)


def approve_contract(contract: Contract, *, note: str, actor, request=None) -> Contract:
    """Record one board member's approval; the contract becomes active (and
    starts pre-approving invoices) once it has the approvals it needs - two
    different members, neither the entrant, when its cap is at or above the
    invoice two-approver threshold (review SEC-002)."""
    require(
        actor, "invoice.approve", second=bool(contract_approvers(contract))
    )  # D170: the second approval may come from the rest of the board
    if not note.strip():
        raise OperationsError("Please add a note: the minutes or resolution that approve it.")
    from core import approval_rules

    # Its approval rule's fresh check (D181; off unless the board sets it).
    approval_rules.require_fresh(CONTRACT_RULE, request, error=OperationsError)
    with transaction.atomic():
        contract = Contract.objects.select_for_update().get(pk=contract.pk)
        if contract.state != "draft":
            raise OperationsError("Only a contract waiting for approval can be approved.")
        entrant = contract.entered_by_id == actor.pk and not _starter_may_approve(
            CONTRACT_RULE, contract.amount_cap_cents
        )
        short = entrant or len(contract_approvers(contract)) + 1 < contract_approvals_required(
            contract
        )
        alone = short and approval_rules.fallback(
            CONTRACT_RULE, actor, request, started_at=contract.created_at
        )
        problem = None if alone else _not_contract_entrant(contract, actor)
        if problem:
            raise OperationsError(approval_rules.refusal(CONTRACT_RULE, problem))
        if actor.pk in contract_approvers(contract):
            raise OperationsError(
                approval_rules.refusal(
                    CONTRACT_RULE,
                    "You have already approved this contract; a different board "
                    "member must give the second approval.",
                )
            )
        # The row set to one board member: its entrant approves alone, with a
        # fresh check, recorded by name and emailed (B4).
        by_rule = approval_rules.starter_alone(
            CONTRACT_RULE,
            actor,
            request,
            is_starter=contract.entered_by_id == actor.pk and not alone,
            amount_cents=contract.amount_cap_cents,
            error=OperationsError,
            words="You entered this contract; a different board member must approve it.",
        )
        if alone or by_rule:
            approval_rules.record_alone(
                CONTRACT_RULE, actor, request, "contract.approve", contract, basis=alone or by_rule
            )
        ContractApproval.objects.create(
            contract=contract,
            approver=actor,
            amount_cap_cents=contract.amount_cap_cents,
            total_cap_cents=contract.total_cap_cents,
            note=note.strip()[:4000],
        )
        record_event(
            "contract.approval_given",
            actor=actor,
            request=request,
            target=contract,
            metadata={
                "have": len(contract_approvers(contract)),
                "need": contract_approvals_required(contract),
            },
        )
        if _contract_ready(contract, actor) is None:
            contract = CONTRACT.apply(contract, "approve", actor=actor, request=request, note=note)
    return contract


def create_contract(
    *,
    vendor: Vendor,
    title: str,
    category,
    schedule: str,
    amount_cap_cents: int,
    starts_on,
    citation: str,
    ends_on=None,
    total_cap_cents: int | None = None,
    actor,
    request=None,
) -> Contract:
    require(actor, "contract.manage")
    title = " ".join((title or "").split())[:200]
    citation = " ".join((citation or "").split())[:200]
    if not title or not citation:
        raise OperationsError("A contract needs a title and the resolution that approves it.")
    if schedule not in Schedule.values:
        raise OperationsError("Choose how often the vendor invoices.")
    if not amount_cap_cents or amount_cap_cents <= 0:
        raise OperationsError("Set the most one invoice may be.")
    if ends_on and ends_on < starts_on:
        raise OperationsError("A contract cannot end before it starts.")
    if total_cap_cents is not None and total_cap_cents < amount_cap_cents:
        raise OperationsError(
            "The contract's total cannot be less than the most one invoice may be."
        )
    contract = Contract.objects.create(
        vendor=vendor,
        title=title,
        category=category,
        schedule=schedule,
        amount_cap_cents=amount_cap_cents,
        total_cap_cents=total_cap_cents,
        starts_on=starts_on,
        ends_on=ends_on,
        citation=citation,
        entered_by=actor,
        # Fixed now, so changing the threshold rule later cannot reduce it.
        required_approvals=_contract_approvals_by_rule(amount_cap_cents),
    )
    record_event(
        "contract.entered",
        actor=actor,
        request=request,
        target=contract,
        metadata={
            "amount_cap_cents": amount_cap_cents,
            "total_cap_cents": total_cap_cents,
            "schedule": schedule,
        },
    )
    return contract


def end_contract(contract: Contract, *, ends_on, actor, request=None) -> Contract:
    """Set the last day an active contract covers (once)."""
    require(actor, "contract.manage")
    with transaction.atomic():
        contract = Contract.objects.select_for_update().get(pk=contract.pk)
        if contract.state != "active" or contract.ends_on is not None:
            raise OperationsError("Only an open-ended active contract can be given an end date.")
        if ends_on < contract.starts_on:
            raise OperationsError("A contract cannot end before it starts.")
        Contract.objects.filter(pk=contract.pk).update(ends_on=ends_on)
        contract.ends_on = ends_on
    record_event(
        "contract.ended",
        actor=actor,
        request=request,
        target=contract,
        metadata={"ends_on": ends_on.isoformat()},
    )
    return contract


def contract_status(contract: Contract, on=None) -> dict:
    """This period's invoice (if received) and spend to date."""
    on = on or timezone.localdate()
    period = contract.period_for(on)
    invoices = list(contract.invoices.exclude(state__in=["void", "rejected"]))
    return {
        "period": period,
        # Also one with the board, or approved by it, which holds no period (``_contract_period``).
        "this_period": next(
            (i for i in invoices if i.contract_period == period),
            next(
                (
                    i
                    for i in invoices
                    if not i.contract_period
                    and i.state != "draft"
                    and contract.period_for(i.invoice_date) == period
                ),
                None,
            ),
        ),
        "total_cents": sum(i.amount_cents for i in invoices),
        "count": len(invoices),
    }


# --- Compliance calendar (Milestone 4) ------------------------------------------------

import calendar as _calendar  # noqa: E402
import datetime as _dt  # noqa: E402

from operations.models import ComplianceItem, Recurrence  # noqa: E402


def _add_months(day: _dt.date, months: int, anchor: int | None = None) -> _dt.date:
    month = day.month - 1 + months
    year, month = day.year + month // 12, month % 12 + 1
    want = anchor or day.day
    return _dt.date(year, month, min(want, _calendar.monthrange(year, month)[1]))


def next_due(item: ComplianceItem) -> _dt.date | None:
    step = {Recurrence.MONTHLY: 1, Recurrence.QUARTERLY: 3, Recurrence.ANNUAL: 12}.get(
        item.recurrence
    )
    return _add_months(item.due_on, step, item.anchor_day) if step else None


def save_compliance_item(
    *, item=None, actor, request=None, seen_due_on=None, **fields
) -> ComplianceItem:
    """``seen_due_on``: the due date the edit form was opened with. A deadline
    marked done meanwhile has moved on, and an old form must not move it back."""
    require(actor, "compliance.manage")
    title = " ".join((fields.get("title") or "").split())[:200]
    if not title or not fields.get("due_on"):
        raise OperationsError("An item needs a title and a due date.")
    fields["title"] = title
    from operations.models import ComplianceCategory

    if fields.get("category") not in ComplianceCategory.values:
        raise OperationsError("Choose a category.")
    if fields.get("recurrence") not in Recurrence.values:
        raise OperationsError("Choose how often it repeats.")
    remind = fields.get("remind_days", 30)
    if not isinstance(remind, int) or not 0 <= remind <= 365:
        raise OperationsError("Remind between 0 and 365 days before.")
    fields["anchor_day"] = fields["due_on"].day
    if item is not None and item.due_on == fields["due_on"]:
        # The date was not touched: a monthly 31st that stands on February 28 goes on
        # to March 31.
        fields.pop("anchor_day")
    if item is None:
        item = ComplianceItem.objects.unscoped("save compliance item: compliance items").create(
            **fields
        )
    else:
        rows = ComplianceItem.objects.unscoped("save compliance item: compliance items").filter(
            pk=item.pk
        )
        if seen_due_on is not None:
            # A one-off item marked done keeps its date and leaves the calendar.
            rows = rows.filter(due_on=seen_due_on, active=True)
        if not rows.update(**fields):
            raise OperationsError(
                "This deadline changed since you opened it. Check its due date and edit it again."
            )
        item.refresh_from_db()
    record_event("compliance.saved", actor=actor, request=request, target=item)
    return item


def complete_compliance_item(
    item: ComplianceItem, *, actor, done_on=None, seen_due_on=None, request=None
):
    """Mark done; a recurring item moves to its next due date. Only if it is
    still due on the date the person saw, so a double-click cannot skip a
    period (BUG-015)."""
    require(actor, "compliance.manage")
    done_on = done_on or timezone.localdate()
    nxt = next_due(item)
    fields = {"last_done_on": done_on}
    if nxt:
        fields.update(due_on=nxt, reminded_for=None)
    else:
        fields.update(active=False)
    updated = (
        ComplianceItem.objects.unscoped("complete compliance item: compliance items")
        .filter(pk=item.pk, due_on=seen_due_on or item.due_on, active=True)
        .update(**fields)
    )
    if not updated:
        raise OperationsError("Already marked done.")
    record_event(
        "compliance.done",
        actor=actor,
        request=request,
        target=item,
        metadata={"recurring": bool(nxt)},
    )
    item.refresh_from_db()
    return item


def due_soon(on=None):
    on = on or timezone.localdate()
    out = []
    for item in ComplianceItem.objects.unscoped("due soon: compliance items").filter(active=True):
        if item.due_on - _dt.timedelta(days=item.remind_days) <= on:
            out.append(item)
    return out


def compliance_reminder_needed(args, user=None) -> bool:
    """Whether one of these items is still to be done by its date (``core.reminders``):
    "item=date" each."""
    items = ComplianceItem.objects.unscoped("compliance reminder still needed").filter(
        active=True, pk__in=[a.partition("=")[0] for a in args]
    )
    return any(f"{i.pk}={i.due_on}" in args for i in items)


def _compliance_subject(fresh) -> str:
    first = min(fresh, key=lambda i: i.due_on)
    more = len(fresh) - 1
    tail = f" (+{more} more)" if more else ""
    return f"Compliance: {first.title} due {first.due_on:%B} {first.due_on.day}{tail}"[:200]


def send_compliance_reminders(on=None, *, again: bool = False) -> int:
    """Email the board once per due date when an item enters its window (``again``: a
    later try the same morning). Raises ``MailNotSent`` when the mail service failed."""
    from django.conf import settings

    from community.services import board_emails

    on = on or timezone.localdate()
    fresh = [i for i in due_soon(on) if i.reminded_for != i.due_on]
    if not fresh:
        return 0
    lines = "\n".join(
        f"- {i.title}: due {i.due_on:%B %-d, %Y}" + (" (overdue)" if i.due_on < on else "")
        for i in fresh
    )
    body = (
        f"These items are coming up on the compliance calendar:\n\n{lines}\n\n"
        "What to do: finish each one by its due date, then mark it done on the compliance "
        f"calendar:\n{settings.PORTAL_BASE_URL}/board/compliance/\n\n-- \n{settings.SITE_NAME}"
    )
    from comms.notify import mail_board
    from core import reminders
    from core.email import mail_tried

    with mail_tried(again) as counts:
        mail_board(
            board_emails(),
            subject=_compliance_subject(fresh),
            body=body,
            area="Compliance",
            due=min(i.due_on for i in fresh),
            # Asked again when a digest goes: marked done by then, it isn't listed.
            reminder=reminders.ref("compliance", *(f"{i.pk}={i.due_on}" for i in fresh)),
        )
    if counts.lost:
        from operations.tasks import MailNotSent

        raise MailNotSent("the deadline reminders could not be emailed")  # not marked
    for i in fresh:
        ComplianceItem.objects.unscoped("send compliance reminders: compliance items").filter(
            pk=i.pk
        ).update(reminded_for=i.due_on)
    return len(fresh)


COMPLIANCE_STARTERS = [
    # (title, category, month, day, recurrence, remind_days, notes)
    (
        "Association insurance renewal (property, liability, D&O, fidelity)",
        "insurance",
        None,
        None,
        "annual",
        60,
        "Get renewal quotes; check limits against the Declaration.",
    ),
    (
        "Federal tax return (Form 1120-H)",
        "tax",
        4,
        15,
        "annual",
        45,
        "Due the 15th day of the 4th month after the fiscal year ends.",
    ),
    (
        "Pennsylvania corporate annual report",
        "corporate",
        None,
        None,
        "annual",
        45,
        "Check the due date with the PA Department of State.",
    ),
    (
        "Reserve study update",
        "reserve",
        None,
        None,
        "annual",
        90,
        "Many associations update every 3-5 years; set the real date.",
    ),
    (
        "Annual owners' meeting and election",
        "governance",
        None,
        None,
        "annual",
        75,
        "Notice to owners 10 to 60 days before (68 Pa.C.S. § 5308).",
    ),
    ("Snow removal contract", "contract", 10, 1, "annual", 30, ""),
]


def add_starter_items(*, actor) -> int:
    """Suggested items to edit; dates the board doesn't know yet are set a year
    out so they show up for review."""
    require(actor, "compliance.manage")
    today = timezone.localdate()
    added = 0
    for title, category, month, day, recurrence, remind, notes in COMPLIANCE_STARTERS:
        if (
            ComplianceItem.objects.unscoped("add starter items: compliance items")
            .filter(title=title)
            .exists()
        ):
            continue
        if month:
            due = _dt.date(today.year, month, day)
            if due < today:
                due = _dt.date(today.year + 1, month, day)
        else:
            due = _add_months(today, 12)
        ComplianceItem.objects.unscoped("add starter items: compliance items").create(
            title=title,
            category=category,
            due_on=due,
            recurrence=recurrence,
            remind_days=remind,
            notes=notes,
        )
        added += 1
    if added:
        # Every change is audited: the starter items were the one compliance
        # write without an event (found by the simulation, 0.47.0).
        record_event(
            "compliance.starters_added",
            actor=None if actor is SYSTEM else actor,
            metadata={"count": added},
        )
    return added


def vendor_email_addresses(limit: int = 2000) -> list[str]:
    """Vendors' email addresses, lower case (read only; the inbox's phishing
    check compares a sender's domain with known contacts' domains, 0.77.0)."""
    from operations.models import Vendor

    return [
        v.strip().lower()
        for v in Vendor.objects.exclude(email="").values_list("email", flat=True)[:limit]
        if v
    ]


def vendor_types_by_email(limit: int = 2000) -> dict[str, str]:
    """Vendors' email addresses (lower case) and what each does (its
    services, else "Vendor"), for the Inbox's sender line (D200; read only)."""
    from operations.models import Vendor

    out: dict[str, str] = {}
    for email, services in Vendor.objects.exclude(email="").values_list("email", "services")[
        :limit
    ]:
        key = (email or "").strip().lower()
        if key and key not in out:
            out[key] = (services or "").strip()
    return out


def vendor_uses_email(value: str, *, domain: bool = False) -> bool:
    """Whether a vendor's email is ``value`` (or, with ``domain``, ends with
    ``value``, e.g. "@example.org"). The association inbox never blocks a
    vendor (comms.inbox_receive.block_sender)."""
    from operations.models import Vendor

    value = (value or "").strip()
    if not value:
        return False
    if domain:
        return Vendor.objects.filter(email__iendswith=value).exists()
    return Vendor.objects.filter(email__iexact=value).exists()
