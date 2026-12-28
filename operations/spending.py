"""Spending controls before an invoice is approved (0.55, invoice UX).

What the board sees on an invoice before approving it, and what approval
checks:

- the invoice file: Approve is refused until a file is attached that passes
  the upload rules and the malware scan (``has_clean_file``);
- the budget line it is coded to (``ledger.services.budget_position``): the
  budget for the year, spent so far (approved and paid invoices, so
  approved-but-unpaid count), this invoice and what is left after it;
- the contract it is under, if any: the contract's total (not to exceed),
  spent so far against it, warnings at 80% and 100%;
- the work order it is for, if any: its approved estimate, invoiced so far
  and whether this invoice takes it more than the rule
  ``workorder.estimate_over_percent`` over.

Over budget, over the contract's total or over the estimate by more than the
rule, approval stays possible but needs a note saying why
(``approval_problem``). Who approves and how many approvals an invoice needs
are unchanged (``operations.services``).

Work order estimates: the manager or a board member records the vendor's
quote (amount and quote file); a board member other than the person who
entered it approves it, never one the vendor's conflict disclosure names.
The work order with its approved estimate is the association's spending
authorization; there are no separate purchase orders (D150).

Contracts: a recurring contract whose next invoice is overdue by the
contract's interval plus ``contract.missing_invoice_grace_days`` (a monthly
contract with no invoice for 45 days), and contracts at 80% or more of their
total, are My items for the board and manager.
"""

from __future__ import annotations

import datetime

from django.db import transaction
from django.db.models import Max, Q, Sum
from django.utils import timezone

from audit.services import record_event
from community.rules import rule
from core import conflicts
from core.money import format_cents
from core.policy import require

SPENT_STATES = ("approved", "paid")
LIVE_STATES_EXCLUDED = ("void", "rejected")
NEAR_PERCENT = 80
QUOTE_LABEL = "Quote"
INTERVAL_DAYS = {"monthly": 30, "quarterly": 91, "annual": 365}


class SpendingError(ValueError):
    pass


# --- The invoice file -------------------------------------------------------------------


def has_clean_file(invoice) -> bool:
    """At least one file on the invoice passes the scan rule (the same rule
    as every stored file: documents.services.scan_allows_download)."""
    from documents.attachments import attachments_for

    return _a_clean_one(attachments_for(invoice))


def _a_clean_one(attachments) -> bool:
    from documents.attachments import current_scan
    from documents.services import scan_allows_download

    return any(scan_allows_download(current_scan(a)) for a in attachments)


def read_together(invoices) -> dict:
    """The ``memo`` for a page that shows ``approval_view`` of many invoices: their files
    and what was read on their bills, in three reads and not three each (D-SPEED-SHARED)."""
    from documents.models import Attachment
    from operations.models import BillReading, Invoice

    ids = [invoice.pk for invoice in invoices]
    files: dict[int, list] = {pk: [] for pk in ids}
    if ids:
        for attachment in Attachment.objects.filter(
            owner_type=Invoice._meta.label_lower, owner_id__in=[str(pk) for pk in ids]
        ).prefetch_related("scans"):
            files[int(attachment.owner_id)].append(attachment)
    readings = {
        reading.invoice_id: reading
        for reading in BillReading.objects.select_related("confirmed_by").filter(invoice_id__in=ids)
    }
    return {"files": files, "readings": {pk: readings.get(pk) for pk in ids}}


# --- The budget line --------------------------------------------------------------------


def budget_view(invoice, memo: dict | None = None) -> dict:
    """The invoice's budget line for the year of its date, with this invoice
    and what is left after it. ``memo``: kept by a caller that checks many
    invoices on one page (``ledger.services.budget_position``)."""
    from ledger import services as ledger_services

    if invoice.fund == "reserve":  # never uses up an operating line (#715)
        return {"found": False, "fiscal_year": None, "adopted": False, "reserve": True}
    pos = ledger_services.budget_position(
        invoice.category_id, invoice.invoice_date, exclude_invoice=invoice, memo=memo
    )
    if pos is None:
        return {"found": False, "fiscal_year": None, "adopted": False}
    if not pos["lines"]:
        return {"found": False, "fiscal_year": pos["fiscal_year"], "adopted": pos["adopted"]}
    left = pos["budget_cents"] - pos["spent_cents"] - invoice.amount_cents
    return {
        **pos,
        "found": True,
        "this_cents": invoice.amount_cents,
        "left_cents": left,
        "over": left < 0,
        "over_by_cents": -left if left < 0 else 0,
    }


