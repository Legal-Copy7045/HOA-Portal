from __future__ import annotations

import contextlib
import contextvars
import datetime
import re
from dataclasses import dataclass

from django.conf import settings
from django.db import IntegrityError, transaction
from django.db.models import Count, Q, Sum
from django.urls import reverse
from django.utils import timezone

from audit.services import record_event
from community.models import Lot
from community.rules import rule, rule_with_citation
from community.terms import charge_term, official_term, term_text
from core import conflicts, needs, pdf
from core.locks import lock
from core.money import format_cents
from core.policy import SYSTEM, can, require
from core.scoping import internal, system_access
from core.workflow import NotForYou, Stages, Transition, Workflow, outcome, stage
from ledger import accounts
from ledger.accounts import ALL, CURRENT, MOVED_AWAY, account_q
from ledger.dues import amount_for as dues_amount_for
from ledger.dues import amount_for_period as dues_amount_for_period  # noqa: F401  (other apps)
from ledger.dues import amount_with_citation as dues_amount_with_citation
from ledger.dues import current_amount as dues_current_amount
from ledger.dues import current_with_citation as dues_current_with_citation  # noqa: F401
from ledger.dues import default_effective as dues_default_effective  # noqa: F401  (other apps)
from ledger.dues import next_change as dues_next_change  # noqa: F401  (other apps)
from ledger.dues import schedule_from_rule as dues_schedule_from_rule  # noqa: F401  (other apps)
from ledger.models import (
    CHARGE_KINDS,
    Budget,
    BudgetLine,
    BudgetStatus,
    CollectionCase,
    EntryKind,
    IncomeSource,
    LedgerEntry,
    LetterKind,
    LineKind,
    ResaleRequest,
)


class LedgerError(ValueError):
    pass


def _user(actor):
    return None if actor is SYSTEM else actor


def _allocation():
    from ledger import allocation

    return allocation


def _authorize(actor, action):
    if actor is not SYSTEM:
        require(actor, action)


def _closed(day) -> bool:
    from ledger.books.periods import is_closed

    return is_closed(day)


def _refuse_closed(day, what: str = "This date") -> None:
    """No posting into a closed month (D70)."""
    from ledger.books.periods import refuse_closed

    refuse_closed(day, error=LedgerError, what=what)


def _posted_already(exc: IntegrityError) -> bool:
    """Whether the database refused a second entry for the same month, and not
    something else (a closed month's trigger raises the same Django error)."""
    from psycopg.errors import UniqueViolation

    return isinstance(exc.__cause__, UniqueViolation)


def _refuse_own(actor, matter, action: str, request=None) -> None:
    """Own matters (D65): no staff entry on one's own home's account."""
    conflicts.refuse(
        actor, matter, area="ledger", action=action, request=request, error=LedgerError
    )


def _refuse_own_account(actor, account_id, action: str, request=None) -> None:
    """Own matters on the account the entry lands on (D87): a seller's
    dormant account, or one a removed co-owner left, is still theirs, though
    the home no longer is."""
    from community.models import Account

    if account_id in (None, "") or actor is SYSTEM:
        return
    try:
        account_id = int(account_id)
    except (TypeError, ValueError):
        return  # not an account: the step itself refuses it
    with system_access("own matter: target account"):
        account = Account.objects.filter(pk=account_id).first()
    if account is not None:
        _refuse_own(actor, account, action, request)


# --- Balances -------------------------------------------------------------------------


@internal("ledger service")
def balance(lot_id: int, as_of: datetime.date | None = None, *, account=ALL) -> int:
    """The lot's balance: the sum over its ownership accounts, or one
    account's (``account``: an id, or CURRENT for today's owners)."""
    qs = LedgerEntry.objects.filter(lot_id=lot_id).filter(account_q(lot_id, account))
    if as_of:
        qs = qs.filter(posted_on__lte=as_of)
    return qs.aggregate(s=Sum("amount_cents"))["s"] or 0


@internal("ledger service")
def account_balances() -> dict[int, int]:
    """Balance of every ownership account that has entries."""
    return dict(
        LedgerEntry.objects.filter(account__isnull=False)
        .values_list("account_id")
        .annotate(s=Sum("amount_cents"))
        .values_list("account_id", "s")
    )


@internal("ledger service")
def balances_by_account() -> list[tuple[int, int]]:
    """(lot id, balance) of every ownership account with entries, and of what a home has
    on no account."""
    return list(
        LedgerEntry.objects.values_list("lot_id", "account_id")
        .annotate(s=Sum("amount_cents"))
        .values_list("lot_id", "s")
    )


def past_due(lot_id: int, today: datetime.date | None = None, *, account=ALL) -> int:
    """What is actually overdue on ``today``: the open amounts of charges
    due before that day (open-item accounting, as the charges stood then).
    A charge due today or later, such as dues posted ahead for a later due
    date, does not count yet (BUG-006). Every delinquency notice and letter
    states this amount, never the whole balance (D33-acctfix-4)."""
    today = today or timezone.localdate()
    state = _allocation().state_as_of(lot_id, today, account=account)
    return sum(
        cents
        for pk, cents in state.open.items()
        if cents > 0 and state.entries[pk].posted_on < today
    )


@internal("ledger service")
def balances() -> dict[int, int]:
    """Every home's balance (read once while a page is only read)."""
    from core import request_cache

    def read() -> dict[int, int]:
        return dict(
            LedgerEntry.objects.values_list("lot_id")
            .annotate(s=Sum("amount_cents"))
            .values_list("lot_id", "s")
        )

    return dict(request_cache.remember("ledger.balances", read))


@dataclass
class OwnerStatement:
    brought_forward: int
    entries: list
    balance: int


@internal("ledger service")
def owner_statement(lot_id: int, since: datetime.date | None, *, account=CURRENT) -> OwnerStatement:
    """What a current owner sees: their ownership account (today's, by
    default; D33-acctfix-1), entries from their ownership start, with any
    earlier balance on that account shown as one 'brought forward' line (not
    the detail). Another account's money (a former owner's) is never in it,
    nor an entry moved to another account with its reversal (D34-fixmoney-1).
    A home with no account today shows nothing: its money is no owner's
    (D-OWN-ERA; 0.117 review EXP-002, the owner preview)."""
    if account == CURRENT:
        account = accounts.current_account_id(lot_id)
        if account is None:
            return OwnerStatement(0, [], 0)
    since = since or datetime.date(1900, 1, 1)

    def read() -> tuple[int, list]:
        qs = (
            LedgerEntry.objects.filter(lot_id=lot_id)
            .filter(account_q(lot_id, account))
            .exclude(MOVED_AWAY)
        )
        forward = qs.filter(posted_on__lt=since).aggregate(s=Sum("amount_cents"))["s"] or 0
        return forward, list(qs.filter(posted_on__gte=since))

    # The front page shows it, and My items on it asks for the same one (D-SPEED-SHARED).
    from core import request_cache

    forward, entries = request_cache.remember(
        f"ledger.owner_statement:{lot_id}:{account}:{since}", read
    )
    return OwnerStatement(forward, list(entries), forward + sum(e.amount_cents for e in entries))


@internal("ledger service")
def period_statement(
    lot_id: int,
    start: datetime.date,
    end: datetime.date | None,
    *,
    account=ALL,
    include_after_end: bool = False,
) -> OwnerStatement:
    """What a former owner sees: the entries of their ownership account
    posted while they owned the lot, with the balance brought forward from
    before their time and the balance on the day they sold. Nothing from
    after the sale, except, with ``include_after_end`` (their account went
    dormant with them, so nobody else is on it), later entries on that
    account, such as the board refunding a credit. An entry moved to the
    buyer's account (a sale recorded later with an earlier date) and its
    reversal are left out: they were never this owner's (D34-fixmoney-1)."""
    qs = (
        LedgerEntry.objects.filter(lot_id=lot_id)
        .filter(account_q(lot_id, account))
        .exclude(MOVED_AWAY)
    )
    forward = qs.filter(posted_on__lt=start).aggregate(s=Sum("amount_cents"))["s"] or 0
    entries = qs.filter(posted_on__gte=start)
    if end is not None and not include_after_end:
        entries = entries.filter(posted_on__lt=end)
    entries = list(entries)
    return OwnerStatement(forward, entries, forward + sum(e.amount_cents for e in entries))


# --- Posting ---------------------------------------------------------------------------


# How far the dues are followed (unlisted) for the credit's draw-down to the
# last special assessment installment (at most 60 installments).
MAX_AHEAD_MONTHS = 12 * 6


def _in_date_order(c: UpcomingCharge) -> tuple:
    return (c.due_on, c.kind != "dues")


@dataclass
class UpcomingCharge:
    due_on: datetime.date
    description: str
    amount_cents: int
    covered_by_credit: bool
    # "dues", "special" (a special assessment installment not posted yet) or
    # "plan" (a payment plan installment: it pays charges already on the
    # account, so it adds nothing to the balance).
    kind: str = "dues"
    # Whether automatic payments will pay it (B082): True / False while
    # autopay is on for the account, None when autopay is not on (the
    # caller sets it, ``payments.autopay.mark_upcoming``).
    autopay: bool | None = None


