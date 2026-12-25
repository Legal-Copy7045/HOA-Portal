"""Reversing a committed statement import (D123, owner, 2026-11-29: "someone
uploads the wrong month statement's transactions, posts it, then realizes
... there needs to be the ability to reverse it out and re-post a different
file ... properly accounted for").

* Every committed import is one append-only ``ImportBatch``.
* A board member reverses a whole batch with a reason (the manager may only
  request it: ``ImportReversalRequest``). The reversal deletes and edits
  nothing: it records an ``ImportReversal``, voids each of the batch's bank
  lines with a ``BankLineVoid``, undoes their matches with new undo rows and
  reverses their coding with reversing GL entries dated like the originals.
* It is refused when a line, or its coding, is in a closed month (the board
  reopens the month first, D70), when a matched item is on a recorded bank
  reconciliation (that statement record stands), or when a line cleared an
  owner check (void the clearing first).
* Afterwards the voided lines count nowhere (balances, matching, coding,
  duplicate checks, the close), the file stays as evidence marked reversed,
  and the right file can be imported as usual.
* A request not yet decided holds the month close for the months it covers. The
  board refuses one, or the person who asked takes it back, with a reason
  (``ImportReversalDecision``); the import then stays.

Audit metadata carries ids and counts only.
"""

from __future__ import annotations

from django.db import transaction
from django.utils import timezone

from audit.services import record_event
from core.locks import lock
from core.policy import can, require
from core.scoping import system_access
from ledger.bankfeeds.base import BankFeedError, clean_text
from ledger.bankfeeds.models import (
    BankLineVoid,
    ImportBatch,
    ImportReversal,
    ImportReversalDecision,
    ImportReversalRequest,
)
from ledger.models import AccountingSetup

REASON_MIN = 10


def _reason(
    text: str, ask: str = "Say why the import is reversed (for example: the October file)."
) -> str:
    text = clean_text(text, 300)
    if len(text) < REASON_MIN:
        raise BankFeedError(ask)
    return text


def is_reversed(batch: ImportBatch) -> bool:
    return ImportReversal.objects.filter(batch=batch).exists()


def open_requests():
    """Reversal requests still to decide: the batch is not reversed, and the
    request not refused or taken back."""
    return ImportReversalRequest.objects.filter(
        batch__reversal__isnull=True, decision__isnull=True
    ).select_related("batch__connection")


def may_withdraw(actor, req: ImportReversalRequest) -> bool:
    return req.requested_by_id == getattr(actor, "pk", None) and can(
        actor, "bank_feed.request_reversal"
    )


def decide(req: ImportReversalRequest, *, reason: str, actor, request=None):
    """Close a request without reversing: the person who asked takes it back,
    or a board member refuses it. The import stays in the books."""
    if may_withdraw(actor, req):
        outcome = ImportReversalDecision.WITHDRAWN
    else:
        require(actor, "bank_feed.reverse_import")
        outcome = ImportReversalDecision.REFUSED
    text = _reason(reason, "Say why the import stays (for example: it is the right file).")
    with transaction.atomic():
        AccountingSetup.objects.select_for_update().get(pk=AccountingSetup.get().pk)
        if not open_requests().filter(pk=req.pk).exists():
            raise BankFeedError("This request is already decided.")
        decision = ImportReversalDecision.objects.create(
            request=req, outcome=outcome, reason=text, decided_by=actor
        )
        record_event(
            "bank_feed.import_reversal_decided",
            actor=actor,
            request=request,
            target=req.batch,
            metadata={
                "batch_id": req.batch_id,
                "import_id": req.batch.statement_id,
                "request_id": req.pk,
                "outcome": outcome,
            },
        )
    return decision


def request_reversal(batch: ImportBatch, *, reason: str, actor, request=None):
    """The manager (or a board member) asks the board to reverse a batch."""
    require(actor, "bank_feed.request_reversal")
    if is_reversed(batch):
        raise BankFeedError("This import is already reversed.")
    req = ImportReversalRequest.objects.create(
        batch=batch, reason=_reason(reason), requested_by=actor
    )
    record_event(
        "bank_feed.import_reversal_requested",
        actor=actor,
        request=request,
        target=batch,
        metadata={"batch_id": batch.pk, "import_id": batch.statement_id, "request_id": req.pk},
    )
    return req


def _lines(batch: ImportBatch):
    from ledger.models import BankTransaction

    return list(BankTransaction.objects.filter(statement_import_id=batch.statement_id))