# --- Contracts --------------------------------------------------------------------------


def closed_unpaid(invoices) -> int:
    """What of these invoices was closed without paying (D-BILL-LESS): never spent."""
    from operations.models import InvoicePayment, PaymentMethod

    rows = InvoicePayment.objects.filter(
        method=PaymentMethod.LESS, invoice__in=invoices.order_by().values("pk")
    )
    return rows.aggregate(s=Sum("amount_cents"))["s"] or 0


def invoices_cost(invoices) -> int:
    """What these invoices cost: their amounts, less what was closed without paying."""
    return (invoices.aggregate(s=Sum("amount_cents"))["s"] or 0) - closed_unpaid(invoices)


def contract_spent_cents(contract, *, exclude_invoice_id=None) -> int:
    """Approved and paid invoices under the contract (approved-unpaid count)."""
    from operations.models import Invoice

    rows = Invoice.objects.filter(contract=contract, state__in=SPENT_STATES)
    if exclude_invoice_id:
        rows = rows.exclude(pk=exclude_invoice_id)
    return invoices_cost(rows)


def _level(percent: int) -> str:
    if percent > 100:
        return "over"
    if percent == 100:
        return "reached"
    if percent >= NEAR_PERCENT:
        return "near"
    return ""


def contract_view(contract, invoice=None) -> dict:
    """Spend against the contract's total (not to exceed). With ``invoice``:
    what it would be after that invoice (left out of spent so far)."""
    total = contract.total_cap_cents
    spent = contract_spent_cents(contract, exclude_invoice_id=invoice.pk if invoice else None)
    this = invoice.amount_cents if invoice is not None else 0
    after = spent + this
    out = {
        "contract": contract,
        "total_cents": total,
        "spent_cents": spent,
        "this_cents": this,
        "after_cents": after,
        "has_total": total is not None,
    }
    if total:
        percent = after * 100 // total
        out.update(
            percent=percent,
            bar_percent=min(100, percent),
            level=_level(percent if after <= total else 101),
            left_cents=total - after,
            over=after > total,
        )
    else:
        out.update(percent=None, bar_percent=0, level="", left_cents=None, over=False)
    return out


# --- Work order estimates -------------------------------------------------------------


def latest_estimate(work_order):
    from operations.models import WorkOrderEstimate

    return WorkOrderEstimate.objects.filter(work_order=work_order).first()


def approved_estimate(work_order):
    """The newest estimate a board member approved, or None."""
    from operations.models import WorkOrderEstimate

    return (
        WorkOrderEstimate.objects.filter(work_order=work_order, approvals__isnull=False)
        .distinct()
        .first()
    )


def work_order_invoiced_cents(work_order, *, exclude_invoice_id=None) -> int:
    from operations.models import Invoice

    rows = Invoice.objects.filter(work_order=work_order).exclude(state__in=LIVE_STATES_EXCLUDED)
    if exclude_invoice_id:
        rows = rows.exclude(pk=exclude_invoice_id)
    return invoices_cost(rows)


def estimate_view(work_order, invoice=None) -> dict:
    """The work order's approved estimate against what is invoiced on it
    (every invoice not void or rejected; with ``invoice``, including it)."""
    estimate = approved_estimate(work_order)
    latest = latest_estimate(work_order)
    invoiced = work_order_invoiced_cents(
        work_order, exclude_invoice_id=invoice.pk if invoice else None
    )
    if invoice is not None and invoice.state not in LIVE_STATES_EXCLUDED:
        invoiced += invoice.amount_cents
    limit = rule("workorder.estimate_over_percent")
    limit = 10 if limit is None else int(limit)
    out = {
        "work_order": work_order,
        "estimate": estimate,
        "pending": latest if latest is not None and latest != estimate else None,
        "invoiced_cents": invoiced,
        "limit_percent": limit,
        "flagged": False,
        "over_percent": 0,
    }
    if estimate is not None:
        over = invoiced - estimate.amount_cents
        over_percent = over * 100 // estimate.amount_cents if over > 0 else 0
        out.update(
            over_cents=max(0, over),
            over_percent=over_percent,
            # Over by more than the rule's percent (in cents, no rounding).
            flagged=over > 0 and over * 100 > estimate.amount_cents * limit,
        )
    return out