@internal("ledger service")
def upcoming_charges(
    balance_cents: int,
    *,
    lot_id: int | None = None,
    months: int = 3,
    on=None,
    installments: bool = False,
    plans: bool = True,
) -> list[UpcomingCharge]:
    """The next monthly dues, each at the amount in effect for its month
    (D149). A credit on the account is shown being used up month by month
    (nothing here posts anything).

    A month whose assessment is already posted (posted ahead of time) is in
    the balance already, so it is not listed again (review BUG-005). Prepaid
    credit is drawn down only as each month posts (owner ruling 2026-11-26).

    With ``installments`` (the owner's My account and the dashboard's next
    payment), every special assessment installment not posted yet (owner
    2026-12-07, B082: a levied assessment shows in full, however far ahead)
    and payment plan installments not yet met due before the end of the
    last month listed are included too, in date order (finance review P8).
    The credit is drawn down in date order over everything that will post,
    including the monthly dues of months beyond those listed, so "covered by
    credit" on a later installment is what the open-item allocation will do.
    ``plans=False`` leaves payment plan installments out (the dashboard's
    next payment: they add nothing to the balance)."""
    on = on or timezone.localdate()
    day = min(rule("dues.due_day") or 1, 28)
    credit = -balance_cents if balance_cents < 0 else 0
    year, month = on.year, on.month
    if on.day >= day:
        month += 1
    if month > 12:
        year, month = year + 1, 1
    # Months before the portal's first charge are never posted here (G3,
    # golive.first_charge_on): not listed, and they use none of the credit
    # (release stand-in SIR-503).
    from ledger import go_live

    first = go_live.first_charge_on()
    if first is not None and (year, month) < (first.year, first.month):
        year, month = first.year, first.month
    elif first is not None and on < first and (on.year, on.month) == (first.year, first.month):
        year, month = first.year, first.month  # past the due day, but charged later in it
    first_year, first_month = year, month
    specials: list[UpcomingCharge] = []
    if installments and lot_id is not None:
        specials = _upcoming_specials(lot_id, on)
    # Dues are needed up to the last special installment (unlisted beyond
    # ``months``: they only draw the credit down in the right order).
    last_special = max((c.due_on for c in specials), default=None)
    posted: set[str] = set()
    if lot_id is not None:
        posted = set(
            LedgerEntry.objects.filter(
                lot_id=lot_id,
                kind=EntryKind.ASSESSMENT,
                period__gte=_period(year, month),
                # Also one that was reversed: it is charged again only by hand
                # (``charge_month_again``).
            ).values_list("period", flat=True)
        )
    term = charge_term()
    dues: list[UpcomingCharge] = []
    hidden: list[UpcomingCharge] = []
    # The next ``months`` months not posted yet (a month with no amount set
    # is skipped; the bound stops the search when none is set at all), then
    # the months up to the last special installment, unlisted.
    for _ in range(months + 24 + MAX_AHEAD_MONTHS):
        if month > 12:
            year, month = year + 1, 1
        due_on = datetime.date(year, month, day)
        if first is not None and (year, month) == (first.year, first.month):
            due_on = go_live.first_payment_on(first)  # never before the first charge (#426)
        if len(dues) >= months and (last_special is None or due_on > last_special):
            break
        amount = dues_amount_for(year, month) or 0
        if amount and _period(year, month) not in posted:
            row = UpcomingCharge(
                due_on, term.monthly_title(datetime.date(year, month, 1)), amount, False
            )
            (dues if len(dues) < months else hidden).append(row)
        month += 1
    extra: list[UpcomingCharge] = []
    if installments and plans and lot_id is not None:
        # Plan installments up to the end of the last month listed (three
        # months without dues).
        last = dues[-1].due_on if dues else None
        index = (
            (last.year * 12 + last.month) if last else (first_year * 12 + first_month - 1 + months)
        )
        horizon = datetime.date(index // 12, index % 12 + 1, 1)
        extra = _upcoming_plan_installments(lot_id, on, horizon)
    for c in sorted(dues + hidden + specials, key=_in_date_order):
        c.covered_by_credit = credit >= c.amount_cents
        credit = max(credit - c.amount_cents, 0)
    return sorted(dues + specials + extra, key=_in_date_order)


@internal("ledger service")
def upcoming_within(
    balance_cents: int, *, lot_id: int, days: int = 90, on=None
) -> list[UpcomingCharge]:
    """My account's Upcoming charges (owner 2026-12-08, 0.88.0): every
    charge due from ``on`` to ``days`` days later, whatever its kind: the
    monthly dues, special assessment installments and payment plan
    installments. The credit is drawn down as ``upcoming_charges`` does
    (over everything that will post), so "covered by credit" is unchanged."""
    on = on or timezone.localdate()
    end = on + datetime.timedelta(days=days)
    # Enough months that every monthly charge due by ``end`` is listed.
    months = days // 28 + 2
    rows = upcoming_charges(balance_cents, lot_id=lot_id, months=months, on=on, installments=True)
    return [c for c in rows if c.due_on <= end]


def _upcoming_specials(lot_id: int, on: datetime.date) -> list[UpcomingCharge]:
    """Special assessment installments not posted yet, due from ``on``, on
    today's ownership account (feature on or off: a levy that exists is
    owed either way)."""
    from ledger import special_assessments

    out: list[UpcomingCharge] = []
    for sa in special_assessments.for_lot(lot_id):
        for row in sa["installments"]:
            if row["status"] == "upcoming" and on <= row["due_on"]:
                out.append(
                    UpcomingCharge(
                        row["due_on"],
                        special_assessments.describe(sa["assessment"], row["number"]),
                        row["amount_cents"],
                        False,
                        "special",
                    )
                )
    return out


@internal("ledger service")
def special_installments_not_posted(
    lot_id: int, account_id, through: datetime.date, *, since: datetime.date | None = None
) -> int:
    """Cents of the home's special assessment installments not posted yet
    that fall due from ``since`` (today) to ``through``, on the ownership
    account ``account_id`` (monthly automatic payments that include
    installments pay them early, owner 2026-12-10). One whose due day has
    passed unposted is never posted (no owner that day, D175), so it is never
    paid early (0.92.0 review BUG-001)."""
    from ledger import special_assessments

    since = since or timezone.localdate()

    return sum(
        row["amount_cents"]
        for sa in special_assessments.for_lot(lot_id, account=account_id)
        for row in sa["installments"]
        if row["status"] == "upcoming" and since <= row["due_on"] <= through
    )


def _upcoming_plan_installments(
    lot_id: int, on: datetime.date, horizon: datetime.date
) -> list[UpcomingCharge]:
    """Payment plan installments not met, due from ``on`` to before
    ``horizon``, on today's ownership account."""
    from ledger import payment_plans

    out: list[UpcomingCharge] = []
    for plan in payment_plans.active_on_current_account(lot_id):
        paid = payment_plans.toward_plan(plan, on)
        rows = payment_plans.schedule(plan, on)
        previous = 0
        count = len(rows)
        for row in rows:
            inst = row["installment"]
            left = row["cumulative_cents"] - max(paid, previous)
            previous = row["cumulative_cents"]
            if row["status"] == "met" or left <= 0 or inst.due_on >= horizon:
                continue
            if row["status"] == "missed":
                continue  # past due: in the amount due already
            out.append(
                UpcomingCharge(
                    inst.due_on,
                    f"Payment plan installment {inst.number} of {count}",
                    min(left, inst.amount_cents),
                    False,
                    "plan",
                )
            )
    return out


def _period(year: int, month: int) -> str:
    return f"{year:04d}-{month:02d}"


def assessment_months(today: datetime.date, *, back: int = 3, ahead: int = 3) -> list[dict]:
    """Months to offer when posting the monthly charge (D48, replaces the
    browser's month grid): ``back`` months before this one to ``ahead`` after,
    each with how many homes already have it posted. Posting again stays safe:
    homes already charged for a month are skipped. ``note`` says, in one line,
    what the list alone would hide: homes whose charge for the month was
    reversed and not charged again, and a month posted at an amount other
    than the one now in effect (posted ahead of a budget change)."""
    first = today.replace(day=1)
    months = []
    for offset in range(-back, ahead + 1):
        index = first.year * 12 + first.month - 1 + offset
        months.append(datetime.date(index // 12, index % 12 + 1, 1))
    periods = [_period(m.year, m.month) for m in months]
    from community import owned_homes

    with system_access("count posted assessments"):
        posted = {
            row["period"]: row["n"]
            for row in LedgerEntry.objects.filter(kind=EntryKind.ASSESSMENT, period__in=periods)
            .order_by()
            .values("period")
            .annotate(n=Count("lot_id", distinct=True))
        }
        # Charges that still stand (not reversed), by month and amount.
        standing: dict[str, dict[int, int]] = {}
        for row in (
            LedgerEntry.objects.filter(
                kind=EntryKind.ASSESSMENT, period__in=periods, reversed_by__isnull=True
            )
            .order_by()
            .values("period", "amount_cents")
            .annotate(n=Count("lot_id", distinct=True))
        ):
            standing.setdefault(row["period"], {})[row["amount_cents"]] = row["n"]
        standing_homes = {
            row["period"]: row["n"]
            for row in LedgerEntry.objects.filter(
                kind=EntryKind.ASSESSMENT, period__in=periods, reversed_by__isnull=True
            )
            .order_by()
            .values("period")
            .annotate(n=Count("lot_id", distinct=True))
        }
    out = []
    for month, period in zip(months, periods, strict=True):
        n = posted.get(period, 0)
        amount_now = dues_amount_for(month.year, month.month) or 0
        reversed_homes = n - standing_homes.get(period, 0)
        # The amount most homes hold (a first month charged by the day, D175,
        # is a smaller amount on one home and is not "the old amount").
        amounts = standing.get(period, {})
        usual = max(amounts, key=lambda a: (amounts[a], a)) if amounts else None
        old_amount = usual if usual is not None and amount_now and usual != amount_now else None
        notes = []
        if old_amount is not None:
            notes.append(
                f"{month:%B %Y} was posted at the old amount ({format_cents(old_amount)}; "
                f"the amount is now {format_cents(amount_now)}). Posting again adds nothing: "
                "correct the difference on each home's account."
            )
        if reversed_homes > 0:
            notes.append(
                term_text(
                    f"{month:%B %Y}: the {{term}} was reversed on {reversed_homes} "
                    f"home{'' if reversed_homes == 1 else 's'}. Posting the month again skips "
                    "a home once charged: check the home's account, and if the charge is still "
                    "owed, use Charge back a cost there."
                )
            )
        # D175: only homes with an owner on the month's first day are charged.
        lot_count = owned_homes.counted_homes(month)
        out.append(
            {
                "value": period,
                "label": f"{month:%B %Y}",
                # The amount in effect that month (D149).
                "amount_cents": amount_now,
                "posted": bool(lot_count) and n >= lot_count,
                "partly": 0 < n < lot_count,
                "old_amount_cents": old_amount,
                "reversed_homes": max(reversed_homes, 0),
                "notes": notes,
            }
        )
    return out


def this_month_missed(months: list[dict], today: datetime.date) -> bool:
    """Is this month among ``months`` (``assessment_months``) on no home at all, although
    the portal has begun the monthly charge (a first charge date that has come, or an
    earlier month posted)? Then it is the one to post, never next month's in its place.
    A month on some homes only is not chosen: the list says so."""
    from ledger import go_live

    period = _period(today.year, today.month)
    row = next((m for m in months if m["value"] == period), None)
    if row is None or row["posted"] or row["partly"]:
        return False
    if go_live.period_before_first_charge(today.year, today.month):
        return False
    if go_live.first_charge_on() is not None:
        return True
    began = charges_began()
    return began is not None and began < today.replace(day=1)


# The automatic posting (ledger.tasks.monthly_assessments) runs early on the
# 1st; after this hour, site time, a month still not posted is flagged.
AUTO_POST_DEADLINE_HOUR = 6


def auto_post_deadline(on: datetime.date) -> datetime.datetime:
    """When a month not posted yet is flagged on ``on``, its 1st: AUTO_POST_DEADLINE_HOUR,
    or half an hour after a later time a sysadmin chose (core.job_times)."""
    from core import job_times

    at = datetime.datetime.combine(on, job_times.time_of("monthly_assessments", on=on))
    usual = datetime.datetime.combine(on, datetime.time(AUTO_POST_DEADLINE_HOUR))
    return timezone.make_aware(max(usual, at + datetime.timedelta(minutes=30)))


def auto_post_status(now: datetime.datetime | None = None) -> dict:
    """For the Owner accounts card when ``dues.auto_post`` is on (D48): this
    month's posting (how many homes, when), the next run, and whether the
    run looks missed (past the 1st's run and this month not on every home)."""
    now = timezone.localtime(now or timezone.now())
    first = now.date().replace(day=1)
    period = _period(first.year, first.month)
    from community import owned_homes

    with system_access("auto-post status"):
        lot_count = owned_homes.counted_homes(first)  # D175: homes with an owner
        rows = LedgerEntry.objects.filter(kind=EntryKind.ASSESSMENT, period=period).order_by()
        homes = rows.values("lot_id").distinct().count()
        first_created = rows.order_by("created_at").values_list("created_at", flat=True).first()
    next_first = (first + datetime.timedelta(days=32)).replace(day=1)
    from ledger.go_live import first_charge_on

    began = first_charge_on()
    if began is not None:  # nothing posts before the portal's first charge
        next_first = max(next_first, began.replace(day=1))
    past_run = now >= auto_post_deadline(first)
    return {
        "month": first,
        "period": period,
        "homes": homes,
        "posted_on": timezone.localdate(first_created) if first_created else None,
        "next": next_first,
        "complete": bool(lot_count) and homes >= lot_count,
        "missed": past_run and bool(lot_count) and homes < lot_count,
    }


# --- D175 addendum (owner 2026-12-07): "prorate the first owner, whole months on sales" ---


def prorated_cents(amount_cents: int, start: datetime.date) -> tuple[int, int, int]:
    """(cents, days, days in the month) for a monthly charge owed from
    ``start`` to the month's end, inclusive: days / days-in-month of the
    amount, in whole cents, rounded half up. The 1st is the whole month;
    the last day is one day."""
    import calendar

    in_month = calendar.monthrange(start.year, start.month)[1]
    days = in_month - start.day + 1
    cents = (2 * amount_cents * days + in_month) // (2 * in_month)
    return cents, days, in_month


def charges_began() -> datetime.date | None:
    """The first day of the first month the portal posted the monthly charge
    for (the earliest assessment period on record), or None before any.
    Owners whose deed predates it were billed by the previous manager: they
    are never "first owners" (no proration, no note; coordinator 2026-12-07)."""
    with system_access("charges began"):
        period = (
            LedgerEntry.objects.filter(
                kind=EntryKind.ASSESSMENT, period__regex=r"^[0-9]{4}-[0-9]{2}$"
            )
            .order_by("period")
            .values_list("period", flat=True)
            .first()
        )
    if not period:
        return None
    year, month = (int(x) for x in period.split("-")[:2])
    return datetime.date(year, month, 1)


def first_owner_start(lot_id: int, year: int, month: int) -> datetime.date | None:
    """The day a home's first owner started inside this month (after the
    1st), when the home had no current owner the day before: a new build or
    an ownerless home given owners. A sale (the seller still owned it the
    day before) is never a first owner: whole months, the title company
    prorates at closing."""
    from community.models import Ownership

    first = datetime.date(year, month, 1)
    nxt = (first + datetime.timedelta(days=32)).replace(day=1)
    began = charges_began()
    if began is None:
        return None  # before the portal's first monthly charge: nothing prorated
    with system_access("first owner"):
        starts = sorted(
            Ownership.objects.filter(lot_id=lot_id, start_date__gt=first, start_date__lt=nxt)
            .values_list("start_date", flat=True)
            .distinct()
        )
        for start in starts:
            if start < began:
                return None  # an existing owner from before the portal's charges
            before = start - datetime.timedelta(days=1)
            if not Ownership.objects.active(before).filter(lot_id=lot_id).exists():
                return start
            return None  # an owner the day before: a sale or a co-owner added
    return None


def _prorate_on() -> bool:
    value = rule("dues.prorate_first_month")
    return value is None or bool(value)


def _post_first_month(lot, start, *, year, month, amount, posted_on, description, actor) -> bool:
    cents, days, in_month = prorated_cents(amount, start)
    if cents <= 0:
        return False
    from ledger.books.periods import open_date

    try:
        with transaction.atomic():
            LedgerEntry.objects.create(
                lot=lot,
                posted_on=open_date(max(posted_on, start)),  # never into a closed month (D70)
                kind=EntryKind.ASSESSMENT,
                amount_cents=cents,
                period=_period(year, month),
                description=f"{description} (Prorated: {days} of {in_month} days)"[:200],
                posted_by=_user(actor),
            )
    except IntegrityError as exc:
        if not _posted_already(exc):
            raise
        return False  # already posted for this lot and month
    return True


def post_first_month(lot, *, actor, request=None, today: datetime.date | None = None) -> bool:
    """A home gets its first owner after this month's charges were posted
    (D175 addendum): its prorated charge for this month posts now. Nothing
    for an earlier month (never back-charged: the board's note says what it
    would have been), nothing when the month is not posted yet (the run will
    include it), nothing for a sale. Returns whether a charge was posted."""
    today = today or timezone.localdate()
    year, month = today.year, today.month
    if not _prorate_on():
        return False
    start = first_owner_start(lot.pk, year, month)
    if start is None or start > today:
        return False
    period = _period(year, month)
    with system_access("first month"):
        if not LedgerEntry.objects.filter(kind=EntryKind.ASSESSMENT, period=period).exists():
            return False
    amount = dues_amount_for(year, month)
    if not amount:
        return False
    day = min(rule("dues.due_day") or 1, 28)
    posted_on = datetime.date(year, month, day)
    done = _post_first_month(
        lot,
        start,
        year=year,
        month=month,
        amount=amount,
        posted_on=posted_on,
        # The books keep the official title (D-EVERYDAY-TERM).
        description=official_term().monthly_title(posted_on),
        actor=actor,
    )
    if done:
        record_event(
            "ledger.assessments_posted",
            actor=_user(actor),
            request=request,
            metadata={
                "period": period,
                "lots": 1,
                "amount_cents": amount,
                "without_owner": 0,
                "prorated": 1,
            },
        )
    return done


def uncharged_since_owner(lot, today: datetime.date | None = None) -> dict | None:
    """D175: the current owner's deed date is earlier than the charges on
    this home (an owner assigned to a home that had none): the months since
    it for which other homes were charged and this one was not. None when
    there are none (the board's note on the home's page)."""
    from community.models import Ownership

    today = today or timezone.localdate()
    with system_access("charges since the owner"):
        ownership = Ownership.objects.active(today).filter(lot=lot).order_by("start_date").first()
        if ownership is None:
            return None
        since = ownership.start_date
    began = charges_began()
    if began is None or since < began:
        # Setup, or an owner from before the portal's charges began (go-live:
        # the previous manager billed them): an ordinary existing owner.
        return None
    with system_access("charges since the owner"):
        first = since.replace(day=1)
        periods = {
            _period(d.year, d.month)
            for d in LedgerEntry.objects.filter(
                kind=EntryKind.ASSESSMENT, posted_on__gte=first, posted_on__lte=today
            )
            .exclude(lot=lot)
            .dates("posted_on", "month")
        }
        mine = set(
            LedgerEntry.objects.filter(
                kind=EntryKind.ASSESSMENT, lot=lot, period__in=periods
            ).values_list("period", flat=True)
        )
    missing = sorted(periods - mine)
    if not missing:
        return None
    note = {"since": since, "months": len(missing), "prorated_cents": None}
    if since.day > 1 and _prorate_on() and first_owner_start(lot.pk, since.year, since.month):
        amount = dues_amount_for(since.year, since.month) or 0
        if amount:
            cents, days, in_month = prorated_cents(amount, since)
            note.update(prorated_cents=cents, prorated_days=days, prorated_of=in_month)
    return note


@internal("ledger service")
def refuse_new_fiscal_year_start(*, error=LedgerError) -> None:
    """Budgets, closed years and the tax worksheet go by the year's number: once a budget is
    adopted or a month closed, another start month would move them all to other months
    (#708)."""
    from ledger.books import periods
    from ledger.models import Budget

    # Adopting a budget and closing a month take the same lock, so neither slips in after
    # this check (#775).
    periods.lock_books()
    with system_access("fiscal year start: is it in use"):
        adopted = Budget.objects.filter(adopted_on__isnull=False).exists()
    # Months and years closed with the imported history count too.
    if adopted or any(periods.standing_closes(kind) for kind in periods.PeriodKind):
        raise error(
            "The month the fiscal year starts in can't change any more: a budget is adopted or "
            "a month is closed, and they would move to other months."
        )


def _months_to_charge_again(lot, periods) -> dict[str, tuple[int, str, datetime.date]]:
    """Of ``periods``, those whose charge on this home was reversed and not posted since:
    what it is charged for the month today, the words for it and the first day it covers:
    a whole month, or the first owner's days."""
    from community import owned_homes
    from ledger import go_live

    out: dict[str, tuple[int, str, datetime.date]] = {}
    with system_access("months whose charge was reversed"):
        rows = LedgerEntry.objects.filter(
            kind=EntryKind.ASSESSMENT, lot=lot, period__in=set(periods)
        ).values_list("period", "reversed_by")
        standing = {period for period, undone in rows if undone is None}
        for period in {period for period, _undone in rows} - standing:
            year, month = (int(x) for x in period.split("-"))
            if go_live.period_before_first_charge(year, month):
                continue  # paid outside the portal, as the monthly posting has it
            first = datetime.date(year, month, 1)
            amount, extra, start = dues_amount_for(year, month) or 0, "", first
            if lot.pk not in owned_homes.owned_lot_ids(first):
                start = first_owner_start(lot.pk, year, month) if _prorate_on() else None
                if start is None:
                    continue
                amount, days, in_month = prorated_cents(amount, start)
                extra = f" (Prorated: {days} of {in_month} days)"
            if amount > 0:
                words = f"{official_term().monthly_title(first)}{extra}"[:200]
                out[period] = (amount, words, start)
    return out


def charge_again_choices(lot, entries) -> dict[int, int]:
    """For the home's page: entry id -> cents, beside the last reversed charge of each month
    that can be posted again."""
    last = {
        e.period: e.pk
        for e in sorted(entries, key=lambda e: e.pk)
        if e.kind == EntryKind.ASSESSMENT and e.period
    }
    months = _months_to_charge_again(lot, last) if last else {}
    return {last[period]: cents for period, (cents, _words, _start) in months.items()}


def charge_month_again(
    entry: LedgerEntry, *, seen_cents: int | None = None, actor, request=None
) -> LedgerEntry:
    """Post a month's charge again on one home after it was reversed (#708), at the amount in
    effect for that month now (``seen_cents``: what the page showed). Never by itself: a
    reversal may be meant to stay. Dated today, so nobody is late for it the day it is
    posted, on the account of whoever owned the home for that month."""
    from ledger import accounts, allocation

    _authorize(actor, "ledger.manage")
    _refuse_own(actor, entry, "charge", request)
    if entry.kind != EntryKind.ASSESSMENT or not entry.period:
        raise LedgerError("Only a monthly charge is posted again this way.")
    # No sale is recorded between finding whose month it was and posting it.
    with accounts.no_sale_meanwhile(entry.lot_id):
        allocation.lock_lot(entry.lot_id)
        choice = _months_to_charge_again(entry.lot, [entry.period]).get(entry.period)
        if choice is None:
            raise LedgerError("This month is already charged, or this home isn't charged for it.")
        cents, words, _start = choice
        if seen_cents is not None and seen_cents != cents:
            raise LedgerError("The amount for this month has changed. Check it and try again.")
        due = accounts.day_charged_again(accounts.periods(entry.lot_id), entry.period)
        with system_access("months whose charge was reversed"):
            charges = LedgerEntry.objects.filter(
                kind=EntryKind.ASSESSMENT, lot_id=entry.lot_id, period=entry.period
            )
            # A page from before a later charge of the month was reversed too (#775).
            if charges.filter(pk__gt=entry.pk).exists():
                raise LedgerError(
                    "This month was charged and reversed again since you opened this page. "
                    "Open the page again to charge it."
                )
            before = charges.count()
            # Whose month it was by the sales on record now: a charge moved to the buyer by
            # a sale recorded late never goes back to the seller.
            account_id = accounts.account_on(entry.lot_id, due)
            new = LedgerEntry(
                lot=entry.lot,
                account_id=account_id,
                posted_on=max(due, entry.posted_on, timezone.localdate()),
                kind=EntryKind.ASSESSMENT,
                amount_cents=cents,
                period=entry.period,
                again=before,
                description=words,
                posted_by=_user(actor),
            )
            # A month nobody's account covers stays on none: never today's owner's.
            new._no_account = account_id is None
            new.save()
        record_event(
            "ledger.assessment_charged_again",
            actor=_user(actor),
            request=request,
            target=new,
            metadata={
                "lot_id": entry.lot_id,
                "period": entry.period,
                "amount_cents": cents,
                "instead_of": entry.pk,
            },
        )
    return new


def post_monthly_assessments(*, year: int, month: int, actor, request=None) -> int:
    _authorize(actor, "ledger.manage")
    # G3 (owner 2026-12-21): nothing is posted for a month before the
    # portal's first charge (golive.first_charge_on, cited).
    from ledger import go_live

    too_early = go_live.refusal_for_period(year, month)
    if too_early:
        raise LedgerError(too_early)
    amount = dues_amount_for(year, month)  # the amount in effect that month (D149)
    term = charge_term()
    if not amount:
        raise LedgerError(
            term_text(
                "Set the monthly {term} amount (with its citation) in Community settings first.",
                term,
            )
        )
    day = min(rule("dues.due_day") or 1, 28)
    posted_on = datetime.date(year, month, day)
    _refuse_closed(posted_on, "The charge date")
    period = _period(year, month)
    # One name for the monthly charge (WT-003, D42): "Assessment - December 2026",
    # with the official title in the books (D-EVERYDAY-TERM); owners read the
    # everyday name through allocation.charge_title.
    description = official_term().monthly_title(posted_on)
    created = 0
    with system_access("post assessments"):
        lots = list(Lot.objects.all())
    # D175 (owner 2026-12-07): no dues until an owner is assigned. A home is
    # charged a month when it has an owner on that month's first day, so
    # charges begin with the first period starting on or after the
    # ownership's start date; earlier months are never back-charged.
    # (A pro-rata first charge would plug in here, per home, for an
    # ownership that starts inside the month: not built, owner to decide.)
    from community import owned_homes

    lots, skipped = owned_homes.split(lots, datetime.date(year, month, 1))
    # D175 addendum: a home whose first owner started inside this month
    # (after the 1st) is charged by day for it; later months are whole.
    prorated = 0
    if _prorate_on():
        still = []
        for lot in skipped:
            start = first_owner_start(lot.pk, year, month)
            if start is not None and _post_first_month(
                lot,
                start,
                year=year,
                month=month,
                amount=amount,
                posted_on=posted_on,
                description=description,
                actor=actor,
            ):
                prorated += 1
            elif start is None:
                still.append(lot)
        skipped = still
    created += prorated
    for lot in lots:
        try:
            with transaction.atomic():
                LedgerEntry.objects.create(
                    lot=lot,
                    posted_on=posted_on,
                    kind=EntryKind.ASSESSMENT,
                    amount_cents=amount,
                    period=period,
                    description=description,
                    posted_by=_user(actor),
                )
            created += 1
        except IntegrityError as exc:
            if not _posted_already(exc):
                raise
            continue  # already posted for this lot and month
    record_event(
        "ledger.assessments_posted",
        actor=_user(actor),
        request=request,
        metadata={
            "period": period,
            "lots": created,
            "amount_cents": amount,
            "without_owner": len(skipped),
            "prorated": prorated,
        },
    )
    # The monthly statement emails (D42): queued after commit, by the
    # automatic posting and the board's button alike; each account at most
    # once a month (ledger.StatementEmail), so a second posting sends nothing.
    from ledger.tasks import send_statement_emails

    transaction.on_commit(lambda: send_statement_emails.defer(year=year, month=month))
    return created


def statement_bounced(about: str) -> None:
    """A monthly statement's email bounced (``comms.bounces``): the owner's goes on paper."""
    from ledger import statement_again

    statement_again.bounced(about)


_ACCOUNT_NUMBER = re.compile(r"\d{9,}")


def _contribution_payments(lot, account_id):
    """The buyers' capital contributions on accounts other than this one."""
    from ledger.models import CapitalContributionEntry

    return (
        CapitalContributionEntry.objects.unscoped("duplicate check: the closing's own")
        .filter(contribution__lot=lot, role="payment")
        .exclude(entry__account_id=account_id)
        .values("entry_id")
    )


def _duplicate_reference(lot, reference: str, account_id: int | None = None) -> bool:
    """A payment with this check number or reference is already on this home's
    ledger and still stands. A reversed payment (a bounced check) does not
    count, so the same check can be deposited again (review BUG-006). Both
    payment entry paths use this, so they agree."""
    if not reference:
        return False
    same = LedgerEntry.objects.unscoped("duplicate check").filter(
        lot=lot,
        kind=EntryKind.PAYMENT,
        reference=reference[:40],
        reversed_by__isnull=True,
    )
    if account_id is not None:
        # One closing check pays the seller's account and the buyer's capital
        # contribution, which the transfer records (D-PAYOFF).
        same = same.exclude(pk__in=_contribution_payments(lot, account_id))
    return same.exists()


ONLINE_METHODS = frozenset({"online", "stripe"})


def _check_apply_to(lot, apply_to, account_id=None) -> list[int]:
    """Charge ids chosen for a payment: open charges of this lot and of the
    account the payment goes to only (D33-acctfix-1)."""
    if not apply_to:
        return []
    from ledger import allocation

    account = account_id if account_id is not None else accounts.CURRENT
    open_ids = {c.entry.pk for c in allocation.open_charges(lot.pk, account=account)}
    ids = []
    for value in apply_to:
        try:
            charge_id = int(value)
        except (TypeError, ValueError) as exc:
            raise LedgerError("Choose charges from this home's open charges.") from exc
        if charge_id not in open_ids:
            raise LedgerError("Choose charges from this home's open charges.")
        if charge_id not in ids:
            ids.append(charge_id)
    return ids


def _post_payment(
    lot, *, amount_cents, received_on, method, reference, apply_to, actor, account_id=None
):
    entry = LedgerEntry(
        lot=lot,
        account_id=account_id,
        posted_on=received_on,
        kind=EntryKind.PAYMENT,
        amount_cents=-amount_cents,
        description=f"Payment ({method})",
        reference=reference[:40],
        posted_by=_user(actor),
    )
    entry._apply_to = apply_to  # read by ledger.allocation when the entry posts
    with transaction.atomic():
        entry.save()
    return entry


@internal("ledger service")
def record_payment(
    *,
    lot: Lot,
    amount_cents: int,
    received_on,
    method: str = "check",
    reference: str = "",
    apply_to: list[int] | None = None,
    account_id: int | None = None,
    closing: ResaleRequest | None = None,
    actor,
    request=None,
) -> LedgerEntry:
    """A payment received by check, cash, ACH... ``apply_to``: charges the
    payer chose, in order; the rest follows the application rule.
    ``account_id``: the ownership account it pays (by default the one its
    date falls in), e.g. a former owner's arrears paid at settlement.
    ``closing``: the request whose payoff page this pays (D-PAYOFF): no check
    fee, since the page's total could not include one, and it stays on the
    seller's account when the sale is recorded.

    Online (Stripe) payments are never entered here: only the Stripe sync
    records them, from what Stripe itself reports (D32-payments)."""
    _authorize(actor, "ledger.manage")
    _refuse_own(actor, lot, "record_payment", request)
    if (method or "").strip().lower() in ONLINE_METHODS:
        raise LedgerError("Online payments are recorded automatically from Stripe.")
    if amount_cents <= 0:
        raise LedgerError("A payment must be a positive amount.")
    _refuse_closed(received_on, "The date received")
    if _ACCOUNT_NUMBER.search(reference.replace(" ", "").replace("-", "")):
        raise LedgerError("Enter a check number or short reference, never an account number.")
    account_id = accounts.check_account(lot.pk, account_id)
    from ledger import payoff as payoffs

    if account_id is None and payoffs.pays(closing, lot.pk, closing and closing.account_id):
        account_id = closing.account_id  # also when the sale was recorded meanwhile
    if account_id is None:
        account_id = accounts.account_on(lot.pk, received_on)
    _refuse_own_account(actor, account_id, "record_payment", request)
    # The payment and its check fee (D-FEES) are saved together or not at
    # all (0.129.0 review BUG-004). The reference is checked under the home's lock:
    # the same check sent twice at once is recorded once.
    with transaction.atomic():
        _allocation().lock_lot(lot.pk)
        if _duplicate_reference(lot, reference, account_id):
            raise LedgerError(f"Payment {reference[:40]} for this home is already recorded.")
        entry = _post_payment(
            lot,
            amount_cents=amount_cents,
            received_on=received_on,
            method=method,
            reference=reference,
            apply_to=_check_apply_to(lot, apply_to, account_id),
            actor=actor,
            account_id=account_id,
        )
        record_event(
            "ledger.payment_recorded",
            actor=_user(actor),
            request=request,
            target=entry,
            metadata={"lot_id": lot.pk, "amount_cents": amount_cents},
        )
        pays_page = payoffs.pays(closing, lot.pk, account_id)
        if pays_page:
            payoffs.keep_payment(closing, entry)
        if (method or "").strip().lower() == "check" and actor is not SYSTEM:
            _charge_check_fee(entry, closing=pays_page, actor=actor, request=request)
    return entry


def _closed_account(lot_id: int, account_id: int | None) -> bool:
    """A former owner's account, closed by a sale on or before today: only a
    check on one is a closing check (Aikido PR 213: a future buyer's or any
    other account that isn't open today still carries the fee)."""
    today = timezone.localdate()
    return account_id is not None and any(
        pk == account_id and closed is not None and closed <= today
        for pk, _opened, closed in accounts.periods(lot_id)
    )


def _charge_check_fee(payment: LedgerEntry, *, closing: bool = False, actor, request=None) -> None:
    """The board's convenience fee for a check (D-FEES, owner 2026-12-17):
    only with the rule set and cited, while checks are accepted; never for
    payments the system records (imports). One fee per check, tied to it
    (``CheckFee``) so the books book it to its own account and a returned
    check takes it back."""
    from ledger.models_collect import CheckFee
    from payments.services import CHECK_FEE_RULE, check_fee

    cents, citation = check_fee()
    if not cents:
        return
    if closing or _closed_account(payment.lot_id, payment.account_id):
        # A closing check (a sale's settlement, paying a former owner's
        # account, or one recorded from a payoff page, D-PAYOFF) carries no
        # convenience fee (owner 2026-12-18). Recorded, so a check put on a
        # closed account to skip the fee shows on the
        # Activity log (release review EXP-004).
        record_event(
            "ledger.check_fee_not_charged",
            actor=_user(actor),
            request=request,
            target=payment,
            metadata={"lot_id": payment.lot_id, "reason": "closing_check"},
        )
        return
    with transaction.atomic():
        fee = post_charge(
            lot=payment.lot,
            kind=EntryKind.OTHER_CHARGE,
            amount_cents=cents,
            description=f"Check payment fee ({citation})"[:200],
            posted_on=payment.posted_on,
            account_id=payment.account_id,
            by_rule=CHECK_FEE_RULE,
            actor=actor,
            request=request,
        )
        CheckFee.objects.create(payment=payment, fee=fee, citation=citation[:200])


@internal("ledger service")
def record_online_payment(
    *,
    lot: Lot,
    amount_cents: int,
    received_on,
    payment_intent_id: str,
    apply_to,
    actor,
    account_id: int | None = None,
) -> LedgerEntry:
    """Only for payments.sync, after Stripe confirmed the payment (actor is
    SYSTEM; no form or view reaches this). ``account_id``: the account of
    the person who paid (stored on the checkout when they started it), kept
    even if the home was sold meanwhile (BUG-003, D34-fixmoney-1); the
    chosen charges are that account's. Without it, the account of
    ``received_on``."""
    if actor is not SYSTEM:
        raise PermissionError("Online payments are recorded only by the Stripe sync.")
    if amount_cents <= 0 or not payment_intent_id:
        raise LedgerError("An online payment needs an amount and its Stripe reference.")
    account_id = accounts.check_account(lot.pk, account_id)
    if account_id is None:
        account_id = accounts.account_on(lot.pk, received_on)
    open_ids = {c.entry.pk for c in _allocation().open_charges(lot.pk, account=account_id)}
    from ledger.books.periods import open_date

    entry = _post_payment(
        lot,
        account_id=account_id,
        amount_cents=amount_cents,
        received_on=open_date(received_on),  # a closed month: today (D70)
        method="online",
        reference=payment_intent_id,
        apply_to=[int(c) for c in (apply_to or []) if int(c) in open_ids],
        actor=actor,
    )
    record_event(
        "ledger.payment_recorded",
        actor=None,
        target=entry,
        metadata={"lot_id": lot.pk, "amount_cents": amount_cents},
    )
    return entry


@dataclass
class BatchPayment:
    lot: Lot
    amount_cents: int
    received_on: datetime.date
    reference: str = ""


def check_payment(p: BatchPayment, *, today: datetime.date | None = None) -> list[str]:
    """Why one payment row cannot be recorded (empty when it can)."""
    today = today or timezone.localdate()
    errors = []
    if p.amount_cents <= 0:
        errors.append("Enter an amount above $0.00.")
    if p.received_on > today:
        errors.append("The date received cannot be in the future.")
    elif _closed(p.received_on):
        errors.append(f"{p.received_on:%B %Y} is closed: enter it with today's date.")
    if _ACCOUNT_NUMBER.search(p.reference.replace(" ", "").replace("-", "")):
        errors.append("Enter a check number, never an account number.")
    elif _duplicate_reference(p.lot, p.reference, accounts.account_on(p.lot.pk, p.received_on)):
        errors.append(f"Check {p.reference} for this home is already recorded.")
    return errors


@internal("ledger service")
def record_payments(payments: list[BatchPayment], *, actor, request=None) -> list[LedgerEntry]:
    """A stack of checks entered on one page: all are recorded, or none.
    Each is a normal payment (with its own audit event) plus one batch event."""
    _authorize(actor, "ledger.manage")
    if not payments:
        raise LedgerError("Enter at least one payment.")
    for p in payments:
        _refuse_own(actor, p.lot, "record_payment", request)
        _refuse_own_account(
            actor, accounts.account_on(p.lot.pk, p.received_on), "record_payment", request
        )
    seen = set()
    for p in payments:
        if check_payment(p):
            raise LedgerError("Fix the payments marked below; nothing was recorded.")
        if p.reference and (p.lot.pk, p.reference) in seen:
            raise LedgerError(f"Check {p.reference} is entered twice for the same home.")
        seen.add((p.lot.pk, p.reference))
    with transaction.atomic():
        for lot_id in sorted({p.lot.pk for p in payments}):  # one order: no deadlock
            _allocation().lock_lot(lot_id)
        entries = [
            record_payment(
                lot=p.lot,
                amount_cents=p.amount_cents,
                received_on=p.received_on,
                method="check",
                reference=p.reference,
                actor=actor,
                request=request,
            )
            for p in payments
        ]
    record_event(
        "ledger.payments_batch_recorded",
        actor=_user(actor),
        request=request,
        metadata={
            "count": len(entries),
            "total_cents": sum(p.amount_cents for p in payments),
        },
    )
    return entries


def _approved_chargeback(chargeback, actor) -> bool:
    """``chargeback`` is a waiting charge-back being approved by ``actor``,
    a board member who may approve it (``ledger.chargebacks._approve``)."""
    if chargeback is None or not can(actor, "chargeback.approve"):
        return False
    from ledger.models_adjustments import ChargeBackDecision

    return not ChargeBackDecision.objects.filter(chargeback_id=chargeback.pk).exists()


# Fees priced by a governing rule with its citation that post as other charges
# (a fee the rule sets is not a free-form charge, D146 addendum A).
RULE_PRICED_FEES = frozenset(
    {
        "collections.returned_check_fee_cents",
        "notices.paper_fee_cents",  # D-PAPERFEE
        "payments.check_fee_cents",  # D-FEES
    }
)


def _refuse_late_fee(lot: Lot, amount_cents: int) -> None:
    """One typed on a home's account: only the board's cited fee, never on a held home
    or in the period without late fees."""
    from ledger import collection_holds, go_live

    if not late_fee_cited():
        raise LedgerError(LATE_FEE_UNCITED)
    if go_live.before_first_charge() or (go_live.covers_all() and go_live.running()):
        raise LedgerError("No late fee can be charged yet: the period without late fees runs.")
    if amount_cents > int(rule("late_fee.cents")):
        raise LedgerError("That is more than the late fee the board set.")
    if held := collection_holds.refusal(lot.pk):
        raise LedgerError(held)


def _priced_by_rule(key: str, amount_cents: int) -> bool:
    """True when ``amount_cents`` is exactly the fee a cited rule sets."""
    if key not in RULE_PRICED_FEES:
        return False
    value, citation = rule_with_citation(key)
    return bool(citation) and value is not None and int(value) == amount_cents


@internal("ledger service")
def post_charge(
    *,
    lot: Lot,
    kind: str,
    amount_cents: int,
    description: str,
    posted_on=None,
    account_id: int | None = None,
    collection_cost_citation: str = "",
    actor,
    request=None,
    chargeback=None,
    by_rule: str = "",
    reference: str = "",
) -> LedgerEntry:
    """A charge typed on one home's account: a late fee (the board) or a
    fee priced by rule (a resale certificate fee). A free-form other charge
    is a charge-back (owner decision 2026-11-30, D146 addendum): it posts
    only from an approved ``ledger.chargebacks`` proposal (``chargeback``),
    or as the system (imports, demo data), never typed by one person."""
    _authorize(actor, "ledger.manage")
    _refuse_own(actor, lot, "post_charge", request)
    if kind == EntryKind.LEGAL_COST:
        # A collection cost (owner 2026-11-30): only a collection notice's
        # mailing cost comes this way (ledger.collection_costs), and only
        # under the board's cited rule; legal costs keep ledger/legal.py.
        # Taking one back stays the board's (reverse_entry, D146).
        if not collection_cost_citation.strip():
            raise LedgerError("A collection cost needs the rule that allows it, with its citation.")
    elif kind not in (EntryKind.OTHER_CHARGE, EntryKind.LATE_FEE, EntryKind.RESALE_FEE):
        raise LedgerError(term_text("Use the monthly {term} posting for the {term}."))
    if kind == EntryKind.LATE_FEE:
        _authorize(actor, "late_fee.post")  # a board decision, not the manager's
        if not settings.LEDGER_LATE_FEES_ENABLED:
            raise LedgerError(
                "Late fees are switched off on this server (LEDGER_LATE_FEES_ENABLED)."
            )
        _refuse_late_fee(lot, amount_cents)
    if amount_cents <= 0 or not description.strip():
        raise LedgerError("A charge needs a positive amount and a description.")
    posted_on = posted_on or timezone.localdate()
    _refuse_closed(posted_on, "The charge date")
    account_id = accounts.check_account(lot.pk, account_id)
    _refuse_own_account(
        actor, account_id or accounts.account_on(lot.pk, posted_on), "post_charge", request
    )
    if (
        kind == EntryKind.OTHER_CHARGE
        and actor is not SYSTEM
        and not _approved_chargeback(chargeback, actor)
        and not _priced_by_rule(by_rule, amount_cents)
    ):
        raise LedgerError(
            "Another cost charged to a home is a charge-back: use Charge back a cost, with the "
            "rule that allows it; a second board member approves it and the owners are told."
        )
    entry = LedgerEntry.objects.create(
        lot=lot,
        account_id=account_id,
        posted_on=posted_on,
        kind=kind,
        amount_cents=amount_cents,
        description=description.strip()[:200],
        reference=(reference or "")[:40] if actor is SYSTEM else "",
        posted_by=_user(actor),
    )
    record_event(
        "ledger.charge_posted",
        actor=_user(actor),
        request=request,
        target=entry,
        metadata={"lot_id": lot.pk, "kind": kind, "amount_cents": amount_cents},
    )
    return entry


@internal("ledger service")
def post_credit(
    *,
    lot: Lot,
    amount_cents: int,
    description: str,
    account_id: int | None = None,
    actor,
    request=None,
    credit_request=None,
    posted_on=None,
    reference: str = "",
    since=None,
) -> LedgerEntry:
    """A credit on an owner's account. Board members post it alone; the
    manager proposes it and a board member approves (owner decision
    2026-11-30, D146 addendum B: ``ledger.charge_reversals.propose_credit``;
    the approver posts it here with ``credit_request``). The system's own
    credits (a disbursement's statement credits) are not posted here."""
    _authorize(actor, "ledger.manage")
    _refuse_own(actor, lot, "post_credit", request)
    if amount_cents <= 0 or not description.strip():
        raise LedgerError("A credit needs a positive amount and a reason.")
    account_id = accounts.check_account(lot.pk, account_id)
    _refuse_own_account(
        actor,
        account_id or accounts.account_on(lot.pk, timezone.localdate()),
        "post_credit",
        request,
    )
    if actor is not SYSTEM and not can(
        actor,
        "ledger.credit_owner",
        matter=lot,
        since=credit_request.proposed_at if credit_request is not None else since,
    ):
        raise LedgerError(
            "A board member approves a credit on an owner's account: propose the credit with "
            "its reason instead."
        )
    how: dict = {}
    if credit_request is not None:
        how = {"how": "approved", "reversal_request_id": credit_request.pk}
    elif actor is not SYSTEM:
        how = {"how": "board"}
    # Only the system dates a credit or gives it a reference (G4: an opening
    # opening balance carried over, dated its as-of day).
    if actor is not SYSTEM:
        posted_on, reference = None, ""
    posted_on = posted_on or timezone.localdate()
    if posted_on != timezone.localdate():
        _refuse_closed(posted_on, "The credit date")
    entry = LedgerEntry.objects.create(
        lot=lot,
        account_id=account_id,
        posted_on=posted_on,
        reference=(reference or "")[:40],
        kind=EntryKind.CREDIT,
        amount_cents=-amount_cents,
        description=description.strip()[:200],
        posted_by=_user(actor),
    )
    record_event(
        "ledger.credit_posted",
        actor=_user(actor),
        request=request,
        target=entry,
        metadata={"lot_id": lot.pk, "amount_cents": amount_cents, **how},
    )
    return entry


def _recorded_refunds(payment: LedgerEntry):
    """Refunds recorded against an online payment that still stand (a
    recorded refund carries the payment's Stripe reference)."""
    return LedgerEntry.objects.unscoped("recorded refunds").filter(
        lot_id=payment.lot_id,
        kind=EntryKind.REFUND,
        reference=payment.reference,
        reversed_by__isnull=True,
    )


ONLINE_REFUND_PREFIX = "Refund at Stripe "


def online_refund_description(refund_id: str) -> str:
    """The stored description of an online refund's entry: it names the
    Stripe refund, which is how its receipt finds it (D-REFUND-RECEIPT).
    Owners never see it (``payments.services.owner_payment_text``)."""
    return f"{ONLINE_REFUND_PREFIX}{refund_id}"[:200]


@internal("ledger service")
def record_online_refund(
    *,
    payment: LedgerEntry,
    amount_cents: int,
    refund_id: str,
    actor,
    request=None,
    approved_account_id: int | None = None,
) -> LedgerEntry:
    """Record on the account the part of an online payment refunded at Stripe
    (the payment's share, without the surcharge: D33-acctfix-5). Only for
    payments.services.record_refund, from a refund Stripe reported. The owner
    has the money back, so the account goes up by it; the journal books it
    against Stripe clearing. A full refund may instead reverse the payment,
    which also reopens the charges it paid.

    A payment moved to another account (a sale recorded with an earlier date,
    or the board's reassign) is a reversal plus a ``moved_from`` copy: the
    refund goes on the copy the payment lives as now, and the move's own
    reversal is not a refund (catch-up #326).

    ``approved_account_id``: the account a refund request was approved on. Checked again
    under the payment's lock, so a move at that moment never books it on another account
    (CodeRabbit, PR 463)."""
    _authorize(actor, "ledger.manage")
    if payment.kind != EntryKind.PAYMENT or not payment.reference or amount_cents <= 0:
        raise LedgerError("Only part of an online payment can be recorded as refunded.")
    first = payment
    payment = live_copy(first)
    if payment is None:
        raise LedgerError("This payment was reversed; that already records the refund.")
    # D87 (SEC-001): never on an account the actor is or was on the deed of.
    _refuse_own_account(actor, payment.account_id, "record_refund", request)
    description = online_refund_description(refund_id)
    with transaction.atomic():
        # Append-only: an advisory lock, never a row lock (core.locks).
        lock(LedgerEntry, payment.pk)
        now = live_copy(first)
        if now is None:
            raise LedgerError("This payment was reversed; that already records the refund.")
        if now.pk != payment.pk:
            raise LedgerError("The payment moved to another account just now. Try again.")
        if approved_account_id is not None and payment.account_id != approved_account_id:
            raise LedgerError(
                "the payment has moved to another account since the request was approved"
            )
        refunds = _recorded_refunds(payment)
        if refunds.filter(description=description).exists():
            raise LedgerError("This refund is already recorded on the account.")
        already = refunds.aggregate(s=Sum("amount_cents"))["s"] or 0
        if already + amount_cents > -payment.amount_cents:
            raise LedgerError("The refunds would be more than the payment.")
        entry = LedgerEntry.objects.create(
            lot_id=payment.lot_id,
            account_id=payment.account_id,
            posted_on=timezone.localdate(),
            kind=EntryKind.REFUND,
            amount_cents=amount_cents,
            description=description,
            reference=payment.reference,
            posted_by=_user(actor),
        )
    record_event(
        "ledger.refund_recorded",
        actor=_user(actor),
        request=request,
        target=entry,
        metadata={"lot_id": payment.lot_id, "amount_cents": amount_cents},
    )
    return entry


# Charges a person types one at a time on the Home account page (post_charge).
# Monthly and special assessments, interest and every batch run (late fees for
# a month carry a period) are never "one's own typing mistake" (0.54.0 BUG-001).
TYPED_CHARGE_KINDS = frozenset({EntryKind.OTHER_CHARGE, EntryKind.LATE_FEE, EntryKind.RESALE_FEE})


def own_same_day(actor, entry: LedgerEntry) -> bool:
    """``actor`` typed ``entry`` themselves, one at a time, today (D146: the
    manager may take back their own typing mistake the same day, alone). An
    entry of a bulk run (the monthly assessments, special assessment
    installments, a month's late fees or interest) never counts, even when
    the manager started the run."""
    if actor is SYSTEM or actor is None or entry.posted_by_id is None:
        return False
    if entry.kind not in TYPED_CHARGE_KINDS or entry.period or entry.moved_from_id:
        return False
    return (
        entry.posted_by_id == actor.pk
        and timezone.localdate(entry.created_at) == timezone.localdate()
    )


def reverses_alone(actor, entry: LedgerEntry, *, since=None) -> bool:
    """May ``actor`` reverse ``entry`` without a second person (D146)? The
    board (``ledger.reverse_charge``) and the system may; on an owner's
    charge anyone else (the manager) only an entry they posted today, and
    otherwise proposes the reversal (``ledger.charge_reversals``)."""
    if actor is SYSTEM or entry.kind not in CHARGE_KINDS:
        return True
    # The matter and its waiting time let the board permissions' fallback
    # judge (D170, Aikido #61): an approved proposal passes when it was made.
    return can(actor, "ledger.reverse_charge", matter=entry, since=since) or own_same_day(
        actor, entry
    )


@internal("ledger service")
def reverse_entry(
    entry: LedgerEntry,
    *,
    reason: str,
    actor,
    request=None,
    reversal_request=None,
    claim_credit: bool = False,
) -> LedgerEntry:
    """Corrections are new, opposite entries (CLAUDE.md rule 5).
    ``claim_credit``: only ``operations.claim_credit.undo``, which takes back
    the claim's payment in the same step."""
    _authorize(actor, "ledger.manage")
    # Interest (D80) and charged collection costs (D82) are board decisions,
    # and so is taking one back: never the manager.
    if entry.kind == EntryKind.INTEREST:
        _authorize(actor, "interest.reverse")
    elif entry.kind == EntryKind.LEGAL_COST:
        _authorize(actor, "legal.post_costs")
    elif entry.kind == EntryKind.OTHER_CHARGE:
        # A charge-back (0.54.0) is a board decision; so is taking it back.
        from ledger.chargebacks import is_chargeback_entry

        if is_chargeback_entry(entry):
            _authorize(actor, "chargeback.approve")
    # An owner's charge (D146): a board decision; the manager proposes it,
    # except their own entry posted today. Returned bank payments
    # (payments.sync, as SYSTEM) are not charges and are unchanged.
    since = reversal_request.proposed_at if reversal_request is not None else None
    if not reverses_alone(actor, entry, since=since):
        raise LedgerError(
            "A board member approves reversing an owner's charge: propose the reversal "
            "with its reason instead."
        )
    _refuse_own(actor, entry, "reverse", request)
    how: dict = {}
    if reversal_request is not None:
        how = {"how": "approved", "reversal_request_id": reversal_request.pk}
    elif actor is not SYSTEM and entry.kind in CHARGE_KINDS:
        how = {
            "how": "board"
            if can(actor, "ledger.reverse_charge", matter=entry, since=since)
            else "own_same_day"
        }
    if not reason.strip():
        raise LedgerError("Give the reason for the reversal.")
    if entry.kind == EntryKind.REVERSAL:
        raise LedgerError("A reversal cannot itself be reversed; post a new entry instead.")
    from ledger.writeoffs import refuse_reversal

    refuse_reversal(entry, error=LedgerError)  # 0.55.0: the write-off page only
    if not claim_credit:
        from operations.claim_credit import refuse_reversal as refuse_claim_credit

        refuse_claim_credit(entry, error=LedgerError)  # undone from the claim (D-CLAIM-CREDIT)
    from ledger.disbursements import refuse_check_reversal

    refuse_check_reversal(entry)  # #650: the check is voided instead
    try:
        with transaction.atomic():
            # The entry's advisory lock (entries are append-only, so never a
            # row lock): a refund recorded on the same payment at the same
            # moment waits, and sees this reversal (core.locks).
            lock(LedgerEntry, entry.pk)
            if (
                entry.kind == EntryKind.PAYMENT
                and entry.reference
                and _recorded_refunds(entry).exists()
            ):
                raise LedgerError(
                    "Part of this payment is recorded as refunded; reverse that refund entry "
                    "first, or the refund would count twice."
                )
            reversal = LedgerEntry.objects.create(
                lot_id=entry.lot_id,
                posted_on=timezone.localdate(),
                kind=EntryKind.REVERSAL,
                amount_cents=-entry.amount_cents,
                reverses=entry,
                description=f"Reversal of #{entry.pk}: {reason.strip()}"[:200],
                posted_by=_user(actor),
            )
            # A proposal still waiting to reverse this entry is closed with
            # it, "reversed directly" (0.54.0 BUG-007).
            if reversal_request is None and actor is not SYSTEM and entry.kind in CHARGE_KINDS:
                from ledger.charge_reversals import close_for_direct_reversal

                close_for_direct_reversal(entry, reversal, actor=actor, request=request)
            if entry.kind == EntryKind.PAYMENT:
                # A check payment taken back (entered in error, or returned
                # by the bank) takes its convenience fee with it (D-FEES,
                # 0.129.0 review BUG-003).
                from ledger.returned_checks import take_back_check_fee

                take_back_check_fee(entry, request=request)
    except IntegrityError as exc:
        raise LedgerError("This entry has already been reversed.") from exc
    record_event(
        "ledger.entry_reversed",
        actor=_user(actor),
        request=request,
        target=reversal,
        metadata={
            "lot_id": entry.lot_id,
            "reverses": entry.pk,
            **how,
        },
    )
    return reversal


def with_moved_copies(ids) -> set[int]:
    """``ids`` and every copy made of them when entries moved to another
    account (``moved_from``, a sale recorded with an earlier date or a
    reassigned payment), copies of copies too: a fee found by its first
    entry stays that fee after a move (0.129.0 review BUG-002)."""
    found = set(ids)
    new = set(found)
    with system_access("moved copies of fee entries"):
        while new:
            new = (
                set(LedgerEntry.objects.filter(moved_from_id__in=new).values_list("pk", flat=True))
                - found
            )
            found |= new
    return found


def _move_check_fee(payment, target, numbers, reason, actor) -> LedgerEntry | None:
    """Inside ``reassign_entry``: move a check payment's standing fee to the
    payment's new account (a reversal and a ``moved_from`` copy, like the
    payment). None when there is no fee to move."""
    from ledger.models_collect import CheckFee

    if payment.kind != EntryKind.PAYMENT:
        return None
    row = CheckFee.objects.unscoped("reassign: its check fee").filter(payment=first_of(payment))
    row = row.first()
    fee = live_copy(row.fee) if row is not None else None
    if fee is None and row is not None:
        return _restore_check_fee(row, target, actor)
    if fee is None or fee.account_id == target.pk:
        return None
    lock(LedgerEntry, fee.pk)
    from ledger.books.periods import open_date  # never into a closed month (D70)

    # A check moved onto a former owner's (closed) account is a closing
    # check: its fee is taken back, not moved (owner 2026-12-18).
    closing = _closed_account(fee.lot_id, target.pk)
    words = (
        f"{CLOSING_WORDS} {target.number}: no check fee"
        if closing
        else f"Moved to account {target.number} with its check"
    )
    LedgerEntry.objects.create(
        lot_id=fee.lot_id,
        posted_on=open_date(fee.posted_on),
        kind=EntryKind.REVERSAL,
        amount_cents=-fee.amount_cents,
        reverses=fee,
        description=f"{words}: #{fee.pk} ({reason})"[:200],
        posted_by=_user(actor),
    )
    if closing:
        return None
    copy = LedgerEntry(
        lot_id=fee.lot_id,
        account_id=target.pk,
        posted_on=open_date(fee.posted_on),
        kind=fee.kind,
        amount_cents=fee.amount_cents,
        description=fee.description,
        reference=fee.reference,
        period=fee.period,
        moved_from=fee,
        posted_by=_user(actor),
    )
    copy._defer_allocation = True
    copy.save()
    return copy


CLOSING_WORDS = "Closing check moved to account"


def _restore_check_fee(row, target, actor) -> LedgerEntry | None:
    """A check charged its fee, moved onto a closed account (fee taken back)
    and now moved back onto the current account carries its fee again
    (release review BUG-004). Only a fee taken back by that closing move
    returns: a fee reversed for any other reason (a correction) stays off."""
    if _closed_account(row.fee.lot_id, target.pk):
        return None
    with system_access("restore a check fee taken back by a closing move"):
        last = (
            LedgerEntry.objects.filter(pk__in=with_moved_copies({row.fee.pk}))
            .order_by("-pk")
            .first()
        )
        undo = LedgerEntry.objects.filter(reverses=last).first()
    if undo is None or not undo.description.startswith(CLOSING_WORDS):
        return None
    from ledger.books.periods import open_date

    lock(LedgerEntry, last.pk)
    copy = LedgerEntry(
        lot_id=last.lot_id,
        account_id=target.pk,
        posted_on=open_date(last.posted_on),
        kind=last.kind,
        amount_cents=last.amount_cents,
        description=last.description,
        reference=last.reference,
        period=last.period,
        moved_from=last,
        posted_by=_user(actor),
    )
    copy._defer_allocation = True
    copy.save()
    return copy


def entry_ids_posted_by(ids, end) -> set[int]:
    """Of the entries ``ids``, those posted on or before ``end``."""
    with system_access("entries by date"):
        return set(
            LedgerEntry.objects.filter(pk__in=ids, posted_on__lte=end).values_list("pk", flat=True)
        )


def first_of(entry: LedgerEntry) -> LedgerEntry:
    """The entry a moved copy was first made from (itself if never moved)."""
    seen = set()
    while entry.moved_from_id and entry.pk not in seen:
        seen.add(entry.pk)
        with system_access("first of a moved entry"):
            entry = LedgerEntry.objects.get(pk=entry.moved_from_id)
    return entry


def live_copy(entry: LedgerEntry) -> LedgerEntry | None:
    """The copy of ``entry`` still standing (not reversed) after any moves,
    or None when every copy is reversed."""
    with system_access("live copy of a moved entry"):
        ids = with_moved_copies({entry.pk})
        return (
            LedgerEntry.objects.filter(pk__in=ids, reversed_by__isnull=True).order_by("-pk").first()
        )


# --- Moving entries after a sale recorded with an earlier date (D34-fixmoney-1) -------------

_period_change: contextvars.ContextVar[dict | None] = contextvars.ContextVar(
    "ledger_period_change", default=None
)


@contextlib.contextmanager
def account_periods_change(lot_id: int, *, actor, request=None):
    """Wrap a change to a lot's ownership account periods (community
    services: recording or ending an ownership, a transfer). When the outer
    change is done, entries already posted that now belong to another
    account are moved there (``move_entries``). Nested changes of the same
    lot are handled once, by the outermost."""
    active = _period_change.get()
    if active is not None and lot_id in active:
        yield
        return
    token = _period_change.set({**(active or {}), lot_id: True})
    try:
        with transaction.atomic():
            # Lock the lot before reading the periods (fixres BUG-007): two
            # changes to the same lot at once take turns, so the second
            # compares with what the first left.
            with system_access("lock lot for account periods"):
                list(Lot.objects.select_for_update().filter(pk=lot_id).values_list("pk"))
            before = accounts.periods(lot_id)
            yield
            move_entries(lot_id, before, actor=actor, request=request)
            detach_before_ownership(lot_id, actor=actor, request=request)
            from ledger import capital_contribution

            capital_contribution.take_back_unheld(lot_id, actor=actor)  # D-SALE-MOVED
            # Automatic payments end with the ownership account (D46).
            from payments.services import ownership_changed

            ownership_changed(lot_id)
    finally:
        _period_change.reset(token)


# The account whose payments stay where they are while a recorded sale is moved or
# called off: the buyers' own money stays theirs (D-SALE-MOVED).
_payments_stay: contextvars.ContextVar[frozenset] = contextvars.ContextVar(
    "payments_stay", default=frozenset()
)


@contextlib.contextmanager
def payments_stay_on(holder: list):
    """While open, payments on the accounts named in ``holder`` (filled in by the
    caller once it knows them) are not moved by a change of account periods."""
    token = _payments_stay.set(holder)
    try:
        yield
    finally:
        _payments_stay.reset(token)


def _without_closing_payments(lot_id: int, plan: list) -> list:
    """The payment recorded from a seller's payoff page stays on the seller's
    account when the sale is recorded for the same day or an earlier one
    (D-PAYOFF). While a recorded sale is changed, so does a payment that was
    the buyers' from the start, with the fee for its check or for its return
    (``payments_stay_on``). Every other payment moves as before."""
    from ledger import payoff as payoffs

    if not plan:
        return plan
    closing = payoffs.closing_payment_ids(lot_id)
    theirs = _theirs_from_the_start(lot_id, set(_payments_stay.get()))
    return [(e, target) for e, target in plan if e.pk not in closing and e.pk not in theirs]


def _theirs_from_the_start(lot_id: int, account_ids: set) -> set[int]:
    """The payments first recorded on one of these accounts and still there,
    and the fees charged for them. A payment an earlier change of dates moved
    there (the sellers' own check, when the sale was first recorded with too
    early a day) is not: it goes by its date like everything else."""
    from ledger.models import CheckFee, ReturnedCheck

    if not account_ids:
        return set()
    rows = {
        pk: (kind, account_id, moved_from)
        for pk, kind, account_id, moved_from in LedgerEntry.objects.filter(
            lot_id=lot_id
        ).values_list("pk", "kind", "account_id", "moved_from_id")
    }

    def first(pk: int) -> int:
        while rows[pk][2] in rows:
            pk = rows[pk][2]
        return pk

    def stays(pk: int) -> bool:
        account_id = rows[pk][1]
        return account_id in account_ids and rows[first(pk)][1] == account_id

    paid = {pk for pk, row in rows.items() if row[0] == EntryKind.PAYMENT and stays(pk)}
    fees = {
        fee
        for model in (CheckFee, ReturnedCheck)
        for fee, payment in model.objects.filter(
            payment__lot_id=lot_id, fee__isnull=False
        ).values_list("fee_id", "payment_id")
        if payment in paid
    }
    return paid | {pk for pk in rows if first(pk) in fees and rows[pk][1] in account_ids}


@internal("ledger service")
def move_entries(
    lot_id: int, before: list | None, *, actor, request=None, plan: list | None = None
) -> list[LedgerEntry]:
    """Move to the right ownership account every entry the old account
    periods (``before``) had put on another one (ledger.accounts.
    moves_after_change). Each move is two new entries and never changes an
    amount: a reversal on the old account, dated like the original, and a
    copy on the new account (``moved_from``), same date, kind, amount,
    reference and month. A payment keeps the charges it was applied to:
    they are read before anything is reversed, and the payment's copy is
    applied first to the copies of those charges (fixres BUG-002). The board
    gets a My items entry listing the moves (``EntryMoveNotice``, fixres
    BUG-003). Returns the copies."""
    from community.models import Account
    from ledger import allocation
    from ledger.models import EntryMoveNotice

    if plan is None:
        plan = _without_closing_payments(lot_id, accounts.moves_after_change(lot_id, before))
    if not plan:
        return []
    numbers = dict(Account.objects.filter(lot_id=lot_id).values_list("pk", "number"))
    moving = {entry.pk for entry, _t in plan}
    # What each moving payment pays now, read before any reversal unwinds it.
    directed = {
        entry.pk: [c for c, _cents in allocation.applications_of(entry.pk) if c in moving]
        for entry, _t in plan
        if entry.amount_cents < 0
    }
    from ledger.books.periods import open_date

    with transaction.atomic():
        # The moving entries' advisory locks, as a refund or a reversal of
        # one of them takes (core.locks).
        lock(LedgerEntry, *moving)
        for entry, target in plan:
            LedgerEntry.objects.create(
                lot_id=lot_id,
                posted_on=open_date(entry.posted_on),  # never into a closed month (D70)
                kind=EntryKind.REVERSAL,
                amount_cents=-entry.amount_cents,
                reverses=entry,
                description=f"Moved to {_account_words(numbers, target)}: #{entry.pk}"[:200],
                posted_by=_user(actor),
            )
        copies: dict[int, LedgerEntry] = {}
        for entry, target in plan:
            copy = LedgerEntry(
                lot_id=lot_id,
                account_id=target,
                posted_on=open_date(entry.posted_on),
                kind=entry.kind,
                amount_cents=entry.amount_cents,
                description=entry.description,
                reference=entry.reference,
                period=entry.period,
                moved_from=entry,
                posted_by=_user(actor),
            )
            copy._defer_allocation = True  # applied below, all together
            copy._no_account = target is None
            copy.save()
            copies[entry.pk] = copy
        allocation.post_moved(
            lot_id,
            [
                (copies[entry.pk], [copies[c].pk for c in directed.get(entry.pk, [])])
                for entry, _t in plan
            ],
        )
        out = list(copies.values())
        old_ids = sorted({e.account_id for e, _t in plan if e.account_id})
        new_ids = sorted({t for _e, t in plan if t is not None})
        nowhere = any(t is None for _e, t in plan)
        EntryMoveNotice.objects.create(
            lot_id=lot_id,
            copy_ids=[c.pk for c in out],
            from_accounts=(", ".join(numbers.get(a, str(a)) for a in old_ids) or "no account")[
                :200
            ],
            to_accounts=", ".join(
                [numbers.get(a, str(a)) for a in new_ids] + ([NO_OWNER_WORDS] if nowhere else [])
            )[:200],
        )
        record_event(
            "ledger.entries_moved",
            actor=_user(actor),
            request=request,
            metadata={
                "lot_id": lot_id,
                "count": len(out),
                "from_accounts": ",".join(str(a) for a in old_ids),
                "to_accounts": ",".join([str(a) for a in new_ids] + (["none"] if nowhere else [])),
            },
        )
    return out


# Where an entry goes when nobody on record owned the home on its date
# (D-OWN-ERA): no owner's account.
NO_OWNER_WORDS = "no owner on record"


def _account_words(numbers: dict, target) -> str:
    if target is None:
        return NO_OWNER_WORDS
    return f"account {numbers.get(target, target)}"


@internal("ledger service")
def detach_before_ownership(lot_id: int, *, actor, request=None) -> list[LedgerEntry]:
    """Take off every ownership account what is dated before that account
    opened (``accounts.before_opening``, D-OWN-ERA, owner 2026-12-15: an
    owner is never liable for charges from before their ownership). Moves
    them to no account, the home's "no owner on record" group the board
    collects or writes off, by the usual move (reversal + copy, nothing
    edited). Run after every change of account periods and once a day for
    what older releases placed (idempotent)."""
    with transaction.atomic():
        with system_access("lock lot for account periods"):
            list(Lot.objects.select_for_update().filter(pk=lot_id).values_list("pk"))
        plan = accounts.before_opening(lot_id)
        if not plan:
            return []
        return move_entries(lot_id, None, actor=actor, request=request, plan=plan)


REASSIGNABLE = {EntryKind.PAYMENT, EntryKind.CREDIT}


def reassign_entry(
    entry: LedgerEntry, *, account_id: int, reason: str, actor, request=None
) -> LedgerEntry:
    """The board moves a payment or credit to another ownership account of
    the same lot (owner decision 2026-11-26), e.g. a seller's settlement
    check that a backdated sale moved to the buyer. Like every move it never
    changes an amount: a reversal on the old account and a copy on the
    chosen one (``moved_from``), applied there by the application rule. A
    later change of ownership dates leaves it where the board put it
    (``accounts.moves_after_change`` only moves entries the date rule
    placed). Returns the copy."""
    from community.models import Account
    from ledger import allocation
    from ledger.books.periods import open_date  # never into a closed month (D70)

    _authorize(actor, "ledger.reassign")
    _refuse_own(actor, entry, "reassign", request)
    reason = reason.strip()
    if not reason:
        raise LedgerError("Give the reason for moving it.")
    if entry.kind not in REASSIGNABLE:
        raise LedgerError("Only a payment or a credit can be moved to another account.")
    # The account it would land on counts too (D87): nobody moves money onto
    # an account they are or were on the deed of.
    _refuse_own_account(actor, account_id, "reassign", request)
    # Authorized above (board only); the entry came from the caller's scoped
    # lookup, and the target account must belong to the same lot.
    with transaction.atomic(), system_access("board moves an entry to another account"):
        list(Lot.objects.select_for_update().filter(pk=entry.lot_id).values_list("pk"))
        # Append-only: an advisory lock, never a row lock (core.locks).
        lock(LedgerEntry, entry.pk)
        entry = LedgerEntry.objects.unscoped("reassign").get(pk=entry.pk)
        if LedgerEntry.objects.unscoped("reassign").filter(reverses=entry).exists():
            raise LedgerError("This entry was already reversed or moved.")
        target = Account.objects.filter(pk=account_id, lot_id=entry.lot_id).first()
        if target is None:
            raise LedgerError("Choose one of this home's accounts.")
        if target.pk == entry.account_id:
            raise LedgerError("It is already on that account.")
        numbers = dict(Account.objects.filter(lot_id=entry.lot_id).values_list("pk", "number"))
        LedgerEntry.objects.create(
            lot_id=entry.lot_id,
            posted_on=open_date(entry.posted_on),
            kind=EntryKind.REVERSAL,
            amount_cents=-entry.amount_cents,
            reverses=entry,
            description=f"Moved to account {target.number}: #{entry.pk} ({reason})"[:200],
            posted_by=_user(actor),
        )
        copy = LedgerEntry(
            lot_id=entry.lot_id,
            account_id=target.pk,
            posted_on=open_date(entry.posted_on),
            kind=entry.kind,
            amount_cents=entry.amount_cents,
            description=entry.description,
            reference=entry.reference,
            period=entry.period,
            moved_from=entry,
            posted_by=_user(actor),
        )
        copy._defer_allocation = True
        copy.save()
        moved = [(copy, [])]
        # A check payment's convenience fee (D-FEES) goes with it (Aikido
        # PR 210): the fee stays on the account its payment is on.
        fee_copy = _move_check_fee(entry, target, numbers, reason, actor)
        if fee_copy is not None:
            moved.append((fee_copy, []))
        allocation.post_moved(entry.lot_id, moved)
        record_event(
            "ledger.entry_reassigned",
            actor=_user(actor),
            request=request,
            metadata={
                "lot_id": entry.lot_id,
                "entry_id": entry.pk,
                "from_account": str(numbers.get(entry.account_id, "")),
                "to_account": str(target.number),
            },
        )
    return copy


@internal("ledger service")
def moved_notes(entries) -> dict[int, str]:
    """For the moved copies among ``entries``: "Moved from account N on
    <date>" (fixres BUG-003), shown on board pages and owner statements."""
    from core.dates import short_date

    ids = [e.moved_from_id for e in entries if getattr(e, "moved_from_id", None)]
    if not ids:
        return {}
    numbers = dict(
        LedgerEntry.objects.unscoped("moved notes")
        .filter(pk__in=ids)
        .values_list("pk", "account__number")
    )
    return {
        e.pk: f"Moved from account {numbers.get(e.moved_from_id) or '(none)'}"
        f" on {short_date(e.created_at)}"
        for e in entries
        if getattr(e, "moved_from_id", None)
    }


ONLINE_PAYMENT_DESCRIPTION = "Payment (online)"


@internal("ledger service")
def owner_entry_text(entries) -> dict[int, str]:
    """What owners read for the online (Stripe) payments and refunds among
    ``entries``, by entry id: "Online payment (credit card)" and the like,
    never Stripe's code (payments.services.owner_payment_text). An online
    payment with no Stripe record reads "Online payment". Presentation only:
    the stored description and reference stay as posted (append-only)."""
    from payments.services import owner_payment_text

    out = owner_payment_text(entries)
    for e in entries:
        if e.pk not in out and e.kind == "payment" and e.description == ONLINE_PAYMENT_DESCRIPTION:
            out[e.pk] = "Online payment"
    return out


@internal("ledger service")
def owner_open_charges(charges) -> list:
    """``allocation.open_charges`` as owners see them: an online payment
    applied to a charge in plain words and without its Stripe reference
    (board pages keep the reference)."""
    import dataclasses

    from ledger import owner_words

    # Late interest and late fees in plain words (0.67.0, WP-HOME-003).
    plain = owner_words.plain([c.entry for c in charges])
    charges = [
        dataclasses.replace(c, title=plain[c.entry.pk][0], why=plain[c.entry.pk][1])
        if c.entry.pk in plain
        else c
        for c in charges
    ]
    pays = [p for c in charges for p in c.payments]
    if not pays:
        return list(charges)
    with system_access("owner payment words"):
        entries = list(LedgerEntry.objects.filter(pk__in={p.entry_id for p in pays}))
    words = owner_entry_text(entries)
    out = []
    for c in charges:
        applied = [
            dataclasses.replace(p, description=words[p.entry_id], reference="")
            if p.entry_id in words
            else p
            for p in c.payments
        ]
        out.append(dataclasses.replace(c, payments=applied))
    return out


# Finance review U13: what an amount due is made of, by kind of charge.
_DUE_PARTS = [
    (EntryKind.ASSESSMENT, "{terms}"),
    (EntryKind.SPECIAL_ASSESSMENT, "special assessment installments"),
    (EntryKind.LATE_FEE, "late fees"),
    (EntryKind.INTEREST, "interest"),
    (EntryKind.LEGAL_COST, "collection costs"),
    (EntryKind.RESALE_FEE, "resale certificate fee"),
    (EntryKind.OTHER_CHARGE, "other charges"),
]


def due_breakdown(charges, balance_cents: int) -> dict | None:
    """ "$306.38 = $6.38 interest + $300.00 special assessment installments;
    your assessments are paid." for owners, or None when the open charges do
    not add up to the amount due (a credit not yet used) or there is one kind
    of charge only (the amount says it already)."""
    totals: dict[str, int] = {}
    for c in charges:
        if c.open_cents > 0:
            kind = c.entry.kind if c.entry.kind in dict(_DUE_PARTS) else EntryKind.OTHER_CHARGE
            totals[kind] = totals.get(kind, 0) + c.open_cents
    if balance_cents <= 0 or sum(totals.values()) != balance_cents:
        return None
    if list(totals) == [EntryKind.ASSESSMENT]:
        return None
    parts = [
        f"{format_cents(totals[k])} {term_text(label)}" for k, label in _DUE_PARTS if k in totals
    ]
    return {
        "text": f"{format_cents(balance_cents)} = " + " + ".join(parts),
        "terms_paid": EntryKind.ASSESSMENT not in totals,
    }


def open_move_notices(lot_id: int, *, user) -> list:
    """The lot's move notices the board has not checked yet, each with its
    copies (``notice.moved``: list of (entry, note))."""
    from ledger.models import EntryMoveNotice

    notices = list(
        EntryMoveNotice.objects.for_user(user).filter(lot_id=lot_id, checked_at__isnull=True)
    )
    for notice in notices:
        moved = list(LedgerEntry.objects.for_user(user).filter(pk__in=notice.copy_ids))
        notes = moved_notes(moved)
        notice.moved = [(e, notes.get(e.pk, "")) for e in moved]
    return notices


def check_move_notice(notice, *, actor, request=None):
    """The board checked the moved entries (and put back, with the account
    choice, any that belonged where they were)."""
    from ledger.models import EntryMoveNotice

    _authorize(actor, "ledger.manage")
    _refuse_own(actor, notice, "check_moves", request)
    updated = (
        EntryMoveNotice.objects.unscoped("check move notice")
        .filter(pk=notice.pk, checked_at__isnull=True)
        .update(checked_at=timezone.now(), checked_by=_user(actor))
    )
    if not updated:
        raise LedgerError("These moved entries are already marked checked.")
    record_event(
        "ledger.moves_checked",
        actor=_user(actor),
        request=request,
        target=notice,
        metadata={"lot_id": notice.lot_id, "count": notice.count},
    )
    return notice


# --- Aging (credits applied to the oldest charges first) ------------------------------------

# One set of buckets everywhere (UX review): Current (due today or not yet
# due), then 1-30, 31-60, 61-90 and over 90 days past the charge's due date.
BUCKETS = ("current", "1_30", "31_60", "61_90", "over_90")
BUCKET_LABELS = {
    "current": "Current",
    "1_30": "1\u201330 days",
    "31_60": "31\u201360 days",
    "61_90": "61\u201390 days",
    "over_90": "Over 90 days",
}


def _bucket(age_days: int) -> str:
    if age_days <= 0:
        return "current"
    if age_days <= 30:
        return "1_30"
    if age_days <= 60:
        return "31_60"
    if age_days <= 90:
        return "61_90"
    return "over_90"


def aging(lot_id: int, as_of: datetime.date | None = None, *, account=ALL) -> dict[str, int]:
    as_of = as_of or timezone.localdate()
    charges, credit = _allocation().open_items_as_of(lot_id, as_of, account=account)
    result = dict.fromkeys(BUCKETS, 0)
    for posted_on, open_cents in charges:
        result[_bucket((as_of - posted_on).days)] += open_cents
    result["credit"] = credit
    return result


def aging_columns(a: dict[str, int]) -> list[tuple[str, int]]:
    """(label, cents) for each bucket, in order, for tables and stat cards."""
    return [(BUCKET_LABELS[b], a[b]) for b in BUCKETS]


@dataclass
class AmountDue:
    amount_cents: int  # what is owed now (0 when paid up or in credit)
    due_on: datetime.date | None  # when the oldest unpaid charge is or was due
    past_due: bool


def amount_due(lot_id: int, today: datetime.date | None = None, *, account=CURRENT) -> AmountDue:
    """What is owed on an account (today's owners' by default) and by when
    ("Due by <date>": the oldest unpaid charge's date). Shared by My account
    and the dashboard's balance to-do."""
    today = today or timezone.localdate()
    account = accounts.resolve(lot_id, account)
    owed = balance(lot_id, account=account)
    if owed <= 0:
        return AmountDue(0, None, False)
    open_ = _allocation().open_charges(lot_id, account=account)
    due_on = min((c.due_on for c in open_), default=today)
    return AmountDue(owed, due_on, due_on < today)


@dataclass
class StatementRow:
    posted_on: datetime.date | None
    description: str
    charge_cents: int
    payment_cents: int
    balance_cents: int
    # The posted words behind plain ones (0.67.0, WP-HOME-003): an interest
    # or late fee line's calculation and citation, shown under "Why?".
    why: str = ""
    # The ledger entry behind the line, and its receipt's download link when
    # it is an online payment the viewer may open (D-RECEIPT-LINE).
    entry_id: int | None = None
    receipt_url: str = ""
    receipt_number: str = ""


def statement_rows(statement: OwnerStatement) -> list[StatementRow]:
    """The statement as Charges / Payments / running Balance columns, so a
    payment reads as a payment, not as a negative amount."""
    running = statement.brought_forward
    rows = []
    if statement.brought_forward:
        rows.append(StatementRow(None, "Balance brought forward", 0, 0, running))
    from ledger import owner_words

    notes = owner_moved_notes(statement.entries)
    words = owner_entry_text(statement.entries)
    plain = owner_words.plain(statement.entries)
    names = owner_words.everyday_names()
    for e in statement.entries:
        running += e.amount_cents
        # D-EVERYDAY-TERM: the monthly charge in the board's everyday name.
        shown = words.get(e.pk) or owner_words.everyday(e, names)
        text, why = plain.get(e.pk, (shown, ""))
        rows.append(
            StatementRow(
                e.posted_on,
                f"{text} ({notes[e.pk]})" if e.pk in notes else text,
                max(e.amount_cents, 0),
                max(-e.amount_cents, 0),
                running,
                why,
                e.pk,
            )
        )
    return rows


def owner_moved_notes(entries) -> dict[int, str]:
    """``moved_notes`` as owners read them (0.67.0, WP-HOME-024): "moved to
    this account on Dec 3", never the other account's internal number."""
    from core.dates import short_date

    return {
        e.pk: f"moved to this account on {short_date(e.created_at)}"
        for e in entries
        if getattr(e, "moved_from_id", None)
    }


@internal("ledger service")
def delinquent_lots(min_age_days: int = 30, as_of=None) -> list[tuple[Lot, int, dict]]:
    """Lots with charges open past ``min_age_days``, with what is open on
    them. Open charges, not the netted balance: a former owner's credit on
    the old account never hides the current owner's arrears (D33-acctfix-1)."""
    out = []
    with system_access("delinquency list"):
        lots = {lot.pk: lot for lot in Lot.objects.all()}
    for lot_id in balances():
        a = aging(lot_id, as_of)
        owed = sum(a[b] for b in BUCKETS)
        if owed <= 0:
            continue
        overdue = a["31_60"] + a["61_90"] + a["over_90"] if min_age_days >= 30 else owed
        if overdue > 0:
            out.append((lots[lot_id], owed, a))
    return sorted(out, key=lambda r: -r[1])


@internal("ledger service")
def statement_pdf(
    lot: Lot, *, since: datetime.date | None = None, reminder: bool = False, mailed=False
):
    """The account statement (and, with ``reminder``, the first delinquency
    notice with the statement attached), in the association's layout.
    ``mailed``: the board prints it to mail (the prefer-email box)."""
    from ledger import letters

    if reminder:
        return letters.notice_pdf(lot, "first")
    return letters.statement_pdf(lot, since=since, mailed=mailed)


# --- Collections (tracking only; no automatic fees or legal steps) -----------------------

# --- Payment plans in the collection workflow (D76) ---------------------------------------
# Where a case returns when its payment plan ends unpaid: the state before the plan.
PLAN_END_STATES = {
    "open": "open",
    "reminder": "reminder_sent",
    "second": "second_reminder",
    "final": "final_notice",
}


def _plan_approved(obj, actor):
    from core import features
    from ledger import payment_plans

    # With the payment_plans feature off, the note-only step works as before.
    if actor is SYSTEM or not features.enabled("payment_plans"):
        return None
    if payment_plans.approved_plan(obj) is not None:
        return None
    from core.workflow import NotForYou

    return NotForYou("Set up the payment plan on its own page; its approval moves the case.")


def _after_refer(obj, actor):
    from ledger import collection_policy

    collection_policy.attach_referral_packet(obj, actor)


def _plan_service_only(obj, actor):
    from core.workflow import NotForYou

    return None if actor is SYSTEM else NotForYou("Recorded when the payment plan ends.")


COLLECTION = Workflow(
    "collection",
    [
        Transition(
            "send_reminder", {"open"}, "reminder_sent", "collections.manage", "First reminder sent"
        ),
        Transition(
            "send_second_reminder",
            {"reminder_sent"},
            "second_reminder",
            "collections.manage",
            "Second reminder sent",
        ),
        Transition(
            "send_final_notice",
            {"second_reminder"},
            "final_notice",
            "collections.manage",
            "Final notice sent",
        ),
        Transition(
            "payment_plan",
            {"open", "reminder_sent", "second_reminder", "final_notice"},
            "payment_plan",
            "collections.manage",
            "Payment plan agreed",
            note_required=True,
            # D76: only once a payment plan is approved (ledger/payment_plans.py).
            guard=_plan_approved,
        ),
        # D76: a payment plan that ends unpaid (defaulted or cancelled, or
        # completed with something past due) returns the case to where it
        # was before the plan. Taken by ledger/payment_plans.py only.
        *[
            Transition(
                f"plan_end_{key}",
                {"payment_plan"},
                state,
                "collections.manage",
                "Payment plan ended",
                note_required=True,
                guard=_plan_service_only,
            )
            for key, state in PLAN_END_STATES.items()
        ],
        Transition(
            "refer",
            {"second_reminder", "final_notice", "payment_plan"},
            "referred",
            "collections.refer",
            "Referred for legal collection (board)",
            note_required=True,
            # 0.55.0: the referral packet goes with the case's legal files.
            after=_after_refer,
        ),
        Transition(
            "close",
            {
                "open",
                "reminder_sent",
                "second_reminder",
                "final_notice",
                "payment_plan",
                "referred",
            },
            "closed",
            "collections.manage",
            "Close (paid or resolved)",
            note_required=True,
        ),
    ],
    # The stage tracker (D99): reminders in order; a payment plan or a
    # referral to counsel only when it happens.
    stages=Stages(
        "ledger.collectioncase",
        [
            stage("Opened", "open", who="The manager: send the first reminder"),
            stage("First reminder", "reminder_sent", who="The manager: send the second reminder"),
            stage("Second reminder", "second_reminder", who="The manager: send the final notice"),
            stage(
                "Final notice", "final_notice", who="The board: refer it or agree a payment plan"
            ),
            stage(
                "Payment plan", "payment_plan", branch=True, who="The owner: pay the installments"
            ),
            stage(
                "Referred to counsel",
                "referred",
                branch=True,
                who="Counsel: pursue it; the board closes it once paid or resolved",
            ),
            stage("Closed", "closed"),
        ],
        due=lambda obj: obj.follow_up_on,
    ),
)


@internal("ledger service")
def open_case(*, lot: Lot, notes: str = "", actor, request=None) -> CollectionCase:
    require(actor, "collections.manage")
    conflicts.refuse(
        actor, lot, area="collection", action="open", request=request, error=LedgerError
    )
    if CollectionCase.objects.filter(lot=lot).exclude(state="closed").exists():
        raise LedgerError("This home already has an open collection case.")
    try:
        with transaction.atomic():
            from ledger.accounts import current_account_id

            case = CollectionCase.objects.create(
                lot=lot,
                account_id=current_account_id(lot.pk),
                opened_by=_user(actor),
                notes=notes,
            )
    except IntegrityError as exc:
        raise LedgerError("This home already has an open collection case.") from exc
    record_event(
        "collection.opened",
        actor=_user(actor),
        request=request,
        target=case,
        metadata={"lot_id": lot.pk, "balance_cents": balance(lot.pk)},
    )
    return case


# --- Budgets -------------------------------------------------------------------------------


def fiscal_months(fiscal_year: int) -> list[tuple[int, int]]:
    from core.site_name import community_profile

    start = community_profile().fiscal_year_start_month
    months = []
    year, month = fiscal_year, start
    for _ in range(12):
        months.append((year, month))
        month += 1
        if month == 13:
            year, month = year + 1, 1
    return months


def create_budget(*, fiscal_year: int, actor, request=None) -> Budget:
    require(actor, "budget.draft")  # the manager drafts; the board adopts (D115)
    try:
        budget = Budget.objects.create(fiscal_year=fiscal_year)
    except IntegrityError as exc:
        raise LedgerError("That year already has a budget.") from exc
    record_event(
        "budget.created",
        actor=_user(actor),
        request=request,
        target=budget,
        metadata={"fiscal_year": fiscal_year},
    )
    return budget


@transaction.atomic
def add_line(
    budget: Budget,
    *,
    kind: str,
    name: str,
    annual_cents: int,
    category=None,
    income_source: str = "",
    actor,
    request=None,
    month_cents: list[int] | None = None,
    role: str = "",
) -> BudgetLine:
    require(actor, "budget.draft")
    from ledger import budget_versions

    budget_versions.lock_draft(budget)
    if budget.status != BudgetStatus.DRAFT:
        raise LedgerError("An adopted budget cannot be changed; restate it by board resolution.")

    budget_versions.refuse_while_with_the_board(budget)
    annual_cents, month_cents = budget_versions.clean_amounts(annual_cents, month_cents)
    if role and role not in budget_versions.ROLES:
        raise LedgerError("Choose what the line is for.")
    if kind == LineKind.EXPENSE and category is None and not role:
        raise LedgerError("Expense lines need an expense category.")
    if kind == LineKind.INCOME and income_source not in IncomeSource.values:
        raise LedgerError("Income lines need an income source.")
    line = BudgetLine.objects.create(
        budget=budget,
        kind=kind,
        name=name.strip()[:120],
        annual_cents=annual_cents,
        category=category,
        income_source=income_source,
        month_cents=month_cents,
        role=role,
    )
    record_event(
        "budget.line_added",
        actor=_user(actor),
        request=request,
        target=budget,
        metadata={"kind": kind, "annual_cents": annual_cents},
    )
    return line


def last_budget_adopted_on() -> datetime.date | None:
    """The day the board adopted its latest budget (the owners' 30 days to
    reject it count from then, 68 Pa.C.S. § 5303(b)); None without one."""
    return (
        Budget.objects.filter(adopted_on__isnull=False)
        .order_by("-adopted_on")
        .values_list("adopted_on", flat=True)
        .first()
    )


def adopt_budget(
    budget: Budget,
    *,
    actor,
    request=None,
    expected_fingerprint: str = "",
    resolution=None,
    adopted_on: datetime.date | None = None,
) -> Budget:
    """Adopt a draft (board only, D115): its figures are kept as version 1
    (append-only) and the reserve contribution line becomes the reserve
    plan's annual contribution. Refused unless it balances to zero (0.48.0)
    and, from the board agenda, unless its figures are the ones the board
    was sent (``expected_fingerprint``, BUG-003). ``adopted_on``: the day the
    board voted, when its votes are entered later."""
    require(actor, "budget.adopt")
    from ledger import budget_versions

    def refuse_unless_ready():
        if budget.status != BudgetStatus.DRAFT or not budget.lines.exists():
            raise LedgerError("Only a draft budget with lines can be adopted.")
        problem = budget_versions.balance_problem(budget)
        if problem:
            raise LedgerError(problem)

    refuse_unless_ready()
    # 0.55.0: the Declaration's cap on a yearly increase of the monthly
    # charge; above it only with the owners' vote linked (ledger/dues_cap.py).
    from ledger import dues_cap
    from ledger.books import periods as book_periods

    try:
        dues_cap.refuse_over_cap(budget, actor=actor, request=request)
    except dues_cap.CapError as exc:
        raise LedgerError(str(exc)) from exc
    with transaction.atomic():
        # The year the budget is for keeps its months (``refuse_new_fiscal_year_start``).
        book_periods.lock_books()
        # Checked again under the budget's lock: a line saved meanwhile is seen,
        # and none is saved after.
        budget_versions.lock_draft(budget)
        refuse_unless_ready()
        if over := dues_cap.adoption_problem(budget):
            raise LedgerError(over)
        if expected_fingerprint and budget_versions.fingerprint(budget) != expected_fingerprint:
            raise LedgerError(
                "The draft changed after the board was asked to adopt it: send it for board "
                "approval again."
            )
        # Review BUG-002 (0.115): the amount the draft was modeled on (proposed,
        # or today's amount kept) is the one adoption schedules, never re-rounded
        # to the rounding step once adopted.
        from ledger.budget_prep import per_home

        modeled = per_home(budget)
        Budget.objects.filter(pk=budget.pk).update(
            status=BudgetStatus.ADOPTED,
            adopted_on=min(adopted_on or timezone.localdate(), timezone.localdate()),
            adopted_by=actor,
            proposed_monthly_cents=modeled["monthly_cents"] if modeled["homes"] else None,
        )
        budget.refresh_from_db()
        budget_versions.record_adopted(budget, actor=actor, request=request)
        # The new monthly amount per home from the budget's first month,
        # citing the adoption resolution (D149); the board may cancel it
        # before it starts.
        from ledger import dues

        dues.schedule_from_budget(budget, resolution=resolution, actor=actor, request=request)
        from governance import opcal

        opcal.budget_adopted(budget.fiscal_year, budget.adopted_on, actor=actor, request=request)
    record_event(
        "budget.adopted",
        actor=actor,
        request=request,
        target=budget,
        metadata={"fiscal_year": budget.fiscal_year},
    )
    budget.refresh_from_db()
    return budget


def _reserve_transfers(months) -> list[int]:
    import calendar

    from ledger.books import funds
    from ledger.books.models import Fund
    from ledger.books.statements import income_statement

    if not months or funds.books_start() is None:
        return [0] * len(months)
    out = []
    for year, month in months:
        start = datetime.date(year, month, 1)
        end = datetime.date(year, month, calendar.monthrange(year, month)[1])
        out.append(sum(income_statement(start, end, Fund.RESERVE)["transfers"]))
    return out


# D-FEES (owner 2026-12-17): the fees a budget may give a line of their own,
# with the owner charges each reads before the books start (the card surcharge
# is not an owner charge: only the books have it).
FEE_ENTRY_SOURCES = {
    IncomeSource.LATE_FEES: (EntryKind.LATE_FEE,),
    IncomeSource.INTEREST: (EntryKind.INTEREST,),
    IncomeSource.COLLECTION_COSTS: (EntryKind.LEGAL_COST,),
    IncomeSource.RETURNED_CHECKS: (),
    IncomeSource.CARD_SURCHARGE: (),
    IncomeSource.CHECK_FEES: (),
    IncomeSource.PAPER_FEES: (),
}


def income_entries(source: str, present) -> Q:
    """The owner charges an income line of ``source`` reads before the books
    start. ``present``: the sources the budget has lines for; a fee without
    a line of its own is part of Other income (late fees, interest, collection
    costs, returned-check fees and charge-backs)."""
    from ledger import returned_checks

    present = set(present)
    if source == IncomeSource.RETURNED_CHECKS:
        return Q(kind=EntryKind.OTHER_CHARGE, pk__in=returned_checks.fee_entry_ids())
    if source == IncomeSource.CHECK_FEES:
        return Q(kind=EntryKind.OTHER_CHARGE, pk__in=returned_checks.check_fee_entry_ids())
    if source == IncomeSource.PAPER_FEES:
        from comms.services import paper_fee_entry_ids

        return Q(kind=EntryKind.OTHER_CHARGE, pk__in=paper_fee_entry_ids())
    if source in FEE_ENTRY_SOURCES:
        return Q(kind__in=FEE_ENTRY_SOURCES[source]) if FEE_ENTRY_SOURCES[source] else Q(pk__in=[])
    if source == IncomeSource.OTHER:
        kinds = {EntryKind.OTHER_CHARGE}
        for fee, fee_kinds in FEE_ENTRY_SOURCES.items():
            if fee not in present:
                kinds |= set(fee_kinds)
        q = Q(kind__in=sorted(kinds))
        if IncomeSource.RETURNED_CHECKS in present:
            q &= ~Q(pk__in=returned_checks.fee_entry_ids())
        if IncomeSource.CHECK_FEES in present:
            q &= ~Q(pk__in=returned_checks.check_fee_entry_ids())
        if IncomeSource.PAPER_FEES in present:
            from comms.services import paper_fee_entry_ids

            q &= ~Q(pk__in=paper_fee_entry_ids())
        return q
    kinds = {
        IncomeSource.ASSESSMENTS: [EntryKind.ASSESSMENT],
        IncomeSource.RESALE_FEES: [EntryKind.RESALE_FEE],
        # A special assessment line (Balance to Zero, D115; BUG-001).
        IncomeSource.SPECIAL: [EntryKind.SPECIAL_ASSESSMENT],
        IncomeSource.CAPITAL: [EntryKind.CAPITAL_CONTRIBUTION],
    }
    return Q(kind__in=kinds.get(source, []))


@internal("ledger service")
def _actual_for(line: BudgetLine, months) -> list[int]:
    from operations.models import Invoice
    from operations.spending import invoices_cost

    present = {x.income_source for x in line.budget.lines.all() if x.kind == LineKind.INCOME}
    out = []
    if line.kind == LineKind.EXPENSE and line.role:
        # The reserve contribution (no category): what the books moved to the
        # reserve fund that month (0.48.0, BUG-009); 0 without books.
        return _reserve_transfers(months)
    for year, month in months:
        if line.kind == LineKind.EXPENSE:
            total = invoices_cost(
                Invoice.objects.filter(
                    category=line.category,
                    fund="operating",
                    state__in=["approved", "paid"],
                    invoice_date__year=year,
                    invoice_date__month=month,
                )
            )
        else:
            total = (
                LedgerEntry.objects.filter(
                    income_entries(line.income_source, present),
                    posted_on__year=year,
                    posted_on__month=month,
                    reversed_by__isnull=True,
                ).aggregate(s=Sum("amount_cents"))["s"]
                or 0
            )
        out.append(total)
    return out


@internal("ledger service")
def budget_vs_actual(budget: Budget) -> dict:
    """The budget against the year's actuals. While the books are in use, the
    books' own figures (``statements.budget_vs_actual``, the one calculation,
    finance review F5, owner 2026-12-16), whether or not a month is closed;
    before the books start, invoices and owner charges by date."""
    from ledger.books import close

    months = fiscal_months(budget.fiscal_year)
    if close.books_in_use():
        from ledger.books import statements

        data = statements.budget_vs_actual(budget.fiscal_year, budget=budget)
        n = len(months)

        def full(values):
            return (list(values) + [0] * n)[:n]

        return {
            "months": months,
            "rows": [
                {
                    **r,
                    "planned": full(r["planned"]),
                    "actual": full(r["actual"]),
                }
                for r in data["rows"]
            ],
            "unbudgeted": data["unbudgeted"],
            "from_books": True,
        }
    rows = []
    for line in budget.lines.select_related("category"):
        planned = line.monthly_cents()
        actual = _actual_for(line, months)
        rows.append(
            {
                "line": line,
                "planned": planned,
                "actual": actual,
                "planned_total": sum(planned),
                "actual_total": sum(actual),
                "variance": sum(actual) - sum(planned),
            }
        )
    return {"months": months, "rows": rows}


def budget_position(
    category_id: int | None,
    on: datetime.date,
    *,
    exclude_invoice_id=None,
    exclude_invoice=None,
    memo: dict | None = None,
):
    """The budget for an expense category in the fiscal year of ``on``
    (0.55, invoice UX): the adopted budget's lines coded to it (their names
    and annual total) and what is spent so far that year by the same measure
    as Budget vs actual (approved and paid invoices dated in the year, so
    approved-but-unpaid count), leaving out ``exclude_invoice_id`` (the
    invoice being looked at). None when the category has no line in an
    adopted budget for that year. The operating fund's spending only: what the
    reserve pays never uses up an operating line (#715).

    ``exclude_invoice`` (the invoice itself, freshly read) leaves it out
    without asking the database again. ``memo`` (a dict the caller keeps for
    one page) shares the year's budget, the books' income statement and the
    category totals between calls: My items checks every invoice waiting for
    approval, and each used to work out the whole income statement again
    (about 50 reads an invoice, D-SPEED-NAV)."""
    from operations.models import Invoice
    from operations.spending import closed_unpaid, invoices_cost

    if not category_id:
        return None
    if exclude_invoice is not None:
        exclude_invoice_id = exclude_invoice.pk
    memo = {} if memo is None else memo

    def kept(key, make):
        if key not in memo:
            memo[key] = make()
        return memo[key]

    first_year, first_month = fiscal_months(on.year)[0]
    fiscal_year = on.year if (on.year, on.month) >= (first_year, first_month) else on.year - 1
    budget = kept(
        ("budget", fiscal_year),
        lambda: Budget.objects.filter(fiscal_year=fiscal_year, status=BudgetStatus.ADOPTED).first(),
    )
    if budget is None:
        return {"fiscal_year": fiscal_year, "adopted": False, "lines": [], "budget_cents": 0}
    lines = kept(
        ("lines", budget.pk, category_id),
        lambda: list(budget.lines.filter(kind=LineKind.EXPENSE, category_id=category_id)),
    )
    if not lines:
        return {"fiscal_year": fiscal_year, "adopted": True, "lines": [], "budget_cents": 0}
    months = fiscal_months(fiscal_year)
    start = datetime.date(*months[0], 1)
    last_year, last_month = months[-1]
    end = datetime.date(
        last_year + (last_month == 12), last_month % 12 + 1, 1
    ) - datetime.timedelta(days=1)

    def spent_query():
        return Invoice.objects.filter(
            category_id=category_id,
            fund="operating",
            state__in=["approved", "paid"],
            invoice_date__gte=start,
            invoice_date__lte=end,
        )

    def excluded_cents() -> int:
        # The invoice being looked at, when it counts in the year's spending.
        if not exclude_invoice_id:
            return 0
        if exclude_invoice is not None:
            inv = exclude_invoice
            counts = (
                inv.category_id == category_id
                and inv.fund == "operating"
                and inv.state in ("approved", "paid")
                and start <= inv.invoice_date <= end
            )
            if not counts:
                return 0
            return inv.amount_cents - closed_unpaid(Invoice.objects.filter(pk=inv.pk))
        return invoices_cost(spent_query().filter(pk=exclude_invoice_id))

    from ledger.books import close

    if kept("books_in_use", close.books_in_use):
        # The books' own figure (finance review F5, owner 2026-12-16), on the
        # accrual basis so bills approved and not yet paid count, as here
        # before, and spending coded from the bank (an insurance debit) too.
        from ledger import chart
        from ledger.books import statements
        from operations.models import ExpenseCategory

        def account_for():
            cat = ExpenseCategory.objects.filter(pk=category_id).first()
            return chart.canonical(f"{cat.code} {cat.name}") if cat else ""

        account = kept(("account", category_id), account_for)
        stmt = kept(
            ("income_statement", start, end),
            lambda: statements.income_statement(start, end, "operating", basis="accrual"),
        )
        books = sum(r["total"] for r in stmt["expense_rows"] if r["account"] == account)
        spent_cents = books - excluded_cents()
    else:
        total = kept(
            ("spent", category_id, start, end),
            lambda: invoices_cost(spent_query()),
        )
        spent_cents = total - excluded_cents()
    return {
        "fiscal_year": fiscal_year,
        "adopted": True,
        "budget_id": budget.pk,
        "lines": [line.name for line in lines],
        "budget_cents": sum(line.annual_cents for line in lines),
        "spent_cents": spent_cents,
    }


# --- Resale certificates ----------------------------------------------------------------------


ISSUED_CERTIFICATE_LABEL = "Issued certificate"


@internal("ledger service")
def _issue(obj, actor):
    """Issue (D192, owner 2026-12-09): the issuer is the signatory, with no
    separate signing step. Their name, capacity and authority go in the
    signature block; the PDF is sealed with the document seal when one is
    set up (else issued unsealed, and the page says so); its SHA-256 is kept
    for Verify a signed document; the copy is stored and served unchanged
    (review D5). It is the certificate's number 1 (D-RESALE-CORRECT)."""
    _sign_and_store(obj, actor)
    if obj.fee_cents:
        LedgerEntry.objects.create(
            lot_id=obj.lot_id,
            posted_on=timezone.localdate(),
            kind=EntryKind.RESALE_FEE,
            amount_cents=obj.fee_cents,
            description=f"{obj.doc_name} {obj.number_label}",
            posted_by=_user(actor),
        )
    _tell_resale_requester(obj, "issued")


@internal("ledger service")
def _correct(obj, actor):
    """A corrected certificate (D-RESALE-CORRECT, owner 2026-12-13): made
    again from today's figures and the certificate's saved answers, signed
    by the person correcting it, sealed and stored as the next number. The
    one before stays exactly as issued, marked superseded; no fee is charged
    again. The certificate says what was corrected (the step's note) and
    that the buyer's five days under § 5407(d) start again (owner
    2026-12-13: a corrected certificate restarts them)."""
    from core.models import WorkflowEvent

    event = (
        WorkflowEvent.objects.filter(workflow="resale", object_id=str(obj.pk), action="correct")
        .order_by("-pk")
        .first()
    )
    reason = event.note if event is not None else ""
    revision = _sign_and_store(obj, actor, reason=reason, correcting=True)
    _tell_resale_requester(obj, "corrected", revision=revision)


def certificate_revisions(obj: ResaleRequest) -> list:
    """Every certificate issued for ``obj``, oldest first (the request was
    fetched through the reader's scoped queryset)."""
    from ledger.models import ResaleCertificateRevision

    with system_access("resale: certificates of a request already in scope"):
        return list(
            ResaleCertificateRevision.objects.filter(resale_id=obj.pk)
            .select_related("issued_by")
            .order_by("number")
        )


def _answers_snapshot(obj: ResaleRequest) -> dict:
    from ledger import resale

    fields = (*resale.PER_CERT_FIELDS, "other_disclosures", "unit_conditions_answer")
    return {f: getattr(obj, f) for f in (*fields, "unit_conditions")}


def _sign_and_store(obj, actor, *, reason: str = "", correcting: bool = False):
    """Sign, seal, store and record one certificate for ``obj`` (the first
    issue, or a correction when ``reason`` is given); returns its
    ``ResaleCertificateRevision``."""
    from django.core.files.uploadedfile import SimpleUploadedFile

    from core.workflow import WorkflowError
    from documents import esign_seal
    from documents.attachments import attach
    from ledger import payoff as payoffs
    from ledger import resale
    from ledger.models import ResaleCertificateRevision

    if actor is SYSTEM:
        raise WorkflowError("A person issues the certificate: it is their signature.")
    problems = resale.issue_problems(obj, actor)
    if problems:
        raise WorkflowError(problems[0])
    earlier = certificate_revisions(obj)
    number = (earlier[-1].number + 1) if earlier else 1
    correction = None
    if earlier or correcting:
        if not reason.strip():
            raise WorkflowError("Say what was corrected: it is printed on the certificate.")
        # A certificate issued before 0.107.0 without a stored copy has no
        # revision row: the correction is still its number 2 (review BUG-004).
        number = max(number, 2)
        correction = {
            "number": number,
            "supersedes_number": earlier[-1].number if earlier else 1,
            "supersedes_at": earlier[-1].issued_at if earlier else obj.issued_at,
            "reason": " ".join(reason.split())[:1000],
        }
    who = resale.signatory(actor)
    method = resale.signing_method(resale.current_request())
    cert = esign_seal.configured()
    obj.issued_at = timezone.now()
    obj.issued_by = actor
    obj.issuer_name = who.name[:150]
    obj.issuer_capacity = who.capacity[:300]
    obj.issuer_capacity_kind = who.kind[:12]
    obj.issuer_authority = who.authority[:300]
    obj.issued_method = method
    obj.seal_certificate_sha256 = cert.sha256 if cert else ""
    figures = payoffs.figures(obj, correcting=correction is not None)
    data = resale.build(obj, correction=correction, payoff=figures)
    if cert:
        try:
            data, obj.seal_certificate_sha256 = esign_seal.seal(
                data,
                reason=f"{obj.doc_name} {obj.number_label} "
                + (f"corrected (certificate {number})" if correction else "issued"),
            )
        except esign_seal.SealError as exc:
            raise WorkflowError(
                "The document seal could not be applied; nothing was issued. Check the seal "
                "under Keys and connections."
            ) from exc
    obj.sealed = bool(cert)
    obj.issued_sha256 = resale.sha256(data)
    obj.save(
        update_fields=[
            "issued_at",
            "issued_by",
            "issuer_name",
            "issuer_capacity",
            "issuer_capacity_kind",
            "issuer_authority",
            "issued_method",
            "seal_certificate_sha256",
            "sealed",
            "issued_sha256",
        ]
    )
    # Keep the certificate exactly as issued (review D5): later downloads serve
    # this stored copy, never a fresh rendering from today's data. A
    # correction is a new file; the one before is kept (D-RESALE-CORRECT).
    stored = attach(
        obj,
        SimpleUploadedFile(
            f"{obj.doc_name.lower().replace(' ', '-')}-{obj.pk}"
            + (f"-{number}" if number > 1 else "")
            + ".pdf",
            data,
            "application/pdf",
        ),
        actor=actor,
        label=ISSUED_CERTIFICATE_LABEL,
        allowed={"pdf"},
    )
    revision = ResaleCertificateRevision.objects.create(
        resale=obj,
        number=number,
        attachment=stored,
        issued_at=obj.issued_at,
        issued_by=actor,
        issuer_name=obj.issuer_name,
        issuer_capacity=obj.issuer_capacity,
        issuer_capacity_kind=obj.issuer_capacity_kind,
        issuer_authority=obj.issuer_authority,
        issued_method=method,
        sha256=obj.issued_sha256,
        sealed=obj.sealed,
        seal_certificate_sha256=obj.seal_certificate_sha256,
        answers=_answers_snapshot(obj),
        payoff_cents=figures.total_cents,
        payoff_contribution_cents=figures.contribution_cents,
        good_through=figures.good_through,
        reason=correction["reason"] if correction else "",
    )
    # Ids and the capacity kind only (no names, D192 (e)).
    record_event(
        "resale.certificate_corrected" if correction else "resale.certificate_signed",
        actor=actor,
        target=obj,
        metadata={
            "resale_id": obj.pk,
            "revision": number,
            "capacity_kind": obj.issuer_capacity_kind,
            "method": method,
            "sealed": obj.sealed,
        },
    )
    return revision


def _resale_cancelled(obj, actor):
    _tell_resale_requester(obj, "cancelled")


def _tell_resale_requester(obj: ResaleRequest, what: str, *, revision=None) -> None:
    """0.88.0 (owner 2026-12-08, end-to-end hand-offs): the person who asked
    (their login) and the form's "Email for updates" learn the certificate
    was issued or the request canceled. No PDF in the email (comms.md: the
    certificate is not emailed); the seller downloads it after signing in."""
    from accounts.models import User
    from comms.notify import send_now
    from core.site_name import short_name

    emails = set()
    with system_access("resale: who asked"):
        user = User.objects.filter(pk=obj.requested_by_id, is_active=True).first()
    if user is not None and user.email:
        emails.add(user.email)
    if obj.requester_email:
        emails.add(obj.requester_email)
    if not emails:
        return
    with system_access("resale: home"):
        home = Lot.objects.get(pk=obj.lot_id).label
    link = f"{settings.PORTAL_BASE_URL}{reverse('resale_detail', args=[obj.pk])}"
    if obj.payoff_only:
        done = "is ready" if what == "issued" else "canceled"
        subject = f"Payoff page {obj.number_label} {done}"
        body = (
            f"The payoff page for {home} (68 Pa.C.S. § 5315(h)) is ready.\n\n"
            f"The owner downloads it after signing in to the portal:\n{link}"
            if what == "issued"
            else f"The request for a payoff page for {home} was canceled. The reason is on the "
            f"request in the portal:\n{link}"
        )
    elif what == "issued":
        subject = f"Resale certificate {obj.number_label} issued"
        body = (
            f"The resale certificate for {home} (68 Pa.C.S. § 5407) was issued.\n\n"
            f"The seller downloads it after signing in to the portal:\n{link}"
        )
    elif what == "corrected":
        subject = f"Corrected resale certificate {obj.number_label} issued"
        body = (
            f"A corrected resale certificate for {home} (68 Pa.C.S. § 5407) was issued. It "
            "replaces the certificate issued before, which no longer applies. Give the buyer "
            "the corrected certificate: the buyer's five days to cancel under § 5407(d) start "
            "again when they receive it.\n\n"
            f"The seller downloads it after signing in to the portal:\n{link}"
        )
    else:
        subject = f"Resale certificate {obj.number_label} canceled"
        body = (
            f"The request for a resale certificate for {home} was canceled. The reason is "
            f"on the request in the portal:\n{link}"
        )
    send_now(
        sorted(emails),
        subject=f"[{short_name()}] {subject}"[:200],
        body=f"{body}\n\n-- \n{settings.SITE_NAME}",
    )


def _resale_correct_guard(obj, actor):
    if obj.payoff_only:  # a new one is as quick, and says a new good-through date
        return NotForYou("Ask for an updated payoff page instead.")
    return _resale_issue_guard(obj, actor)


PAYOFF_ISSUE = {
    "label": "Issue payoff page",
    "confirm": "Issue and sign the payoff page? You sign it as yourself, in your office "
    "or role; it is stored, and the owner is told.",
}


def payoff_steps(steps: list) -> list:
    """Steps, or (step, why not) pairs, in a payoff page's words. There is
    nothing to prepare: the figures are the portal's."""
    import dataclasses

    def words(t):
        return dataclasses.replace(t, **PAYOFF_ISSUE) if t.action == "issue" else t

    out = [(words(s[0]), *s[1:]) if isinstance(s, tuple) else words(s) for s in steps]
    return [s for s in out if (s[0] if isinstance(s, tuple) else s).action != "start"]


def resale_steps(obj, actor) -> list:
    """The request's next steps, in the words for what was asked for."""
    steps = RESALE.available(obj, actor)
    return payoff_steps(steps) if obj.payoff_only else steps


def _resale_issue_guard(obj, actor):
    from ledger import resale

    return resale.issue_guard(obj, actor)


RESALE = Workflow(
    "resale",
    [
        Transition("start", {"submitted"}, "in_progress", "resale.manage", "Start preparing"),
        Transition(
            "issue",
            {"submitted", "in_progress"},
            "issued",
            "resale.manage",
            "Issue certificate",
            guard=lambda obj, actor: _resale_issue_guard(obj, actor),
            after=_issue,
            confirm="Issue and sign the certificate? You sign it as yourself, in your office or "
            "role; it is sealed and stored, and the seller is told.",
        ),
        # D-RESALE-CORRECT (owner 2026-12-13): a corrected certificate
        # supersedes the one issued; the note says what was corrected and is
        # printed on it.
        Transition(
            "correct",
            {"issued"},
            "issued",
            "resale.manage",
            "Issue a corrected certificate",
            guard=lambda obj, actor: _resale_correct_guard(obj, actor),
            note_required=True,
            after=_correct,
            confirm="Issue a corrected certificate? You sign it as yourself; it replaces the "
            "certificate issued before (which is kept), the buyer's five days to cancel start "
            "again, and the seller is told.",
        ),
        Transition(
            "cancel",
            {"submitted", "in_progress"},
            "cancelled",
            "resale.manage",
            "Cancel",
            note_required=True,
            after=_resale_cancelled,
        ),
    ],
    # The stage tracker (D99).
    stages=Stages(
        "ledger.resalerequest",
        [
            stage("Requested", "submitted", who="The manager: start preparing it"),
            stage("Being prepared", "in_progress", who="The manager: issue the certificate"),
            stage("Issued", "issued"),
        ],
        [outcome("Canceled", "cancelled")],
        due=lambda obj: obj.due_on,
    ),
)


@internal("ledger service")
def request_resale(
    *,
    lot: Lot,
    requester_name: str,
    requester_email: str = "",
    expected_settlement=None,
    purpose: str = ResaleRequest.SALE,
    tell: bool = True,
    actor,
    request=None,
) -> ResaleRequest:
    """Ask for a resale certificate, or for the payoff page by itself
    (``purpose``, D-PAYOFF): the law gives ten business days from the request
    for the page (68 Pa.C.S. § 5315(h)), with no fee. ``tell``: False when the
    caller issues it at once and calls ``tell_resale_requested`` if it can't."""
    require(actor, "resale.request")
    if purpose not in dict(ResaleRequest.PURPOSES):
        raise LedgerError("Choose what you need.")
    from core.policy import can, roles_for

    if not can(actor, "resale.manage") and lot.pk not in roles_for(actor).owned_lot_ids:
        raise LedgerError("Owners can request a certificate only for their own home.")
    days = rule("resale.deadline_days")
    from core.dates import add_business_days
    from ledger import payoff as payoffs
    from ledger.accounts import current_account_id

    payoff_only = purpose != ResaleRequest.SALE
    account_id = current_account_id(lot.pk)
    if purpose == ResaleRequest.PAYOFF_SALE and not payoffs.certificate_issued(lot.pk, account_id):
        raise LedgerError(
            "No resale certificate has been issued for this sale yet. Ask for the resale "
            "certificate: its payoff page comes with it."
        )
    today = timezone.localdate()
    if payoff_only:
        due_on = add_business_days(today, payoffs.STATUTORY_BUSINESS_DAYS)
    else:
        due_on = today + datetime.timedelta(days=days) if days else None
    obj = ResaleRequest.objects.create(
        purpose=purpose,
        lot=lot,
        # C-1: the selling owners' account, pinned for the life of the request.
        account_id=account_id,
        requested_by=actor,
        requester_name=requester_name.strip()[:120],
        requester_email=requester_email,
        expected_settlement=expected_settlement,
        fee_cents=None if payoff_only else rule("resale.fee_cents"),
        due_on=due_on,
    )
    record_event(
        "resale.requested", actor=actor, request=request, target=obj, metadata={"lot_id": lot.pk}
    )
    if tell:
        tell_resale_requested(obj, actor=actor)
    return obj


@internal("ledger service")
def tell_resale_requested(obj: ResaleRequest, *, actor) -> None:
    """0.88.0 (owner 2026-12-08): whoever prepares it is told, with the
    statutory deadline (the board when no manager serves); never the
    person who asked, nor anyone whose own home it is (D65)."""
    payoff_only = obj.payoff_only
    from core.dates import short_date
    from core.manager_routing import tell_who_must_act

    tell_who_must_act(
        "resale.manage",
        obj,
        subject=f"{obj.doc_name} requested",
        lines=[
            "A payoff page was requested (68 Pa.C.S. § 5315(h))."
            if payoff_only
            else "A resale certificate was requested (68 Pa.C.S. § 5407).",
            f"Due by {short_date(obj.due_on)}." if obj.due_on else "No deadline is set.",
            "What to do: open it, check the amount and choose Issue payoff page."
            if payoff_only
            else "What to do: open it, start preparing it and issue the certificate.",
        ],
        link=reverse("resale_detail", args=[obj.pk]),
        area="Finance",
        due=obj.due_on,
        exclude=actor,
    )


@internal("ledger service")
def resale_certificate(obj: ResaleRequest) -> bytes:
    """The resale certificate under 68 Pa.C.S. § 5407 with its attachments
    (``ledger.resale.build``; the wording is in ``ledger.letters``). Before
    issue it is a draft for review; the issued copy is stored once and served
    unchanged (``issued_certificate``)."""
    from ledger import resale

    return resale.build(obj)


def corrected_certificate_preview(obj: ResaleRequest) -> bytes:
    """A draft of the corrected certificate (D-RESALE-CORRECT): today's
    figures and the saved answers, unsigned, titled as a draft, with the
    correction note's place shown."""
    from ledger import resale

    earlier = certificate_revisions(obj)
    last = earlier[-1] if earlier else None
    correction = {
        "number": (last.number + 1) if last else 2,
        "supersedes_number": last.number if last else 1,
        "supersedes_at": last.issued_at if last else obj.issued_at,
        "reason": "[what was corrected: the note given when it is issued]",
    }
    return resale.build(obj, correction=correction, preview=True)


def resale_source_clause(pos) -> str:
    """Where the certificate's money figures come from, e.g. "per the books
    as of Dec 9, 2026; no month has been closed yet"."""
    from ledger.money import _day

    if pos.from_books:
        if pos.closed:
            return f"per the books as of the end of {pos.as_of:%B %Y}, the last month closed"
        return f"per the books as of {_day(pos.as_of)}; no month has been closed yet"
    reserve_on = pos.funds["reserve"].as_of
    on = f"; the reserve as of {_day(reserve_on)}" if reserve_on else ""
    return f"typed figures, before the books started{on}"


@internal("resale capital expenditures")
def resale_capital_expenditures(today: datetime.date) -> list[tuple[str, int]]:
    """§ 5407(a)(4): capital expenditures proposed for the current and the two
    next succeeding fiscal years: approved and in-progress capital projects
    (what is left of each budget) and the reserve plan's replacements due in
    those years (each while its feature is on). Totals and titles only."""
    from core import features
    from ledger.books import periods

    out: list[tuple[str, int]] = []
    if features.enabled("capital_projects"):
        from operations import capital_projects

        for row in capital_projects.proposed_spending():
            out.append((f"{row['title']} (capital project, {row['status']})", row["left"]))
    if features.enabled("reserves"):
        from ledger import reserve_plan

        fy = periods.fiscal_year_of(today)
        projection, _balance = reserve_plan.current_projection()
        for row in projection.rows:
            if fy <= row.year <= fy + 2:
                for name, cents in row.items:
                    out.append((f"{name} (reserve plan, {row.year})", cents))
    return out


@internal("resale capital expenditures by year")
def resale_capital_by_year(today: datetime.date) -> list[tuple[int, list[tuple[str, int]]]]:
    """§ 5407(a)(4) by fiscal year: the current and the two next, each with
    its items (an empty list is stated "None"). Approved and in-progress
    capital projects count in the current year (what is left of each
    budget); the reserve plan's replacements in the year they fall due."""
    from core import features
    from ledger.books import periods

    fy = periods.fiscal_year_of(today)
    years: dict[int, list[tuple[str, int]]] = {fy: [], fy + 1: [], fy + 2: []}
    if features.enabled("capital_projects"):
        from operations import capital_projects

        for row in capital_projects.proposed_spending():
            years[fy].append((f"{row['title']} (capital project, {row['status']})", row["left"]))
    if features.enabled("reserves"):
        from ledger import reserve_plan

        projection, _balance = reserve_plan.current_projection()
        for row in projection.rows:
            if row.year in years:
                years[row.year] += [(f"{name} (reserve plan)", cents) for name, cents in row.items]
    return sorted(years.items())


def issued_certificate(obj: ResaleRequest):
    """The stored PDF given to the buyer, or None before issue."""
    from documents.attachments import attachments_for

    return attachments_for(obj).filter(label=ISSUED_CERTIFICATE_LABEL).order_by("-id").first()


@internal("ledger service")
def save_disclosures(
    obj: ResaleRequest,
    text: str,
    *,
    actor,
    request=None,
    unit_answer: str | None = None,
    unit_text: str | None = None,
    answers: dict | None = None,
) -> None:
    """The board's statements for this certificate: other disclosures (item
    10) and, when given, item 11 for this home (``unit_answer``: none_known
    or stated, with ``unit_text``) and the certificate's own answers
    (``answers``: ``ledger.resale.PER_CERT_FIELDS``, D-NEEDS: items 3, 5, 8,
    11 for the community and 14, what the board knows on the day)."""
    require(actor, "resale.manage")
    conflicts.refuse(
        actor, obj, area="resale", action="disclosures", request=request, error=LedgerError
    )
    fields = {"other_disclosures": text[:5000]}
    if unit_answer is not None:
        if unit_answer not in ("", "none_known", "stated"):
            raise LedgerError("Choose an answer for item 11.")
        fields["unit_conditions_answer"] = unit_answer
        fields["unit_conditions"] = (unit_text or "")[:5000] if unit_answer == "stated" else ""
    if answers is not None:
        from ledger import resale

        for field_name, _n, _w in resale.PER_CERT_TEXT:
            if field_name in answers:
                fields[field_name] = (answers[field_name] or "").strip()[:5000]
        for answer, details, needs_details, number, _what in resale.PER_CERT_CHOICES:
            if answer not in answers:
                continue
            value = (answers[answer] or "").strip()
            allowed = {c for c, _label in ResaleRequest._meta.get_field(answer).choices}
            if value and value not in allowed:
                raise LedgerError(f"Choose an answer for item {number}.")
            fields[answer] = value
            text = (answers.get(details) or "").strip()[:5000]
            fields[details] = text if value == needs_details else ""
    with transaction.atomic():
        locked = ResaleRequest.objects.select_for_update().get(pk=obj.pk)
        # D-RESALE-CORRECT: an issued certificate's answers may be changed for
        # a corrected certificate; the issued one keeps what it printed.
        if locked.state not in ("submitted", "in_progress", "issued"):
            raise LedgerError("This request was canceled: its answers can no longer change.")
        ResaleRequest.objects.filter(pk=obj.pk).update(**fields)
        record_event("resale.disclosures_saved", actor=actor, request=request, target=obj)


def set_case_follow_up(case: CollectionCase, on, *, actor, request=None) -> CollectionCase:
    """Board or manager: the date to check on this collection case next."""
    _authorize(actor, "collections.manage")
    conflicts.refuse(
        actor, case, area="collection", action="follow_up", request=request, error=LedgerError
    )
    CollectionCase.objects.unscoped("follow-up").filter(pk=case.pk).update(follow_up_on=on)
    case.follow_up_on = on
    record_event(
        "followup.set",
        actor=actor,
        request=request,
        target=case,
        metadata={"kind": "collection", "object_id": case.pk, "on": on.isoformat() if on else None},
    )
    return case


# --- Late fees (decision D21: definable, automatic only when switched on) --------------


def late_fee_cited() -> bool:
    """The late fee is set, with the board resolution that sets it. The Declaration
    names interest but no late fee, so without one nobody may charge it
    (D-LATE-FEE-AUTO)."""
    fee, citation = rule_with_citation("late_fee.cents")
    return bool(fee) and bool((citation or "").strip())


LATE_FEE_UNCITED = needs.rule(
    "No late fee can be charged yet: the board sets one by resolution. Record the amount with "
    "the resolution as its citation in Community settings.",
    "late_fee.cents",
)


def late_fee_candidates(*, year: int, month: int, on=None, on_the_way=None) -> list[dict]:
    """Lots whose dues for this month are still open (unpaid, in whole or in
    part) on ``on``, past the grace period of the late-fee rule, and have no
    late fee for the month yet (D33-acctfix-2). Other open charges, such as a
    charge not yet due, never make the month's dues late; a credit that paid
    the dues (a prepayment) means they are not late, and so does a bank payment
    sent in time that is still on its way (``payments.bank_status.paid_in_time``):
    ``on_the_way``, a list, is given those homes' labels. Nor is money paid ahead
    that is short only by a later raise (``ledger.prepaid_gap.only_the_rise_is_open``),
    or a month that was paid in full while the law put part of the money on an older
    fee or month (``paid_but_for_fees``).
    ``balance_cents`` is what is still open of that month's dues."""
    on = on or timezone.localdate()
    fee = rule("late_fee.cents")
    grace = rule("late_fee.grace_days")
    if not fee or grace is None:
        return []
    period = _period(year, month)
    out = []
    # D76: no late fee while the home keeps a payment plan (rule
    # payment_plan.suspend_late_fees, fixed on each plan).
    from ledger import collection_holds, go_live, prepaid_gap
    from ledger.late_fee_auto import posted_late
    from ledger.payment_plans import late_fee_suspended
    from payments.bank_status import paid_but_for_fees, paid_in_time

    on_hold = collection_holds.in_force_map()
    past_holds = collection_holds.PastHolds()
    # Per account (review BUG-004, 0.44.0): a seller's plan never stops the buyer's fee.
    suspended = late_fee_suspended(on)
    from community import owned_homes

    owned = owned_homes.owned_lot_ids(on)  # D175: no fee for a home with no owner
    with system_access("late fee candidates"):
        assessments = LedgerEntry.objects.filter(kind=EntryKind.ASSESSMENT, period=period)
        already = set(
            LedgerEntry.objects.filter(kind=EntryKind.LATE_FEE, period=period).values_list(
                "lot_id", flat=True
            )
        )
        for entry in assessments.select_related("lot"):
            late_from = entry.posted_on + datetime.timedelta(days=int(grace) + 1)
            if entry.moved_from_id:
                # Moved here when a sale's day changed: these owners have the grace
                # days from when it reached their account (D-SALE-MOVED-MONEY).
                late_from += posted_late(entry)
            if (
                on < late_from
                or entry.lot_id in already
                or entry.lot_id not in owned
                or (entry.lot_id in on_hold and _held_account(entry, on_hold[entry.lot_id]))
                or past_holds.cover(entry.lot_id, entry.account_id, late_from)
                or (entry.lot_id, entry.account_id) in suspended
                # The go-live grace period holds dues owed before it began
                # (or every month that falls late inside it, when it covers all).
                or go_live.late_fee_waived(entry.posted_on, late_from, on)
            ):
                continue
            open_cents = _allocation().state_as_of(entry.lot_id, on).open.get(entry.pk, 0)
            if open_cents <= 0:
                continue  # this month's dues are paid (or reversed)
            if paid_in_time(entry, open_cents, late_from, on):
                if on_the_way is not None:
                    on_the_way.append(entry.lot.label)
                continue
            if prepaid_gap.only_the_rise_is_open(entry, on):
                continue  # paid ahead at the old amount
            if paid_but_for_fees(entry, late_from, on):
                continue  # paid in full; the law put part of it on an older fee or month
            out.append(
                {
                    "lot": entry.lot,
                    "balance_cents": open_cents,
                    "late_from": late_from,
                    "entry": entry,
                    # The fee belongs with the dues it penalises (BUG-002).
                    "account_id": entry.account_id,
                }
            )
    return out


def _held_account(entry: LedgerEntry, hold) -> bool:
    """The hold is for the account that owes this charge, not a seller's."""
    return hold.account_id is None or entry.account_id == hold.account_id


@internal("ledger service")
def post_late_fees(
    *,
    year: int,
    month: int,
    actor,
    request=None,
    on=None,
    skip_lots=frozenset(),
    only_lots=None,
    approval=None,
) -> int:
    """Post the late fee to each late lot for the month (once per lot and month).
    The board does this by button; SYSTEM only under the board's standing approval
    (``ledger.late_fee_auto``). ``skip_lots``: lot ids whose fee for the month was
    waived on Month close, or waits for a person. ``only_lots``: the homes that were
    checked, nobody else. ``approval``: the standing approval (its State) the portal acts
    under; every fee asks again whether it stands, and the fee is within it."""
    from ledger import late_fee_auto

    if actor is SYSTEM:
        approval = approval or late_fee_auto.approved()
        if approval is None:
            return 0
    else:
        _authorize(actor, "late_fee.post")
    if not settings.LEDGER_LATE_FEES_ENABLED:
        raise LedgerError("Late fees are switched off on this server (LEDGER_LATE_FEES_ENABLED).")
    fee, citation = rule_with_citation("late_fee.cents")
    if not fee:
        raise LedgerError(
            "Set the late fee amount (with its citation) in Community settings first."
        )
    if not late_fee_cited():
        raise LedgerError(LATE_FEE_UNCITED)
    if approval is not None and int(fee) > approval.limits.get("fee_cents", fee):
        return 0
    _refuse_closed(on or timezone.localdate(), "The date of the fee")
    period = _period(year, month)
    created = 0
    for row in late_fee_candidates(year=year, month=month, on=on):
        if row["lot"].pk in skip_lots or (only_lots is not None and row["lot"].pk not in only_lots):
            continue
        try:
            with transaction.atomic():
                if not late_fee_auto.may_save(approval, row):
                    continue
                LedgerEntry.objects.create(
                    lot=row["lot"],
                    account_id=row["account_id"],
                    posted_on=on or timezone.localdate(),
                    kind=EntryKind.LATE_FEE,
                    amount_cents=fee,
                    period=period,
                    description=f"Late fee {datetime.date(year, month, 1):%B %Y}"
                    + (f" ({citation})" if citation else ""),
                    posted_by=_user(actor),
                )
            created += 1
        except IntegrityError as exc:
            if not _posted_already(exc):
                raise
            continue
    record_event(
        "ledger.late_fees_posted",
        actor=_user(actor),
        request=request,
        metadata={
            "period": period,
            "lots": created,
            "amount_cents": fee,
            "automatic": actor is SYSTEM,
        },
    )
    return created


# --- Budget notices to owners (Milestone 4) ------------------------------------------


def budget_summary(budget: Budget) -> dict:
    lines = list(budget.lines.all())
    income = sum(line.annual_cents for line in lines if line.kind == "income")
    expense = sum(line.annual_cents for line in lines if line.kind != "income")
    reserve = sum(line.annual_cents for line in lines if line.kind != "income" and line.role)
    return {
        "lines": lines,
        "income": income,
        "expense": expense,
        "reserve": reserve,
        "operating_expense": expense - reserve,
        "net": income - expense,
    }


BUDGET_NOTICE_KINDS = {"proposed": "budget_proposed", "adopted": "budget_adopted"}


def _check_budget_notice(budget: Budget, stage: str, actor) -> None:
    """Drafting a budget notice (owner 2026-12-07: the manager or a board
    member drafts; a board member approves)."""
    require(actor, "budget.draft")
    if stage == "proposed":
        if budget.status != BudgetStatus.DRAFT or not budget.lines.exists():
            raise LedgerError("Send the proposed budget while it is a draft with lines.")
    elif stage == "adopted":
        if budget.status != BudgetStatus.ADOPTED:
            raise LedgerError("Adopt the budget first.")
    else:
        raise LedgerError("Unknown notice.")


def budget_notice_wording(budget: Budget, stage: str) -> tuple[str, str, dict]:
    """The notice's subject, body and facts, written once for email and
    paper alike (owner 2026-12-07): the budget's income and expenses, and
    for the adopted budget the monthly amount, its start and citation."""
    from community.models import CommunityProfile

    found = budget_notice_values(budget, stage)
    profile = CommunityProfile.get()
    values = {
        **found["values"],
        "association": profile.legal_name or settings.SITE_NAME,
        "contact": pdf.letter_contact(profile),
    }

    def fill(text: str) -> str:
        for key, value in values.items():
            text = text.replace("{" + key + "}", str(value))
        return text

    facts = {
        "budget": values["budget"],
        "income": values["budget_income"],
        "expenses": values["budget_expense"],
        "monthly amount": values["monthly_amount"],
        "adopted on": values["adopted_on"],
    }
    return fill(found["subject"]), fill(found["body"]), facts


def _notice_budget(comm) -> Budget:
    return Budget.objects.get(pk=comm.source_id)


def _budget_stage(comm) -> str:
    return "proposed" if comm.kind == BUDGET_NOTICE_KINDS["proposed"] else "adopted"


def _budget_notice_on_release(comm, release, actor, request) -> None:
    budget = _notice_budget(comm)
    stage = _budget_stage(comm)
    field = "proposed_notice_sent_at" if stage == "proposed" else "adopted_notice_sent_at"
    Budget.objects.filter(pk=budget.pk).update(**{field: release.released_at})
    record_event(
        "budget.notice_sent",
        actor=_user(actor),
        request=request,
        target=budget,
        metadata={
            "stage": stage,
            "emailed": release.email_addresses,
            "paper": release.paper_people,
        },
    )


def _budget_mailing_defaults(comm) -> dict:
    from comms import papermail

    return papermail.source_defaults(budget=_notice_budget(comm), stage=_budget_stage(comm))


def register_budget_notices() -> None:
    """The budget notices are owner communications (owner 2026-12-07)."""
    from comms import services as comms

    for which, kind in BUDGET_NOTICE_KINDS.items():
        comms.register_communication_source(
            kind,
            comms.communication_source(
                label=f"{which} budget notice",
                title=lambda comm, which=which: (
                    f"the {which} budget notice for {_notice_budget(comm)}"
                ),
                url=lambda comm: reverse("budget_detail", args=[comm.source_id]),
                on_release=_budget_notice_on_release,
                mailing_defaults=_budget_mailing_defaults,
            ),
        )


def budget_notice_status(budget: Budget, stage: str) -> dict | None:
    from comms import services as comms

    return comms.owner_communication_status(BUDGET_NOTICE_KINDS[stage], budget.pk)


def draft_budget_notice(budget: Budget, *, stage: str, actor, request=None):
    """Draft a budget notice for the board's approval ("proposed" before
    the meeting, "adopted" with the monthly amount). Counsel should confirm
    the notice period for your Bylaws. A notice already sent can be drafted
    again (a revised budget)."""
    from comms import services as comms

    _check_budget_notice(budget, stage, actor)
    subject, body, facts = budget_notice_wording(budget, stage)
    try:
        return comms.draft_owner_communication(
            kind=BUDGET_NOTICE_KINDS[stage],
            source_id=budget.pk,
            subject=subject,
            body=body,
            facts=facts,
            again=True,
            actor=actor,
            request=request,
        )
    except comms.owner_communication_error() as exc:
        raise LedgerError(str(exc)) from exc


def send_budget_notice(budget: Budget, *, stage: str, actor, approver, request=None) -> dict:
    """Draft, approve and email a budget notice at once: demo data and the
    simulation only (no page calls it)."""
    from comms import owner_comms

    comm = draft_budget_notice(budget, stage=stage, actor=actor, request=request)
    try:
        st = owner_comms.approve_with(comm, approver, request=request)
    except owner_comms.CommunicationError as exc:
        raise LedgerError(str(exc)) from exc
    owner_comms.deliver_now(comm)
    return {
        "emailed": st.release.email_addresses,
        "paper": st.release.paper_people,
        "communication": comm,
    }


def _budget_dues(budget: Budget) -> tuple[int | None, str, datetime.date]:
    """The monthly {term} in effect from the budget's first month (or, for a
    budget whose year has begun, next month), with its citation (D149)."""
    from ledger import dues

    start = dues.budget_start(budget)
    if budget.status == BudgetStatus.DRAFT:
        preview = dues.preview_for_budget(budget)
        if preview is not None:
            return preview["amount_cents"], "proposed", start
    amount, cite = dues_amount_with_citation(start.year, start.month)
    return amount, cite, start


def _budget_rejection_line(budget: Budget) -> str:
    """The owners' right to reject it, with its last day (68 Pa.C.S. § 5303(b)); nothing
    once that day has passed."""
    from governance.opcal import REJECTION_DAYS

    until = budget.adopted_on + datetime.timedelta(days=REJECTION_DAYS)
    if until < timezone.localdate():
        return ""
    cast = rule("vote.budget_rejection_basis") == "cast"
    of = "of the ballots cast" if cast else "of all homes that can vote"
    return (
        f"Owners may reject this budget until {until:%B} {until.day}, {until.year}, by a vote of "
        f"{rule('vote.budget_rejection_percent')}% {of} "
        "(68 Pa.C.S. § 5303(b)). Without such a vote it stands.\n\n"
    )


def budget_notice_values(budget: Budget, stage: str) -> dict:
    """The budget notice's facts and default wording for a paper copy (D55),
    the same figures as the notice email. The caller checks ``mail.print``."""
    if stage not in ("proposed", "adopted"):
        raise LedgerError("Unknown notice.")
    if stage == "adopted" and budget.status != BudgetStatus.ADOPTED:
        raise LedgerError("Adopt the budget first.")
    summary = budget_summary(budget)
    dues, cite, start = _budget_dues(budget)
    term = charge_term().variants()
    # Owner 2026-12-12: where each home's monthly amount goes, from the one
    # source the budget page and the board pack use; said only when it is
    # the amount charged.
    from ledger import budget_prep

    split = budget_prep.assessment_split(budget)
    where = ""
    if split["homes"] and split["monthly_cents"] and split["monthly_cents"] == dues:
        where = (
            f"Where each home's {format_cents(split['monthly_cents'])} a month goes: "
            f"{format_cents(split['operating_month_cents'])} pays for running the community "
            f"and {format_cents(split['reserve_month_cents'])} goes into the reserve fund for "
            "future repairs and replacements"
            + f" ({format_cents(split['reserve_year_cents'])} a year to the reserve in all)."
        )
    values = {
        "budget": str(budget),
        "budget_income": format_cents(summary["income"]),
        "budget_expense": format_cents(summary["expense"]),
        "monthly_amount": (
            (format_cents(dues) + f" from {start:%B %Y}" + (f" ({cite})" if cite else ""))
            if dues
            else ""
        ),
        "budget_link": settings.PORTAL_BASE_URL + reverse("owner_budget"),
        "where_it_goes": where,
        "adopted_on": (
            f"{budget.adopted_on:%B} {budget.adopted_on.day}, {budget.adopted_on.year}"
            if budget.adopted_on
            else ""
        ),
    }
    if stage == "proposed":
        subject = "Proposed budget for {budget}"
        body = (
            "The board has proposed the {budget}: income {budget_income}, expenses "
            "{budget_expense}.\n\n"
            + (
                f"Monthly {term['term']}: {{monthly_amount}}\n\n{{where_it_goes}}\n\n"
                if where
                else ""
            )
            + "You can read the details online (sign in first): "
            "{budget_link}\n\nIf you have questions, please contact {contact}."
        )
    else:
        subject = f"Adopted budget and {term['term']} for {{budget}}"
        body = (
            "The board adopted the {budget} on {adopted_on}.\n\n"
            + (f"Monthly {term['term']}: {{monthly_amount}}\n\n" if dues else "")
            + (
                "If you paid ahead or pay once a year: this uses up the money you paid sooner. "
                "Your next statement and My account say if it runs short, by how much and "
                "when to pay the rest.\n\n"
                if dues and dues > (dues_current_amount() or dues)
                else ""
            )
            + ("{where_it_goes}\n\n" if where else "")
            + _budget_rejection_line(budget)
            + "You can read the details online (sign in first): {budget_link}\n\n"
            "If you have questions, please contact {contact}."
        )
    return {"values": values, "subject": subject, "body": body}


def paper_letter_templates() -> list[tuple[str, str]]:
    """Letters and certificates wording that can be mailed as a paper
    mailing (D55): the delinquency notices, (kind, name)."""
    return [
        (k, LetterKind(k).label) for k in (LetterKind.FIRST, LetterKind.SECOND, LetterKind.FINAL)
    ]


def paper_letter_template(kind: str) -> dict:
    from ledger import letters

    if kind not in dict(paper_letter_templates()):
        raise LedgerError("Unknown letter.")
    tpl = letters.template(kind)
    return {"subject": tpl.subject, "body": tpl.body}


def paper_letter_certified(kind: str) -> bool:
    """Is this wording sent certified and regular mail?"""
    from ledger import letters

    return kind in dict(paper_letter_templates()) and bool(letters.template(kind).certified)


def paper_letter_values(lot: Lot, *, account: int | None = None) -> dict:
    """{amount} and {days} for one home's delinquency wording (D55): the
    amount past due on ``account`` (default the current one) and the notice
    period."""
    from ledger import go_live, letters

    days = rule("collections.notice_days") or 10
    asked = go_live.amount_to_ask(lot.pk, account=account or CURRENT)
    return {
        "amount": format_cents(max(asked, 0)),
        "days": letters._days_text(int(days)),
    }


def owner_visible_budget():
    """The budget owners see: the adopted one for the current or latest year,
    or a proposed one the board has sent out."""
    proposed = Budget.objects.filter(
        status=BudgetStatus.DRAFT, proposed_notice_sent_at__isnull=False
    ).first()
    adopted = Budget.objects.filter(status=BudgetStatus.ADOPTED).first()
    if proposed and (adopted is None or proposed.fiscal_year > adopted.fiscal_year):
        return proposed
    return adopted


def save_letter_template(
    kind: str, *, subject: str, body: str, certified: bool, actor, request=None
):
    from ledger.models import LetterKind, LetterTemplate

    _authorize(actor, "letters.manage")
    if kind not in LetterKind.values:
        raise LedgerError("Unknown letter.")
    if not (body or "").strip():
        raise LedgerError("The letter needs some text.")
    LetterTemplate.objects.update_or_create(
        kind=kind,
        defaults={
            "subject": " ".join((subject or "").split())[:200],
            "body": body.strip()[:6000],
            "certified": bool(certified),
            "updated_by": actor,
            "updated_at": timezone.now(),
        },
    )
    record_event(
        "ledger.letter_template_saved", actor=actor, request=request, metadata={"kind": kind}
    )


def generate_notice(lot: Lot, kind: str, *, actor, request=None) -> bytes:
    """A delinquency notice (with statement) or a statement, for printing."""
    from ledger import letters

    _authorize(actor, "collections.manage")
    conflicts.refuse(actor, lot, area="collection", action="notice", request=request)
    data = (
        letters.statement_pdf(lot, mailed=True)
        if kind == "statement"
        else letters.notice_pdf(lot, kind)
    )
    record_event(
        "ledger.notice_generated",
        actor=actor,
        request=request,
        target=lot,
        metadata={"kind": kind, "lot_id": lot.pk},
    )
    return data


# --- The accrual books (D138): called by operations when an invoice is decided ---------------


def accrue_invoice(invoice, *, actor=SYSTEM):
    """An approved vendor invoice: expense (or prepaid) against accounts
    payable in the accrual books (``ledger.books.accrual``)."""
    from ledger.books import accrual

    return accrual.accrue(invoice, actor=actor)


def reverse_invoice_accrual(invoice, *, actor=SYSTEM, why: str = "voided"):
    """A voided or declined invoice: the accrual reversed, never edited."""
    from ledger.books import accrual

    return accrual.reverse(invoice, actor=actor, why=why)


# --- The chart of accounts (0.54.0) -----------------------------------------------------


def chart_claim(
    label: str, *, kind: str = "", fund: str = "", previous: str = "", actor, request=None
) -> str:
    """For other apps naming an account (an expense line): adds it to the
    chart of accounts, or renames the account ``previous`` was (same number,
    new name). Returns "" or the refusal to show (a number another account
    already has). The caller has checked its own permission."""
    from ledger import chart

    try:
        chart.claim(label, kind=kind, fund=fund, previous=previous, actor=actor, request=request)
    except chart.ChartError as exc:
        return str(exc)
    return ""


# --- The books' structure in the configuration file (D-CONFIG, 2026-12-03) ----------------


def books_config() -> dict:
    """For the configuration export: the chart of accounts, funds, account
    mapping, categories, coding rules and bank accounts (``ledger.books_config``)."""
    from ledger import books_config as bc

    return bc.collect()


def books_config_check(section) -> dict:
    """A file's books section, checked field by field (raises
    ``BooksConfigError`` naming where)."""
    from ledger import books_config as bc

    return bc.validate(section)


def books_config_problems() -> list[str]:
    """Why a configuration import may not replace this install's books
    set-up ([] when it may)."""
    from ledger import books_config as bc

    return bc.problems()


def import_books_config(section: dict, *, actor, request=None):
    """Lay a checked books section over this install's standard set-up,
    through the chart, accounting, books and bank-feed services."""
    from ledger import books_config as bc

    return bc.apply(section, actor=actor, request=request)


# --- Insurance claim proceeds (0.55) ------------------------------------------------------


def insurance_deposit_lines(limit: int = 60) -> list:
    """Bank deposits in the books neither matched nor coded, newest first:
    the lines a claim's payment received can be."""
    from ledger.books import coding

    lines = [x for x in coding.unhandled_lines() if x.amount_cents > 0]
    return sorted(lines, key=lambda x: (x.posted_on, x.pk), reverse=True)[:limit]


def code_insurance_proceeds(line_id: int, *, fund: str, memo: str, actor, request=None):
    """Code one bank deposit to Insurance claim proceeds (4850) in ``fund``,
    the fund that pays the repair (the journal adds the due to / due from
    lines when the money lands in the other fund's account). Returns the GL
    entry; raises ``LedgerError`` with a message to show."""
    from ledger.books import coding
    from ledger.books.funds import BooksError
    from ledger.books.models import GLCategory
    from ledger.models import BankTransaction

    line = BankTransaction.objects.filter(pk=line_id).first()
    if line is None:
        raise LedgerError("Choose the bank deposit.")
    if line.amount_cents <= 0:
        raise LedgerError("Choose a deposit (money in), not a payment out.")
    category = GLCategory.objects.filter(key="insurance_proceeds").first()
    if category is None:
        raise LedgerError("The Insurance claim proceeds category is missing from the books.")
    try:
        return coding.code_line(line, category, actor=actor, memo=memo, fund=fund, request=request)
    except BooksError as exc:
        raise LedgerError(str(exc)) from exc


# --- The monthly assessment (0.55) --------------------------------------------------------


def monthly_assessment_cents(month: datetime.date) -> int:
    """The monthly assessment per home for the month of ``month``: one
    function for every page that shows a future month's amount (payment
    slips first), so a dues schedule by effective date plugs in here. Today
    the dues schedule (``ledger.dues``, D149)."""
    from ledger import dues

    return int(dues.amount_for(month.year, month.month) or 0)


def insurance_fidelity_basis(today: datetime.date) -> tuple[int | None, int]:
    """D205: what the fidelity requirement's formula reads: (the reserve
    balance in cents, None when it is not known from the books or the reserve
    plan's typed starting balance; the monthly assessment of every home
    together, in cents)."""
    from ledger import money, reserve_plan

    pos = money.position(today)
    known = pos.from_books or reserve_plan.starting_balance().source != "none"
    homes = Lot.objects.unscoped("insurance fidelity requirement: number of homes").count()
    # Money in the association's custody: the reserve's own cash (F3).
    return (pos.reserve_cash if known else None), homes * monthly_assessment_cents(today)


# --- Capital contribution on a sale (0.55.0) -------------------------------------------


@internal("ledger service")
def record_capital_contribution(**kwargs):
    """The sale's capital contribution, kept with the transfer (called by
    community.services.transfer_lot). See ledger/capital_contribution.py."""
    from ledger import capital_contribution

    try:
        return capital_contribution.record_on_transfer(**kwargs)
    except capital_contribution.ContributionError as exc:
        raise LedgerError(str(exc)) from exc


def move_capital_contribution(account_id: int, to, *, actor) -> None:
    """The sale moved to another day (``community.sale_change``)."""
    from ledger import capital_contribution

    capital_contribution.sale_moved(account_id, to, actor=actor)


def payment_banked(entry: LedgerEntry) -> bool:
    """Whether this owner payment went to the bank (it is in a deposit)."""
    from ledger.accounting import _deposited_ids

    return entry.pk in _deposited_ids()


def capital_contribution_terms(on=None):
    """What the capital contribution of a sale on that day (today when not
    given) is, or None."""
    from ledger import capital_contribution

    return capital_contribution.terms(on)


def capital_contribution_problem(method: str, check_reference: str = "") -> str:
    """A check of the transfer form's contribution fields, or ""."""
    from ledger import capital_contribution

    if method == "closing":
        try:
            capital_contribution.clean_reference(check_reference)
        except capital_contribution.ContributionError as exc:
            return str(exc)
    return ""


# --- Paper statements (0.55) -------------------------------------------------------------


def is_yearly_summary(period: str) -> bool:
    """Whether a mailed statement's period key is a yearly summary's (D202)."""
    from ledger.statement_send import summary_year

    return summary_year(period) is not None


@internal("ledger service")
def paper_statement_paragraphs(
    lot: Lot,
    *,
    names: str,
    address: str,
    opening_on: datetime.date | None = None,
    account: int | None = None,
    paper_fee: tuple = (),
    pay_code: bool = False,
) -> tuple[list, int]:
    """One home's statement for a paper batch (comms.paper_statements): the
    same statement as the email's PDF (letterhead, amount due, How to pay
    with the mailing address, activity, tear-off slip), addressed to the
    owners on that letter at the address it is mailed to. ``opening_on``:
    the opening statement from that day (D169)."""
    from ledger import letters

    if opening_on is not None:
        from ledger import opening_statements

        return letters.statement_paragraphs(
            lot,
            recipient=(names, address),
            opening=opening_statements.intro_paragraphs(lot, opening_on),
            mailed=True,
            account=account,
            paper_fee=paper_fee,
            pay_code=pay_code,
        )
    return letters.statement_paragraphs(
        lot,
        recipient=(names, address),
        mailed=True,
        account=account,
        paper_fee=paper_fee,
        pay_code=pay_code,
    )


def notice_statement_paragraphs(
    lot: Lot, *, names: str, address: str, account: int | None = None
) -> tuple[list, int]:
    """The account statement a delinquency notice encloses (its "attached
    statement of your account", ``letters.notice_pdf`` page 2), addressed to
    the owners on one Paper mail letter: printed after each letter of a
    Letters and certificates mailing, on paper and through a print-and-mail
    service alike (owner 2026-12-04). Mailed as the official notice: no
    prefer-email box."""
    from ledger import letters

    return letters.statement_paragraphs(lot, recipient=(names, address), account=account)


@internal("ledger service")
def homes_owing(lot_ids) -> set[int]:
    """Of ``lot_ids``, the homes whose current account has a balance owed
    now (paper statements by default, owner 2026-12-07: "only for people
    with a balance")."""
    # In one query whatever the number of homes (0.88.0 review: My items
    # asks on every board page): each home's accounts with what is owed on
    # each, the current one picked as ``balance`` does. A home with no
    # account open or to come (rare) is read on its own.
    from django.db.models import OuterRef, Subquery

    from community.models import Account

    lot_ids = set(lot_ids)
    if not lot_ids:
        return set()
    today = timezone.localdate()
    owed = (
        LedgerEntry.objects.filter(account_id=OuterRef("pk"), lot_id=OuterRef("lot_id"))
        .values("account_id")
        .annotate(t=Sum("amount_cents"))
        .values("t")
    )
    with system_access("paper statement homes"):
        rows: dict[int, list] = {}
        sums: dict[int, int] = {}
        for pk, lot_id, opened, closed, total in (
            Account.objects.filter(lot_id__in=lot_ids)
            .annotate(s=Subquery(owed))
            .order_by("opened_on", "id")
            .values_list("pk", "lot_id", "opened_on", "closed_on", "s")
        ):
            rows.setdefault(lot_id, []).append((pk, opened, closed))
            sums[pk] = total or 0
        out = set()
        for lot_id in lot_ids:
            current = accounts.pick(rows.get(lot_id, []), today)
            if current is None:
                if balance(lot_id, account=CURRENT) > 0:
                    out.add(lot_id)
            elif sums.get(current, 0) > 0:
                out.add(lot_id)
        return out


@internal("ledger service")
def month_charge_posted(year: int, month: int) -> bool:
    """Whether the monthly charge for the month is posted on any home (a
    paper statement batch waits for it, so the statement shows it), or
    there is no monthly charge to post."""
    from ledger import dues

    if not dues.amount_for(year, month):
        return True
    with system_access("month charge posted"):
        return LedgerEntry.objects.filter(
            kind=EntryKind.ASSESSMENT, period=_period(year, month)
        ).exists()


def check_payment_details(lot) -> dict:
    """For a printed letter's "Paying by check" (the invitation's Getting
    started page, 0.58.0): payable to, the remit-to lines from Letters and
    certificates (empty when none is set) and the home's account number."""
    from ledger import letters

    facts = letters.balance_questions(former=False)
    _names, _salutation, _address, account = letters._recipients(lot)
    return {
        "payable_to": facts["payable_to"],
        "remit_lines": facts["remit_lines"],
        "account_number": account,
    }


# --- Go-live (D169) --------------------------------------------------------------------


def record_carried_stage(lot, **kwargs):
    """The collection stage carried over from the previous manager, for the
    register import (community) and the Collections page:
    ``ledger.carried_stage.record`` (board only, audited, append-only)."""
    from ledger import carried_stage

    return carried_stage.record(lot, **kwargs)
