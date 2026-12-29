"""What is out of the ordinary on a home's statement (D-STATEMENT-AUTO).

When the portal mails the paper statements by itself nobody looks at them first
(owner 2026-12-23: "they'll just go with no eyeballs"), so a home with one of
these keeps its statement back for a person:

* its balance rose by more than the board allows on top of the assessments since
  the last statement;
* the bank shows a deposit that may be this owner's and isn't on the account yet,
  so the statement would ask for money already paid;
* its account is with the attorney, who then does the writing;
* collection is on hold for it (a bankruptcy, a dispute): a person decides whether to write.
"""

from __future__ import annotations

import datetime

from django.db.models import Q, Sum
from django.utils import timezone

from core.scoping import system_access
from ledger.models import CollectionCase, EntryKind, LedgerEntry

DEPOSIT_DAYS = 45

ROSE = "its balance went up much more than usual since the last statement"
DEPOSIT = "a bank deposit that may be this owner's payment isn't on the account yet"
ATTORNEY = "its account is with the association's attorney, who writes to the owner instead"
HOLD = "collection is on hold for this home, so a person decides whether to write to it"


def _rose(lot_id: int, account_id, since: datetime.date, seen_at, allowed: int) -> bool:
    """More was added since the last statement than is usual. What it showed: entries
    dated by ``since`` and recorded by ``seen_at``, so a charge dated back counts as new.
    A special assessment installment goes to every home and is no surprise, and neither it
    nor the payment that settled it hides another charge."""
    shown = Q(posted_on__lte=since)
    if seen_at is not None:
        shown &= Q(created_at__lte=seen_at)
    kind, reverses = EntryKind, "reverses__kind"  # a reversal goes with what it reverses
    special = Q(kind=kind.SPECIAL_ASSESSMENT) | Q(**{reverses: kind.SPECIAL_ASSESSMENT})
    paid = Q(kind=kind.PAYMENT) | Q(**{reverses: kind.PAYMENT})
    with system_access("paper statements: how much a balance rose"):
        # As the statement: what is dated later isn't on it yet.
        entries = LedgerEntry.objects.filter(lot_id=lot_id, posted_on__lte=timezone.localdate())
        if account_id:
            entries = entries.filter(account_id=account_id)
        sums = entries.aggregate(
            now=Sum("amount_cents"),
            every=Sum("amount_cents", filter=~shown),
            special=Sum("amount_cents", filter=~shown & special),
            paid=Sum("amount_cents", filter=~shown & paid),
        )
    levied, received = sums["special"] or 0, sums["paid"] or 0
    added = (sums["every"] or 0) - levied - received
    added += min(received + max(levied, 0), 0) if received < 0 else received
    return (sums["now"] or 0) > 0 and added > allowed


def _deposits(today: datetime.date, since: datetime.date) -> set[int]:
    """Accounts an unmatched deposit of the last weeks, or since the last statement
    (quarterly ones look back further), may belong to."""
    from ledger.bankfeeds import matching, owner_hints
    from ledger.books import coding

    handled = coding.handled_line_ids()  # the books say already what these are
    since = min(since, today - datetime.timedelta(days=DEPOSIT_DAYS))
    lines = [
        x
        for x in matching.unmatched_lines(limit=1000)
        if x.amount_cents > 0 and x.posted_on >= since and x.pk not in handled
    ]
    return {
        s["hint"].account_id
        for s in owner_hints.suggestions(lines, most=None)
        if not _on_the_account(s["line"], s["hint"].account_id)
    }


def _on_the_account(line, account_id: int) -> bool:
    """The payment is recorded already; only its bank line isn't matched yet."""
    from ledger.bankfeeds import owner_hints
    from ledger.bankfeeds.base import BankFeedError

    try:
        recorded = owner_hints._deposit_for(line, account_id) or owner_hints._payment_for(
            line, account_id
        )
    except BankFeedError:  # more than one
        return True
    return recorded is not None


def _with_attorney(lot_ids) -> set[tuple[int, int | None]]:
    from ledger.legal import is_with_counsel

    with system_access("paper statements: accounts with the attorney"):
        cases = list(CollectionCase.objects.filter(lot_id__in=lot_ids).exclude(state="closed"))
        return {(c.lot_id, c.account_id) for c in cases if is_with_counsel(c)}


def concerns(
    rows: list[tuple[int, int, int | None]],
    *,
    since: datetime.date,
    seen_at: datetime.datetime | None,
    months: list[datetime.date],
    rise_cents: int,
) -> dict[int, str]:
    """{letter index: why it waits} for ``rows`` of (index, lot id, account id).
    ``since``: the day the last statement showed; ``seen_at``: when it was made, if
    known; ``months``: the months whose
    assessment was charged after it; ``rise_cents``: how much more is still usual."""
    from ledger import carried_stage, collection_holds, services

    allowed = sum(services.monthly_assessment_cents(m) for m in months) + rise_cents
    deposits = _deposits(timezone.localdate(), since)
    attorney = _with_attorney({lot for _i, lot, _a in rows})
    held = collection_holds.in_force_map()
    out = {}
    for index, lot_id, account_id in rows:
        if (
            (lot_id, account_id) in attorney
            or (lot_id, None) in attorney
            or carried_stage.with_attorney(lot_id)  # brought over from before the portal (D169)
        ):
            out[index] = ATTORNEY
        elif lot_id in held and held[lot_id].account_id in (None, account_id):
            out[index] = HOLD
        elif account_id in deposits:
            out[index] = DEPOSIT
        elif _rose(lot_id, account_id, since, seen_at, allowed):
            out[index] = ROSE
    return out
