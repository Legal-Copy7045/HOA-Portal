"""Owner-facing words for late interest and late fee lines (0.67.0,
WP-HOME-003): "Late interest on the Oct 4 charge" instead of the posted
calculation and Declaration citation, which stay available behind a small
"Why?" (the stored description is the legal record and is never changed,
append-only). Presentation only, for My account and My history."""

from __future__ import annotations

import datetime

from core.dates import short_date
from core.scoping import system_access
from ledger.models import EntryKind, LedgerEntry

# How many charge dates a line names before it says "N overdue charges".
MAX_DATES = 3


def _dates_text(days: list[datetime.date]) -> str:
    words = [short_date(d) for d in days]
    if len(words) == 1:
        return f"the {words[0]} charge"
    return "the " + ", ".join(words[:-1]) + f" and {words[-1]} charges"


def _interest_words(entry) -> str:
    """Which overdue charges the interest was worked out on: those open on
    the posting day and past the grace period, as ``ledger.interest``
    counts them (today's rule for the grace period)."""
    from ledger import allocation, interest

    policy = interest.current_policy()
    kinds = interest.principal_kinds(policy.include_fees)
    cutoff = entry.posted_on - datetime.timedelta(days=policy.grace_days)
    state = allocation.state_as_of(entry.lot_id, entry.posted_on, account=entry.account_id)
    days = sorted(
        state.entries[pk].posted_on
        for pk, cents in state.open.items()
        if cents > 0
        and pk != entry.pk
        and state.entries[pk].kind in kinds
        and state.entries[pk].posted_on < cutoff
        and state.entries[pk].reverses_id is None
    )
    if not days:
        return "Late interest on overdue charges"
    if len(days) > MAX_DATES:
        return (
            f"Late interest on {len(days)} overdue charges (the oldest from {short_date(days[0])})"
        )
    return f"Late interest on {_dates_text(days)}"


def _late_fee_words(entry) -> str:
    """The month's dues it penalises: "Late fee on the Nov 1 charge"; a
    special assessment installment's fee keeps its title, without the
    citation."""
    if entry.period:
        with system_access("owner words: the dues a late fee is for"):
            dues = (
                LedgerEntry.objects.filter(
                    lot_id=entry.lot_id, kind=EntryKind.ASSESSMENT, period=entry.period
                )
                .order_by("posted_on")
                .values_list("posted_on", flat=True)
                .first()
            )
        if dues:
            return f"Late fee on {_dates_text([dues])}"
    text = entry.description
    if text.endswith(")") and " (" in text:
        text = text[: text.rindex(" (")]
    return text or "Late fee"


def plain(entries) -> dict[int, tuple[str, str]]:
    """For the interest and late fee charges among ``entries`` (not their
    reversals): entry id -> (plain words, the posted description for
    "Why?")."""
    out = {}
    for e in entries:
        if getattr(e, "reverses_id", None):
            continue
        if e.kind == EntryKind.INTEREST:
            out[e.pk] = (_interest_words(e), e.description)
        elif e.kind == EntryKind.LATE_FEE:
            out[e.pk] = (_late_fee_words(e), e.description)
    return out
