"""The monthly assessment per home, effective-dated (D149).

One question, one function: what is the monthly {term} per home for a
month? ``amount_for(year, month)``. Posting, Upcoming charges, autopay, the
resale certificate, statements, the budget notice and the help page all read
it; nothing else reads rule ``dues.monthly_cents`` for an amount.

* **Schedule** (``AssessmentRate``, append-only): an amount effective from the
  1st of a month until a later row takes over, with its source and citation.
  Of two rows for the same month the later one counts.
* **Budget adoption** (``schedule_from_budget``, called by
  ``ledger.services.adopt_budget``): the adopted budget's per-home amount
  (``budget_prep.per_home``) from the budget's first month, citing the
  adoption resolution. A budget adopted after its first month has begun
  takes effect the next month (the current month may be posted already).
* **Restatement** (``schedule_from_restatement``): when a restatement
  changes what owners must pay, the change is spread over the months left
  from the restatement's effective month and scheduled from that month.
* **Community settings** (``schedule_from_rule``, called by
  ``community.services.set_rule``): a typed amount takes effect next month
  unless the board picks this month; with no amount in effect yet it starts
  this month. Once an amount is in effect it changes only by a board
  resolution (owner 2026-12-15, D-ASSESS-RESOLUTION), named with it.
* **Cancel** (``cancel``): a board member with ``community.manage_rules``
  cancels a scheduled amount before its month starts, naming the board
  resolution and a reason: a new ``AssessmentRateCancel`` row.

Months before the first row fall back to the rule's value (a community that
has never scheduled anything). Integer cents throughout.
"""

from __future__ import annotations

import datetime

from django.db import transaction
from django.utils import timezone

from audit import actions
from audit.services import record_event
from community.rules import rule_with_citation
from core.policy import SYSTEM, require
from ledger.models_dues import AssessmentRate, AssessmentRateCancel, RateSource

DUES_RULE = "dues.monthly_cents"
MANAGE = "community.manage_rules"
MAX_AMOUNT_CENTS = 10_000_000  # $100,000 a month: anything above is a typing mistake


def _spec(name: str, description: str, *fields: str) -> None:
    actions.register(actions.ActionSpec(name, description, frozenset(fields)))


_spec(
    "ledger.assessment_scheduled",
    "Monthly assessment amount scheduled",
    "rate_id",
    "amount_cents",
    "effective_month",
    "source",
    "budget_id",
)
_spec(
    "ledger.assessment_increase_over_cap_refused",
    "Monthly assessment increase above the cap refused",
    "amount_cents",
    "old_cents",
    "effective_month",
    "source",
    "cap_bp",
)
_spec(
    "ledger.assessment_schedule_cancelled",
    "Scheduled monthly assessment amount canceled",
    "rate_id",
    "amount_cents",
    "effective_month",
)


class DuesError(ValueError):
    """A scheduling step the service refuses (shown on the page)."""


def first_of(day: datetime.date) -> datetime.date:
    return day.replace(day=1)


