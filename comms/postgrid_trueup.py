"""PostGrid's monthly bill against the portal's estimates (owner 2026-11-30).

PostGrid's API gives no price for a letter, so each mailing sent through it is
entered as PostGrid's invoice at an estimate from the price rules
(``print_mail.price``). When PostGrid bills, the board or the manager enters
the bill: its number, dates and total. PostGrid bills as often as it likes (a
first real one covered a single day, D-POSTGRID-BILLS), so the page lists the
live mailings no bill covers yet, checks those sent in the bill's dates, and the
person says which are on it (``PostGridBillPiece``). A mailing is on one bill in
force at most, so none is counted twice. The difference from their estimates:

* bill higher: ``record`` enters one more PostGrid invoice for the difference,
  numbered ``PG-BILL-`` and the bill's number or month, on the postage expense line, for the normal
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

While PostGrid's bank charges settle by themselves (D-USE-CHARGES), a mailing already
charged counts at its share of the charge, a higher bill within the board's tolerance is
authorized by it, and a lower one needs no journal entry: the charge corrects the books.

A bill is entered once (by its number; without one, by its dates; append-only
``PostGridTrueUp``); a mistake is put right with ``reverse`` (a new row, amounts
negated), after which its mailings are free and it may be entered again.
PostGrid's bill (PDF or CSV) may be attached; it is checked and scanned like
every upload. Owners' collection charges are never re-adjusted.
Audit: ids and amounts only.
"""

from __future__ import annotations

import datetime
from dataclasses import dataclass

from django.db import transaction
from django.utils import timezone

from audit.services import record_event
from comms.models import PostGridBillPiece, PostGridTrueUp, ProviderMailing
from core import locks
from core.policy import require
from core.scoping import system_access

BILL_FILES = {"pdf", "csv"}
# PostGrid dates a charge by its own clock and may charge a letter when it prints
# it, so a mailing sent up to this many days before a bill's first day is offered
# as on it. The person checks.
EARLY_DAYS = 3
MAX_DAYS = 366


class TrueUpError(ValueError):
    """A refusal with a message safe to show."""


def first_of(day: datetime.date) -> datetime.date:
    return day.replace(day=1)


def _next(month: datetime.date) -> datetime.date:
    return (month.replace(day=28) + datetime.timedelta(days=4)).replace(day=1)


def month_dates(month: datetime.date) -> tuple[datetime.date, datetime.date]:
    first = first_of(month)
    return first, _next(first) - datetime.timedelta(days=1)


@dataclass(frozen=True)
class Piece:
    """A live mailing or board letter sent through PostGrid."""

    key: str  # "m" or "l" and its number
    at: datetime.datetime
    cents: int
    words: str
    category: object = None

    @property
    def day(self) -> datetime.date:
        return timezone.localtime(self.at).date()


def _in_force():
    return PostGridTrueUp.objects.filter(reverses__isnull=True, reversed_by__isnull=True)


class Covered:
    """Which mailings the bills in force cover: by name, or, for a whole month
    entered before bills had dates, whatever was mailed in it until then."""

    def __init__(self):
        with system_access("postgrid true-up"):
            self.keys = {
                f"m{mailing}" if mailing else f"l{letter}"
                for mailing, letter in PostGridBillPiece.objects.filter(
                    bill__in=_in_force()
                ).values_list("mailing_id", "letter_event_id")
            }
            self.months = dict(
                _in_force().filter(ends_on__isnull=True).values_list("month", "entered_at")
            )
            self.dates = list(
                _in_force().filter(ends_on__isnull=False).values_list("starts_on", "ends_on")
            )

    def has(self, key: str, at: datetime.datetime) -> bool:
        until = self.months.get(first_of(timezone.localtime(at).date()))
        return key in self.keys or (until is not None and at <= until)

    def dated(self, at: datetime.datetime) -> bool:
        """Whether a bill's dates hold a mailing of this moment (``on_bill``'s days)."""
        day, early = timezone.localtime(at).date(), datetime.timedelta(days=EARLY_DAYS)
        return any(first - early <= day <= last for first, last in self.dates)


