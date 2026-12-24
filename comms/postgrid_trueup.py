"""PostGrid's monthly bill against the portal's estimates (owner 2026-11-30).

PostGrid's API gives no price for a letter, so each mailing sent through it is
entered as PostGrid's invoice at an estimate from the price rules
(``print_mail.price``). Once a month the board or the manager enters
PostGrid's bill total for the month; the portal shows that month's estimates
(live mailings sent through PostGrid in it) and the difference:

* bill higher: ``record`` enters one more PostGrid invoice for the difference,
  numbered ``PG-BILL-YYYY-MM``, on the postage expense line, for the normal
  invoice approval (the manager may enter it; never decide it);
* bill lower (owner 2026-11-30): an adjusting journal entry is prepared for
  the difference through ``ledger.books.adjustments.enter`` (accrual basis:
  debit 2100 Accounts payable, credit the postage expense line the month's
  PostGrid invoices used, operating fund), dated today, reason "PostGrid bill
  YYYY-MM lower than the estimates". It is a proposal: nothing posts until a
  different board member approves it (the person who entered it never does).
  Where it cannot be prepared (no permission to enter journal entries, the
  books not set up, the account not in the chart, a closed month), the
  true-up is recorded without it and ``journal_problem`` says why;
* the same: recorded, nothing to post.

One true-up per month (append-only ``PostGridTrueUp``); a mistake is put right
with ``reverse`` (a new row, amounts negated), after which the month may be
entered again. PostGrid's bill (PDF or CSV) may be attached; it is checked and
scanned like every upload. Owners' collection charges are never re-adjusted.
Audit: ids and amounts only.
"""

from __future__ import annotations

import datetime

from django.db import transaction
from django.db.models import Sum
from django.utils import timezone

from audit.services import record_event
from comms.models import PostGridTrueUp, ProviderMailing
from core import locks
from core.policy import require
from core.scoping import system_access

BILL_FILES = {"pdf", "csv"}


class TrueUpError(ValueError):
    """A refusal with a message safe to show."""


def first_of(day: datetime.date) -> datetime.date:
    return day.replace(day=1)


def _next(month: datetime.date) -> datetime.date:
    return (month.replace(day=28) + datetime.timedelta(days=4)).replace(day=1)


def estimated_cents(month: datetime.date) -> int:
    """The month's estimates: live mailings and live board letters sent
    through PostGrid in it (each was entered as PostGrid's invoice at its
    estimate, so neither is invoiced again by the true-up)."""
    from documents import board_letters

    month = first_of(month)
    tz = timezone.get_current_timezone()
    start = datetime.datetime.combine(month, datetime.time.min, tzinfo=tz)
    end = datetime.datetime.combine(_next(month), datetime.time.min, tzinfo=tz)
    with system_access("postgrid true-up"):
        total = (
            ProviderMailing.objects.filter(
                provider="postgrid", live=True, sent_at__gte=start, sent_at__lt=end
            ).aggregate(s=Sum("estimated_cents"))["s"]
            or 0
        )
    return int(total) + board_letters.live_service_estimates_cents(start, end)


def _standing(month: datetime.date) -> PostGridTrueUp | None:
    """The month's true-up still in force (entered and not reversed)."""
    with system_access("postgrid true-up"):
        return (
            PostGridTrueUp.objects.filter(
                month=month, reverses__isnull=True, reversed_by__isnull=True
            )
            .order_by("-entered_at")
            .first()
        )


def history() -> list[PostGridTrueUp]:
    """The months entered, newest first; each with ``journal_status`` (the
    prepared entry's "waiting", "approved", "refused" or "withdrawn")."""
    from ledger.books import adjustments

    with system_access("postgrid true-up"):
        rows = list(
            PostGridTrueUp.objects.select_related("invoice", "reverses", "journal_entry")[:36]
        )
        for r in rows:
            r.journal_status = adjustments.status(r.journal_entry) if r.journal_entry else ""
    return rows


