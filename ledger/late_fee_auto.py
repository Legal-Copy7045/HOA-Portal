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


def on() -> bool:
    return standing.in_force(LATE_FEES) is not None


def not_ready() -> str:
    """Why the board can't approve it yet, or ""."""
    from community.rules import rule
    from ledger import services

    if not settings.LEDGER_LATE_FEES_ENABLED:
        return "Late fees are switched off on this server."
    if not services.late_fee_cited():
        return (
            "Record the late fee with the board resolution that sets it, on Community settings. "
            "The Declaration provides for interest, not for a late fee."
        )
    if rule("late_fee.grace_days") is None:
        return "Record how many days after the due date a fee applies first."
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


def _late(today: datetime.date) -> dict[int, object]:
    """{lot id: home} of the fees due now: the month's and special assessments'."""
    from ledger import services
    from ledger import special_assessments as sa

    rows = [
        *services.late_fee_candidates(year=today.year, month=today.month, on=today),
        *sa.late_fee_candidates(today),
    ]
    return {r["lot"].pk: r["lot"] for r in rows}


def run(today: datetime.date | None = None) -> int:
    """Post the late fees due now; how many."""
    from ledger import collection_auto, services
    from ledger import special_assessments as sa

    state = standing.in_force(LATE_FEES)
    if state is None:
        return 0
    today = today or timezone.localdate()
    row = state.approval
    late = _late(today)
    waits = collection_auto.payment_concerns(late)
    go = set(late) - set(waits)
    if go and (problem := _problem(state.limits, len(go | _posted(today)))):
        if collection_auto.record(row, Auto.STOPPED, step=Auto.LATE_FEE, reason=problem):
            _tell_board(problem)
        return 0
    for lot_id, why in waits.items():
        collection_auto.record(row, Auto.HELD, lot=late[lot_id], step=Auto.LATE_FEE, reason=why)
    if not go:
        return 0
    skip = frozenset(waits)
    try:
        posted = services.post_late_fees(
            year=today.year, month=today.month, actor=SYSTEM, on=today, skip_lots=skip
        ) + sa.post_late_fees(actor=SYSTEM, on=today, skip_lots=skip)
    except ValueError:  # the month's books are closed
        reason = "the books of this month are closed"
        if collection_auto.record(row, Auto.STOPPED, step=Auto.LATE_FEE, reason=reason):
            _tell_board(reason)
        return 0
    if posted:
        collection_auto.record(row, Auto.SENT, step=Auto.LATE_FEE, reason=_count(posted))
    return posted


def _count(n: int) -> str:
    return f"{n} late fee{'' if n == 1 else 's'} posted"


def _tell_board(why: str) -> None:
    from comms.notify import send_now
    from community.services import board_emails

    send_now(
        board_emails(),
        subject="Late fees were not posted",
        body=(
            f"The portal did not post this month's late fees: {why}.\n\n"
            "What to do: look into it. It tries again tomorrow, or a board member posts them:\n"
            f"{settings.PORTAL_BASE_URL}{_url()}\n"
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
    if standing.shown(LATE_FEES) is None:
        return {"on": False, "stopped": "", "waits": {}}
    today = today or timezone.localdate()
    month = today.replace(day=1)
    with system_access("automatic late fees"):
        last = _steps(lot__isnull=True).first()
        waits = dict(
            _steps(lot__isnull=False, outcome=Auto.HELD, at__date__gte=month)
            .order_by("id")
            .values_list("lot_id", "reason")
        )
    halted = (
        last is not None and last.outcome == Auto.STOPPED and timezone.localdate(last.at) >= month
    )
    return {"on": True, "stopped": last.reason if halted else "", "waits": waits}


def my_items(user) -> list:
    """A home whose fee waits for a board member, and a month that stopped."""
    from core import conflicts
    from core.my_items import Item
    from ledger import services

    if not can(user, "late_fee.post"):
        return []
    found = panel()
    if not found["stopped"] and not found["waits"]:
        return []
    out = []
    if found["stopped"]:
        why = found["stopped"]
        out.append(
            Item(
                "Collections",
                "The portal did not post this month's late fees",
                f"{why[:1].upper()}{why[1:]}. Look into it, or post them yourself",
                _url(),
                "warning",
            )
        )
    today = timezone.localdate()
    for r in services.late_fee_candidates(year=today.year, month=today.month):
        why = found["waits"].get(r["lot"].pk)
        if why and not conflicts.own_matter(user, r["lot"]):
            out.append(
                Item(
                    "Collections",
                    f"Decide the late fee: {r['lot'].label}",
                    f"The portal left it to you because {why}",
                    _url(),
                    "warning",
                )
            )
    return out


def recent() -> list[tuple]:
    """What it did lately, for the page of automations: no home named."""
    with system_access("automatic late fees"):
        rows = list(_steps().all()[:6])
    out = []
    for r in rows:
        if r.outcome == Auto.STOPPED:
            words = f"Not posted: {r.reason}"
        elif r.outcome == Auto.HELD:
            words = f"One home left to a person: {r.reason}"
        else:
            words = r.reason
        out.append((r.at, words, _url()))
    return out
