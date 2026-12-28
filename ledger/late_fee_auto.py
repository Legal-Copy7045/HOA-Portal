"""Late fees post by themselves (D-LATE-FEE-AUTO, owner 2026-12-24).

The Declaration provides for interest on an unpaid charge (§ 8.12) but names no late
fee, so no late fee is posted, by hand or by the portal, without the citation of the
board resolution that sets it on the rule ``late_fee.cents``
(``ledger.services.late_fee_cited``).

Off until a board member proposed it with its limits and another approved it
(``operations.standing``; it replaces the setting ``late_fee.auto_apply``). A daily
job after the bank feed then posts the month's fee, and the fee on a late special
assessment installment, once each. Months the go-live grace period covers never get
one (``ledger.go_live``), nor a home with no owner, a plan that suspends fees or a hold.
A home whose payment is under way or may be at the bank waits for a person, and so does
everything when the bank information is old, the fee is over the board's limit or more
homes are late than the board expected (``run``). A board member's home pays like any other.
"""

from __future__ import annotations

import datetime

from django.conf import settings
from django.urls import reverse
from django.utils import timezone

from community.rules import rule, rule_with_citation
from core.money import format_cents
from core.policy import SYSTEM, can
from core.scoping import system_access
from ledger import bank_news, collection_holds, go_live
from ledger.models_auto import CollectionAutoStep as Auto
from operations import standing
from operations.standing_specs import LATE_FEES

JOB = "late_fees"
SOLD = "the home was sold, so the fee would be a former owner's"


def approved():
    """The State of the board's approval in force, or None."""
    return standing.in_force(LATE_FEES)


def on() -> bool:
    return approved() is not None


def not_ready() -> str:
    """Why the board can't approve it yet, or ""."""
    from core import needs
    from ledger import services

    if not settings.LEDGER_LATE_FEES_ENABLED:
        return "Late fees are switched off on this server."
    if not services.late_fee_cited():
        return needs.rule(
            "Record the late fee with the board resolution that sets it, on Community settings. "
            "The Declaration provides for interest, not for a late fee.",
            "late_fee.cents",
        )
    if rule("late_fee.grace_days") is None:
        return needs.rule(
            "Record how many days after the due date a fee applies first.", "late_fee.grace_days"
        )
    if go_live.first_charge_on() is None:
        return "Record the first charge date first."
    if go_live.window() is None or not go_live.covers_all():
        return "Record the period without late fees at the start, for every charge, first."
    if bank_news.seen_until() is None:
        return "Connect the bank account that takes owners' payments, or import its statement."
    return ""


def _posted(today: datetime.date) -> set[int]:
    """Homes the portal charged a fee this month already."""
    from ledger.models import EntryKind, LedgerEntry

    with system_access("automatic late fees: posted this month"):
        return set(
            LedgerEntry.objects.filter(
                kind=EntryKind.LATE_FEE, posted_by__isnull=True, posted_on__gte=today.replace(day=1)
            ).values_list("lot_id", flat=True)
        )


def _problem(limits: dict, homes: int) -> str:
    fee, _citation = rule_with_citation("late_fee.cents")
    if problem := not_ready():
        return problem[:1].lower() + problem[1:].rstrip(".")
    if problem := bank_news.problem(limits["bank_days"]):
        return problem
    if int(fee) > limits["fee_cents"]:
        return (
            f"the late fee is {format_cents(fee)}, over the {format_cents(limits['fee_cents'])} "
            "the board approved"
        )
    if homes > limits["homes"]:
        return f"{homes} homes would be charged this month, over the limit of {limits['homes']}"
    return ""


def _typed(first: datetime.date) -> list[tuple[int, int | None, datetime.date]]:
    """(lot id, account id, day) of the late fees a person typed on a home's account since
    ``first``: they name no month. Those the board posted on a special assessment are not typed."""
    from ledger.models import EntryKind, LedgerEntry, SpecialAssessmentLateFee

    with system_access("automatic late fees: typed by a person"):
        typed = LedgerEntry.objects.filter(
            kind=EntryKind.LATE_FEE, period="", posted_by__isnull=False, posted_on__gte=first
        ).exclude(pk__in=SpecialAssessmentLateFee.objects.values("entry_id"))
        return list(
            typed.values_list("lot_id", "account_id", "posted_on").order_by("posted_on", "pk")
        )


