"""The go-live grace period (owner, 2026-12-01).

When the association moves owners to the portal, some owners carry a
balance from before (an opening balance, or months they had not paid) and
do not pay monthly. The board may record a grace period by resolution: the
rules ``golive.grace_start`` and ``golive.grace_end`` (community/rules.py,
both cited). From the first day to the last day, inclusive:

- charges posted BEFORE the first day (the balances that existed when the
  portal went live) get no late fee, no interest and no new collection
  notice, reminder or policy step;
- charges posted on or after the first day follow the normal rules.

When the board also records ``golive.grace_all_charges`` (yes, cited;
owner 2026-12-18: "for the first 60 days, the board will levy no late
payment penalties"), the period covers every charge, not only the opening
balances: charges posted during it are held too, and a charge that falls
late during it never gets that late fee (the dues of a month that went late
inside the period carry no late fee afterwards either). Interest and
reminders follow the normal rules again from the day after the last day.

After the last day everything follows the normal rules again. Nothing is
reversed or changed: the grace period only stops new fees, interest and
notices while it runs. Read by ``ledger.services.late_fee_candidates``,
``ledger.special_assessments.late_fee_candidates``,
``ledger.interest.principal_for``, ``ledger.collection_policy.timeline``,
``ledger.accounting.send_courtesy_reminders`` and
``ledger.accounting.generate_case_letter``.
"""

from __future__ import annotations

import datetime

from django.utils import timezone

from community.rules import rule_with_citation
from core.money import format_cents

START_RULE = "golive.grace_start"
END_RULE = "golive.grace_end"
ALL_RULE = "golive.grace_all_charges"


def window() -> tuple[datetime.date, datetime.date, str] | None:
    """(first day, last day, citation) when both days are recorded and in
    order, else None."""
    start, start_cite = rule_with_citation(START_RULE)
    end, end_cite = rule_with_citation(END_RULE)
    if not isinstance(start, datetime.date) or not isinstance(end, datetime.date):
        return None
    if end < start:
        return None
    return start, end, (start_cite or end_cite or "").strip()


def covers_all() -> bool:
    """Does the grace period cover every charge (``golive.grace_all_charges``,
    saved with its citation), not only the balances owed before it?"""
    value, _cite = rule_with_citation(ALL_RULE)
    return value is True


def running(on: datetime.date | None = None) -> tuple[datetime.date, datetime.date, str] | None:
    """The window when the grace period is running on ``on``, else None."""
    w = window()
    on = on or timezone.localdate()
    if w is None or not (w[0] <= on <= w[1]):
        return None
    return w


def held_before(on: datetime.date | None = None) -> datetime.date | None:
    """The day before which charges are held when the grace period is running
    on ``on`` (no late fee, interest or new notice): its first day, or the day
    after its last day when it covers every charge. None when no grace period
    is running."""
    w = running(on)
    if w is None:
        return None
    if covers_all():
        return w[1] + datetime.timedelta(days=1)
    return w[0]


def is_held(posted_on: datetime.date, on: datetime.date | None = None) -> bool:
    """Is a charge posted on ``posted_on`` held by the grace period on ``on``?"""
    start = held_before(on)
    return start is not None and posted_on < start


def late_fee_waived(posted_on: datetime.date, late_on: datetime.date, on=None) -> bool:
    """No late fee for a charge posted on ``posted_on`` that falls late on
    ``late_on``: the grace period holds it on ``on``, or it covers every
    charge and the charge fell late inside it (a penalty for paying late in
    the grace period is never charged afterwards)."""
    if is_held(posted_on, on):
        return True
    w = window()
    return w is not None and covers_all() and w[0] <= late_on <= w[1]


def past_due_not_held(lot_id: int, today: datetime.date | None = None, *, account=None) -> int:
    """What is past due on ``today`` leaving out the held opening balances
    (the same open-item figures as ``ledger.services.past_due``)."""
    from ledger import allocation
    from ledger.accounts import ALL

    today = today or timezone.localdate()
    start = held_before(today)
    state = allocation.state_as_of(lot_id, today, account=ALL if account is None else account)
    return sum(
        cents
        for pk, cents in state.open.items()
        if cents > 0
        and state.entries[pk].posted_on < today
        and (start is None or state.entries[pk].posted_on >= start)
    )


def held_cents(lot_id: int, today: datetime.date | None = None, *, account=None) -> int:
    """What is still open today of the charges the grace period holds and
    that are already past due (a charge posted today is not late yet: 0.139.0
    review BUG-003, when the period covers every charge)."""
    from ledger import allocation
    from ledger.accounts import ALL

    today = today or timezone.localdate()
    start = held_before(today)
    if start is None:
        return 0
    state = allocation.state_as_of(lot_id, today, account=ALL if account is None else account)
    return sum(
        cents
        for pk, cents in state.open.items()
        if cents > 0
        and state.entries[pk].posted_on < start
        and state.entries[pk].posted_on < today
    )


def _day(d: datetime.date) -> str:
    return f"{d:%B} {d.day}, {d.year}"


def notice_words(on: datetime.date | None = None) -> str:
    """What the grace period holds, for board messages ("the go-live grace
    period holds it until ..."): "" when none is running."""
    w = running(on)
    if w is None:
        return ""
    what = "every balance" if covers_all() else "the opening balance"
    return f"the go-live grace period holds {what} until {_day(w[1])}"


def owner_line(lot_id: int, today: datetime.date | None = None) -> str:
    """The line on My account and statements for a home whose current
    account still has a held opening balance (or for every home while the
    grace period covers every charge), else ""."""
    from ledger.accounts import CURRENT

    today = today or timezone.localdate()
    w = running(today)
    if w is None:
        return ""
    if covers_all():
        return (
            f"No late fees until {_day(w[1])}: while owners move to the portal, nothing you "
            "owe carries a late fee or interest and no overdue reminder goes out until then. "
            "Charges are still due on their usual dates, so please pay as usual."
        )
    held = held_cents(lot_id, today, account=CURRENT)
    if held <= 0:
        return ""
    end = w[1]
    return (
        f"No late fees on your opening balance until {end:%B} {end.day}, {end.year}: "
        f"the {format_cents(held)} owed before {w[0]:%B} {w[0].day}, {w[0].year} carries no "
        "late fee or interest until then. New charges are due as usual."
    )
