"""Which ownership account a ledger entry belongs to (D33-acctfix-1).

A lot's money is kept per ``community.Account`` (one ownership period):
every entry carries the account it was posted under, and payments and
credits are applied only to charges of the same account. After a sale the
seller's credit (or debt) stays on the old, dormant account and the buyer
starts clean. The lot's balance is the sum over its accounts.

An entry belongs to the account whose period covers its posting date
(``posted_on``, which for a charge is its due date), so a check dated before
the sale is the seller's even when it is entered later. A reversal (or a
recorded refund) belongs to the account of the entry it corrects; a late
fee to the account of the month's dues it penalises; an online payment to
the account of the person who paid (stored on its checkout). Entries dated
when no account covers the day (before the lot's first owner on record, in
a gap between two owners, or after the last one left) belong to no account
(``None``), a group of their own the board deals with (D-OWN-ERA, owner
2026-12-15: an owner is never liable for charges from before their
ownership, so such entries never land on the next owner's account).

When the account periods change afterwards (a sale recorded with an earlier
date), entries posted by the rule on the old periods that now belong to
another account are moved (``moves_after_change``, D34-fixmoney-1): each is
reversed on its old account and posted again, unchanged, on the right one
(``LedgerEntry.moved_from``). Nothing is edited; owner pages leave such a
pair out (``MOVED_AWAY``), the board sees both.
"""

from __future__ import annotations

import contextlib
import datetime

from django.db.models import F, Q
from django.utils import timezone

from core.scoping import internal

# Readers take ``account=ALL`` (the whole lot, the default), ``CURRENT`` (the
# account open today: what current owners and contacts see), an account id,
# or None (entries with no account).
ALL = "all"
CURRENT = "current"


# An entry moved to another account, and the reversal that took it off this
# one (D34-fixmoney-1): they cancel out, and were never this account's
# owners' money, so owner pages leave them out.
MOVED_AWAY = Q(moved_to__isnull=False) | Q(reverses__moved_to__isnull=False)


def periods(lot_id: int) -> list[tuple[int, datetime.date, datetime.date | None]]:
    """The lot's account periods as (id, opened_on, closed_on), oldest first;
    read once per page and home (0.56.0). Not per person: the same rows for
    whoever asks (callers check their own permissions)."""
    from core import request_cache

    return list(request_cache.remember(f"ledger.periods:{lot_id}", lambda: _read_periods(lot_id)))


@internal("ledger accounts")
def _read_periods(lot_id: int) -> list[tuple[int, datetime.date, datetime.date | None]]:
    from community.models import Account

    return list(
        Account.objects.filter(lot_id=lot_id)
        .order_by("opened_on", "id")
        .values_list("pk", "opened_on", "closed_on")
    )


def account_on(lot_id: int, on: datetime.date) -> int | None:
    """The id of the lot's account for an entry posted on ``on``."""
    return pick(periods(lot_id), on)


def pick(accounts: list[tuple[int, datetime.date, datetime.date | None]], on) -> int | None:
    """The rule on plain (id, opened_on, closed_on) rows, oldest first (also
    used by migration 0015 to assign the entries posted before it)."""
    covering = [
        pk for pk, opened, closed in accounts if opened <= on and (closed is None or closed > on)
    ]
    if covering:
        return covering[-1]
    # Before the first owner on record, between two owners, or after the last
    # one left: nobody on record owned the home that day, so no owner's
    # account answers for it (owner 2026-12-15, D-OWN-ERA: an account is one
    # owner and one home; an owner never owes what came before their time).
    return None


@contextlib.contextmanager
def no_sale_meanwhile(lot_id: int):
    """Until the block ends no sale of the home is recorded (``transfer_lot``
    takes the same row): who is written to and what they are sent are read
    for one account. Entries may still post."""
    from django.db import transaction

    from community.models import Lot
    from core.scoping import system_access

    with transaction.atomic():
        with system_access("no sale meanwhile"):
            Lot.objects.select_for_update(no_key=True).filter(pk=lot_id).first()
        yield