def open_pieces() -> list[Piece]:
    """Live mailings entered as PostGrid's invoice that no bill covers yet,
    oldest first. Not here: one sent while PostGrid was topped up in advance or
    paid by somebody else (no invoice), or whose invoice was rejected or voided:
    its estimate is not in the books, so a bill for it counts in full."""
    from documents import board_letters
    from operations import use_charges

    covered = Covered()
    with system_access("postgrid true-up"):
        mailings = list(
            ProviderMailing.objects.filter(
                provider="postgrid", live=True, invoice__isnull=False
            ).select_related("invoice__category")
        )
        letters = board_letters.live_service_events()
        owed = use_charges.now_owed(row.invoice for row in [*mailings, *letters])
        found = [
            Piece(
                f"m{row.pk}",
                row.sent_at,
                owed[row.invoice_id],
                f"Paper mail {row.mailing_id}, {row.pieces_count} "
                f"piece{'' if row.pieces_count == 1 else 's'}",
                row.invoice.category,
            )
            for row in mailings
            if owed[row.invoice_id] is not None
        ]
        found += [
            Piece(
                f"l{e.pk}",
                e.at,
                owed[e.invoice_id],
                f"Board letter L-{e.letter_id}",
                e.invoice.category,
            )
            for e in letters
            if owed[e.invoice_id] is not None
        ]
    return sorted((p for p in found if not covered.has(p.key, p.at)), key=lambda p: (p.at, p.key))


def on_bill(piece: Piece, starts_on: datetime.date, ends_on: datetime.date) -> bool:
    """Whether a bill of these dates is likely to hold the piece."""
    return starts_on - datetime.timedelta(days=EARLY_DAYS) <= piece.day <= ends_on


def suggested(starts_on: datetime.date, ends_on: datetime.date) -> list[Piece]:
    return [p for p in open_pieces() if on_bill(p, starts_on, ends_on)]


def _refuse_twice(number: str, starts_on, ends_on, chosen) -> None:
    """A bill already entered: the same number, or dates that meet another
    bill's when either has no number to tell them apart. A month entered before
    bills had dates covers what was mailed until then: a numbered bill of later
    days, with mailings of its own (``chosen``), is another one."""
    for row in _in_force():
        first, last = month_dates(row.month)
        first, last = row.starts_on or first, row.ends_on or last
        if number and row.bill_number:
            if number.casefold() != row.bill_number.casefold():
                continue
            words = f"PostGrid's bill {row.bill_number} is"
        elif starts_on <= last and first <= ends_on:
            if number and row.ends_on is None:
                if chosen and starts_on >= timezone.localtime(row.entered_at).date():
                    continue
                raise TrueUpError(
                    f"PostGrid's bill for {span(first, last)} was entered for the whole month. "
                    "If this is another one, correct that entry first, then enter each bill with "
                    "its number."
                )
            words = f"A PostGrid bill for {span(first, last)} is"
        else:
            continue
        raise TrueUpError(
            f"{words} already entered. If this is another one, give the number printed on each; "
            "to enter it again, correct that entry first."
        )


def span(first: datetime.date, last: datetime.date) -> str:
    """The bill's dates in words: a whole month by its name."""
    if (first, last) == month_dates(first):
        return f"{first:%B %Y}"
    if first == last:
        return f"{first:%B} {first.day}, {first.year}"
    return f"{first:%b} {first.day}, {first.year} to {last:%b} {last.day}, {last.year}"


def label(row: PostGridTrueUp) -> str:
    first, last = month_dates(row.month)
    return span(row.starts_on or first, row.ends_on or last)


def history() -> list[PostGridTrueUp]:
    """The bills entered, newest first; each with ``dates`` (in words) and
    ``journal_status`` (the prepared entry's "waiting", "approved", "refused" or "withdrawn")."""
    from ledger.books import adjustments

    with system_access("postgrid true-up"):
        rows = list(
            PostGridTrueUp.objects.select_related("invoice", "reverses", "journal_entry")[:36]
        )
        for r in rows:
            r.dates = label(r)
            r.journal_status = adjustments.status(r.journal_entry) if r.journal_entry else ""
    return rows


def not_billed() -> str:
    """Why PostGrid's bills are not entered (D-SERVICE-TOPUPS), or ""."""
    from operations import service_topups

    return {
        "prepaid": "PostGrid is topped up in advance (Outside service costs), so its top-ups are "
        "the expense and no bill is entered.",
        "not_ours": "PostGrid is not on the association's account yet (Outside service costs), so "
        "its bill is not the association's to enter.",
    }.get(service_topups.paid_how("postgrid"), "")