def _quote_files(work_order):
    from documents.attachments import attachments_for

    return attachments_for(work_order).filter(label=QUOTE_LABEL)


def has_clean_quote(work_order) -> bool:
    from documents.attachments import current_scan
    from documents.services import scan_allows_download

    return any(scan_allows_download(current_scan(a)) for a in _quote_files(work_order))


_NOT_SAID = object()  # no page showed a vendor (a caller other than the form)


def record_estimate(
    work_order,
    *,
    amount_cents: int,
    quote,
    note: str = "",
    vendor_id=_NOT_SAID,
    actor,
    request=None,
):
    """The vendor's quote for a work order: its amount and the quote file
    (checked and scanned like every upload). A revised quote is a new
    estimate that needs its own approval. ``vendor_id``: the vendor the page
    showed, None when it showed none; refused when the work order has another
    one by now (SIR-6258, 0.169 review SIR-506)."""
    from core.locks import lock
    from operations.models import WorkOrder

    require(actor, "workorder.manage")
    with transaction.atomic():
        lock(WorkOrder, work_order.pk)  # a change of vendor takes it too
        work_order.refresh_from_db()
        if vendor_id is not _NOT_SAID and vendor_id != work_order.vendor_id:
            raise SpendingError(
                "The work order's vendor changed while you filled this in: check whose quote it is."
            )
        return _record_estimate(work_order, amount_cents, quote, note, actor, request)


def _record_estimate(work_order, amount_cents: int, quote, note: str, actor, request):
    from documents.attachments import attach
    from documents.services import DocumentError
    from operations.models import WorkOrderEstimate

    if work_order.state in ("closed", "cancelled"):
        raise SpendingError("This work order is closed: no new estimate.")
    if work_order.vendor_id is None:
        raise SpendingError(
            "Choose the work order's vendor first: a quote is approved for the vendor who gave it."
        )
    if not isinstance(amount_cents, int) or amount_cents <= 0:
        raise SpendingError("Enter the quoted amount.")
    if quote is None:
        raise SpendingError("Attach the vendor's quote (a PDF or a photo).")
    try:
        attach(work_order, quote, actor=actor, label=QUOTE_LABEL, request=request)
    except DocumentError as exc:
        raise SpendingError(f"The quote was not accepted: {exc}") from exc
    estimate = WorkOrderEstimate.objects.create(
        work_order=work_order,
        vendor_id=work_order.vendor_id,
        amount_cents=amount_cents,
        note=" ".join((note or "").split())[:500],
        entered_by=actor,
    )
    record_event(
        "work_order.estimate_recorded",
        actor=actor,
        request=request,
        target=work_order,
        metadata={"estimate_id": estimate.pk, "amount_cents": amount_cents},
    )
    return estimate


VENDOR_CHANGED = (
    "The work order's vendor changed after this quote was recorded: record the new "
    "vendor's quote first."
)


def _vendor_changed(estimate) -> bool:
    """An estimate recorded before its vendor was kept names none."""
    return estimate.vendor_id is not None and estimate.vendor_id != estimate.work_order.vendor_id


def estimate_block_reason(estimate, actor) -> str | None:
    """Why ``actor`` may not approve this estimate now, or None (for the
    page; the service checks again)."""
    from core import policy

    if not policy.can(actor, "invoice.approve"):
        return "Board members approve estimates."
    if estimate.approvals.filter(approver=actor).exists():
        return "You approved this estimate."
    if conflicts.own_matter(actor, estimate):
        return conflicts.note_for(estimate, actor)
    if _vendor_changed(estimate):
        return VENDOR_CHANGED
    from core import approval_rules

    # Never a button the service refuses (owner report 2026-12-12): the one
    # who entered it sees Approve only when the approval rules let them
    # finish alone (the rule, setup mode, sole board member).
    if estimate.entered_by_id == actor.pk and not approval_rules.starter_could_finish(
        ESTIMATE_RULE, actor, started_at=estimate.created_at
    ):
        return (
            "Waiting for another board member: you entered this estimate, so a board "
            "member other than you approves it."
        )
    return _quote_problem(estimate) or None