def case_account_id(case) -> int | None:
    """The ownership account a collection case concerns (BUG-004): the one
    kept when the case was opened, also when a sale is recorded later with an
    earlier date (cases from before it was kept: the one that sale closed, else
    the one open that day). A
    sale while the case is open leaves its arrears, costs and any plan with
    the seller's account, never the buyer's."""
    if case.account_id is not None:
        return case.account_id
    day = timezone.localdate(case.opened_at)
    from community.models import Account
    from core.scoping import system_access

    with system_access("collection case: the account it was opened for"):
        # A sale recorded since with a date on or before that day: until then
        # the case could only be about the sellers (0.169 review SIR-501).
        sellers = (
            Account.objects.filter(
                lot_id=case.lot_id,
                closed_on__gt=F("opened_on"),
                closed_on__lte=day,
                closed_recorded_at__gte=case.opened_at,
            )
            .order_by("closed_recorded_at", "opened_on")
            .values_list("pk", flat=True)
            .first()
        )
    return sellers if sellers is not None else account_on(case.lot_id, day)


def household_since(lot_id: int) -> datetime.date | None:
    """When today's ownership account began: what everyone on it sees their
    money from (owner 2026-12-15, D-OWN-ERA): the household shares one
    account, so a person added without a transfer (a spouse, a trust, a
    contact) sees exactly what the existing owners see. Accounts split only
    on a transfer of ownership."""
    on = timezone.localdate()
    for _pk, opened, closed in periods(lot_id):
        if opened <= on and (closed is None or closed > on):
            return opened
    return None


def current_account_id(lot_id: int) -> int | None:
    """The account current owners and contacts see: the one open today."""
    return account_on(lot_id, timezone.localdate())


def resolve(lot_id: int, account):
    """``account`` as an id (or None), or ALL."""
    if account == CURRENT:
        return current_account_id(lot_id)
    return account


def account_q(lot_id: int, account, field: str = "account_id") -> Q:
    """A filter for ``account`` (ALL: no filter)."""
    account = resolve(lot_id, account)
    if account == ALL:
        return Q()
    if account is None:
        return Q(**{f"{field}__isnull": True})
    return Q(**{field: account})


@internal("ledger accounts")
def for_new_entry(entry) -> int | None:
    """The account a new entry belongs to (set when it is first saved)."""
    from ledger.models import LedgerEntry

    if entry.reverses_id:
        return (
            LedgerEntry.objects.filter(pk=entry.reverses_id)
            .values_list("account_id", flat=True)
            .first()
        )
    if entry.kind == "late_fee" and entry.period:
        dues = _dues_account(entry.lot_id, entry.period)
        if dues is not _NONE:
            return dues
    return account_on(entry.lot_id, entry.posted_on)


_NONE = object()


def _dues_account(lot_id: int, period: str):
    """The account of the month's dues still standing (_NONE: no such dues)."""
    from ledger.models import LedgerEntry

    rows = list(
        LedgerEntry.objects.filter(
            lot_id=lot_id, kind="assessment", period=period, reversed_by__isnull=True
        )
        .order_by("-id")
        .values_list("account_id", flat=True)[:1]
    )
    return rows[0] if rows else _NONE


def day_charged_again(rows, period: str) -> datetime.date:
    """The day that says whose a month charged again after its reversal is, on plain account
    rows: its due day, or the day the home's first owner started when that is later in the
    month (#775)."""
    from community.rules import rule

    first = datetime.date(*(int(x) for x in period.split("-")), 1)
    due = first.replace(day=min(rule("dues.due_day") or 1, 28))
    if pick(rows, first) is None and pick(rows, due) is None:
        start = min((opened for _pk, opened, _closed in rows), default=due)
        if start > due and (start.year, start.month) == (due.year, due.month):
            return start
    return due