def record(
    *,
    month=None,
    starts_on=None,
    ends_on=None,
    bill_number: str = "",
    pieces=None,
    bill_cents: int,
    bill_file=None,
    warnings=(),
    actor,
    request=None,
) -> PostGridTrueUp:
    """Enter a bill of ``month``, or of the dates it prints. ``pieces``: the
    keys of the mailings on it (``open_pieces``); None takes ``suggested``.
    ``warnings``: what the bill reader warned of (keys of
    ``operations.bills.APPROVER_WORDS``), for whoever approves the invoice."""
    require(actor, "mail.print")
    require(actor, "invoice.enter")
    if month is not None:
        starts_on, ends_on = month_dates(month)
    if not starts_on or not ends_on or ends_on < starts_on:
        raise TrueUpError("Enter the first and the last day PostGrid's bill covers.")
    if starts_on > timezone.localdate():
        raise TrueUpError("Those dates have not started yet.")
    if (ends_on - starts_on).days > MAX_DAYS:
        raise TrueUpError("Those dates are more than a year apart. Check them against the bill.")
    number = " ".join((bill_number or "").split())
    if len(number) > 40:
        raise TrueUpError("That bill number is too long. Check it against the bill.")
    month, dates = first_of(ends_on), span(starts_on, ends_on)
    whole = (starts_on, ends_on) == month_dates(starts_on)
    if bill_cents < 0:
        raise TrueUpError("PostGrid's bill is an amount of zero or more.")
    from operations import service_topups

    if reason := not_billed():
        raise TrueUpError(reason)
    if not service_topups.owed_on("postgrid", ends_on):
        raise TrueUpError(
            "That bill ends before the first month the association pays PostGrid (Outside "
            "service costs), so it is not the association's to enter."
        )
    from comms import print_mail
    from operations import use_charges

    with transaction.atomic():
        locks.lock(PostGridTrueUp, 0)  # one bill at a time: each looks at every other's
        use_charges.lock_settlements()  # and no bank charge settles its mailings meanwhile
        with system_access("postgrid true-up"):
            free = {p.key: p for p in open_pieces()}
        if pieces is None:
            pieces = [k for k, p in free.items() if on_bill(p, starts_on, ends_on)]
        chosen = [p for k, p in free.items() if k in set(pieces)]
        with system_access("postgrid true-up"):
            _refuse_twice(number, starts_on, ends_on, chosen)
        if not set(pieces) <= set(free):
            raise TrueUpError(
                "One of those mailings is on another bill now. Check the list and enter it again."
            )
        estimate = sum(p.cents for p in chosen)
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
            # A bill entered again after a correction gets its own number.
            name = number or (f"{month:%Y-%m}" if whole else f"{starts_on}-{ends_on:%m-%d}")
            with system_access("postgrid true-up"):
                earlier = PostGridTrueUp.objects.filter(reverses__isnull=True)
                earlier = (
                    earlier.filter(bill_number__iexact=number)
                    if number
                    else earlier.filter(month=month, bill_number="")
                ).count()
            billed = f"PG-BILL-{name}" + (f"-{earlier + 1}" if earlier else "")
            try:
                invoice = ops.create_invoice(
                    vendor=print_mail._vendor(actor=actor, request=request),
                    number=billed,
                    invoice_date=timezone.localdate(),
                    amount_cents=difference,
                    category=category,
                    description=(
                        f"PostGrid's bill {f'{number} ' if number else ''}for {dates} was "
                        f"${bill_cents / 100:,.2f}; the portal's estimates for the "
                        f"{len(chosen)} mailing(s) on it came to ${estimate / 100:,.2f}. "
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
            else:
                invoice = _within_tolerance(invoice, estimate, bill_cents, request)
        journal, problem = None, ""
        if difference < 0 and _charge_settles():
            problem = CHARGE_CORRECTS
        elif difference < 0:
            journal, problem = _prepare_journal(
                number or (f"{month:%Y-%m}" if whole else dates),
                chosen,
                -difference,
                has_file=bill_file is not None,
                actor=actor,
                request=request,
            )
        row = PostGridTrueUp.objects.create(
            month=month,
            starts_on=starts_on,
            ends_on=ends_on,
            bill_number=number,
            bill_cents=bill_cents,
            estimated_cents=estimate,
            difference_cents=difference,
            invoice=invoice,
            journal_entry=journal,
            journal_problem=problem[:300],
            entered_by=actor,
        )
        PostGridBillPiece.objects.bulk_create(
            PostGridBillPiece(
                bill=row,
                mailing_id=int(p.key[1:]) if p.key[0] == "m" else None,
                letter_event_id=int(p.key[1:]) if p.key[0] == "l" else None,
                estimated_cents=p.cents,
            )
            for p in chosen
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


CHARGE_CORRECTS = (
    "No adjusting entry is needed: the bank charge settles PostGrid's invoices for what it took."
)


def goes_with(invoice_ids) -> dict[int, list[int]]:
    """A bill's difference belongs with the mailings on that bill: their invoices, oldest
    first (``use_charges.GOES_WITH``)."""
    out = {}
    with system_access("postgrid true-up"):
        for bill in PostGridTrueUp.objects.filter(invoice_id__in=invoice_ids):
            pieces = PostGridBillPiece.objects.filter(bill=bill).select_related(
                "mailing__invoice", "letter_event__invoice"
            )
            on_it = [
                i
                for i in ((p.mailing or p.letter_event).invoice for p in pieces)
                if i is not None and i.pk in set(invoice_ids)
            ]
            if on_it:
                on_it.sort(key=lambda i: (i.invoice_date, i.pk))
                out[bill.invoice_id] = [i.pk for i in on_it]
    return out


def _charge_settles():
    """The board's approval that settles PostGrid's bank charges, or None."""
    from comms import print_mail
    from operations import use_charges
    from operations.models import Vendor

    vendor = Vendor.objects.filter(name__iexact=print_mail.PROVIDER_NAMES["postgrid"]).first()
    return use_charges.in_force(vendor.pk) if vendor is not None else None


def _within_tolerance(invoice, estimate: int, bill_cents: int, request):
    """A bill for mailings the portal sent, as far above their estimates as a charge may
    be, needs no other approval. One that lists no mailing does."""
    from operations import authorize, standing, use_charges

    st = _charge_settles()
    if (
        st is None
        or not estimate
        or bill_cents > st.limits["charge_cents"]
        or not use_charges.tolerance(st.limits).allows(estimate, bill_cents)
        or not authorize.approval_carries(st.approval, invoice)
        or not standing.hold(st)  # turned off or lowered meanwhile
    ):
        return invoice
    return authorize.authorize(
        invoice, standing=st.approval, estimated_cents=invoice.amount_cents, request=request
    )


def _expense_account(pieces: list[Piece]) -> str:
    """The postage line the bill's latest mailing was entered on (as the
    accrual books post them, ``accrual._expense_account``), else the default."""
    from comms import print_mail

    category = pieces[-1].category if pieces else print_mail.default_category()
    return f"{category.code} {category.name}".strip() if category else ""


def _prepare_journal(name: str, pieces: list[Piece], cents: int, *, has_file: bool, actor, request):
    """(the draft adjusting entry, "") or (None, why not)."""
    from core.policy import can
    from ledger.books import adjustments, funds
    from ledger.models_adjustments import JournalBasis

    if not can(actor, "books.journal_enter"):
        return None, (
            "You may not enter journal entries, so no adjusting entry was prepared: a board "
            "member enters it in Accounting."
        )
    expense = _expense_account(pieces)
    if not expense:
        return None, "No postage expense line was found, so no adjusting entry was prepared."
    reason = f"PostGrid bill {name} lower than the estimates" + (
        " (PostGrid's bill is attached to the entry on PostGrid's monthly bill)."
        if has_file
        else "."
    )
    memo = f"PostGrid's bill {name} below the estimates"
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
    """Put a mistaken entry right with a new row; the bill may then be
    entered again. What it posted is undone first, through its own approval
    path (BUG-006): its invoice rejected or voided, its adjusting journal
    entry refused; until then the correction is refused with what to do."""
    require(actor, "mail.print")
    require(actor, "invoice.enter")
    if not reason.strip():
        raise TrueUpError("Give the reason for the correction.")
    with transaction.atomic():
        locks.lock(PostGridTrueUp, 0)
        with system_access("postgrid true-up"):
            standing = _in_force().filter(pk=row.pk).exists()
        if not standing:
            raise TrueUpError("Only an entry in force can be corrected.")
        # BUG-006 (0.55.0 full check): what the entry posted must be undone
        # first, or a re-entered bill would count it twice.
        if row.invoice_id:
            from operations import use_charges
            from operations.models import Invoice

            invoice = Invoice.objects.get(pk=row.invoice_id)  # its state now
            if use_charges.now_owed([invoice])[invoice.pk] and invoice.state == "void":
                raise TrueUpError(
                    f"A lower bank charge settled its invoice {invoice.number}, which is entered "
                    "again for what was charged. Undo that payment and void the newer invoice "
                    "first, then correct this entry."
                )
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
            starts_on=row.starts_on,
            ends_on=row.ends_on,
            bill_number=row.bill_number,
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
