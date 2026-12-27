"""Matching bank lines to the cash book, for the monthly reconciliation.

Suggestions need the exact amount and a nearby date:
- money in: a deposit batch dated within 5 days of the bank line whose
  reference the bank line carries (the deposit's bank reference, or the check
  number of a payment in it: owner money is never matched on the amount alone,
  D123, since many homes pay the same amount; a deposit without a clear
  reference stays unmatched for a person to assign), or a
  Stripe payout arriving within 3 days of it (payments.sync.PAYOUT_BANK_DAYS;
  online payments reach the bank only in payouts, D33-acctfix-6);
- money out: a vendor payment dated up to 5 days after or 45 days before
  the bank line (a mailed check clears weeks later, and one whose number the
  line carries at any time after it was written; the automatic match takes
  a vendor payment only on the account it is paid from, the primary operating
  account, and a vendor check only when the line carries its number,
  ``automatic_fit``, so a transfer of the same amount is never taken for it),
  or a deposited owner
  payment that bounced (returned item), within 5 days and carrying its check
  number or deposit reference; a check to an owner
  (D52) issued on or before the bank line whose description carries its
  check number.

A person confirms each match. Confirmed matches are ticked in advance on the
reconciliation page, where recording the statement clears them (the existing
ReconciledItem mechanism). Nothing is posted to the ledger from here.
"""

from __future__ import annotations

import datetime
from dataclasses import dataclass

from django.db import transaction
from django.utils import timezone

from audit.services import record_event
from core.policy import SYSTEM, require
from ledger import accounting as acc
from ledger import check_numbers
from ledger.bankfeeds.base import BankFeedError
from ledger.models import AccountingSetup, BankMatch, BankTransaction, DepositBatch, ReconciledItem

DEPOSIT_DAYS = 5
PAYMENT_DAYS_BEFORE = 45  # paid on, up to this long before the bank line
PAYMENT_DAYS_AFTER = 5
RETURNED_DAYS = 5
SUGGESTIONS_PER_LINE = 3


@dataclass(frozen=True)
class Candidate:
    kind: str  # deposit | payment | returned | payout | check
    object_id: int
    on: datetime.date
    amount_cents: int
    label: str
    days_apart: int
    # References the bank line must carry (owner money, D123).
    refs: tuple = ()
    # A vendor payment's method (check, ach, card, other); "" for other kinds.
    method: str = ""
    # The other payments the same check or transfer made (a reimbursement
    # request with several items, D-CLAIM-ITEMS): matched and undone together.
    others: tuple = ()


def active_matches():
    """Matches confirmed and not undone."""
    undone = BankMatch.objects.filter(undoes__isnull=False).values_list("undoes_id", flat=True)
    return BankMatch.objects.filter(undoes__isnull=True).exclude(pk__in=undone)


def _taken() -> tuple[set[int], set[tuple[str, int]]]:
    rows = list(active_matches().values_list("transaction_id", "kind", "object_id"))
    return {r[0] for r in rows}, {(r[1], r[2]) for r in rows}


def matched_ids(kind: str, object_ids) -> set[int]:
    """Of these cash-book items, those a bank line is matched to: the bank has
    paid them, as much as one ticked on a reconciled statement."""
    return set(
        active_matches()
        .filter(kind=kind, object_id__in=list(object_ids))
        .values_list("object_id", flat=True)
    )