QUOTE_WAITING = "Waiting for the quote file's malware scan."
QUOTE_REFUSED = "This quote's file can't be used. Record the quote again with a clean file."


def _quote_problem(estimate) -> str:
    """Why this estimate's own file stops its approval ("" when it passed the scan): an
    older quote that passed says nothing about it."""
    from operations.work_order_send import _quote_for, quote_refused

    if _quote_for(estimate) is not None:
        return ""
    return QUOTE_REFUSED if quote_refused(estimate) else QUOTE_WAITING


ESTIMATE_RULE = "workorder.estimate"  # its approval rule (D181, core.approval_rules)


def approve_estimate(estimate, *, note: str = "", actor, request=None):
    """A board member approves the work order's newest estimate: never the
    manager, never the person who entered it (unless initial setup mode lets
    one board member act alone, D112), never one the vendor's conflict
    disclosure names (D65), and only with a clean quote file attached. It
    authorizes the work; each invoice is still approved as usual."""
    from core import approval_rules
    from core.locks import lock
    from operations.models import WorkOrder, WorkOrderEstimate, WorkOrderEstimateApproval

    # D170 (0.60.0 review EXP-002): a narrowed first approval; the second may
    # come from the rest of the board.
    require(
        actor,
        "invoice.approve",
        second=WorkOrderEstimateApproval.objects.filter(estimate=estimate).exists(),
    )
    conflicts.refuse(
        actor, estimate, area="work_order", action="approve_estimate", request=request,
        error=SpendingError,
    )  # fmt: skip
    # The row's fresh check, when it is on, for every approver (CodeRabbit
    # sweep), not only one completing it alone.
    approval_rules.require_fresh(ESTIMATE_RULE, request, error=SpendingError)
    with transaction.atomic():
        lock(WorkOrder, estimate.work_order_id)
        estimate = WorkOrderEstimate.objects.select_related("work_order").get(pk=estimate.pk)
        wo = estimate.work_order
        if wo.state in ("closed", "cancelled"):
            raise SpendingError("This work order is closed.")
        if latest_estimate(wo).pk != estimate.pk:
            raise SpendingError("A newer estimate replaced this one: approve that one instead.")
        if _vendor_changed(estimate):
            raise SpendingError(VENDOR_CHANGED)
        if problem := _quote_problem(estimate):
            raise SpendingError(
                "This quote's file has not passed the malware scan yet: approve once it has."
                if problem == QUOTE_WAITING
                else problem
            )
        if WorkOrderEstimateApproval.objects.filter(estimate=estimate, approver=actor).exists():
            raise SpendingError("You have already approved this estimate.")
        alone = ""
        if estimate.entered_by_id == actor.pk:
            alone = approval_rules.alone(
                ESTIMATE_RULE, actor, request, started_at=estimate.created_at
            )
            if not alone:
                raise SpendingError(
                    approval_rules.refusal(
                        ESTIMATE_RULE,
                        "You entered this estimate; another board member must approve it.",
                    )
                )
        if alone:
            approval_rules.record_alone(
                ESTIMATE_RULE, actor, request, "workorder.estimate_approve", estimate, basis=alone
            )
        approval = WorkOrderEstimateApproval.objects.create(
            estimate=estimate,
            approver=actor,
            amount_cents=estimate.amount_cents,
            note=" ".join((note or "").split())[:500],
        )
        record_event(
            "work_order.estimate_approved",
            actor=actor,
            request=request,
            target=wo,
            metadata={"estimate_id": estimate.pk, "amount_cents": estimate.amount_cents},
        )
    return approval


# --- Before approval ----------------------------------------------------------------------


