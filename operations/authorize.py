"""A step that shows its cost authorizes that cost (D-SEND-AUTHORIZES, owner
2026-12-24: "by a board member approving the send, that should be sufficient to
consider it authorized").

The portal enters the invoice of a mailing the moment the service took the letters.
``after_send`` then approves it without asking anybody again when

* a person who may approve invoices pressed Send and saw the estimate, and it came to no
  more than ``allows`` lets it (the page counts one page a letter), or
* the board's standing approval (``operations.standing``) sent it,

and keeps who, the estimate and when (``SpendAuthorization``). Anybody else's send
(the manager's) goes to the board for approval, with a page saying what it cost. So
does an amount that needs two board approvals, and one of the sender's own interest. The
send stands in for the second person of a vendor's first bill: the portal works the
amount out, nobody types it.
The letters are gone by then, so nothing here ever undoes the send.
"""

from __future__ import annotations

import logging
from contextvars import ContextVar

from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import transaction
from django.utils import timezone

from audit.services import record_event
from core.money import format_cents
from core.policy import SYSTEM, can
from operations.models import Invoice, SpendAuthorization

logger = logging.getLogger(__name__)
# The invoice ``authorize`` is approving now: its caller judged what it authorizes, which for
# a bank charge's difference is less than the whole invoice.
_JUDGED: ContextVar[int | None] = ContextVar("authorized_now", default=None)
OVER_CENTS = 25_00  # what a send may cost more than its estimate, or half of it if more