def _open_items(today):
    """Cash-book items not on a reconciled statement and not matched yet."""
    _, taken_items = _taken()
    items = acc.uncleared(today + datetime.timedelta(days=PAYMENT_DAYS_BEFORE))
    voided = set(
        DepositBatch.objects.filter(voids__isnull=False).values_list("voids_id", flat=True)
    )
    out: list[Candidate] = []
    from core.scoping import system_access
    from ledger.models import DepositItem

    with system_access("bank matching: payment references"):
        entry_refs: dict = {}
        for batch_id, reference in DepositItem.objects.values_list("batch_id", "entry__reference"):
            if reference:
                entry_refs.setdefault(batch_id, []).append(reference)
    for d in items["deposits"]:
        if d.voids_id or d.pk in voided or ("deposit", d.pk) in taken_items:
            continue
        ref = f" · {d.bank_reference}" if d.bank_reference else ""
        refs = tuple(r for r in [d.bank_reference, *entry_refs.get(d.pk, [])] if r)
        out.append(
            Candidate("deposit", d.pk, d.deposited_on, d.total_cents, f"Deposit{ref}", 0, refs)
        )
    from operations.vendor_checks import voided_payment_ids

    void_checks = voided_payment_ids()
    open_payments = [
        p
        for p in items["payments"]
        if ("payment", p.pk) not in taken_items and p.pk not in void_checks
    ]
    joined, inside = _paid_together(open_payments)
    for p in open_payments:
        if p.pk in inside:
            continue
        ref = f" · {p.reference}" if p.reference else ""
        label = f"Payment to {p.invoice.vendor.name}{ref}"
        # A vendor check's number: the automatic match needs it on the bank line.
        refs = (p.reference,) if p.method == "check" and p.reference else ()
        rest = joined.get(p.pk, ())
        cents = p.amount_cents + sum(o.amount_cents for o in rest)
        others = tuple(o.pk for o in rest)
        if rest:
            label += f" · {len(rest) + 1} items"
        out.append(Candidate("payment", p.pk, p.paid_on, -cents, label, 0, refs, p.method, others))
    for p in items["payouts"]:
        if ("payout", p.pk) in taken_items:
            continue
        out.append(
            Candidate(
                "payout", p.pk, p.arrival_date, p.amount_cents, f"Stripe payout {p.payout_id}", 0
            )
        )
    for e in items["returned"]:
        if ("returned", e.pk) in taken_items:
            continue
        out.append(
            Candidate(
                "returned",
                e.pk,
                e.posted_on,
                -e.amount_cents,
                f"Returned payment · {e.lot.label}",
                0,
                tuple(r for r in [e.reference, getattr(e.reverses, "reference", "")] if r),
            )
        )
    for c in items["checks"]:
        if ("check", c.pk) in taken_items:
            continue
        label = f"Check #{c.number} · {c.lot_label}"
        out.append(Candidate("check", c.pk, c.issued_on, -c.amount_cents, label, 0))
    return out


def _paid_together(payments) -> tuple[dict[int, list], set[int]]:
    """(the first payment of a check or transfer with several -> the others,
    and the ids of those others): one line on the bank statement. Only while
    all of them are open; else each is matched on its own."""
    from operations.models import RequestPayoutItem

    by_id = {p.pk: p for p in payments}
    groups: dict[int, list[int]] = {}
    for payout_id, payment_id in RequestPayoutItem.objects.order_by("payment_id").values_list(
        "payout_id", "payment_id"
    ):
        groups.setdefault(payout_id, []).append(payment_id)
    joined, inside = {}, set()
    for ids in groups.values():
        if len(ids) > 1 and all(pk in by_id for pk in ids):
            joined[ids[0]] = [by_id[pk] for pk in ids[1:]]
            inside.update(ids[1:])
    return joined, inside


def _check_number_in(line: BankTransaction, label: str) -> bool:
    import re

    number = label.split("#", 1)[1].split(" ", 1)[0].lstrip("0")
    text = f"{line.description or ''} {getattr(line, 'check_number', '') or ''}"
    return any(d.lstrip("0") == number for d in re.findall(r"[0-9]+", text))


def _tokens(text: str) -> list[str]:
    import re

    return re.findall(r"[A-Z0-9]+", (text or "").upper())


def reference_in(line: BankTransaction, refs) -> bool:
    """The bank line carries one of ``refs`` (a deposit reference or a check
    number), as whole words: "D0001" is not in "D00012"."""
    words = _tokens(line.description) + _tokens(getattr(line, "check_number", ""))
    joined = f" {' '.join(words)} "
    for ref in refs:
        parts = _tokens(ref)
        if not parts or len("".join(parts)) < 3:
            continue
        if f" {' '.join(parts)} " in joined:
            return True
        number = "".join(parts).lstrip("0")
        if number.isdigit() and any(w.lstrip("0") == number for w in words if w.isdigit()):
            return True
    return False


