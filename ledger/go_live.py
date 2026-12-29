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

from community.rules import rule, rule_at, rule_origin, rule_with_citation
from core.money import format_cents
from ledger.accounts import ALL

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
    after its last day when it covers every charge. Before the first portal
    charge, everything carried over is held the same way: the portal takes no
    money yet, so no reminder may ask for it (catch-up #440 BUG-003). None
    when neither applies."""
    first = before_first_charge(on)
    w = running(on)
    if w is None:
        return first
    start = w[1] + datetime.timedelta(days=1) if covers_all() else w[0]
    return max(start, first) if first else start


def is_held(posted_on: datetime.date, on: datetime.date | None = None) -> bool:
    """Is a charge posted on ``posted_on`` held by the grace period on ``on``?"""
    start = held_before(on)
    return start is not None and posted_on < start


def notices_count_from(posted_on: datetime.date, on: datetime.date) -> datetime.date:
    """The day the formal notices' days are counted from for a charge posted on
    ``posted_on``: the day it was let go, when the grace period (or the wait for the
    first portal charge) held it, else its own day (D-PRACTICE-YEAR)."""
    days = [posted_on]
    w, first = window(), first_charge_on()
    if w is not None and w[1] < on and (posted_on <= w[1] if covers_all() else posted_on < w[0]):
        days.append(w[1] + datetime.timedelta(days=1))
    if first is not None and posted_on < first <= on:
        days.append(first)
    return max(days)


def notices_start(late, on: datetime.date, minimum: int = 0) -> tuple[datetime.date, bool]:
    """(the day the formal notices' days start, whether that is the day held charges were
    let go) for ``late``, [(posted on, cents)] past due and not held. With nothing that was
    held, the oldest charge's day, as ever. Else each charge counts from its own start, and
    the first day they reach the policy's minimum decides, so a small new charge never
    starts the notices for an opening balance that is still waiting its days."""
    counted = sorted((notices_count_from(day, on), day, cents) for day, cents in late)
    if all(start == day for start, day, _cents in counted):
        return counted[0][0], False
    total, start = 0, counted[0][0]
    for begins, _day, cents in counted:
        total, start = total + cents, begins
        if total >= minimum:
            break
    return start, any(s == start and s > day for s, day, _cents in counted)


def late_fee_waived(posted_on: datetime.date, late_on: datetime.date, on=None) -> bool:
    """No late fee for a charge posted on ``posted_on`` that falls late on
    ``late_on``: the grace period holds it on ``on``, or it covers every
    charge and the charge fell late inside it (a penalty for paying late in
    the grace period is never charged afterwards). The same for one that fell
    late before the portal took any payment (stand-in SIR-5951)."""
    if is_held(posted_on, on):
        return True
    first = first_charge_on()
    if first is not None and posted_on < first and late_on <= first:
        return True
    w = window()
    return w is not None and covers_all() and w[0] <= late_on <= w[1]


def amount_to_ask(lot_id: int, today: datetime.date | None = None, *, account=None) -> int:
    """What a reminder or notice asks for: what is past due and not held. When everything
    past due is held (the board prints a notice all the same), what is past due (release
    0.166 review SIR-501)."""
    from ledger.services import past_due

    account = ALL if account is None else account
    asked = past_due_not_held(lot_id, today, account=account)
    return asked if asked > 0 else past_due(lot_id, today, account=account)


def past_due_not_held(lot_id: int, today: datetime.date | None = None, *, account=None) -> int:
    """What is past due on ``today`` leaving out the held opening balances
    (the same open-item figures as ``ledger.services.past_due``)."""
    from ledger import allocation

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


def past_due_parts(lot_id: int, *, account=ALL) -> tuple[int, int, datetime.date | None]:
    """(past due and not held, past due but held, the oldest day not held) today, of one
    reading (#510). ``account`` None: the charges on no owner's account."""
    from ledger import allocation

    today = timezone.localdate()
    start = held_before(today)
    state = allocation.state_as_of(lot_id, today, account=account)
    late = [
        (state.entries[pk].posted_on, cents)
        for pk, cents in state.open.items()
        if cents > 0 and state.entries[pk].posted_on < today
    ]
    asked = [(on, cents) for on, cents in late if start is None or on >= start]
    owed = sum(cents for _on, cents in asked)
    held = sum(cents for _on, cents in late) - owed
    return owed, held, min((on for on, _cents in asked), default=None)


def held_cents(lot_id: int, today: datetime.date | None = None, *, account=None) -> int:
    """What is still open today of the charges the grace period holds and
    that are already past due (a charge posted today is not late yet: 0.139.0
    review BUG-003, when the period covers every charge)."""
    today = today or timezone.localdate()
    return _held_of(lot_id, today, held_before(today), account=account)


def _held_of(lot_id: int, today: datetime.date, start, *, account=None, state=None) -> int:
    from ledger import allocation

    if start is None:
        return 0
    state = state or allocation.state_as_of(
        lot_id, today, account=ALL if account is None else account
    )
    return sum(
        cents
        for pk, cents in state.open.items()
        if cents > 0 and state.entries[pk].posted_on < start and state.entries[pk].posted_on < today
    )


def _held_until(posted_on: datetime.date, on: datetime.date) -> tuple[datetime.date, bool]:
    """(the first day a charge posted on ``posted_on`` and held on ``on`` is no longer held,
    whether that is the first portal charge day). A balance from before the grace period, or
    any charge when it covers them all, waits for its end, also when the period only starts
    by the first charge day; another one waits only for that day (stand-in SIR-4503)."""
    first, w = before_first_charge(on), window()
    ends = {first, w[1] + datetime.timedelta(days=1) if w else None} - {None}
    for day in sorted(ends):
        if day > on and not is_held(posted_on, day):
            return day, day == first
    return on, False


def paused_words(on: datetime.date, posted_on: datetime.date) -> str:
    """The Collections page's status of a home whose past due balance is all held:
    ``posted_on``, a held charge's day."""
    until, first = _held_until(posted_on, on)
    if first:
        return f"Paused: the portal takes no payments until {_day(until)}"
    return f"Paused: go-live grace period until {_day(until - datetime.timedelta(days=1))}"


def soonest_held(lot_id: int, today: datetime.date | None = None, *, account=None):
    """The day of the held past-due charge that is let go first, or None."""
    return _soonest_of(lot_id, today or timezone.localdate(), account=account)


def held_now(lot_id: int, today: datetime.date, *, account=None) -> tuple:
    """(``held_cents``, ``soonest_held``) of one reading, so a payment in between never gives
    an amount without its day (#510)."""
    from ledger import allocation

    start = held_before(today)
    if start is None:
        return 0, None
    state = allocation.state_as_of(lot_id, today, account=ALL if account is None else account)
    return _held_of(lot_id, today, start, state=state), _soonest_of(lot_id, today, state=state)


def _soonest_of(lot_id: int, today: datetime.date, *, account=None, state=None):
    from ledger import allocation

    start = held_before(today)
    if start is None:
        return None
    state = state or allocation.state_as_of(
        lot_id, today, account=ALL if account is None else account
    )
    days = [
        state.entries[pk].posted_on
        for pk, cents in state.open.items()
        if cents > 0 and state.entries[pk].posted_on < min(start, today)
    ]
    return min(days, key=lambda d: _held_until(d, today)[0], default=None)


def _day(d: datetime.date) -> str:
    return f"{d:%B} {d.day}, {d.year}"


def notice_words(lot_id: int, on: datetime.date | None = None, *, account=None) -> str:
    """Why a home's past due balance gets no reminder or notice now, for board messages
    ("the go-live grace period holds it until ..."); "" when nothing is held."""
    on = on or timezone.localdate()
    posted_on = soonest_held(lot_id, on, account=account)
    if posted_on is None:
        return ""
    until, first = _held_until(posted_on, on)
    if first:
        return f"the portal takes no payments until {_day(until)}"
    what = "every balance" if covers_all() else "the opening balance"
    return f"the go-live grace period holds {what} until {_day(until - datetime.timedelta(days=1))}"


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
    # The grace period's own opening balances, whatever else is held before the first charge.
    held = _held_of(lot_id, today, w[0], account=CURRENT)
    if held <= 0:
        return ""
    end = w[1]
    return (
        f"No late fees on your opening balance until {end:%B} {end.day}, {end.year}: "
        f"the {format_cents(held)} owed before {w[0]:%B} {w[0].day}, {w[0].year} carries no "
        "late fee or interest until then. New charges are due as usual."
    )


# --- Nothing due until the first portal charge (G3, go-live plan 2026-12-21) ---------------
# Owner 2026-12-21: open the portal so owners can make their accounts and set
# up their payments early, "but nothing be done until the first assessment
# is posted in April". The board records the day of the first charge the
# portal collects (``golive.first_charge_on``, cited: the resolution that
# moves payments to the portal). Before that day:
#
# - no monthly charge is posted for an earlier month, by the button or by
#   automatic posting (``refuse_before_first_charge``; the automatic run
#   skips those months quietly, never as a missed posting);
# - autopay charges nothing (``payments.autopay.charge_due``) and no
#   one-time payment or prepayment is taken (``payments.checkout.quote``);
# - owners read "Nothing is due yet" with the date and the first month the
#   portal collects, and that they pay earlier months as they do today
#   (``owner_banner``, My account, the setup wizard's Paying step and the
#   autopay page).
#
# It never names the payment supplier, and changes no amount: the amount
# stays the one the board's resolution set (``dues.amount``).

FIRST_CHARGE_RULE = "golive.first_charge_on"


def first_charge_on() -> datetime.date | None:
    """The day of the first charge the portal collects, when recorded."""
    value, _cite = rule_with_citation(FIRST_CHARGE_RULE)
    return value if isinstance(value, datetime.date) else None


def months_not_kept(months: list[datetime.date], first: datetime.date | None, empty) -> int:
    """How many of a year's leading ``months`` (first days) lie before ``first`` (the
    portal's first charge) with nothing recorded (``empty(i)``): they were collected
    and spent outside the portal, so no comparison counts their budget
    (#830, D-FIRST-YEAR-BUDGET)."""
    n = 0
    for i, day in enumerate(months):
        if first is None or day >= first.replace(day=1) or not empty(i):
            break
        n += 1
    return n


def before_first_charge(on: datetime.date | None = None) -> datetime.date | None:
    """The first charge day while ``on`` (default today) is before it, else
    None: the portal takes no money yet."""
    first = first_charge_on()
    on = on or timezone.localdate()
    if first is None or on >= first:
        return None
    return first


def online_from() -> str:
    """What paper and pages made before the portal takes any money add to "Pay
    online": " from April 1, 2027"; "" from that day on (#457 SIR-536, #468 SIR-504)."""
    first = before_first_charge()
    return f" from {_day(first)}" if first else ""


def period_before_first_charge(year: int, month: int) -> bool:
    """Is the month (year, month) before the month of the first charge?"""
    first = first_charge_on()
    return first is not None and (year, month) < (first.year, first.month)


def awaiting_first_charge_date(month: datetime.date) -> bool:
    """On the live portal nothing posts by itself for ``month`` (its 1st) until the board
    recorded the first charge date, or posted a month by hand and let it stand: that same
    month, or an earlier one before the month's own run (D-FIRST-CHARGE-WAITS). An earlier
    month posted later starts the next 1st, never this month at once."""
    if first_charge_on() is not None:
        return False
    from django.db.models import Q

    from comms import mailhold
    from core.scoping import system_access
    from ledger.models import EntryKind, LedgerEntry

    if not mailhold.applies():
        return False
    period = f"{month:%Y-%m}"
    with system_access("first charge: any month posted"):
        return not LedgerEntry.objects.filter(
            Q(period=period) | Q(period__lt=period, created_at__lt=monthly_run(month)),
            kind=EntryKind.ASSESSMENT,
            period__regex=r"^[0-9]{4}-[0-9]{2}$",
            reverses__isnull=True,
            reversed_by__isnull=True,
        ).exists()


def next_month(month: datetime.date) -> datetime.date:
    return (month.replace(day=1) + datetime.timedelta(days=32)).replace(day=1)


def posting_waits(month: datetime.date) -> bool:
    """Would the next 1st also pass without a charge? Then the board is asked for the
    date; not once a month posted by hand starts the ones after it."""
    return awaiting_first_charge_date(month) and awaiting_first_charge_date(next_month(month))


SKIPPED_MONTHS = 3  # as many back as Owner accounts offers to post (services.assessment_months)


def skipped_month(today: datetime.date | None = None) -> datetime.date | None:
    """The earliest month past that no home was ever charged for, on the live portal: since
    the first charge date or, with none, since the first month posted by hand. No run goes
    back to it: the date was recorded, or another month was posted, too late for it."""
    if not rule("dues.auto_post"):
        return None
    first = first_charge_on()
    from django.db.models import Min

    from comms import mailhold
    from core.scoping import system_access
    from ledger.books.periods import is_closed
    from ledger.dues import amount_for
    from ledger.models import EntryKind, LedgerEntry

    this = (today or timezone.localdate()).replace(day=1)
    if (first is not None and first >= this) or not mailhold.applies():
        return None
    months = [this]
    for _ in range(SKIPPED_MONTHS):
        months.insert(0, (months[0] - datetime.timedelta(days=1)).replace(day=1))
    with system_access("first charge: months never posted"):
        charges = LedgerEntry.objects.filter(
            kind=EntryKind.ASSESSMENT, period__regex=r"^[0-9]{4}-[0-9]{2}$"
        ).order_by()
        if first is None:
            standing = charges.filter(reverses__isnull=True, reversed_by__isnull=True)
            start = standing.aggregate(start=Min("period"))["start"]
        else:
            start = f"{first:%Y-%m}"
        months = [m for m in months[:-1] if start and f"{m:%Y-%m}" >= start]
        posted = set(
            charges.filter(period__in=[f"{m:%Y-%m}" for m in months])
            .values_list("period", flat=True)
            .distinct()
        )
    return next(
        (
            m
            for m in months
            # Not one whose books are closed: it can't be posted any more (#822).
            if f"{m:%Y-%m}" not in posted and amount_for(m.year, m.month) and not is_closed(m)
        ),
        None,
    )


def monthly_run(month: datetime.date) -> datetime.datetime:
    """When the month's charge posts by itself: early on ``month``, its 1st
    (ledger.tasks.monthly_assessments, at the time on Scheduled jobs)."""
    from core import job_times

    at = job_times.time_of("monthly_assessments", on=month)
    return timezone.make_aware(datetime.datetime.combine(month, at))


def late_first_day(month: datetime.date) -> datetime.date | None:
    """The first charge day in ``month`` (its 1st) when the board saved that date only
    after the month's automatic run: the charge then posts on the day itself, or with
    the next daily check when the day has passed, never before it.
    None in every other case (it posts with the run on the 1st)."""
    first = first_charge_on()
    if first is None or first.replace(day=1) != month:
        return None
    run = monthly_run(month)
    if timezone.now() < run or rule_at(FIRST_CHARGE_RULE, run) == first:
        return None
    return first


def refusal_for_period(year: int, month: int) -> str:
    """Why a monthly charge for (year, month) may not be posted, or ""."""
    if not period_before_first_charge(year, month):
        return ""
    first = first_charge_on()
    return (
        f"The portal's first charge is for {first:%B %Y} (Go-live: first portal charge, "
        f"{_day(first)}). Earlier months are not posted here: owners pay them as before."
    )


def first_payment_on(first: datetime.date) -> datetime.date:
    """The day the first month is due and paid automatically: its due day, or
    the first charge day when that is later (#452)."""
    return max(first, first.replace(day=min(rule("dues.due_day") or 1, 28)))


def nothing_due_words(first: datetime.date | None = None) -> str:
    """What an owner reads instead of a pay button before the first charge."""
    first = first or before_first_charge()
    if first is None:
        return ""
    return (
        f"Nothing is due here yet. Your first payment through the portal is the {first:%B %Y} "
        f"payment, due {_day(first_payment_on(first))}. Pay earlier months the way you do today."
    )


def autopay_words(first: datetime.date | None = None) -> str:
    """The first automatic payment's line before the first charge."""
    first = first or before_first_charge()
    if first is None:
        return ""
    return (
        f"First automatic payment: {_day(first_payment_on(first))}, for {first:%B %Y}. "
        "Nothing is charged before then."
    )


def owner_banner(user) -> str:
    """The owners' banner before the first charge: shown to a person who
    owns a home (or pays for one), never to the board side alone."""
    first = before_first_charge()
    if first is None or user is None or not getattr(user, "is_authenticated", False):
        return ""
    from core import policy

    roles = policy.roles_for(user)
    if not (roles.owned_lot_ids or roles.account_lot_ids):
        return ""
    # Release 0.155 stand-in SIR-801: name the first month the portal
    # collects, so an owner never pays that month the old way too (a first
    # charge day after the due day still collects its own month).
    return (
        f"The portal starts taking payments on {_day(first)}, beginning with the "
        f"{first:%B %Y} payment. Pay earlier months the way you do today. You can save a "
        "payment method or set up automatic payments now: nothing is charged before then."
    )


# --- What the board still has to do around the first charge (D-GOLIVE-FIXES) ----------------

BOARD_ITEM_DAYS = 14


def _date_items(today: datetime.date) -> list:
    """Automatic posting is on but waits for the first charge date (D-FIRST-CHARGE-WAITS)."""
    from django.urls import reverse

    from core.my_items import Item

    if not rule("dues.auto_post") or not posting_waits(today.replace(day=1)):
        return []
    link = reverse("community_settings") + f"#rule-{FIRST_CHARGE_RULE}"
    return [
        Item(
            "Finance overview",
            "Record the first portal charge date",
            "Automatic posting is on, but it waits: no home is charged by itself until the "
            "date of the first charge is recorded or a board member posts a month.",
            link,
            "warning",
            nav="ledger_home",
            action_label="Record the date",
            action_url=link,
        )
    ]


def _skipped_items(today: datetime.date, first: datetime.date | None) -> list:
    """A month past that no home was charged for (``skipped_month``)."""
    from django.urls import reverse

    from core.my_items import Item

    skipped = skipped_month(today)
    if skipped is None:
        return []
    link = reverse("ledger_home") + "#post-monthly"
    return [
        Item(
            "Finance overview",
            f"No home was charged for {skipped:%B %Y}",
            "Automatic posting doesn't go back to a month already past. Post it by hand"
            + (f", or correct the first portal charge date ({_day(first)})." if first else "."),
            link,
            "warning",
            nav="ledger_home",
            action_label=f"Post {skipped:%B}",
            action_url=link,
        )
    ]


def board_items(user, today: datetime.date | None = None) -> list:
    """My items for the board from two weeks before the first charge: mail to the
    community is still held (owners would be charged without a statement), and
    automatic posting was never decided (a date recorded before it came with it)."""
    from django.urls import reverse

    from comms import mailhold
    from core.my_items import Item
    from core.policy import can

    # Who may act first: nothing is read for anyone else, on any page's menu.
    can_open, can_set = can(user, mailhold.OPEN), can(user, "community.manage_rules")
    if not (can_open or can_set):
        return []
    first = first_charge_on()
    today = today or timezone.localdate()
    out = _skipped_items(today, first) if can(user, "ledger.manage") else []
    if first is None:
        return out + (_date_items(today) if can_set else [])
    if today < first - datetime.timedelta(days=BOARD_ITEM_DAYS):
        return []
    if can_open and mailhold.active():
        out.append(
            Item(
                "Finance overview",
                "Open mail to the community: owners get no statements yet",
                f"The first portal charge is {_day(first)}. The pre-launch message hold keeps "
                "every statement and notice back; automatic payments don't wait for it.",
                reverse("mail_hold"),
                "danger" if today >= first else "warning",
                first,
                nav="ledger_home",
                action_label="Open mail",
                action_url=reverse("mail_hold_open"),
            )
        )
    if can_set and today < first and rule_origin("dues.auto_post") != "recorded":
        link = reverse("community_settings") + "#rule-dues.auto_post"
        out.append(
            Item(
                "Finance overview",
                "Choose whether the first monthly charge posts itself",
                f"Automatic posting is off, so nobody is charged on {_day(first)} unless a "
                "board member posts the month.",
                link,
                "warning",
                first,
                nav="ledger_home",
                action_label="Choose",
                action_url=link,
            )
        )
    return out
