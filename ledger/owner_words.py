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
# Interest lines worked out in detail per page (the newest); older ones read
# "Late interest on overdue charges", so a long history stays fast (BUG-002).
MAX_DETAILED_INTEREST = 24
GENERIC_INTEREST = "Late interest on overdue charges"
# The rules the wording depends on (BUG-001).
_WORDING_RULES = ("interest.grace_days", "interest.include_fees")


def _rule_history() -> dict[str, list[tuple[datetime.date, str]]]:
    """Each wording rule's recorded values, oldest first: key -> [(day, value)]."""
    from django.utils import timezone

    from community.models import GoverningRule

    out: dict[str, list[tuple[datetime.date, str]]] = {k: [] for k in _WORDING_RULES}
    for key, when, value in (
        GoverningRule.history.filter(key__in=_WORDING_RULES)
        .order_by("history_date", "history_id")
        .values_list("key", "history_date", "value")
    ):
        out[key].append((timezone.localdate(when), value))
    return out


def _rules_same_since(history, posted_on: datetime.date) -> bool:
    """True when the grace period and fee rule recorded on ``posted_on`` are
    the ones in force now (a rule first recorded after that day counts as
    unchanged: nothing else was recorded then)."""
    for versions in history.values():
        then = [v for day, v in versions if day <= posted_on]
        if then and versions and then[-1] != versions[-1][1]:
            return False
    return True


def _dates_text(days: list[datetime.date]) -> str:
    words = [short_date(d) for d in days]
    if len(words) == 1:
        return f"the {words[0]} charge"
    return "the " + ", ".join(words[:-1]) + f" and {words[-1]} charges"


def _interest_words(entry, history=None) -> str:
    """Which overdue charges the interest was worked out on: those open on
    the posting day and past the grace period, as ``ledger.interest``
    counts them. Today's grace period and fee rule are used only when they
    have not changed since the line was posted; otherwise the line says
    "overdue charges" and Why? shows the posted calculation (BUG-001)."""
    from ledger import allocation, interest

    if history is not None and not _rules_same_since(history, entry.posted_on):
        return GENERIC_INTEREST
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
        return GENERIC_INTEREST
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
    entries = list(entries)
    interest_lines = [
        e for e in entries if e.kind == EntryKind.INTEREST and not getattr(e, "reverses_id", None)
    ]
    newest = {
        e.pk
        for e in sorted(interest_lines, key=lambda e: (e.posted_on, e.pk), reverse=True)[
            :MAX_DETAILED_INTEREST
        ]
    }
    history = _rule_history() if interest_lines else None
    for e in entries:
        if getattr(e, "reverses_id", None):
            continue
        if e.kind == EntryKind.INTEREST:
            words = _interest_words(e, history) if e.pk in newest else GENERIC_INTEREST
            out[e.pk] = (words, e.description)
        elif e.kind == EntryKind.LATE_FEE:
            out[e.pk] = (_late_fee_words(e), e.description)
    return out


def everyday_names():
    """(every official title the charge has had, newest first; everyday
    name) of the monthly charge, read once per page (D-EVERYDAY-TERM). Past
    titles come from the setting's history, so a line stored under an
    earlier official title still reads in the everyday name."""
    from community.models import GoverningRule
    from community.terms import RULE_KEY, charge_term, official_term, parse

    titles = [official_term()]
    daily = charge_term()
    if daily == titles[0]:
        return tuple(titles), daily  # no everyday name: nothing to rename, no read
    with system_access("owner words: past charge titles"):
        past = GoverningRule.history.filter(key=RULE_KEY).order_by("-history_date")
        for raw in past.values_list("value", flat=True):
            term = parse(raw)
            if term not in titles:
                titles.append(term)
    return tuple(titles), daily


def everyday(entry, names=None) -> str:
    """A posted line in the board's everyday name for the monthly charge
    (D-EVERYDAY-TERM): "Dues - January 2027" for a charge posted as
    "Common Facility Assessment - January 2027", keeping anything after the
    month ("(Prorated: 10 of 31 days)"); "Written off: Dues - ..."
    likewise. Presentation only: the stored description is the record and is
    never changed (append-only)."""
    from ledger.allocation import DASH, MONTHS

    text = entry.description or ""
    officials, daily = names or everyday_names()
    period = entry.period or ""
    if (
        entry.kind == EntryKind.ASSESSMENT
        and not getattr(entry, "reverses_id", None)
        and len(period) == 7
        and period[4] == "-"
        and period[5:].isdigit()
        and 1 <= int(period[5:]) <= 12
    ):
        month = f"{MONTHS[int(period[5:]) - 1]} {period[:4]}"
        at = text.find(f" {DASH} {month}")
        # Only a posted monthly title ("<name> - <Month YYYY>..."), never a
        # board-typed line that happens to name the month.
        if at > 0 and len(text[:at].split()) <= 4:
            title = f"{daily.variants()['Term']} {DASH} {month}"
            return title + text[at + len(f" {DASH} {month}") :]
    for official in officials:
        old = f"{official.variants()['Term']} {DASH} "
        if official != daily and old in text:
            return text.replace(old, f"{daily.variants()['Term']} {DASH} ")
    return text