def approval_view(invoice, memo: dict | None = None) -> dict:
    """Everything the invoice page shows before approval, and the warnings
    that make a note required. ``memo``: shared by a caller that checks many
    invoices on one page (My items), so the year's budget and books are read
    once (D-SPEED-NAV), and their files too when it comes from ``read_together``."""
    budget = budget_view(invoice, memo)
    contract = contract_view(invoice.contract, invoice) if invoice.contract_id else None
    estimate = estimate_view(invoice.work_order, invoice) if invoice.work_order_id else None
    warnings = []
    if budget["found"] and budget["over"]:
        warnings.append(
            (
                "over_budget",
                f"Over budget: this invoice takes {', '.join(budget['lines'])} "
                f"{format_cents(budget['over_by_cents'])} over its FY{budget['fiscal_year']} "
                "budget.",
            )
        )
    if contract and contract["over"]:
        warnings.append(
            (
                "over_contract",
                f"Over the contract's total: {format_cents(contract['after_cents'])} against "
                f"{format_cents(contract['total_cents'])} not to exceed.",
            )
        )
    if estimate and estimate["flagged"]:
        warnings.append(
            (
                "over_estimate",
                f"Over the approved estimate by {estimate['over_percent']}% "
                f"({format_cents(estimate['over_cents'])}; the rule flags more than "
                f"{estimate['limit_percent']}%).",
            )
        )
    # D-BILL-READ: what the person who entered the bill was warned about.
    from operations import bills

    memo = memo or {}
    if invoice.pk in memo.get("readings", ()):
        warnings += bills.warnings_from(invoice, memo["readings"][invoice.pk])
    else:
        warnings += bills.approver_warnings(invoice)
    files = memo.get("files", {})
    return {
        "budget": budget,
        "contract": contract,
        "estimate": estimate,
        "has_file": _a_clean_one(files[invoice.pk])
        if invoice.pk in files
        else has_clean_file(invoice),
        "warnings": [text for _key, text in warnings],
        "warning_keys": [key for key, _text in warnings],
    }


def warning_keys(invoice) -> list[str]:
    return approval_view(invoice)["warning_keys"]


def approval_problem(invoice, note: str) -> str | None:
    """Why the invoice cannot be approved with this note, or None."""
    if not has_clean_file(invoice):
        return (
            "Attach the invoice file before approving: no file on this invoice has passed "
            "the upload checks and the malware scan yet."
        )
    view = approval_view(invoice)
    if view["warnings"] and not (note or "").strip():
        return f"{view['warnings'][0]} Add a note saying why you approve it anyway."
    return None


# --- My items -----------------------------------------------------------------------------


def _interval_days(contract) -> int:
    grace = rule("contract.missing_invoice_grace_days")
    return INTERVAL_DAYS.get(contract.schedule, 30) + (15 if grace is None else int(grace))


def missing_invoices(today: datetime.date | None = None) -> list[tuple]:
    """(contract, last invoice or start date, days since) for each active
    contract covering today whose next invoice has not arrived within its
    interval plus the grace rule."""
    from operations.models import Contract

    today = today or timezone.localdate()
    out = []
    for contract in (
        Contract.objects.filter(state="active")
        .select_related("vendor")
        .annotate(
            last_invoice=Max(
                "invoices__invoice_date", filter=~Q(invoices__state__in=LIVE_STATES_EXCLUDED)
            )
        )
    ):
        if not contract.covers(today):
            continue
        since = max(contract.last_invoice or contract.starts_on, contract.starts_on)
        days = (today - since).days
        if days >= _interval_days(contract):
            out.append((contract, since, days))
    return out


def my_items(user, today: datetime.date | None = None) -> list:
    """Missing contract invoices, and contracts at 80% or more of their
    total, for whoever enters invoices (board, manager)."""
    from django.urls import reverse

    from core.dates import short_date
    from core.my_items import Item
    from core.policy import can
    from operations.models import Contract

    if not can(user, "invoice.enter"):
        return []
    from operations import bills, service_invoices

    today = today or timezone.localdate()
    out = bills.my_items(user)  # bills uploaded, not entered yet (D-BILL-READ)
    out += service_invoices.my_items(user)
    for contract, since, days in missing_invoices(today):
        out.append(
            Item(
                "Invoices",
                f"No invoice from {contract.vendor.name} for {contract.title} in {days} days",
                f"{contract.get_schedule_display()} contract; last "
                f"{'invoice' if since != contract.starts_on else 'start'} "
                f"{short_date(since)}. Ask the vendor, or check the mail.",
                reverse("contract_detail", args=[contract.pk]),
                "warning",
                nav="contracts",
                icon="receipt",
            )
        )
    for contract in Contract.objects.filter(
        state="active", total_cap_cents__isnull=False
    ).select_related("vendor"):
        view = contract_view(contract)
        if view["level"]:
            out.append(
                Item(
                    "Invoices",
                    f"{contract.title}: {view['percent']}% of its total spent",
                    f"{format_cents(view['spent_cents'])} of "
                    f"{format_cents(view['total_cents'])} not to exceed"
                    + (": the next invoices need the usual approvals." if view["percent"] >= 100
                       else "."),
                    reverse("contract_detail", args=[contract.pk]),
                    "danger" if view["percent"] >= 100 else "warning",
                    nav="contracts",
                    icon="receipt",
                )
            )  # fmt: skip
    return out