def blockers(batch: ImportBatch) -> list[str]:
    """Why the batch cannot be reversed now ([] when it can)."""
    from ledger.bankfeeds.matching import active_matches
    from ledger.books import periods
    from ledger.books.close import undo_moves_closed_item
    from ledger.books.coding import coded_entries
    from ledger.models import DisbursementCheckEvent, ReconciledItem

    if is_reversed(batch):
        return ["This import is already reversed."]
    out = []
    lines = _lines(batch)
    ids = [x.pk for x in lines]
    closed = sorted(
        {x.posted_on.strftime("%B %Y") for x in lines if periods.is_closed(x.posted_on)}
    )
    entries = coded_entries().filter(transaction_id__in=ids)
    closed_entries = sorted(
        {e.posted_on.strftime("%B %Y") for e in entries if periods.is_closed(e.posted_on)}
    )
    months = sorted(set(closed) | set(closed_entries))
    if months:
        out.append(
            f"{', '.join(months)} {'is' if len(months) == 1 else 'are'} closed: the board "
            "reopens the month first (Month and year close), then reverses the import."
        )
    matches = list(active_matches().filter(transaction_id__in=ids).select_related("transaction"))
    if any(undo_moves_closed_item(m) for m in matches):
        out.append(
            "A matched item is in a closed month, and would move to the primary account there: "
            "the board reopens the month first (Month and year close)."
        )
    for kind, object_id in ((m.kind, m.object_id) for m in matches):
        if ReconciledItem.objects.filter(kind=kind, object_id=object_id).exists():
            out.append(
                "A matched item is on a recorded bank reconciliation, which stands as the "
                "record of that statement; ask the treasurer before reversing."
            )
            break
    with system_access("import reversal: checks cleared by its lines"):
        cleared = DisbursementCheckEvent.objects.filter(bank_transaction_id__in=ids).exists()
    if cleared:
        out.append("A line recorded an owner check as cleared: undo that first.")
    return out


def reverse(
    batch: ImportBatch, *, reason: str, actor, request=None, from_request=None
) -> ImportReversal:
    """Reverse the whole batch: void its lines, undo their matches, reverse
    their coding. Board only."""
    from ledger.bankfeeds import settle
    from ledger.bankfeeds.matching import active_matches
    from ledger.books.coding import coded_entries
    from ledger.books.models import GLEntry
    from ledger.models import BankMatch

    require(actor, "bank_feed.reverse_import")
    text = _reason(reason)
    with transaction.atomic():
        # One lock for matching, coding, closing and reversing.
        AccountingSetup.objects.select_for_update().get(pk=AccountingSetup.get().pk)
        # Append-only: an advisory lock, never a row lock (core.locks).
        lock(ImportBatch, batch.pk)
        batch = ImportBatch.objects.get(pk=batch.pk)
        # The request may have been closed while this waited for the lock.
        if from_request is not None and not open_requests().filter(pk=from_request.pk).exists():
            raise BankFeedError(
                "The request to reverse this import was just closed. Read its reason, then "
                "reverse the import again if it is still wrong."
            )
        problems = blockers(batch)
        if problems:
            raise BankFeedError(" ".join(problems))
        lines = _lines(batch)
        ids = [x.pk for x in lines]
        # Payments these lines recorded on approved bills go too (D-BILL-SETTLE).
        settled = list(settle.standing().filter(transaction_id__in=ids))
        paid = settle.BankSettlementItem.objects.filter(settlement__in=settled).count()
        for s in settled:
            try:
                settle.take_back(s, actor=actor, request=request)
            except settle.SettleError as exc:
                raise BankFeedError(str(exc)) from exc
        matches = list(active_matches().filter(transaction_id__in=ids))
        entries = list(coded_entries().filter(transaction_id__in=ids))
        reversal = ImportReversal.objects.create(
            batch=batch,
            reason=text,
            request=from_request,
            lines_voided=len(lines),
            matches_undone=len(matches) + paid,
            entries_reversed=len(entries),
            reversed_by=actor,
        )
        for m in matches:
            BankMatch.objects.create(
                transaction_id=m.transaction_id,
                kind=m.kind,
                object_id=m.object_id,
                undoes=m,
                confirmed_by=actor,
            )
        for e in entries:
            GLEntry.objects.create(
                transaction_id=e.transaction_id,
                posted_on=e.posted_on,  # the same (open) period as the original
                category_id=e.category_id,
                fund=e.fund,
                cash_fund=e.cash_fund,
                cash_account=e.cash_account,
                category_account=e.category_account,
                amount_cents=-e.amount_cents,
                memo=f"Import reversed: {text}"[:200],
                reference=f"Reversal of import batch {batch.pk}",
                coded_by=actor,
                reverses=e,
            )
        for x in lines:
            BankLineVoid.objects.create(transaction=x, reversal=reversal)
    record_event(
        "bank_feed.import_reversed",
        actor=actor,
        request=request,
        target=batch,
        metadata={
            "batch_id": batch.pk,
            "import_id": batch.statement_id,
            "connection_id": batch.connection_id,
            "lines": len(lines),
            "matches": len(matches) + paid,
            "entries": len(entries),
        },
    )
    return reversal


def history(connection=None, limit: int = 20) -> list[dict]:
    """Committed imports and their reversals, newest first (the account's
    import and reconciliation history)."""
    qs = ImportBatch.objects.select_related("statement", "connection", "committed_by")
    if connection is not None:
        qs = qs.filter(connection=connection)
    out = []
    for b in qs[:limit]:
        rev = ImportReversal.objects.filter(batch=b).select_related("reversed_by").first()
        out.append(
            {
                "batch": b,
                "reversal": rev,
                "voided": BankLineVoid.objects.filter(reversal=rev).count() if rev else 0,
                "requests": list(b.requests.all()),
                "at": timezone.localtime(b.committed_at),
            }
        )
    return out
