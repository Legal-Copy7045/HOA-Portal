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
* **Restatement** (``schedule_from_restatement``): the new monthly amount a
  restatement names, from its effective month (next month once that has
  begun) and in place of later amounts in the budget's year; without one
  the amount stays and the reserve contribution takes up the change.
* **Community settings** (``schedule_from_rule``, called by
  ``community.services.set_rule``): a typed amount takes effect next month
  unless the board picks this month; with no amount in effect yet it starts
  this month. Once an amount is in effect a person's change is refused: it
  changes only by a board resolution adopting or restating a budget (owner
  2026-12-15, D-ASSESS-RESOLUTION).
* **Cancel** (``cancel``): a board member with ``community.manage_rules``
  cancels a held change (typed before 0.115) before its month starts, with
  a reason: a new ``AssessmentRateCancel`` row.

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
    "resolution_id",
    "resolution_ref",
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
    "resolution_id",
    "resolution_ref",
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
    """Changes typed without a board resolution before 0.115, held (they
    never apply) until the board cancels them (``AssessmentRateHold``),
    month order."""
    # Review BUG-004 (0.115): once its month begins a held change can no
    # longer be canceled; it lapsed, never applied.
    rows = AssessmentRate.objects.filter(
        cancellation__isnull=True, hold__isnull=False, effective_month__gt=this_month()
    ).order_by("effective_month", "created_at", "id")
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
    the month before), for "from January 2027" lines; None without one. An
    adopted budget that keeps the amount is on the schedule but no change."""
    now = current_amount(on) or 0
    return next((r for r in scheduled(on) if r["applies"] and r["amount_cents"] != now), None)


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
    resolution_ref: str = "",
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
            **_resolution_meta(resolution, resolution_ref),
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


RESTATE_WORDS = (
    "The monthly amount changes only by a board resolution adopting or restating the "
    "budget, since it changes the budget's income and reserve contribution too: use "
    "Restate budget on the adopted budget (Budgets), or adopt next year's budget."
)


def _resolution_meta(resolution, resolution_ref: str) -> dict:
    """Which board resolution a change named, for the audit log (review
    EXP-002, 0.115)."""
    return {
        "resolution_id": getattr(resolution, "pk", None),
        "resolution_ref": "" if resolution is not None else (resolution_ref or "").strip()[:120],
    }


def _resolution_citation(citation: str, resolution, resolution_ref: str) -> str:
    named = (
        f"Board resolution {resolution.number}"
        if resolution is not None
        else (resolution_ref or "").strip()
    )
    citation = (citation or "").strip()
    # Whole parts only (review BUG-005): "2026-1" is not named by "2026-14".
    if not named or named in [part.strip() for part in citation.split(";")]:
        return citation
    return f"{named}; {citation}" if citation else named


def in_setup() -> bool:
    """Setup (review BUG-104): no amount has started yet and every amount
    scheduled was typed (no budget set one), so the first amount may still be
    corrected on Community settings before it starts."""
    live = _live()
    return (
        not live.filter(effective_month__lte=this_month()).exists()
        and not live.exclude(source=RateSource.RULE).exists()
    )


def _changes_amount(amount_cents: int, month: datetime.date) -> bool:
    """Whether recording ``amount_cents`` from ``month`` changes what owners
    pay: never for the very first amount (setup), nor for the same amount
    with nothing scheduled after it (a citation fixed on Community settings).
    Demo data and system steps (``SYSTEM``) are not people changing it."""
    rows = _live_rows()
    if not rows:
        # Review BUG-003: a held amount is an amount already chosen.
        return AssessmentRate.objects.filter(cancellation__isnull=True).exists()
    if in_setup():
        return False
    later = any(r.effective_month > month and r.amount_cents != amount_cents for r in rows)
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
    """An amount typed on Community settings (or the setup wizard): the first
    amount, or the same amount (a citation fixed). Once an amount is set it
    changes only by adopting or restating a budget (owner 2026-12-15), so a
    person's typed change is refused (``RESTATE_WORDS``); system steps and
    demo data (``SYSTEM``) are not people changing it."""
    require(actor, MANAGE)
    start = this_month()
    month = first_of(effective_month) if effective_month else default_effective()
    if month < start:
        raise DuesError("A new amount starts this month or later, never in a month gone by.")
    if actor is not SYSTEM and _changes_amount(amount_cents, month):
        raise DuesError(RESTATE_WORDS)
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
        resolution_ref=resolution_ref,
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


def _first_month(budget) -> datetime.date:
    from ledger.services import fiscal_months

    return datetime.date(*fiscal_months(budget.fiscal_year)[0], 1)


def budget_start(budget, on: datetime.date | None = None) -> datetime.date:
    """The budget's first month, or next month when that has begun already."""
    first = _first_month(budget)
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
    return {
        "amount_cents": amount,
        "month": start,
        "current_cents": now,
        "posted_months": posted_from(start),
    }