def carries_reference(line: BankTransaction, item: Candidate) -> bool:
    """Whether ``line`` names ``item`` well enough to be matched without a
    person: a vendor check only when the line carries its check number (in the
    description or the check number field), never on the amount alone, so a
    transfer between the association's accounts of the same amount is not
    taken for the check; a check recorded without its number is left to a
    person (BUG-001, 0.63.0), like owner money (D123). Other kinds: ``_fits``
    already requires what they need."""
    if item.kind != "payment":
        return True
    if not item.refs:
        return item.method != "check"
    number = "".join(_tokens(item.refs[0]))
    if number.isdigit():
        want = number.lstrip("0")
        words = _tokens(line.description) + _tokens(getattr(line, "check_number", ""))
        return bool(want) and any(w.lstrip("0") == want for w in words if w.isdigit())
    return reference_in(line, item.refs)


def _is_item(item: Candidate, found: tuple[str, int]) -> bool:
    return item.kind == found[0] and found[1] in (item.object_id, *item.others)


def _gap(line: BankTransaction, item: Candidate, cleared: tuple[str, int] | None) -> int | None:
    """``_fits``, but a line that already cleared a check is that check's line and no
    other item's, however late the bank paid it (#751)."""
    if cleared is None:
        return _fits(line, item)
    if not _is_item(item, cleared) or item.amount_cents != line.amount_cents:
        return None
    return abs((line.posted_on - item.on).days)


def _fits(line: BankTransaction, item: Candidate) -> int | None:
    """Days apart when ``item`` could be ``line``; None when it cannot."""
    if item.amount_cents != line.amount_cents:
        return None
    if item.kind in ("deposit", "returned") and not reference_in(line, item.refs):
        return None  # owner money: never on the amount alone (D123)
    gap = (line.posted_on - item.on).days  # positive: the bank is later
    if item.kind == "deposit":
        ok = abs(gap) <= DEPOSIT_DAYS
    elif item.kind == "payment":
        # A check cashed late is still that check when the line carries its number.
        slow = item.method == "check" and bool(item.refs) and carries_reference(line, item)
        ok = gap >= -PAYMENT_DAYS_AFTER and (gap <= PAYMENT_DAYS_BEFORE or slow)
    elif item.kind == "payout":
        from payments.sync import PAYOUT_BANK_DAYS

        ok = abs(gap) <= PAYOUT_BANK_DAYS
    elif item.kind == "check":
        ok = gap >= 0 and _check_number_in(line, item.label)
    else:
        ok = abs(gap) <= RETURNED_DAYS
    return abs(gap) if ok else None


def paying_connection_ids() -> set[int]:
    """The bank accounts vendor payments are paid from. A payment does not
    record its account, so the books' primary operating account
    (``BankAccountSetup.is_primary``) is the one; without a primary, the
    operating-fund accounts. Never a reserve account (BUG-001, 0.63.0)."""
    from ledger.books.models import BankAccountSetup, Fund

    setups = list(BankAccountSetup.objects.filter(fund=Fund.OPERATING))
    primary = [s.connection_id for s in setups if s.is_primary]
    return set(primary) if primary else {s.connection_id for s in setups}


def automatic_fit(line: BankTransaction, item: Candidate, paying: set[int]) -> bool:
    """Whether the automatic match may take ``item`` for ``line``, beyond
    ``_fits``: a vendor payment only on the account it is paid from
    (``paying_connection_ids``) and, for a check, only when the line carries
    its number. A person can still match any of these by hand."""
    if item.kind == "payment" and line.connection_id not in paying:
        return False
    return carries_reference(line, item)


def named_by_reference(item: Candidate) -> bool:
    """The kinds a line names by a reference (a deposit reference or a check
    number), as opposed to the amount and date alone (an ACH or other vendor
    payment, a Stripe payout)."""
    return item.kind in ("deposit", "returned", "check") or (
        item.kind == "payment" and bool(item.refs)
    )


CLEARED_LINE = (
    "This bank line already cleared a check, so its money is in the books. Match it to that "
    "check only."
)
INVESTMENT_LINE = "This bank line belongs to an investment entry, so its money is in the books."
MATCHED_LINE = "This bank line is already matched."
CODED_LINE = (
    "This bank line already has a category, so its money is in the books. Undo the category "
    "first, then match it."
)


def unmatched_lines(connection=None, limit: int = 200):
    """The lines nothing explains yet: not matched, and not booked to a category
    (matching those too would count the money twice, #714)."""
    from ledger.books.coding import handled_line_ids

    qs = (
        BankTransaction.objects.filter(void__isnull=True)
        .select_related("connection")
        .exclude(pk__in=list(handled_line_ids()))
    )
    if connection is not None:
        qs = qs.filter(connection=connection)
    return list(qs.order_by("-posted_on", "-id")[:limit])