@internal("ledger accounts")
def moves_after_change(lot_id: int, before: list) -> list[tuple]:
    """The entries to move after the lot's account periods changed from
    ``before`` to what they are now, as (entry, target account id), oldest
    first (D34-fixmoney-1).

    Only entries the rule had put where they are move, and only to an
    account (never to "no account"): an account the board chose by hand for
    an entry, such as a refund check for a former owner's credit, is kept.
    An entry is the rule's when its account is the one the old periods gave
    its date, or (fixres BUG-001: an ownership ended with an earlier date,
    the buyer recorded in a later step) when the old periods gave its date
    no account, it sits on the account whose period ended last before that
    date, and it was posted before that closing was recorded (so it was
    posted while the account still covered its date). The entries a closing
    left on the closed account are so moved by whichever later step gives
    their date an account again. Reversals and
    recorded refunds follow their entry, so a reversed pair stays together
    on its account; online payments and an expense claim's credit
    (D-CLAIM-CREDIT) stay with the person whose money it is; a sale's capital
    contribution stays with its buyers (D-SALE-MOVED); a late
    fee moves with the month's dues it penalises."""
    from community.models import Account
    from ledger import capital_contribution
    from ledger.models import LedgerEntry, SpecialAssessmentCharge
    from operations.claim_credit import claims_on
    from payments.services import online_entry_ids

    after = periods(lot_id)
    if after == before:
        return []
    closed_at = dict(Account.objects.filter(lot_id=lot_id).values_list("pk", "closed_recorded_at"))
    entries = list(LedgerEntry.objects.filter(lot_id=lot_id).order_by("id"))
    reversed_ids = {e.reverses_id for e in entries if e.reverses_id}
    stays = {
        *online_entry_ids(),
        *claims_on(lot_id),
        *capital_contribution.entry_ids(lot_id),
    }

    def fixed(e) -> bool:
        return e.kind in ("reversal", "refund") or e.pk in reversed_ids or e.pk in stays

    dated = {e.pk: e.posted_on for e in entries}
    # A special assessment's installment is whose it was when due, however late it
    # posted (``special_assessments.post_due``; SIR-6351).
    dated.update(
        SpecialAssessmentCharge.objects.filter(lot_id=lot_id).values_list(
            "entry_id", "installment__due_on"
        )
    )
    # A month charged again after its reversal is whose the month was, not the day's it was
    # posted (``services.charge_month_again``).
    again = {e.pk: e.period for e in entries if e.kind == "assessment" and e.again and e.period}
    copied_from = {e.pk: e.moved_from_id for e in entries if e.moved_from_id}

    def day(e, rows):
        """The date the rule places ``e`` by: a moved copy's is its first
        original's, since a closed month dates the copy today (0.117 review
        BUG-003; every copy, not only those on no account: CodeRabbit sweep)."""
        pk, seen = e.pk, set()
        while copied_from.get(pk) in dated and pk not in seen:
            seen.add(pk)
            pk = copied_from[pk]
        return day_charged_again(rows, again[pk]) if pk in again else dated[pk]

    def placed_by_rule(e) -> bool:
        old = pick(before, day(e, before))
        if e.account_id == old:
            return True
        if old is not None or e.account_id != last_closed(before, day(e, before)):
            return False
        recorded = closed_at.get(e.account_id)
        return recorded is None or e.created_at < recorded

    def by_date(e) -> int | None:
        new = pick(after, day(e, after))
        if new not in (None, e.account_id) and placed_by_rule(e):
            return new
        return None

    plan: dict[int, int] = {}
    for e in entries:
        if fixed(e) or (e.kind == "late_fee" and e.period):
            continue
        target = by_date(e)
        if target is not None:
            plan[e.pk] = target
    dues = {
        (e.period, e.account_id): e.pk
        for e in entries
        if e.kind == "assessment" and e.pk not in reversed_ids
    }
    for e in entries:
        if fixed(e) or e.kind != "late_fee" or not e.period:
            continue
        month = dues.get((e.period, e.account_id))
        if month in plan:
            plan[e.pk] = plan[month]
        elif month is None:  # no dues for the month on its account: by its date
            target = by_date(e)
            if target is not None:
                plan[e.pk] = target
    by_pk = {e.pk: e for e in entries}
    return [(by_pk[pk], plan[pk]) for pk in sorted(plan)]