def posted_from(start: datetime.date) -> list[datetime.date]:
    """Months from ``start`` on that already hold the monthly charge (posted
    ahead): a new amount from ``start`` does not change them, so the pages
    that propose or show the change say so."""
    from core.scoping import system_access
    from ledger.models import EntryKind, LedgerEntry

    with system_access("dues: months posted ahead"):
        periods = set(
            LedgerEntry.objects.filter(
                kind=EntryKind.ASSESSMENT,
                period__gte=f"{start:%Y-%m}",
                reversed_by__isnull=True,
            )
            .order_by()
            .values_list("period", flat=True)
            .distinct()
        )
    return [datetime.date(int(p[:4]), int(p[5:7]), 1) for p in sorted(periods)]


def schedule_from_budget(budget, *, resolution=None, actor, request=None) -> AssessmentRate | None:
    """At adoption (inside ``adopt_budget``): the budget's per-home amount
    from its first month, also when it keeps the amount in effect: a change to
    this year's amount afterwards never carries into the adopted year (#715).
    Nothing when the budget gives no amount, or keeps it for a year that has
    begun."""
    require(actor, "budget.adopt")
    amount, start = budget_amount(budget), budget_start(budget)
    if amount <= 0:
        return None
    if preview_for_budget(budget) is None and start != _first_month(budget):
        return None
    return _record(
        amount_cents=amount,
        effective_month=start,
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
    need_before: int = 0,
    effective_on: datetime.date,
    resolution=None,
    resolution_ref: str = "",
    increase_vote=None,
    amount_cents: int | None = None,
    actor,
    request=None,
) -> AssessmentRate | None:
    """After a restatement that names a new monthly amount (``amount_cents``,
    owner 2026-12-15: the amount changes only when the board names it; a
    restatement without one keeps it and the reserve contribution takes up
    the change): scheduled from the effective month, or next month once that
    has begun, and in place of any amount already scheduled for a later month
    of the budget's year (review BUG-101), so what owners pay matches the
    restated lines. ``need_before`` is kept for old callers."""
    from ledger.services import fiscal_months

    require(actor, "budget.adopt")
    if amount_cents is None or amount_cents <= 0:
        return None
    start = first_of(effective_on)
    if start <= this_month():
        start = add_months(this_month(), 1)
    keys = fiscal_months(budget.fiscal_year)
    if (start.year, start.month) not in keys:
        return None  # the budget's year is over: nothing left to charge
    last = datetime.date(*keys[-1], 1)
    later = sorted(
        {
            r.effective_month
            for r in _live_rows()
            if start < r.effective_month <= last and r.amount_cents != amount_cents
        }
    )
    base = amount_for(start.year, start.month) or 0
    if amount_cents == base and not later:
        return None
    refuse_over_cap(
        amount_cents=amount_cents,
        month=start,
        source=RateSource.RESTATED,
        actor=actor,
        request=request,
        budget=budget,
        vote=increase_vote,
    )
    citation = budget_citation(budget, resolution, resolution_ref)
    first = None
    for month in ([start] if amount_cents != base else []) + later:
        row = _record(
            amount_cents=amount_cents,
            effective_month=month,
            source=RateSource.RESTATED,
            citation=citation,
            budget=budget,
            resolution=resolution,
            resolution_ref=resolution_ref,
            actor=actor,
            request=request,
        )
        first = first or row
    return first


def cancel(
    rate: AssessmentRate,
    *,
    reason: str,
    resolution=None,
    resolution_ref: str = "",
    actor,
    request=None,
) -> AssessmentRateCancel:
    """Cancel a held change (typed before 0.115 without a resolution) before
    its month starts: a board member, with a reason. Cancelling it only keeps
    what the adopted budget set. Any other scheduled amount changes by
    restating the budget (owner 2026-12-15), so it is refused here."""
    from core.locks import lock

    require(actor, MANAGE)
    reason = (reason or "").strip()
    if not reason:
        raise DuesError("Say why the scheduled amount is canceled.")
    if not hasattr(rate, "hold"):
        raise DuesError(RESTATE_WORDS)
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
                **_resolution_meta(resolution, resolution_ref),
            },
        )
    return row