def suggestions(lines=None, *, limit: int | None = SUGGESTIONS_PER_LINE) -> list[dict]:
    """Each unmatched line with its best candidates (closest date first);
    ``limit=None`` keeps every candidate (the automatic match, BUG-002)."""
    lines = unmatched_lines() if lines is None else lines
    lines = list(lines)
    items = _open_items(timezone.localdate())
    cleared = check_numbers.cleared_items(line.pk for line in lines)
    out = []
    for line in lines:
        found = []
        for item in items:
            gap = _gap(line, item, cleared.get(line.pk))
            if gap is not None:
                found.append(
                    Candidate(
                        item.kind,
                        item.object_id,
                        item.on,
                        item.amount_cents,
                        item.label,
                        gap,
                        item.refs,
                        item.method,
                        item.others,
                    )
                )
        found.sort(key=lambda c: (c.days_apart, c.kind, c.object_id))
        out.append({"line": line, "candidates": found if limit is None else found[:limit]})
    return out


def unrecorded(lines) -> list[BankTransaction]:
    """The money-in lines that nothing in the books explains yet, not even a deposit of
    the same amount around the same days. Each item explains one line only: homes pay the
    same amounts."""
    items = sorted(_open_items(timezone.localdate()), key=lambda i: i.on)
    out = sorted((x for x in lines if x.amount_cents > 0), key=lambda x: (x.posted_on, x.pk))
    # A line that carries an item's own reference has it before one of the same amount.
    for explains in (lambda line, item: _fits(line, item) is not None, _same_deposit):
        rest = []
        for line in out:
            item = next((i for i in items if explains(line, i)), None)
            if item is None:
                rest.append(line)
            else:
                items.remove(item)
        out = rest
    return out


def _same_deposit(line: BankTransaction, item: Candidate) -> bool:
    return (
        item.kind == "deposit"
        and item.amount_cents == line.amount_cents
        and abs((line.posted_on - item.on).days) <= DEPOSIT_DAYS
    )


def refuse_coded(line: BankTransaction) -> None:
    """One line explains one movement of money. Read under the matching lock."""
    from ledger.books.coding import coded_line_ids
    from ledger.investments import linked_line_ids

    if line.pk in coded_line_ids():
        raise BankFeedError(CODED_LINE)
    if line.pk in linked_line_ids():
        raise BankFeedError(INVESTMENT_LINE)


def refuse_taken(line: BankTransaction) -> None:
    """A line that already has a match or a category clears no check as well.
    Read under the matching lock."""
    if line.pk in _taken()[0]:
        raise BankFeedError(MATCHED_LINE)
    refuse_coded(line)


def confirm(line: BankTransaction, *, kind: str, object_id: int, actor, request=None) -> BankMatch:
    require(actor, "bank_feed.match")
    if kind not in ("deposit", "payment", "returned", "payout", "check"):
        raise BankFeedError("Choose what this bank line is.")
    with transaction.atomic():
        # One lock for matching and reconciling (the same row reconcile() takes).
        AccountingSetup.objects.select_for_update().get(pk=AccountingSetup.get().pk)
        from ledger.bankfeeds import services as bank_services

        if bank_services.is_voided(line.pk):
            raise BankFeedError(bank_services.VOIDED_LINE)  # BUG-004
        taken_lines, taken_items = _taken()
        if line.pk in taken_lines:
            raise BankFeedError(MATCHED_LINE)
        refuse_coded(line)
        if (kind, int(object_id)) in taken_items:
            raise BankFeedError("That item is already matched to another bank line.")
        if ReconciledItem.objects.filter(kind=kind, object_id=int(object_id)).exists():
            raise BankFeedError("That item is already on a reconciled statement.")
        item = next(
            (
                c
                for c in _open_items(timezone.localdate())
                if c.kind == kind and c.object_id == int(object_id)
            ),
            None,
        )
        cleared = check_numbers.cleared_items([line.pk]).get(line.pk)
        if cleared is not None and (item is None or not _is_item(item, cleared)):
            raise BankFeedError(CLEARED_LINE)
        if item is None or _gap(line, item, cleared) is None:
            raise BankFeedError("That item does not match this bank line's amount and date.")
        from ledger.books.close import refuse_match_into_closed

        returned = int(object_id) if kind == "returned" else 0
        refuse_match_into_closed(line, item.on, returned=returned, error=BankFeedError)  # D70
        match = BankMatch.objects.create(
            transaction=line,
            kind=kind,
            object_id=int(object_id),
            confirmed_by=None if actor is SYSTEM else actor,
        )
        for other in item.others:
            BankMatch.objects.create(
                transaction=line,
                kind=kind,
                object_id=other,
                confirmed_by=None if actor is SYSTEM else actor,
            )
    record_event(
        "bank_feed.match_confirmed",
        actor=None if actor is SYSTEM else actor,
        request=request,
        target=match,
        metadata={"connection_id": line.connection_id, "kind": kind, "object_id": int(object_id)},
    )
    return match