def record(
    *, month, bill_cents: int, bill_file=None, warnings=(), actor, request=None
) -> PostGridTrueUp:
    """``warnings``: what the bill reader warned of (keys of
    ``operations.bills.APPROVER_WORDS``), for whoever approves the invoice."""
    require(actor, "mail.print")
    require(actor, "invoice.enter")
    month = first_of(month)
    if month > first_of(timezone.localdate()):
        raise TrueUpError("Enter a month that has started.")
    if bill_cents < 0:
        raise TrueUpError("PostGrid's bill is an amount of zero or more.")
    from comms import print_mail

    with transaction.atomic():
        locks.lock(PostGridTrueUp, month.year * 100 + month.month)
        if _standing(month) is not None:
            raise TrueUpError(
                f"{month:%B %Y} is already entered: reverse that entry first to enter it again."
            )
        estimate = estimated_cents(month)
        difference = bill_cents - estimate
        invoice = None
        if difference > 0:
            from operations import services as ops

            category = print_mail.default_category()
            if category is None:
                raise TrueUpError(
                    "Choose the postage expense line on Paper mail settings first, so the "
                    "difference can be entered as PostGrid's invoice."
                )
            # A month entered again after a correction gets its own number.
            with system_access("postgrid true-up"):
                earlier = PostGridTrueUp.objects.filter(month=month, reverses__isnull=True).count()
            number = f"PG-BILL-{month:%Y-%m}" + (f"-{earlier + 1}" if earlier else "")
            try:
                invoice = ops.create_invoice(
                    vendor=print_mail._vendor(actor=actor, request=request),
                    number=number,
                    invoice_date=timezone.localdate(),
                    amount_cents=difference,
                    category=category,
                    description=(
                        f"PostGrid's bill for {month:%B %Y} was ${bill_cents / 100:,.2f}; "
                        f"the portal's estimates came to ${estimate / 100:,.2f}. "
                        "This is the difference."
                    ),
                    actor=actor,
                    request=request,
                )
            except ops.OperationsError as exc:
                raise TrueUpError(str(exc)) from exc
            if warnings:
                from operations import bills

                bills.note_warnings(invoice, set(warnings), actor=actor, request=request)
        journal, problem = None, ""
        if difference < 0:
            journal, problem = _prepare_journal(
                month, -difference, has_file=bill_file is not None, actor=actor, request=request
            )
        row = PostGridTrueUp.objects.create(
            month=month,
            bill_cents=bill_cents,
            estimated_cents=estimate,
            difference_cents=difference,
            invoice=invoice,
            journal_entry=journal,
            journal_problem=problem[:300],
            entered_by=actor,
        )
        if bill_file is not None:
            from documents import attachments
            from documents.services import DocumentError

            try:
                attachments.attach(
                    row,
                    bill_file,
                    actor=actor,
                    label="PostGrid's bill",
                    allowed=BILL_FILES,
                    request=request,
                )
            except DocumentError as exc:
                raise TrueUpError(str(exc)) from exc
    record_event(
        "mailing.postgrid_trued_up",
        actor=actor,
        request=request,
        target=row,
        metadata={
            "month": f"{month:%Y-%m}",
            "bill_cents": bill_cents,
            "estimated_cents": estimate,
            "difference_cents": difference,
            "invoice_id": invoice.pk if invoice else None,
            "journal_entry_id": row.journal_entry_id,
        },
    )
    return row


def _expense_account(month: datetime.date) -> str:
    """The postage line the month's PostGrid invoices used (as the accrual
    books post them, ``accrual._expense_account``): a mailing's, else a board
    letter's, else the default one."""
    from comms import print_mail
    from documents import board_letters

    tz = timezone.get_current_timezone()
    start = datetime.datetime.combine(month, datetime.time.min, tzinfo=tz)
    end = datetime.datetime.combine(_next(month), datetime.time.min, tzinfo=tz)
    with system_access("postgrid true-up"):
        sent = (
            ProviderMailing.objects.filter(
                provider="postgrid",
                live=True,
                sent_at__gte=start,
                sent_at__lt=end,
                invoice__isnull=False,
            )
            .select_related("invoice__category")
            .order_by("-sent_at")
            .first()
        )
    if sent:
        category = sent.invoice.category
    else:
        category = board_letters.live_service_category(start, end) or print_mail.default_category()
    return f"{category.code} {category.name}".strip() if category else ""


