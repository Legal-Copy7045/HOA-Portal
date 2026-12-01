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


def held_before(on: datetime.date | None = None) -> datetime.date | None:
    """The first day of the grace period when it is running on ``on``:
    charges posted before it are held (no late fee, interest or new notice).
    None when no grace period is running."""
    w = window()
    on = on or timezone.localdate()
    if w is None or not (w[0] <= on <= w[1]):
        return None
    return w[0]


def is_held(posted_on: datetime.date, on: datetime.date | None = None) -> bool:
    """Is a charge posted on ``posted_on`` held by the grace period on ``on``?"""
    start = held_before(on)
    return start is not None and posted_on < start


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
    """What is still open today of the charges the grace period holds."""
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
        if cents > 0 and state.entries[pk].posted_on < start
    )


def owner_line(lot_id: int, today: datetime.date | None = None) -> str:
    """The line on My account and statements for a home whose current
    account still has a held opening balance, else ""."""
    from ledger.accounts import CURRENT

    today = today or timezone.localdate()
    w = window()
    if w is None or not (w[0] <= today <= w[1]):
        return ""
    held = held_cents(lot_id, today, account=CURRENT)
    if held <= 0:
        return ""
    end = w[1]
    return (
        f"No late fees on your opening balance until {end:%B} {end.day}, {end.year}: "
        f"the {format_cents(held)} owed before {w[0]:%B} {w[0].day}, {w[0].year} carries no "
        "late fee or interest until then. New charges are due as usual."
    )