# --- Waiting for a board member's approval (2026-12-12 sweep) ---------------------------------


def waiting_estimates() -> list:
    """Open work orders whose newest estimate no board member has approved."""
    from operations.models import WorkOrder, WorkOrderEstimate

    open_ids = WorkOrder.objects.exclude(state__in=("closed", "cancelled")).values_list(
        "pk", flat=True
    )
    newest = (
        WorkOrderEstimate.objects.filter(work_order_id__in=open_ids)
        .values("work_order_id")
        .annotate(last=Max("pk"))
        .values_list("last", flat=True)
    )
    return list(
        WorkOrderEstimate.objects.filter(pk__in=newest, approvals__isnull=True)
        .select_related("work_order")
        .order_by("created_at", "pk")[:100]
    )


def refused_quote_items(user, waiting=None) -> list:
    """My items of whoever recorded a quote whose file was refused: the estimate can't be
    approved, so it is recorded again with a clean file (#592). ``waiting``:
    ``waiting_estimates()``, when the caller has it."""
    from django.urls import reverse

    from core import policy
    from core.my_items import Item
    from operations.work_order_send import quote_refused

    if not policy.can(user, "workorder.manage"):
        return []
    out = []
    for est in waiting_estimates() if waiting is None else waiting:
        if est.entered_by_id != user.pk or not quote_refused(est):
            continue
        link = reverse("work_order_detail", args=[est.work_order_id])
        out.append(
            Item(
                "Work orders",
                f"Record a quote again: {est.work_order}",
                "The upload check refused its file, so no one can approve the estimate of "
                f"{format_cents(est.amount_cents)}. Ask the vendor for another copy.",
                link,
                "warning",
                action_label="Open",
                action_url=link,
            )
        )
    return out


def approval_items(user, waiting=None) -> list:
    """My items (and so the dashboard): a work order's estimate and a draft
    contract waiting for this board member's approval. Both waited unseen on
    their own pages before (2026-12-12 sweep, owner report on write-offs)."""
    from django.urls import reverse

    from core import policy
    from core.my_items import Item
    from operations import services as ops
    from operations.models import Contract

    if not policy.can(user, "invoice.approve", second=True):
        return []
    out = []
    first_ok = policy.can(user, "invoice.approve")
    for est in waiting_estimates() if waiting is None else waiting:
        if not first_ok:
            continue  # D170: the first approval is the narrowed one
        reason = estimate_block_reason(est, user)
        if reason is not None and reason != QUOTE_WAITING:
            continue
        link = reverse("work_order_detail", args=[est.work_order_id])
        detail = "Approve the estimate on the work order (a board member other than the one who "
        detail += "entered it)."
        if reason == QUOTE_WAITING:
            detail = "Waiting for the quote file's malware scan, then approve it on the work order."
        out.append(
            Item(
                "Work orders",
                f"Approve an estimate of {format_cents(est.amount_cents)}: {est.work_order}",
                detail,
                link,
                "warning",
                action_label="Review",
                action_url=link,
            )
        )
    for contract in Contract.objects.filter(state="draft").select_related("vendor"):
        approvers = ops.contract_approvers(contract)
        if user.pk in approvers or not policy.can(user, "invoice.approve", second=bool(approvers)):
            continue
        if ops._not_contract_entrant(contract, user) or conflicts.own_matter(user, contract):
            continue
        need = ops.contract_approvals_required(contract)
        link = reverse("contract_detail", args=[contract.pk])
        out.append(
            Item(
                "Invoices",
                f"Approve the contract: {contract.title} ({contract.vendor.name})",
                f"Approvals: {len(approvers)} of {need}. Board members approve it on the "
                "contract page, with the minutes or resolution that approve it.",
                link,
                "warning",
                action_label="Review",
                action_url=link,
            )
        )
    return out