def item_date(kind: str, object_id: int) -> datetime.date | None:
    """The cash book's date of a matched item, as ``_open_items`` reads it."""
    from core.scoping import system_access
    from ledger.models import DisbursementCheck, LedgerEntry
    from operations.models import InvoicePayment
    from payments.models import StripePayout

    model, field = {
        "deposit": (DepositBatch, "deposited_on"),
        "payment": (InvoicePayment, "paid_on"),
        "returned": (LedgerEntry, "posted_on"),
        "payout": (StripePayout, "arrival_date"),
        "check": (DisbursementCheck, "issued_on"),
    }[kind]
    with system_access("bank matching: the matched item's date"):
        return model.objects.filter(pk=object_id).values_list(field, flat=True).first()


def undo(match: BankMatch, *, actor, request=None) -> BankMatch:
    require(actor, "bank_feed.match")
    from ledger.bankfeeds import settle

    settled = settle.of_match(match)
    if settled is not None:  # the line recorded the payment: both go (D-BILL-SETTLE)
        try:
            back = settle.undo(settled, actor=actor, request=request)
        except settle.SettleError as exc:
            raise BankFeedError(str(exc)) from exc
        return BankMatch.objects.get(undoes=match, settlement_item__settlement=back)
    with transaction.atomic():
        AccountingSetup.objects.select_for_update().get(pk=AccountingSetup.get().pk)
        if match.undoes_id or not active_matches().filter(pk=match.pk).exists():
            raise BankFeedError("This match is already undone.")
        # Everything the line was matched to goes together (D-CLAIM-ITEMS).
        together = list(
            active_matches().filter(transaction_id=match.transaction_id).exclude(pk=match.pk)
        )
        ids = [m.object_id for m in (match, *together)]
        if ReconciledItem.objects.filter(kind=match.kind, object_id__in=ids).exists():
            raise BankFeedError("This item is on a reconciled statement; the match stays.")
        from ledger.books.close import undo_moves_closed_item
        from ledger.books.periods import is_closed

        if is_closed(match.transaction.posted_on):
            raise BankFeedError("This bank line is in a closed month; the match stays.")
        if any(undo_moves_closed_item(m) for m in (match, *together)):
            raise BankFeedError("The matched item is in a closed month; the match stays.")
        reversal = _undo_one(match, actor)
        for other in together:
            _undo_one(other, actor)
    record_event(
        "bank_feed.match_undone",
        actor=actor,
        request=request,
        target=match,
        metadata={"kind": match.kind, "object_id": match.object_id},
    )
    return reversal


def _undo_one(match: BankMatch, actor) -> BankMatch:
    return BankMatch.objects.create(
        transaction_id=match.transaction_id,
        kind=match.kind,
        object_id=match.object_id,
        undoes=match,
        confirmed_by=actor,
    )


def matched_for_statement(statement_date: datetime.date) -> dict[str, set[int]]:
    """Cash-book items whose bank line posted by the statement date: ticked
    in advance on the reconciliation page."""
    out: dict[str, set[int]] = {
        k: set() for k in ("deposit", "payment", "returned", "payout", "check")
    }
    for kind, object_id in (
        active_matches()
        .filter(transaction__posted_on__lte=statement_date)
        .values_list("kind", "object_id")
    ):
        out[kind].add(object_id)
    return out


def recent_matches(limit: int = 30):
    return list(
        active_matches()
        .select_related("transaction__connection")
        .order_by("-confirmed_at", "-id")[:limit]
    )