def posted_late(entry) -> datetime.timedelta:
    """How long after its due day this charge was posted: its grace days count from then."""
    return max(timezone.localdate(entry.created_at) - entry.posted_on, datetime.timedelta())


def _counted(late: list[dict], today: datetime.date) -> list[dict]:
    """The rows late by the days owners really had: a charge posted after its due day
    counts its grace days from the day it was posted. The portal posts nothing earlier;
    ``late_from`` moves with it, and a hold or the time without late fees counts on that
    day too. ``by_due_day`` stays the day the board's own list goes by."""
    from payments.bank_status import paid_but_for_fees, paid_in_time

    out = []
    past_holds = None
    for r in late:
        entry = r["entry"] if "entry" in r else r["charge"].entry
        # A month moved by a changed sale comes with its later day already.
        moved_here = "entry" in r and entry.moved_from_id
        if not moved_here and (later := posted_late(entry)):
            past_holds = past_holds or collection_holds.PastHolds()
            moved = r["late_from"] + later
            r = {**r, "late_from": moved, "by_due_day": r["late_from"]}
            if today < moved or go_live.late_fee_waived(entry.posted_on, moved, today):
                continue
            if past_holds.cover(entry.lot_id, entry.account_id, moved):
                continue
            if paid_in_time(entry, _open(entry, today), r["late_from"], today):
                continue
            if paid_but_for_fees(entry, r["late_from"], today):
                continue  # paid in full by then; the law put part of it on an older fee
        out.append(r)
    return out


def _late_by_due_day(r: dict) -> datetime.date:
    """From when a person could type this fee: the board's list goes by the due day."""
    return r.get("by_due_day", r["late_from"])


def _open(entry, today: datetime.date) -> int:
    from ledger import allocation

    return allocation.state_as_of(entry.lot_id, today).open.get(entry.pk, 0)


