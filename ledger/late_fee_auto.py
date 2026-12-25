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

from community.rules import rule_with_citation
from core.money import format_cents
from core.policy import SYSTEM, can
from core.scoping import system_access
from ledger import bank_news, go_live
from ledger.models_auto import CollectionAutoStep as Auto
from operations import standing
from operations.standing_specs import LATE_FEES

JOB = "late_fees"
SOLD = "the home was sold, so the fee would be a former owner's"


def on() -> bool:
    return standing.in_force(LATE_FEES) is not None


def not_ready() -> str:
    """Why the board can't approve it yet, or ""."""
    from community.rules import rule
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


def _typed(first: datetime.date) -> set[tuple[int, datetime.date]]:
    """(lot id, day) of the late fees a person typed on a home's account since ``first``:
    they name no month. Those the board posted on a special assessment are not typed."""
    from ledger.models import EntryKind, LedgerEntry, SpecialAssessmentLateFee

    with system_access("automatic late fees: typed by a person"):
        typed = LedgerEntry.objects.filter(
            kind=EntryKind.LATE_FEE, period="", posted_by__isnull=False, posted_on__gte=first
        ).exclude(pk__in=SpecialAssessmentLateFee.objects.values("entry_id"))
        return set(typed.values_list("lot_id", "posted_on"))


def _months(today: datetime.date, since: datetime.date | None) -> dict[tuple[int, int], list[dict]]:
    """{(year, month): the homes late} of the fees nobody decided yet: this month's, and
    last month's that fell due this month (long grace days), since it was turned on (a
    stop), or because a bank payment sent in time failed or came back."""
    from ledger import services
    from ledger.books.close import waived_late_fee_lots
    from payments.bank_status import fell_through

    this = today.replace(day=1)
    since = min(since or this, this)
    before = (this - datetime.timedelta(days=1)).replace(day=1)
    typed = _typed(before)
    month = datetime.timedelta(days=31)

    def by_hand(r) -> bool:  # typed once this month was late and before the next one was
        return any(
            lot == r["lot"].pk and r["late_from"] <= day < r["late_from"] + month
            for lot, day in typed
        )

    out = {}
    for first in (before, this):
        waived = waived_late_fee_lots(f"{first:%Y-%m}")
        out[(first.year, first.month)] = [
            r
            for r in services.late_fee_candidates(year=first.year, month=first.month, on=today)
            if r["lot"].pk not in waived
            and not by_hand(r)
            and (
                first == this or r["late_from"] >= since or fell_through(r["entry"], r["late_from"])
            )
        ]
    return out


def _special(today: datetime.date, since: datetime.date) -> list[dict]:
    """The special assessment installments that fell late since it was turned on, whose
    fee nobody charged yet; older ones stay on the assessment's own button."""
    from ledger import special_assessments as sa

    late = [r for r in sa.late_fee_candidates(today) if r["late_from"] >= since]
    typed = _typed(since) if late else set()
    return [
        r
        for r in late
        if not any(lot == r["lot"].pk and day >= r["late_from"] for lot, day in typed)
    ]


def rows(today: datetime.date) -> list[dict]:
    """The homes on Late this month: also last month's fees the portal still looks after,
    so people can decide what it left to them."""
    from ledger import services

    if standing.shown(LATE_FEES) is None:
        late = services.late_fee_candidates(year=today.year, month=today.month)
        return _last_months(today) + late
    return [r for late in _months(today, _since()).values() for r in late]


def _last_months(today: datetime.date) -> list[dict]:
    """Last month's fees that fell due this month, as with a due day on the 1st and 30
    days of grace: Late this month lists them although nothing posts by itself."""
    before = today.replace(day=1) - datetime.timedelta(days=1)
    return _months(today, None)[(before.year, before.month)]


def post_by_hand(today: datetime.date, *, actor, request=None) -> int:
    """The board's button: every fee on that list."""
    from ledger import services

    if standing.in_force(LATE_FEES) is None:
        n = services.post_late_fees(
            year=today.year, month=today.month, actor=actor, request=request
        )
        before = today.replace(day=1) - datetime.timedelta(days=1)
        months = {(before.year, before.month): _last_months(today)}
    else:
        n, months = 0, _months(today, _since())
    for (year, month), late in months.items():
        if late:
            every = services.late_fee_candidates(year=year, month=month, on=today)
            skip = {r["lot"].pk for r in every} - {r["lot"].pk for r in late}
            n += services.post_late_fees(
                year=year, month=month, actor=actor, request=request, skip_lots=frozenset(skip)
            )
    return n


def _former(rows: list[dict]) -> set[int]:
    """Homes sold since: the fee would go on the former owners' account."""
    from ledger.accounts import current_account_id

    return {r["lot"].pk for r in rows if r["account_id"] != current_account_id(r["lot"].pk)}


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
            every = services.late_fee_candidates(year=year, month=month, on=today)
            posted += services.post_late_fees(
                year=year,
                month=month,
                actor=SYSTEM,
                on=today,
                skip_lots=frozenset({r["lot"].pk for r in every} - take),
            )
        posted += sa.post_late_fees(
            actor=SYSTEM,
            on=today,
            only=frozenset(r["charge"].pk for r in special if r["lot"].pk not in waits),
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