def allows(shown_cents: int, cents: int) -> bool:
    """Whether a send that showed ``shown_cents`` authorizes ``cents``."""
    return cents <= shown_cents + max(shown_cents // 2, OVER_CENTS)


def may_authorize(person, invoice) -> bool:
    """Whether ``person``'s own step authorizes the cost: they could have approved the
    invoice, had somebody else entered it."""
    from operations import services

    return (
        person is not None
        and person is not SYSTEM
        and can(person, "invoice.approve", matter=invoice, since=invoice.created_at, second=False)
        and not services.own_interest(person, invoice)
        and services._approvals_by_rule(invoice) <= 1
    )


def would_authorize(user, cents: int) -> bool:
    """For a send page: whether this person's send authorizes about ``cents``."""
    from core import approval_rules
    from operations import services

    return (
        can(user, "invoice.approve", second=False)
        and approval_rules.approvals_needed(services.INVOICE_RULE, cents) <= 1
    )


def approval_carries(approval, invoice, cents: int | None = None) -> bool:
    """The standing approval has as many board members behind it as the invoice needs, or
    ``cents`` more of its kind (as SEC-002 for contracts), none with an interest in the
    vendor."""
    from core import approval_rules
    from operations import services, standing

    if cents is None:
        needed = services._approvals_by_rule(invoice)
    else:
        needed = approval_rules.approvals_needed(services.INVOICE_RULE, cents)

    people = standing.state(approval).people
    fair = [p for p in people if not services.own_interest(p, invoice)]
    # Set by the only board member: the page says so, and it stands for one approval.
    return len(fair) == len(people) and len(fair) >= needed


def authorize(
    invoice: Invoice, *, person=None, standing=None, estimated_cents: int, request=None
) -> Invoice:
    """Approve ``invoice`` on ``person``'s step or the ``standing`` approval, which the
    caller checked. While its vendor waits for the board, the invoice does too."""
    from operations import services

    with transaction.atomic():
        row = SpendAuthorization.objects.create(
            invoice=invoice, person=person, standing=standing, estimated_cents=estimated_cents
        )
        record_event(
            "invoice.authorized",
            actor=person,
            request=request,
            target=invoice,
            metadata={
                "basis": "person" if person is not None else "standing",
                "approval_id": standing.pk if standing is not None else None,
                "estimated_cents": estimated_cents,
                "amount_cents": invoice.amount_cents,
            },
        )
        services.INVOICE.apply(invoice, "submit", actor=SYSTEM)
        token = _JUDGED.set(invoice.pk)
        try:
            return _finish(row)
        finally:
            _JUDGED.reset(token)


def _finish(row: SpendAuthorization) -> Invoice:
    from operations import services
    from operations.vendor_onboarding import is_active

    invoice = Invoice.objects.select_for_update().get(pk=row.invoice_id)
    if invoice.state == "pending_approval" and is_active(invoice.vendor_id):
        invoice = services.INVOICE.apply(
            invoice, "approve", actor=SYSTEM, note="Its cost was already authorized"
        )
    return invoice


def finish_waiting() -> int:
    """Approve what was authorized before its vendor was approved."""
    done = 0
    for row in SpendAuthorization.objects.filter(invoice__state="pending_approval"):
        with transaction.atomic():
            if _stands(row):
                done += _finish(row).state == "approved"
            else:
                _leave_to_people(row)
    return done


def _stands(row: SpendAuthorization) -> bool:
    """Whether what authorized it still carries it (#786): the person may still approve such
    an invoice alone, or the automation was on ever since and the approval in force now (a
    changed limit replaces it) has the people for it, none with an interest in the vendor."""
    from operations import standing

    if row.standing_id is None:
        return may_authorize(row.person, row.invoice)
    kind, vendor_id = row.standing.kind, row.standing.vendor_id
    now, since = standing.in_force(kind, vendor_id), standing.on_since(kind, vendor_id)
    return (
        now is not None
        and since is not None
        and since <= row.at
        and approval_carries(now.approval, row.invoice)
    )


def no_longer(invoice: Invoice) -> bool:
    """Whether an authorization of this invoice is on record that doesn't stand any more:
    the board approves it, with as many members as any invoice of its amount needs."""
    if _JUDGED.get() == invoice.pk:
        return False
    row = SpendAuthorization.objects.filter(invoice=invoice).first()
    return row is not None and not _stands(row)


def _leave_to_people(row: SpendAuthorization) -> None:
    """Give the invoice the page an approver needs, once."""
    from documents.attachments import attachments_for

    if not attachments_for(row.invoice):
        day = timezone.localdate(row.at)
        _attach_page(row.invoice, f"Sent on {day:%B} {day.day}, {day.year}", None)


def after_send(
    invoice: Invoice, *, actor, standing=None, shown_cents: int, what: str, request=None
):
    """The invoice of something just sent. ``shown_cents``: the estimate on the page
    the sender saw; ``what``: the pieces, for the board's page. Never raises."""
    from operations.standing import still

    try:
        with transaction.atomic():
            if (
                standing is not None
                and still(standing.pk)  # not turned off while the letters went
                and approval_carries(standing, invoice)
            ):
                authorize(invoice, standing=standing, estimated_cents=shown_cents, request=request)
            elif (
                standing is None
                and allows(shown_cents, invoice.amount_cents)
                and may_authorize(actor, invoice)
            ):
                authorize(invoice, person=actor, estimated_cents=shown_cents, request=request)
            else:
                _ask_the_board(invoice, what, request)
    except Exception as exc:  # the letters went: the invoice waits as a draft
        logger.warning("operations.authorize_failed", extra={"exc_type": type(exc).__name__})
        _say_it_waits(invoice)


def _say_it_waits(invoice: Invoice) -> None:
    """The board hears of an invoice left as a draft (#786)."""
    from core import failed_work

    try:
        failed_work.report("mailing_invoice", str(invoice.pk), 1)
    except Exception as exc:  # never in the way of the letters
        logger.warning("operations.authorize_unsaid", extra={"exc_type": type(exc).__name__})


def _attach_page(invoice: Invoice, what: str, request) -> None:
    from documents.attachments import attach

    attach(
        invoice,
        SimpleUploadedFile(
            f"{invoice.number}.pdf", _page(invoice, what), content_type="application/pdf"
        ),
        actor=None,  # the portal's own page
        label="What the mailing cost",
        allowed={"pdf"},
        request=request,
    )


def _ask_the_board(invoice: Invoice, what: str, request) -> None:
    from operations import services

    _attach_page(invoice, what, request)
    services.INVOICE.apply(invoice, "submit", actor=SYSTEM)


def _page(invoice: Invoice, what: str) -> bytes:
    """What an invoice nobody sent us yet is for: an invoice needs a file."""
    from core import pdf
    from core.report_pdf import Col, ReportDoc, Row

    doc = ReportDoc(
        title=f"Cost of a mailing through {invoice.vendor.name}",
        org=pdf.house_lines()[0],
        generated_on=timezone.localdate(),
        description=(
            f"Made by the portal when the mailing was sent. This is not {invoice.vendor.name}'s "
            "own invoice: the amount is estimated from the price list."
        ),
    )
    doc.table(
        [Col("Mailing"), Col("Estimate", right=True)],
        [
            Row([what, format_cents(invoice.amount_cents)]),
            Row(["Total", format_cents(invoice.amount_cents)], kind="total"),
        ],
    )
    return doc.render()


def shown(invoice: Invoice) -> dict | None:
    """For the invoice's page: who authorized it, instead of its approvals."""
    from operations import standing

    row = (
        SpendAuthorization.objects.filter(invoice=invoice)
        .select_related("person", "standing__proposed_by", "standing__vendor", "standing__category")
        .first()
    )
    if row is None or invoice.approvals.exists():
        return None
    if invoice.state == "pending_approval" and no_longer(invoice):
        return None  # people approve it now
    return {"row": row, "state": standing.state(row.standing) if row.standing_id else None}