def _prepare_journal(month, cents: int, *, has_file: bool, actor, request):
    """(the draft adjusting entry, "") or (None, why not)."""
    from core.policy import can
    from ledger.books import adjustments, funds
    from ledger.models_adjustments import JournalBasis

    if not can(actor, "books.journal_enter"):
        return None, (
            "You may not enter journal entries, so no adjusting entry was prepared: a board "
            "member enters it in Accounting."
        )
    expense = _expense_account(month)
    if not expense:
        return None, "No postage expense line was found, so no adjusting entry was prepared."
    reason = f"PostGrid bill {month:%Y-%m} lower than the estimates" + (
        " (PostGrid's bill is attached to the month's entry on PostGrid's monthly bill)."
        if has_file
        else "."
    )
    memo = f"PostGrid's bill {month:%B %Y} below the estimates"
    lines = [
        adjustments.LineInput(funds.PAYABLE_ACCOUNT, "operating", debit_cents=cents, memo=memo),
        adjustments.LineInput(expense, "operating", credit_cents=cents, memo=memo),
    ]
    try:
        with transaction.atomic():
            entry = adjustments.enter(
                entry_on=timezone.localdate(),
                reason=reason,
                lines=lines,
                basis=JournalBasis.ACCRUAL,
                actor=actor,
                request=request,
            )
    except adjustments.JournalError as exc:
        return None, f"No adjusting entry was prepared: {exc}"
    return entry, ""


def reverse(row: PostGridTrueUp, *, reason: str, actor, request=None) -> PostGridTrueUp:
    """Put a mistaken entry right with a new row; the month may then be
    entered again. What it posted is undone first, through its own approval
    path (BUG-006): its invoice rejected or voided, its adjusting journal
    entry refused; until then the correction is refused with what to do."""
    require(actor, "mail.print")
    require(actor, "invoice.enter")
    if not reason.strip():
        raise TrueUpError("Give the reason for the correction.")
    with transaction.atomic():
        locks.lock(PostGridTrueUp, row.month.year * 100 + row.month.month)
        if row.reverses_id is not None or _standing(row.month) != row:
            raise TrueUpError("Only the month's entry in force can be corrected.")
        # BUG-006 (0.55.0 full check): what the entry posted must be undone
        # first, or a re-entered month would count it twice.
        if row.invoice_id:
            from operations.models import Invoice

            invoice = Invoice.objects.get(pk=row.invoice_id)  # its state now
            if invoice.state not in ("rejected", "void"):
                raise TrueUpError(
                    f"Reject or void its invoice {invoice.number} in invoice approval first, "
                    "then correct this entry."
                )
        if row.journal_entry_id:
            from ledger.books import adjustments
            from ledger.models_adjustments import JournalEntry

            entry = JournalEntry.objects.get(pk=row.journal_entry_id)  # its decision now
            # BUG-002: an approved entry whose reversal is approved no longer
            # stands either; while it stands (or its reversal waits), refuse.
            if adjustments.status(entry) not in (
                "refused",
                "withdrawn",
            ) and not adjustments.is_reversed(entry):
                raise TrueUpError(
                    "Refuse its adjusting journal entry first (or reverse it if it was "
                    "approved, and have the reversal approved), then correct this entry."
                )
        reversal = PostGridTrueUp.objects.create(
            month=row.month,
            bill_cents=-row.bill_cents,
            estimated_cents=-row.estimated_cents,
            difference_cents=-row.difference_cents,
            reverses=row,
            reason=reason.strip()[:300],
            entered_by=actor,
        )
    record_event(
        "mailing.postgrid_true_up_reversed",
        actor=actor,
        request=request,
        target=reversal,
        metadata={"reverses_id": row.pk, "month": f"{row.month:%Y-%m}"},
    )
    return reversal