def first_months(this: datetime.date, *, automatic: bool = True) -> list[datetime.date]:
    """The months (their first days) whose late fee may fall due in the month ``this``,
    oldest first: last month's dues, or those of as many months back as the grace days
    reach, and by itself one more: a month posted late falls late later."""
    firsts = [this]
    for _ in range(int(rule("late_fee.grace_days") or 0) // 28 + 1 + automatic):
        firsts.insert(0, (firsts[0] - datetime.timedelta(days=1)).replace(day=1))
    return firsts


def typed_for(typed: list, home: tuple, start, late_from, first) -> bool:
    """Whether a person typed the late fee of the month ``first`` for this ``home`` (lot id,
    account id): once it was late by the board's list (``start``) and before the next one
    was, as long after the portal's own day (``late_from``). One typed fee is one month's,
    the oldest it can be for: it is taken off ``typed``."""
    following = (first + datetime.timedelta(days=32)).replace(day=1)
    until = late_from + (following - first)
    for i, (lot, account, day) in enumerate(typed):
        if (lot, account) == home and start <= day < until:
            del typed[i]
            return True
    return False


REFUSED_MONTHS = 4  # how far back a refused bank payment's month is looked at


def _last_month(this: datetime.date) -> datetime.date:
    return (this - datetime.timedelta(days=1)).replace(day=1)


def refused_from(this: datetime.date, since: datetime.date | None) -> datetime.date:
    """From which day a refused payment brings back one of ``refused_months``: the one that
    made the portal look is another home's perhaps, and none from before the automation."""
    return max(_last_month(this), since or _last_month(this))


def refused_months(before: datetime.date, this: datetime.date) -> list[datetime.date]:
    """The months before ``before`` to look at too, oldest first, while a bank payment
    failed or came back this month or last: a bank can take 60 days and more (#759)."""
    from payments.bank_status import refused_since

    if not refused_since(_last_month(this)):
        return []
    out: list[datetime.date] = []
    for _ in range(REFUSED_MONTHS):
        out.insert(0, ((out or [before])[0] - datetime.timedelta(days=1)).replace(day=1))
    return out


def moved_months(before: datetime.date, this: datetime.date) -> set[datetime.date]:
    """The months before ``before`` to look at too for the dues a changed sale moved to
    these owners: their grace days count from the day of the change, months later perhaps."""
    from ledger.models import EntryKind, LedgerEntry

    grace = datetime.timedelta(days=int(rule("late_fee.grace_days") or 0) + 1)
    with system_access("late fees: months moved by a changed sale"):
        moved = LedgerEntry.objects.filter(
            kind=EntryKind.ASSESSMENT,
            moved_from__isnull=False,
            period__lt=f"{before:%Y-%m}",  # a copy from a closed month is posted today
            created_at__date__gte=this - grace,
        )
        periods = set(moved.values_list("period", flat=True))
    return {datetime.date.fromisoformat(f"{p}-01") for p in periods if p}


def _months(today: datetime.date, since: datetime.date | None) -> dict[tuple[int, int], list[dict]]:
    """{(year, month): the homes late} of the fees nobody decided yet: this month's, and
    earlier months' that fell due this month (long grace days), since it was turned on (a
    stop), or because a bank payment sent in time failed or came back."""
    from ledger import services
    from ledger.books.close import waived_late_fee_lots
    from payments.bank_status import fell_through

    this = today.replace(day=1)
    automatic = since is not None
    news = refused_from(this, since)
    since = min(since or this, this)
    firsts = first_months(this, automatic=automatic)
    added = firsts[0]
    window = set(firsts)
    refused = refused_months(added, this)
    firsts = sorted({*refused, *moved_months(added, this), *firsts})
    typed = list(_typed(firsts[0]))

    def by_hand(r, first) -> bool:
        home = (r["lot"].pk, r["account_id"])
        return typed_for(typed, home, _late_by_due_day(r), r["late_from"], first)

    out = {}
    for first in firsts:
        waived = waived_late_fee_lots(f"{first:%Y-%m}")
        late = services.late_fee_candidates(year=first.year, month=first.month, on=today)
        start = this if automatic and first == added else since  # the month added above
        out[(first.year, first.month)] = [
            r
            for r in (_counted(late, today) if automatic else late)
            if r["lot"].pk not in waived
            and (
                first == this
                or (first in window and r["late_from"] >= start)
                or (r["entry"].moved_from_id and r["late_from"] >= this)
                or (
                    (first in window or first in refused)
                    and fell_through(
                        r["entry"], r["late_from"], since=news if first in refused else None
                    )
                )
            )
            and not by_hand(r, first)  # last: only a month still to be charged uses one up
        ]
    return out


def _special(today: datetime.date, since: datetime.date) -> list[dict]:
    """The special assessment installments that fell late since it was turned on, whose
    fee nobody charged yet; older ones stay on the assessment's own button."""
    from ledger import special_assessments as sa

    late = _counted(sa.late_fee_candidates(today), today)
    late = [r for r in late if r["late_from"] >= since]
    typed = _typed(min(_late_by_due_day(r) for r in late)) if late else []
    return [
        r
        for r in late
        if not any(
            (lot, account) == (r["lot"].pk, r["account_id"]) and day >= _late_by_due_day(r)
            for lot, account, day in typed
        )
    ]


def rows(today: datetime.date) -> list[dict]:
    """The homes on Late this month: also last month's fees the portal still looks after,
    so people can decide what it left to them."""
    from ledger import services

    if standing.shown(LATE_FEES) is None:
        late = services.late_fee_candidates(year=today.year, month=today.month)
        return [r for rows in _earlier(today).values() for r in rows] + late
    return [r for late in _months(today, _since()).values() for r in late]


def _earlier(today: datetime.date) -> dict[tuple[int, int], list[dict]]:
    """Earlier months' fees that fell due this month, as with a due day on the 1st and 30
    days of grace: Late this month lists them although nothing posts by itself."""
    return {k: v for k, v in _months(today, None).items() if k != (today.year, today.month)}


def post_by_hand(today: datetime.date, *, actor, request=None) -> int:
    """The board's button: every fee on that list."""
    from ledger import services

    if standing.in_force(LATE_FEES) is None:
        n = services.post_late_fees(
            year=today.year, month=today.month, actor=actor, request=request
        )
        months = _earlier(today)
    else:
        n, months = 0, _months(today, _since())
    for (year, month), late in months.items():
        if late:
            only = frozenset(r["lot"].pk for r in late)
            n += services.post_late_fees(
                year=year, month=month, actor=actor, request=request, only_lots=only
            )
    return n


def _former(rows: list[dict]) -> set[int]:
    """Homes sold since: the fee would go on the former owners' account."""
    from ledger.accounts import current_account_id

    return {r["lot"].pk for r in rows if r["account_id"] != current_account_id(r["lot"].pk)}


def may_save(state, row: dict) -> bool:
    """In the transaction that saves one fee: the board didn't turn the automation off or
    change its limits (``state``; None for a person's), nor put the home on hold meanwhile."""
    from core.locks import lock
    from ledger.models_auto import CollectionHold

    if state is not None and not standing.hold(state):
        return False
    lock(CollectionHold, row["lot"].pk)
    held = collection_holds.in_force(row["lot"].pk)
    return held is None or held.account_id not in (None, row["account_id"])


def _since() -> datetime.date:
    return timezone.localdate(standing.on_since(LATE_FEES))


def run(today: datetime.date | None = None) -> int:
    """Post the late fees due now; how many."""
    from ledger import collection_auto, services
    from ledger import special_assessments as sa

    state = standing.in_force(LATE_FEES)
    if state is None:
        return 0
    today = today or timezone.localdate()
    row = state.approval
    months = _months(today, _since())
    monthly = [r for rows in months.values() for r in rows]
    special = _special(today, _since())
    late = {r["lot"].pk: r["lot"] for r in monthly + special}
    waits = collection_auto.payment_concerns(late)
    waits |= dict.fromkeys(_former(monthly + special), SOLD)
    go = set(late) - set(waits)
    if go and (problem := _problem(state.limits, len(go | _posted(today)))):
        if collection_auto.record(row, Auto.STOPPED, step=Auto.LATE_FEE, reason=problem):
            _tell_board(problem, _pages(monthly, special))
        return 0
    for lot_id, why in waits.items():
        collection_auto.record(row, Auto.HELD, lot=late[lot_id], step=Auto.LATE_FEE, reason=why)
    if not go:
        _clear(row)
        return 0
    posted = 0
    try:
        for (year, month), rows in months.items():
            take = {r["lot"].pk for r in rows} - set(waits)
            posted += services.post_late_fees(
                year=year,
                month=month,
                actor=SYSTEM,
                on=today,
                only_lots=frozenset(take),
                approval=state,
            )
        posted += sa.post_late_fees(
            actor=SYSTEM,
            on=today,
            only=frozenset(r["charge"].pk for r in special if r["lot"].pk not in waits),
            approval=state,
        )
    except ValueError:  # the month's books are closed
        reason = "the books of this month are closed"
        if collection_auto.record(row, Auto.STOPPED, step=Auto.LATE_FEE, reason=reason):
            _tell_board(reason, _pages(monthly, special))
        return 0
    if posted:
        collection_auto.record(row, Auto.SENT, step=Auto.LATE_FEE, reason=_count(posted))
    return posted


def _clear(row) -> None:
    """Nothing is left to post: an earlier stop is over (people posted or waived them)."""
    from ledger import collection_auto

    if panel()["stopped"]:
        collection_auto.record(row, Auto.CLEARED, step=Auto.LATE_FEE)


def _count(n: int) -> str:
    return f"{n} late fee{'' if n == 1 else 's'} posted"


def _pages(monthly: list[dict], special: list[dict]) -> list[str]:
    """Where a board member posts these fees: Late this month, and the page of each
    special assessment with one."""
    pages = [_url()] if monthly or not special else []
    ids = {r["charge"].installment.assessment_id for r in special}
    return pages + [_assessment(pk) for pk in sorted(ids)]


def _assessment(pk: int) -> str:
    return reverse("special_assessment_detail", args=[pk])


def _tell_board(why: str, pages: list[str]) -> None:
    from comms.notify import send_now
    from community.services import board_emails

    send_now(
        board_emails(),
        subject="Late fees were not posted",
        body=(
            f"The portal did not post this month's late fees: {why}.\n\n"
            "What to do: look into it. It tries again tomorrow, or a board member posts them:\n"
            + "".join(f"{settings.PORTAL_BASE_URL}{page}\n" for page in pages)
        ),
        board=True,
        area="Money",
    )


def _url() -> str:
    return reverse("ledger_home") + "#late-this-month"


# --- What people see ----------------------------------------------------------------------


def _steps(**which):
    return Auto.objects.filter(step=Auto.LATE_FEE, **which)


def panel(today: datetime.date | None = None) -> dict:
    """For Late this month: whether it is on, what stopped it, and why each home waits."""
    from ledger import collection_auto

    if standing.shown(LATE_FEES) is None:
        return {"on": False, "stopped": "", "waits": {}}
    today = today or timezone.localdate()
    since = today - datetime.timedelta(days=collection_auto.SAY_AGAIN)
    with system_access("automatic late fees"):
        last = _steps(lot__isnull=True).first()
        waits = dict(
            _steps(lot__isnull=False, outcome=Auto.HELD, at__date__gte=since)
            .order_by("id")
            .values_list("lot_id", "reason")
        )
    halted = (
        last is not None and last.outcome == Auto.STOPPED and timezone.localdate(last.at) >= since
    )
    return {"on": True, "stopped": last.reason if halted else "", "waits": waits}


def my_items(user) -> list:
    """A home whose fee waits for a board member, and a month that stopped."""
    from core import conflicts
    from core.my_items import Item
    from ledger import collection_auto

    if not can(user, "late_fee.post"):
        return []
    found = panel()
    if not found["stopped"] and not found["waits"]:
        return []
    out = []
    today = timezone.localdate()
    monthly = [r for late in _months(today, _since()).values() for r in late]
    special = _special(today, _since())
    if found["stopped"]:
        why = found["stopped"]
        out.append(
            Item(
                "Collections",
                "The portal did not post this month's late fees",
                f"{why[:1].upper()}{why[1:]}. Look into it, or post them yourself",
                _pages(monthly, special)[0],
                "warning",
            )
        )
    homes = {r["lot"].pk: (r["lot"], _url()) for r in monthly}
    for r in special:
        page = _assessment(r["charge"].installment.assessment_id)
        homes.setdefault(r["lot"].pk, (r["lot"], page))
    for lot_id, (lot, page) in homes.items():
        why = found["waits"].get(lot_id)
        if why and why not in collection_auto.ONLY_WAITS and not conflicts.own_matter(user, lot):
            out.append(
                Item(
                    "Collections",
                    f"Decide the late fee: {lot.label}",
                    f"The portal left it to you because {why}",
                    page,
                    "warning",
                )
            )
    return out


def recent() -> list[tuple]:
    """What it did lately, for the page of automations: no home named."""
    from ledger import collection_auto

    with system_access("automatic late fees"):
        rows = list(_steps().exclude(outcome=Auto.CLEARED)[:6])
    out = []
    for r in rows:
        if r.outcome == Auto.STOPPED:
            words = f"Not posted: {r.reason}"
        elif r.outcome == Auto.HELD:
            waits = r.reason in collection_auto.ONLY_WAITS
            words = f"One home {'waits' if waits else 'left to a person'}: {r.reason}"
        else:
            words = r.reason
        out.append((r.at, words, _url()))
    return out