@internal("ledger accounts")
def before_opening(lot_id: int) -> list:
    """Entries sitting on an ownership account although they are dated
    before that account opened (D-OWN-ERA, owner 2026-12-15): the rule
    before 0.115 put charges from before a home's first owner on record, and
    from a gap between two owners, on the next owner's account. They belong
    to no account: the new owner never owes them. Each charge the old rule
    placed (no account covered its date and it went to the next one) is
    listed with the target ``None``, oldest first, with the late fees of
    the months whose dues move. Payments, credits, reversals, refunds and
    anything the board put on the account by hand stay."""
    from ledger import capital_contribution
    from ledger.allocation import CHARGE_KIND_VALUES
    from ledger.models import LedgerEntry
    from payments.services import online_entry_ids

    rows = periods(lot_id)
    opened = {pk: start for pk, start, _closed in rows}
    if not opened:
        return []
    entries = list(
        LedgerEntry.objects.filter(lot_id=lot_id, account_id__isnull=False).order_by("id")
    )
    reversed_ids = {e.reverses_id for e in entries if e.reverses_id}
    online = online_entry_ids() | capital_contribution.entry_ids(lot_id)

    def old_rule(e) -> bool:
        """Placed by the rule before 0.115: no account covered its date and
        it went to the next one to open. An entry the board put on an
        account by hand (dated while another account covered the day) stays
        (0.117 review BUG-002)."""
        if pick(rows, e.posted_on) is not None:
            return False
        later = [pk for pk, start, _closed in rows if start > e.posted_on]
        return bool(later) and later[0] == e.account_id

    def owed(e) -> bool:
        """A charge: what an owner would be held liable for. Payments and
        credits stay (money in is never a debt; the board may have chosen
        the account)."""
        if e.kind in ("reversal", "refund") or e.pk in reversed_ids or e.pk in online:
            return False
        return e.amount_cents > 0 and e.kind in CHARGE_KIND_VALUES

    moving = [
        e
        for e in entries
        if e.account_id in opened and e.posted_on < opened[e.account_id] and owed(e) and old_rule(e)
    ]
    plan = {e.pk: (e, None) for e in moving}
    # A late fee follows the month's dues it penalises.
    months = {(e.period, e.account_id) for e in moving if e.kind == "assessment" and e.period}
    for e in entries:
        key = (e.period, e.account_id)
        if e.kind == "late_fee" and e.pk not in plan and key in months and owed(e):
            plan[e.pk] = (e, None)
    return [plan[pk] for pk in sorted(plan)]


def last_closed(accounts: list, on) -> int | None:
    """The account whose period ended last on or before ``on``."""
    ended = [
        (closed, opened, pk)
        for pk, opened, closed in accounts
        if closed is not None and closed <= on
    ]
    return max(ended)[2] if ended else None


@internal("ledger accounts")
def lot_accounts(lot_id: int) -> list:
    """The lot's accounts, newest first, each with its ``balance_cents``."""
    from django.db.models import Sum

    from community.models import Account
    from ledger.models import LedgerEntry

    sums = dict(
        LedgerEntry.objects.filter(lot_id=lot_id)
        .values_list("account_id")
        .annotate(s=Sum("amount_cents"))
        .values_list("account_id", "s")
    )
    out = list(Account.objects.filter(lot_id=lot_id).order_by("-opened_on", "-id"))
    for account in out:
        account.balance_cents = sums.get(account.pk) or 0
    return out


@internal("ledger accounts")
def check_account(lot_id: int, account_id) -> int | None:
    """An account chosen for a new entry: one of this lot's, else an error."""
    from community.models import Account
    from ledger.services import LedgerError

    if account_id in (None, ""):
        return None
    try:
        account_id = int(account_id)
    except (TypeError, ValueError) as exc:
        raise LedgerError("Choose one of this home's accounts.") from exc
    if not Account.objects.filter(lot_id=lot_id, pk=account_id).exists():
        raise LedgerError("Choose one of this home's accounts.")
    return account_id