def add_months(day: datetime.date, months: int) -> datetime.date:
    index = day.year * 12 + day.month - 1 + months
    return datetime.date(index // 12, index % 12 + 1, 1)


def this_month(on: datetime.date | None = None) -> datetime.date:
    return first_of(on or timezone.localdate())


def _live():
    # Held changes (owner 2026-12-15) apply only once the board confirms them.
    return AssessmentRate.objects.filter(cancellation__isnull=True, hold__isnull=True)


def held() -> list[dict]:
    """Changes typed without a board resolution before 0.115, held until the
    board confirms or cancels them (``AssessmentRateHold``), month order."""
    rows = AssessmentRate.objects.filter(cancellation__isnull=True, hold__isnull=False).order_by(
        "effective_month", "created_at", "id"
    )
    return [
        {
            "rate": r,
            "amount_cents": r.amount_cents,
            "month": r.effective_month,
            "source": r.get_source_display(),
            "citation": r.citation,
        }
        for r in rows
    ]


def confirm_held(
    rate: AssessmentRate,
    *,
    resolution=None,
    resolution_ref: str = "",
    actor,
    request=None,
) -> AssessmentRate:
    """The board confirms a held change with the resolution that adopted it:
    the held row is cancelled ("confirmed") and the same amount is scheduled
    for the same month with the resolution (append-only throughout). A month
    that has begun is refused: set a new amount instead."""
    require(actor, MANAGE)
    problem = resolution_problem(resolution, resolution_ref)
    if problem:
        raise DuesError(problem)
    if not hasattr(rate, "hold"):
        raise DuesError("That scheduled amount is not held.")
    with transaction.atomic():
        named = _resolution_citation("", resolution, resolution_ref)
        cancel(
            rate,
            reason=f"Confirmed by {named}: scheduled again with the resolution."[:300],
            resolution=resolution,
            resolution_ref=resolution_ref,
            actor=actor,
            request=request,
        )
        return schedule_from_rule(
            amount_cents=rate.amount_cents,
            citation=rate.citation,
            effective_month=rate.effective_month,
            resolution=resolution,
            resolution_ref=resolution_ref,
            actor=actor,
            request=request,
        )


def _live_rows() -> list[AssessmentRate]:
    """Every live schedule row, newest first, read once per page (0.56.0: My
    account asked once per upcoming month). Community-wide, the same for
    everyone; a write in the page drops it (core.request_cache)."""
    from core import request_cache

    return request_cache.remember(
        "dues.live_rows",
        lambda: list(_live().order_by("-effective_month", "-created_at", "-id")),
    )


def rate_for(year: int, month: int) -> AssessmentRate | None:
    """The schedule row in effect for the month, or None before the first."""
    month_start = datetime.date(year, month, 1)
    for row in _live_rows():
        if row.effective_month <= month_start:
            return row
    return None


def amount_with_citation(year: int, month: int) -> tuple[int | None, str]:
    """(the monthly {term} per home in effect for the month, its citation)."""
    row = rate_for(year, month)
    if row is not None:
        # 0 is "no amount" (the board cleared it on Community settings).
        return (row.amount_cents or None), row.citation
    value, citation = rule_with_citation(DUES_RULE)
    return (int(value) if value else None), citation


def amount_for(year: int, month: int) -> int | None:
    """The monthly {term} per home in effect for the month (None: not set)."""
    return amount_with_citation(year, month)[0]


def current_amount(on: datetime.date | None = None) -> int | None:
    day = on or timezone.localdate()
    return amount_for(day.year, day.month)


def current_with_citation(on: datetime.date | None = None) -> tuple[int | None, str]:
    day = on or timezone.localdate()
    return amount_with_citation(day.year, day.month)


def cap_baseline(month: datetime.date) -> int | None:
    """The amount the yearly increase cap is measured from for a change
    starting in ``month`` (BUG-002, 0.55.0 full check): the lowest monthly
    {term} in effect in the twelve months before it, so increases stacked
    within a year (100 -> 110 -> 121) are counted together. With no amount
    in those months, the amount in effect for the month itself."""
    first = first_of(month)
    amounts = [
        a
        for a in (
            amount_for(d.year, d.month) for d in (add_months(first, -k) for k in range(1, 13))
        )
        if a
    ]
    return min(amounts) if amounts else amount_for(first.year, first.month)


def amount_for_period(period: str) -> int:
    """``"YYYY-MM"`` -> the amount for that month (0 when not set)."""
    year, month = (int(x) for x in period.split("-"))
    return amount_for(year, month) or 0


def next_change(on: datetime.date | None = None) -> dict | None:
    """The first scheduled change after this month (an amount different from
    the month before), for "from January 2027" lines; None without one."""
    rows = scheduled(on)
    return next((r for r in rows if r["applies"]), None)


def scheduled(on: datetime.date | None = None) -> list[dict]:
    """Scheduled amounts that start after this month and are not cancelled,
    in month order: each row, its words, and ``applies`` (False when a later
    row for the same month replaces it)."""
    start = this_month(on)
    rows = list(
        _live()
        .filter(effective_month__gt=start)
        .select_related("budget", "resolution")
        .order_by("effective_month", "created_at", "id")
    )
    latest: dict[datetime.date, int] = {}
    for r in rows:
        latest[r.effective_month] = r.pk
    return [
        {
            "rate": r,
            "amount_cents": r.amount_cents,
            "month": r.effective_month,
            "source": r.get_source_display(),
            "citation": r.citation,
            "applies": latest[r.effective_month] == r.pk,
        }
        for r in rows
    ]


def default_effective(on: datetime.date | None = None) -> datetime.date:
    """When a typed amount starts by default: next month, so this month's
    posting keeps the amount owners were told; this month when no amount is
    in effect yet."""
    start = this_month(on)
    if current_amount(on) is None:
        return start
    return add_months(start, 1)


def _record(
    *,
    amount_cents: int,
    effective_month: datetime.date,
    source: str,
    citation: str,
    actor,
    budget=None,
    resolution=None,
    request=None,
) -> AssessmentRate:
    if not isinstance(amount_cents, int) or not 0 <= amount_cents <= MAX_AMOUNT_CENTS:
        raise DuesError("The monthly amount must be $0 to $100,000.")
    user = None if actor is SYSTEM else actor
    row = AssessmentRate.objects.create(
        amount_cents=amount_cents,
        effective_month=first_of(effective_month),
        source=source,
        budget=budget,
        resolution=resolution,
        citation=(citation or "").strip()[:200],
        created_by=user if getattr(user, "pk", None) else None,
    )
    record_event(
        "ledger.assessment_scheduled",
        actor=row.created_by,
        request=request,
        target=row,
        metadata={
            "rate_id": row.pk,
            "amount_cents": amount_cents,
            "effective_month": row.effective_month.isoformat(),
            "source": source,
            "budget_id": getattr(budget, "pk", None),
        },
    )
    return row


def refuse_over_cap(
    *,
    amount_cents: int,
    month: datetime.date,
    source: str,
    actor,
    request=None,
    budget=None,
    vote=None,
) -> None:
    """The Declaration's cap on the yearly increase (``ledger.dues_cap``,
    financial controls, 0.55.0) for a change scheduled outside budget adoption:
    a typed change on Community settings or a restated budget. Measured from
    the lowest amount of the twelve months before (``cap_baseline``). Over the
    cap a typed change is refused (audited); a restated budget goes ahead when
    the owners' approving vote is given (owner 2026-11-30, as for an adopted
    budget): it is checked like an adoption's and linked to the budget
    (append-only ``AssessmentIncreaseApproval``)."""
    from ledger import dues_cap

    cap = dues_cap.check(cap_baseline(month), amount_cents)
    if not cap.over:
        return
    if vote is not None and budget is not None and source == RateSource.RESTATED:
        problem = dues_cap.vote_problem(vote, cap)
        if not problem:
            dues_cap.record_approval(budget, vote, cap, actor=actor, request=request)
            return
        raise DuesError(problem)
    user = None if actor is SYSTEM else actor
    record_event(
        "ledger.assessment_increase_over_cap_refused",
        actor=user if getattr(user, "pk", None) else None,
        request=request,
        outcome="denied",
        metadata={
            "amount_cents": amount_cents,
            "old_cents": cap.old_cents,
            "effective_month": first_of(month).isoformat(),
            "source": source,
            "cap_bp": cap.cap_bp,
        },
    )
    if source == RateSource.RESTATED:
        raise DuesError(
            cap.message + " Choose the owners' vote approving this increase on the "
            "restatement form, or restate within the cap."
        )
    raise DuesError(
        cap.message + " An increase above the cap is adopted with a budget, once the owners' "
        "approving vote is linked on the budget page."
    )


def resolution_problem(resolution=None, resolution_ref: str = "") -> str:
    """Owner 2026-12-15: the homeowners' monthly amount changes only when the
    board adopts a resolution to change it. "" when one is named (an adopted
    resolution, or its reference typed)."""
    if resolution is not None or (resolution_ref or "").strip():
        return ""
    return (
        "The monthly amount changes only by a board resolution: choose the resolution or "
        "type its reference (Community settings, Monthly assessment per home)."
    )


def _resolution_citation(citation: str, resolution, resolution_ref: str) -> str:
    named = (
        f"Board resolution {resolution.number}"
        if resolution is not None
        else (resolution_ref or "").strip()
    )
    citation = (citation or "").strip()
    if not named or named in citation:
        return citation
    return f"{named}; {citation}" if citation else named


def _changes_amount(amount_cents: int, month: datetime.date) -> bool:
    """Whether recording ``amount_cents`` from ``month`` changes what owners
    pay: never for the very first amount (setup), nor for the same amount
    with nothing scheduled after it (a citation fixed on Community settings).
    Demo data and system steps (``SYSTEM``) are not people changing it."""
    rows = _live_rows()
    if not rows:
        return False
    later = any(r.effective_month > month for r in rows)
    return later or amount_for(month.year, month.month) != amount_cents


def schedule_from_rule(
    *,
    amount_cents: int,
    citation: str,
    effective_month: datetime.date | None = None,
    resolution=None,
    resolution_ref: str = "",
    actor,
    request=None,
) -> AssessmentRate:
    """A change typed on Community settings (or the setup wizard). Once an
    amount is in effect, only by a board resolution (owner 2026-12-15)."""
    require(actor, MANAGE)
    start = this_month()
    month = first_of(effective_month) if effective_month else default_effective()
    if month < start:
        raise DuesError("A new amount starts this month or later, never in a month gone by.")
    if actor is not SYSTEM and _changes_amount(amount_cents, month):
        problem = resolution_problem(resolution, resolution_ref)
        if problem:
            raise DuesError(problem)
    refuse_over_cap(
        amount_cents=amount_cents,
        month=month,
        source=RateSource.RULE,
        actor=actor,
        request=request,
    )
    return _record(
        amount_cents=amount_cents,
        effective_month=month,
        source=RateSource.RULE,
        citation=_resolution_citation(citation, resolution, resolution_ref),
        resolution=resolution,
        actor=actor,
        request=request,
    )


def budget_citation(budget, resolution=None, ref: str = "") -> str:
    if resolution is not None:
        return f"Budget FY{budget.fiscal_year}, resolution {resolution.number}"
    if ref:
        return f"Budget FY{budget.fiscal_year}, {ref}"
    if budget.adopted_on:
        day = budget.adopted_on
        return f"Budget FY{budget.fiscal_year}, adopted {day:%B} {day.day}, {day.year}"
    return f"Budget FY{budget.fiscal_year}"


def budget_start(budget, on: datetime.date | None = None) -> datetime.date:
    """The budget's first month, or next month when that has begun already."""
    from ledger.services import fiscal_months

    year, month = fiscal_months(budget.fiscal_year)[0]
    first = datetime.date(year, month, 1)
    start = this_month(on)
    return first if first > start else max(add_months(start, 1), first)


def budget_amount(budget) -> int:
    from ledger import budget_prep

    figures = budget_prep.per_home(budget)
    return figures["monthly_cents"] if figures["homes"] else 0


def preview_for_budget(budget) -> dict | None:
    """What adopting the draft would schedule (the budget page says so
    before the board adopts); None when it would schedule nothing."""
    amount = budget_amount(budget)
    if amount <= 0:
        return None
    start = budget_start(budget)
    now = amount_for(start.year, start.month)
    if now == amount:
        return None
    return {"amount_cents": amount, "month": start, "current_cents": now}


def schedule_from_budget(budget, *, resolution=None, actor, request=None) -> AssessmentRate | None:
    """At adoption (inside ``adopt_budget``): the budget's per-home amount
    from its first month. Nothing when the budget gives no amount or the
    amount in effect then is the same already."""
    require(actor, "budget.adopt")
    preview = preview_for_budget(budget)
    if preview is None:
        return None
    return _record(
        amount_cents=preview["amount_cents"],
        effective_month=preview["month"],
        source=RateSource.BUDGET,
        citation=budget_citation(budget, resolution),
        budget=budget,
        resolution=resolution,
        actor=actor,
        request=request,
    )


def schedule_from_restatement(
    budget,
    *,
    need_before: int,
    effective_on: datetime.date,
    resolution=None,
    resolution_ref: str = "",
    increase_vote=None,
    actor,
    request=None,
) -> AssessmentRate | None:
    """After a restatement: the change in the year's need (expenses less
    other income), spread over the homes and the months left from the
    effective month, on top of the amount in effect then, rounded up like
    budget preparation. Nothing when the need did not change. A month gone
    by is never charged again: an effective month already begun starts
    next month."""
    from ledger import budget_prep
    from ledger.services import fiscal_months

    require(actor, "budget.adopt")
    figures = budget_prep.per_home(budget)
    delta = figures["need_cents"] - need_before
    if not delta or not figures["homes"]:
        return None
    start = first_of(effective_on)
    if start <= this_month():
        start = add_months(this_month(), 1)
    keys = fiscal_months(budget.fiscal_year)
    if (start.year, start.month) not in keys:
        return None  # the budget's year is over: nothing left to charge
    months_left = len(keys) - keys.index((start.year, start.month))
    base = amount_for(start.year, start.month) or 0
    step = figures["rounding_cents"]
    shares = figures["homes"] * months_left
    if delta > 0:  # rounded up to the step, like budget preparation
        each = -(-delta // shares)  # whole cents, rounded up
        extra = -(-each // step) * step
    else:  # a smaller need lowers the amount by whole steps only
        extra = -((-delta // shares) // step * step)
    amount = base + extra
    if amount <= 0 or amount == base:
        return None
    refuse_over_cap(
        amount_cents=amount,
        month=start,
        source=RateSource.RESTATED,
        actor=actor,
        request=request,
        budget=budget,
        vote=increase_vote,
    )
    return _record(
        amount_cents=amount,
        effective_month=start,
        source=RateSource.RESTATED,
        citation=budget_citation(budget, resolution, resolution_ref),
        budget=budget,
        resolution=resolution,
        actor=actor,
        request=request,
    )


def cancel(
    rate: AssessmentRate,
    *,
    reason: str,
    resolution=None,
    resolution_ref: str = "",
    actor,
    request=None,
) -> AssessmentRateCancel:
    """Cancel a scheduled amount before its month starts: a board member,
    naming the board resolution that cancels it (owner 2026-12-15: the
    amount changes only by resolution), with a reason."""
    from core.locks import lock

    require(actor, MANAGE)
    reason = (reason or "").strip()
    if not reason:
        raise DuesError("Say why the scheduled amount is canceled.")
    problem = resolution_problem(resolution, resolution_ref)
    if problem:
        raise DuesError(problem)
    with transaction.atomic():
        lock(AssessmentRate, rate.pk)
        if AssessmentRateCancel.objects.filter(rate=rate).exists():
            raise DuesError("That scheduled amount is canceled already.")
        if rate.effective_month <= this_month():
            raise DuesError(
                "That amount has started already: set a new amount on Community settings instead."
            )
        row = AssessmentRateCancel.objects.create(
            rate=rate,
            reason=reason[:300],
            resolution=resolution,
            resolution_ref="" if resolution is not None else (resolution_ref or "").strip()[:120],
            cancelled_by=actor,
        )
        record_event(
            "ledger.assessment_schedule_cancelled",
            actor=actor,
            request=request,
            target=rate,
            metadata={
                "rate_id": rate.pk,
                "amount_cents": rate.amount_cents,
                "effective_month": rate.effective_month.isoformat(),
            },
        )
    return row
