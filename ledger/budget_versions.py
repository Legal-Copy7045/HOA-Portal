"""Budget lines by month, Balance to Zero, versions and restatement (D115).

* A line is twelve fiscal months in integer cents: entered month by month
  (snow removal in winter) or an annual amount spread evenly (remainder in
  the last month). ``annual_cents`` is always the months' sum.
* The operating budget balances to zero: operating income less operating
  expenses less the reserve contribution (the equity contribution
  transferred to the reserve fund, shown apart). "Balance to Zero" records
  a surplus as the reserve contribution; a shortfall is raised by the
  assessment or by a special assessment line, as the board chooses.
* Drafts are edited freely (board or manager); adopting is the board's and
  keeps the figures as version 1 (append-only ``BudgetVersion``). After that
  the budget changes only by restatement: a board resolution, an effective
  date and a reason; months before the effective month keep their amounts.
"""

from __future__ import annotations

import datetime

from django.db import transaction
from django.utils import timezone

from audit.services import record_event
from core.policy import SYSTEM, require
from ledger.models import (
    BUDGET_RESTATING,
    Budget,
    BudgetLine,
    BudgetStatus,
    BudgetVersion,
    IncomeSource,
    LineKind,
    LineRole,
    VersionKind,
)
from ledger.services import LedgerError

ROLES = {LineRole.RESERVE_CONTRIBUTION}
# Owner 2026-12-15: a draft has one reserve contribution line, the rest of
# the assessment, so the budget always balances to zero (``sync_assessment``).
RESERVE_NAME = "Reserve contribution"
# The name 0.101-0.112 gave a second line beside the board's (merged by
# migration ledger 0077; kept for reading old versions).
REST_NAME = "Reserve contribution (the rest of the assessment)"
SPECIAL_NAME = "Special assessment (to balance the budget)"
MAX_LINE_CENTS = 10**11  # one billion dollars: anything bigger is a typing slip


class BudgetError(LedgerError):
    pass


def spread(annual_cents: int, count: int = 12) -> list[int]:
    """``annual_cents`` in ``count`` even parts, the cents remainder in the
    last: $5,000.00 over 12 is 416.66 x 11 and 416.74."""
    base = annual_cents // count
    months = [base] * count
    months[-1] += annual_cents - base * count
    return months


def placement(annual_cents: int | None, boxes: list[int | None]) -> dict:
    """How much of a line's year the month boxes place (the line form's
    "Left to place"): ``boxes`` are the twelve months as typed, None blank.
    ``state`` is "even" (no months: the year is spread evenly), "total" (no
    year: just the months' sum), "left", "over" or "placed"."""
    filled = [c for c in boxes if c is not None]
    placed = sum(filled)
    if not filled:
        state = "even"
    elif annual_cents is None:
        state = "total"
    elif placed < annual_cents:
        state = "left"
    elif placed > annual_cents:
        state = "over"
    else:
        state = "placed"
    left = None if annual_cents is None else annual_cents - placed
    return {"state": state, "placed": placed, "annual": annual_cents, "left": left}


def placement_text(p: dict) -> str:
    from core.money import format_cents

    if p["state"] == "even":
        return "No months entered: the year is spread evenly."
    if p["state"] == "total":
        return f"Months add up to {format_cents(p['placed'])}"
    head = f"Placed {format_cents(p['placed'])} of {format_cents(p['annual'])}"
    if p["state"] == "left":
        return f"{head} · {format_cents(p['left'])} left to place"
    if p["state"] == "over":
        return f"{head} · {format_cents(-p['left'])} over"
    return f"{head} · All placed"


def spread_rest(annual_cents: int | None, boxes: list[int | None]) -> list[int]:
    """Twelve months: the typed ones kept, the blank ones sharing what is left
    of the year evenly (``spread``: the cents remainder in the last of them)."""
    from core.money import format_cents

    if annual_cents is None:
        raise BudgetError(
            "Enter the year's amount first: Spread the rest shares what is left of it."
        )
    blanks = [i for i, c in enumerate(boxes) if c is None]
    if not blanks:
        raise BudgetError("Every month has an amount: clear the months to spread the rest over.")
    left = annual_cents - sum(c for c in boxes if c is not None)
    if left < 0:
        raise BudgetError(
            f"The months already add up to {format_cents(annual_cents - left)}, more than "
            f"the year's {format_cents(annual_cents)}."
        )
    parts = iter(spread(left, len(blanks)))
    return [next(parts) if c is None else c for c in boxes]


def clean_amounts(annual_cents, month_cents=None) -> tuple[int, list[int]]:
    """(annual, months as stored): months as entered (each 0 or more), or
    none (an even spread of the annual amount)."""
    if month_cents:
        months = [int(c) for c in month_cents]
        if len(months) != 12 or any(c < 0 or c > MAX_LINE_CENTS for c in months):
            raise BudgetError("Enter twelve monthly amounts, each zero or more.")
        return sum(months), months
    if annual_cents is None or not 0 <= int(annual_cents) <= MAX_LINE_CENTS:
        raise BudgetError("Enter the line's amount for the year (zero or more).")
    return int(annual_cents), []


def _draft(budget: Budget) -> None:
    if budget.status != BudgetStatus.DRAFT:
        raise BudgetError("An adopted budget changes only by restatement (board resolution).")
    refuse_while_with_the_board(budget)


def lock_draft(budget: Budget) -> None:
    """The budget's row lock, and its status read again under it: adding,
    changing and removing lines and adopting take turns, so no line changes
    once the budget is adopted. Inside the caller's transaction."""
    Budget.objects.select_for_update().get(pk=budget.pk)
    budget.refresh_from_db()


def _lock_line(line: BudgetLine) -> None:
    """The line read again under its budget's lock: one removed meanwhile is
    refused, never saved back."""
    lock_draft(line.budget)
    if not BudgetLine.objects.filter(pk=line.pk).exists():
        raise BudgetError("This line was removed from the budget meanwhile.")
    line.refresh_from_db()


def refuse_while_with_the_board(budget: Budget) -> None:
    """A draft the board has been asked to adopt (a written consent open or
    on a meeting's agenda) is frozen: the board adopts exactly the figures it
    was sent (0.48.0, BUG-003). Take it off the meeting's agenda or let the
    consent close to change it."""
    from governance import agenda_sources

    if agenda_sources.with_the_board("budget", budget.pk):
        raise BudgetError(
            "The board has been asked to adopt this draft: it cannot change until that "
            "decision closes or the item is taken off the meeting's agenda."
        )


def fingerprint(budget: Budget) -> str:
    """A hash of every line's figures: what the board is asked to adopt."""
    import hashlib
    import json

    rows = [{k: v for k, v in row.items() if k != "line_id"} for row in _snapshot(lines_of(budget))]
    rows.sort(key=lambda r: json.dumps(r, sort_keys=True))
    if not budget.keep_current_assessment:
        # The board's choice to lower the amount is part of what it adopts
        # (left out when ticked, so fingerprints taken before 0.101 still match).
        rows.append({"keep_current_assessment": False})
    if budget.proposed_monthly_cents is not None:
        # The proposed monthly amount is adopted with the figures (0.114).
        rows.append({"proposed_monthly_cents": budget.proposed_monthly_cents})
    if budget.paying_homes:
        rows.append({"paying_homes": budget.paying_homes})
    return hashlib.sha256(json.dumps(rows, sort_keys=True).encode()).hexdigest()


def balance_problem(budget: Budget, lines=None) -> str:
    """Why the budget cannot be adopted (0.48.0, D115): operating income less
    expenses less the reserve contribution must be zero; "" when it is."""
    from core.money import format_cents

    s = summary(budget, lines)
    if s["balanced"] and lines is None and needs_sync(budget):
        from ledger import budget_prep

        f = budget_prep.per_home(budget)
        return (
            f"The assessment income line is not what {format_cents(f['monthly_cents'])} a month "
            f"per home collects ({format_cents(f['annual_total_cents'])} a year): use Balance to "
            "Zero on the draft first; it puts the rest into the reserve contribution."
        )
    if s["balanced"]:
        return ""
    net = s["net_total"]
    words = "more" if net > 0 else "less"
    return (
        f"The budget does not balance to zero: income is {format_cents(abs(net))} {words} than "
        "operating expenses and the reserve contribution. Use Balance to Zero on the draft "
        "first."
    )


# --- Figures --------------------------------------------------------------------------------


def lines_of(budget: Budget) -> list[BudgetLine]:
    return list(budget.lines.select_related("category").order_by("kind", "role", "name", "id"))


def summary(budget: Budget, lines: list[BudgetLine] | None = None) -> dict:
    """Operating income, operating expenses, the reserve contribution and
    what is left (zero when balanced), per month and for the year. Capital
    contributions always go to the reserve fund (D-CAPRES, owner 2026-12-12):
    reserve income shown apart (``reserve_income``), never operating income."""
    lines = lines if lines is not None else lines_of(budget)
    income, expense, reserve, reserve_income = [0] * 12, [0] * 12, [0] * 12, [0] * 12
    for line in lines:
        if line.kind == LineKind.INCOME:
            target = reserve_income if line.income_source == IncomeSource.CAPITAL else income
        else:
            target = reserve if line.role == LineRole.RESERVE_CONTRIBUTION else expense
        for i, c in enumerate(line.monthly_cents()):
            target[i] += c
    net = [income[i] - expense[i] - reserve[i] for i in range(12)]
    return {
        "income": income,
        "expense": expense,
        "reserve": reserve,
        "reserve_income": reserve_income,
        "net": net,
        "income_total": sum(income),
        "expense_total": sum(expense),
        "reserve_total": sum(reserve),
        "reserve_income_total": sum(reserve_income),
        "net_total": sum(net),
        "balanced": sum(net) == 0,
        "month_totals": [
            income[i] + expense[i] + reserve[i] + reserve_income[i] for i in range(12)
        ],
    }


def reserve_contribution(fiscal_year: int) -> int | None:
    """The adopted budget's reserve contribution for the year (its latest
    version), or None without an adopted budget."""
    budget = Budget.objects.filter(fiscal_year=fiscal_year, status=BudgetStatus.ADOPTED).first()
    if budget is None:
        return None
    return summary(budget)["reserve_total"]


def monthly_operating_expense(months: list[datetime.date]) -> list[int]:
    """Budgeted operating expense (reserve contribution excluded) for each
    calendar month, from the adopted budget of its fiscal year (0 without one):
    the cash-flow forecast's floor for operating spending."""
    from ledger.books.periods import fiscal_year_of
    from ledger.services import fiscal_months

    out = []
    cache: dict[int, tuple[list, list[int]]] = {}
    for month in months:
        fy = fiscal_year_of(month)
        if fy not in cache:
            budget = Budget.objects.filter(fiscal_year=fy, status=BudgetStatus.ADOPTED).first()
            cache[fy] = (fiscal_months(fy), summary(budget)["expense"] if budget else [0] * 12)
        keys, expense = cache[fy]
        try:
            out.append(expense[keys.index((month.year, month.month))])
        except ValueError:
            out.append(0)
    return out


# --- Drafts ---------------------------------------------------------------------------------


@transaction.atomic
def save_line(
    line: BudgetLine,
    *,
    name: str | None = None,
    annual_cents: int | None = None,
    month_cents: list[int] | None = None,
    kind: str | None = None,
    category=None,
    income_source: str = "",
    actor,
    request=None,
) -> BudgetLine:
    """Change a draft line: its name, its type and category (``kind`` given;
    never a role line's), and its year (spread evenly) or months."""
    require(actor, "budget.draft")
    _lock_line(line)
    _draft(line.budget)
    if is_rest_line(line):
        # Owner 2026-12-15: one reserve contribution line, the rest of the
        # assessment: it moves with the proposed amount, never typed.
        raise BudgetError(
            "The reserve contribution is the rest of the assessment: propose the monthly "
            "amount instead, and Balance to Zero sets it."
        )
    if kind is not None and not line.role:
        if kind == LineKind.EXPENSE and category is None:
            raise BudgetError("Expense lines need an expense category.")
        if kind == LineKind.INCOME and income_source not in IncomeSource.values:
            raise BudgetError("Income lines need an income source.")
        if kind not in LineKind.values:
            raise BudgetError("Choose the line's type: income or expense.")
        line.kind = kind
        line.category = category if kind == LineKind.EXPENSE else None
        line.income_source = income_source if kind == LineKind.INCOME else ""
    if name is not None:
        if not name.strip():
            raise BudgetError("A line needs a name.")
        line.name = name.strip()[:120]
    if month_cents and annual_cents is not None and sum(month_cents) != int(annual_cents):
        from core.money import format_cents

        # Owner, 2026-11-29: both typed and different is refused, never one
        # silently winning; nothing is saved.
        raise BudgetError(
            f"The months add up to {format_cents(sum(month_cents))} but the year says "
            f"{format_cents(int(annual_cents))}: fill the rest, use Spread the rest, "
            "or clear the year."
        )
    if month_cents or annual_cents is not None:
        line.annual_cents, line.month_cents = clean_amounts(annual_cents, month_cents)
    line.save()
    record_event(
        "budget.line_changed",
        actor=actor,
        request=request,
        target=line.budget,
        metadata={
            "line_id": line.pk,
            "kind": line.kind,
            "annual_cents": line.annual_cents,
            "by_month": bool(line.month_cents),
        },
    )
    return line


@transaction.atomic
def remove_line(line: BudgetLine, *, actor, request=None) -> None:
    require(actor, "budget.draft")
    _lock_line(line)
    _draft(line.budget)
    budget, pk = line.budget, line.pk
    line.delete()
    record_event(
        "budget.line_removed", actor=actor, request=request, target=budget, metadata={"line_id": pk}
    )


def _add_to(line: BudgetLine, cents: int) -> None:
    months = line.monthly_cents()
    extra = spread(cents)
    line.month_cents = [months[i] + extra[i] for i in range(12)] if line.month_cents else []
    line.annual_cents += cents
    line.save()


def is_rest_line(line) -> bool:
    """A reserve contribution line: on a draft it is the rest of the
    assessment (owner 2026-12-15: one line, kept by ``sync_assessment``),
    never a figure the board types."""
    return line.role == LineRole.RESERVE_CONTRIBUTION


def _sync_plan(budget: Budget, lines: list[BudgetLine]) -> dict | None:
    """What ``sync_assessment`` would make the draft: the monthly amount's
    figures (``budget_prep.per_home``), the {term} income lines' target and
    the one reserve contribution (income less operating expenses, never
    below zero). None with no homes."""
    from ledger import budget_prep

    others = [x for x in lines if not is_rest_line(x)]
    figures = budget_prep.per_home(budget, lines=others)
    if not figures["homes"]:
        return None
    assess = [
        x
        for x in others
        if x.kind == LineKind.INCOME and x.income_source == IncomeSource.ASSESSMENTS
    ]
    target = figures["annual_total_cents"]
    income = sum(
        x.annual_cents
        for x in others
        if x.kind == LineKind.INCOME and x.income_source != IncomeSource.CAPITAL
    )
    income += target - sum(x.annual_cents for x in assess)
    expense = sum(x.annual_cents for x in others if x.kind == LineKind.EXPENSE)
    return {
        "figures": figures,
        "others": others,
        "assess": assess,
        "target": target,
        "remainder": max(income - expense, 0),
    }


def needs_sync(budget: Budget, lines: list[BudgetLine] | None = None) -> bool:
    """True when the draft is not yet what its monthly amount makes it (owner
    2026-12-12, 2026-12-15): the {term} income lines are not what the amount
    collects, or the reserve contribution is not one line holding the rest.
    Balance to Zero puts it right."""
    if budget.status != BudgetStatus.DRAFT:
        return False
    lines = lines_of(budget) if lines is None else list(lines)
    plan = _sync_plan(budget, lines)
    if plan is None:
        return False
    reserve = [x for x in lines if is_rest_line(x)]
    if sum(x.annual_cents for x in plan["assess"]) != plan["target"] or not plan["assess"]:
        return True
    if len(reserve) > 1 or any(x.annual_cents < 0 for x in plan["assess"]):
        return True
    have = reserve[0].annual_cents if reserve else 0
    return have != plan["remainder"] or bool(reserve and reserve[0].name != RESERVE_NAME)


def sync_assessment(budget: Budget, *, actor, request=None, lowering: bool = False) -> dict | None:
    """Make the draft balance to zero the way the board reads it (owner
    2026-12-12, 2026-12-15): the {term} income is what the monthly amount
    collects (``budget_prep.per_home``: the proposed amount, today's amount
    when kept, else the need rounded up) times the homes and twelve months,
    and ONE reserve contribution line is the rest: income less operating
    expenses, so income less expenses less the reserve contribution is zero.
    Any other reserve contribution lines are folded into it. Changing the
    proposed amount only moves that line. None with no homes; ``changed``
    False when the lines already matched. Callers check permission and the
    draft. (``lowering`` is accepted for old callers; the amount decides.)"""
    lines = lines_of(budget)
    plan = _sync_plan(budget, lines)
    if plan is None:
        return None
    figures, others, assess = plan["figures"], plan["others"], plan["assess"]
    reserve = [x for x in lines if is_rest_line(x)]
    changed = False
    first = assess[0] if assess else None
    wanted_first = plan["target"] - sum(x.annual_cents for x in assess[1:])
    if wanted_first < 0 or any(x.annual_cents < 0 for x in assess[1:]):
        # The other assessment lines collect more than the amount does, or one an
        # older release left is negative: one line holds it (never a negative income line).
        for extra in assess[1:]:
            extra.delete()
            others.remove(extra)
        assess, wanted_first, changed = assess[:1], plan["target"], True
    if first is None:
        first = BudgetLine(
            budget=budget,
            kind=LineKind.INCOME,
            name="Assessments",
            income_source=IncomeSource.ASSESSMENTS,
            annual_cents=0,
        )
        others.append(first)
    if first.annual_cents != wanted_first or first.pk is None:
        first.annual_cents, first.month_cents = wanted_first, []
        first.save()
        changed = True
    remainder = plan["remainder"]
    keep = reserve[0] if reserve else None
    for extra in reserve[1:]:
        extra.delete()
        changed = True
    if keep is None and remainder:
        keep = BudgetLine(
            budget=budget,
            kind=LineKind.EXPENSE,
            name=RESERVE_NAME,
            role=LineRole.RESERVE_CONTRIBUTION,
            annual_cents=0,
        )
    if keep is not None:
        if not remainder:
            keep.delete()
            changed = True
            keep = None
        elif (
            keep.annual_cents != remainder
            or keep.month_cents
            or keep.pk is None
            or keep.name != RESERVE_NAME
        ):
            keep.annual_cents, keep.month_cents, keep.name = remainder, [], RESERVE_NAME
            keep.save()
            changed = True
    if changed:
        _synced_event(budget, figures, remainder, actor=actor, request=request)
    return {"changed": changed, "line": keep or first, "figures": figures, "rest_cents": remainder}


def _synced_event(budget, figures, remainder, *, actor, request) -> None:
    record_event(
        "budget.reserve_synced",
        actor=None if actor is SYSTEM else actor,
        request=request,
        target=budget,
        metadata={
            "monthly_cents": figures["monthly_cents"],
            "assessment_cents": figures["annual_total_cents"],
            "reserve_rest_cents": remainder,
            "kept": figures["kept"],
        },
    )


@transaction.atomic
def balance_to_zero(budget: Budget, *, shortfall: str = "", actor, request=None) -> dict:
    """Make the operating budget net to zero (D115). Income above expenses
    becomes (or adds to) the reserve contribution line. Expenses above
    income: ``shortfall`` "assessment" raises the assessment income line
    (one is added if missing), "special" adds a special assessment line; the
    board chooses. The amount is spread evenly over the twelve months."""
    require(actor, "budget.draft")
    budget = Budget.objects.select_for_update().get(pk=budget.pk)
    _draft(budget)
    if shortfall != "special":
        # Owner 2026-12-12: the assessment line is what the monthly amount
        # collects and the reserve contribution takes the rest.
        net_before = summary(budget)["net_total"]
        synced = sync_assessment(budget, actor=actor, request=request)
        if synced is not None and synced["changed"] and summary(budget)["balanced"]:
            record_event(
                "budget.balanced",
                actor=actor,
                request=request,
                target=budget,
                metadata={"how": "reserve", "amount_cents": abs(net_before)},
            )
            return {"how": "reserve", "amount_cents": abs(net_before), "line": synced["line"]}
    lines = lines_of(budget)
    net = summary(budget, lines)["net_total"]
    if net == 0:
        raise BudgetError("The operating budget already balances to zero.")
    if net > 0:
        line = next((x for x in lines if x.role == LineRole.RESERVE_CONTRIBUTION), None)
        how = "reserve"
        if line is None:
            line = BudgetLine(
                budget=budget,
                kind=LineKind.EXPENSE,
                name=RESERVE_NAME,
                role=LineRole.RESERVE_CONTRIBUTION,
                annual_cents=0,
            )
        _add_to(line, net)
        if line.annual_cents < 0:  # never
            raise BudgetError("The reserve contribution cannot be negative.")
    else:
        need = -net
        reserve = next((x for x in lines if x.role == LineRole.RESERVE_CONTRIBUTION), None)
        if shortfall == "assessment":
            how = "assessment"
            line = next(
                (
                    x
                    for x in lines
                    if x.kind == LineKind.INCOME and x.income_source == IncomeSource.ASSESSMENTS
                ),
                None,
            )
            if line is None:
                line = BudgetLine(
                    budget=budget,
                    kind=LineKind.INCOME,
                    name="Assessments",
                    income_source=IncomeSource.ASSESSMENTS,
                    annual_cents=0,
                )
            _add_to(line, need)
        elif shortfall == "special":
            how = "special"
            line = BudgetLine(
                budget=budget,
                kind=LineKind.INCOME,
                name=SPECIAL_NAME,
                income_source=IncomeSource.SPECIAL,
                annual_cents=0,
            )
            _add_to(line, need)
        else:
            raise BudgetError(
                "Expenses are more than income: choose to raise the assessment or to add a "
                "special assessment line."
                + (" (Or lower the reserve contribution.)" if reserve else "")
            )
    record_event(
        "budget.balanced",
        actor=actor,
        request=request,
        target=budget,
        metadata={"how": how, "amount_cents": abs(net)},
    )
    return {"how": how, "amount_cents": abs(net), "line": line}


def set_keep_current(budget: Budget, keep: bool, *, actor, request=None) -> Budget:
    """The board's choice on a draft (owner 2026-12-12): keep today's monthly
    amount when the budget needs less, the difference going to the reserve
    (ticked by default), or lower the amount to the need. Board only
    (``budget.adopt``: the manager never decides); not while the draft is
    with the board for adoption."""
    require(actor, "budget.adopt")
    # One transaction: the row lock below needs one (0.101.0 review BUG-001).
    with transaction.atomic():
        given = budget
        budget = Budget.objects.select_for_update().get(pk=budget.pk)
        _draft(budget)
        keep = bool(keep)
        given.keep_current_assessment = keep
        if budget.keep_current_assessment != keep:
            Budget.objects.filter(pk=budget.pk).update(keep_current_assessment=keep)
            record_event(
                "budget.keep_assessment_set",
                actor=actor,
                request=request,
                target=budget,
                metadata={"keep": keep},
            )
            budget.refresh_from_db()
        # Only the reserve contribution moves; the budget still balances to zero.
        sync_assessment(budget, actor=actor, request=request, lowering=not keep)
        budget.refresh_from_db()
        return budget


_KEEP = object()


def set_proposed_amount(
    budget: Budget, cents: int | None, *, homes=_KEEP, actor, request=None
) -> Budget:
    """ "Propose assessment amount" (owner 2026-12-15): the monthly {term} per
    home this draft is modeled on. Everything above the operating costs is
    the reserve contribution (one line), so the draft still balances to zero;
    sending the draft for board approval proposes this amount with it, and
    adopting it schedules it (``dues.schedule_from_budget``). ``None`` clears
    it (today's amount when it covers the costs, else the need). Whoever
    drafts the budget proposes (``budget.draft``); only the board adopts. Not
    below what the operating costs need, nor while the draft is with the
    board. ``homes``: the homes expected to pay (owner 2026-12-15; ``None``
    every home), left as it is when not given."""
    from core.money import format_cents
    from ledger import budget_prep, dues

    require(actor, "budget.draft")
    with transaction.atomic():
        given = budget
        budget = Budget.objects.select_for_update().get(pk=budget.pk)
        _draft(budget)
        homes_before = budget.paying_homes
        if homes is not _KEEP:
            homes = _paying_homes(homes)
            if homes != budget.paying_homes:
                Budget.objects.filter(pk=budget.pk).update(paying_homes=homes)
                budget.refresh_from_db()
        if cents is not None:
            cents = int(cents)
            if cents <= 0:
                raise BudgetError("Propose an amount above $0.00, or leave it blank.")
            if cents > dues.MAX_AMOUNT_CENTS:
                raise BudgetError("That amount is too large: check the number.")
            figures = budget_prep.per_home(budget, proposed=cents)
            if figures["homes"] and cents < figures["needed_monthly_cents"]:
                raise BudgetError(
                    f"The operating costs need at least "
                    f"{format_cents(figures['needed_monthly_cents'])} a month per home: propose "
                    "that or more (everything above it is the reserve contribution)."
                )
        if cents is None and not budget.keep_current_assessment:
            # Review BUG-007 (0.115): the keep box is gone from the page, so a
            # blank proposal always means today's amount (when it covers the
            # costs), as the page says.
            Budget.objects.filter(pk=budget.pk).update(keep_current_assessment=True)
            budget.refresh_from_db()
        if budget.proposed_monthly_cents != cents or budget.paying_homes != homes_before:
            before = budget.proposed_monthly_cents
            Budget.objects.filter(pk=budget.pk).update(proposed_monthly_cents=cents)
            record_event(
                "budget.assessment_proposed",
                actor=actor,
                request=request,
                target=budget,
                metadata={
                    "amount_cents": cents,
                    "before_cents": before,
                    "paying_homes": budget.paying_homes,
                    "homes_before": homes_before,
                },
            )
            budget.refresh_from_db()
        given.proposed_monthly_cents = budget.proposed_monthly_cents
        given.paying_homes = budget.paying_homes
        sync_assessment(budget, actor=actor, request=request)
        budget.refresh_from_db()
        return budget


def _paying_homes(homes) -> int | None:
    """The homes expected to pay, checked: 1 to every home; every home (or
    none given) is stored as None."""
    from ledger import budget_prep

    if homes in (None, ""):
        return None
    homes = int(homes)
    every = budget_prep.homes()
    if not 0 < homes <= every:
        raise BudgetError(f"Homes expected to pay: 1 to {every}.")
    return None if homes == every else homes


def ensure_balanced(budget: Budget, *, actor, shortfall: str = "assessment", request=None):
    """Balance to Zero when the draft does not balance yet (the demo data and
    the simulation use it before adopting, 0.48.0); None when it already did."""
    if summary(budget)["balanced"] and not needs_sync(budget):
        return None
    result = None
    if not summary(budget)["balanced"]:
        result = balance_to_zero(budget, shortfall=shortfall, actor=actor, request=request)
    if needs_sync(budget):
        # Owner 2026-12-12: today's amount kept, the rest to the reserve.
        result = balance_to_zero(budget, shortfall=shortfall, actor=actor, request=request)
    return result


# --- Versions -------------------------------------------------------------------------------


def _snapshot(lines: list[BudgetLine]) -> list[dict]:
    return [
        {
            "line_id": x.pk,
            "kind": x.kind,
            "name": x.name,
            "category_id": x.category_id,
            "income_source": x.income_source,
            "role": x.role,
            "months": x.monthly_cents(),
            "annual_cents": x.annual_cents,
        }
        for x in lines
    ]


def _version(budget, kind, *, actor, effective_on, resolution=None, ref="", reason=""):
    lines = lines_of(budget)
    s = summary(budget, lines)
    number = (budget.versions.order_by("-number").values_list("number", flat=True).first() or 0) + 1
    return BudgetVersion.objects.create(
        budget=budget,
        number=number,
        kind=kind,
        lines=_snapshot(lines),
        income_cents=s["income_total"],
        expense_cents=s["expense_total"],
        reserve_cents=s["reserve_total"],
        resolution=resolution,
        resolution_ref=ref,
        effective_on=effective_on,
        reason=reason,
        recorded_by=actor,
    )


def record_adopted(budget: Budget, *, actor, request=None) -> BudgetVersion:
    """Version 1, at adoption; the reserve contribution goes to the reserve plan."""
    version = _version(budget, VersionKind.ADOPTED, actor=actor, effective_on=budget.adopted_on)
    _to_reserve_plan(budget, version, actor=actor, request=request)
    return version


def _to_reserve_plan(budget, version, *, actor, request) -> None:
    """Only the budget of the fiscal year in progress feeds the plan (0.48.0,
    BUG-013): next year's, adopted in the autumn, takes over when that year
    starts (``sync_reserve_plan``, daily); an old year's restatement never."""
    if not any(x["role"] for x in version.lines):
        return
    from ledger import reserve_plan
    from ledger.books.periods import fiscal_year_of

    if budget.fiscal_year != fiscal_year_of(timezone.localdate()):
        return

    reserve_plan.set_budgeted_contribution(
        version.reserve_cents, fiscal_year=budget.fiscal_year, actor=actor, request=request
    )


def sync_reserve_plan() -> bool:
    """Daily: the adopted budget of the year in progress gives the reserve
    plan its annual contribution (once a new fiscal year starts)."""
    from core.policy import SYSTEM
    from ledger import reserve_plan
    from ledger.books.periods import fiscal_year_of

    fy = fiscal_year_of(timezone.localdate())
    budget = Budget.objects.filter(fiscal_year=fy, status=BudgetStatus.ADOPTED).first()
    if budget is None or not budget.lines.filter(role=LineRole.RESERVE_CONTRIBUTION).exists():
        return False
    before = reserve_plan.ReservePlanSettings.get().annual_contribution_cents
    cents = summary(budget)["reserve_total"]
    reserve_plan.set_budgeted_contribution(cents, fiscal_year=fy, actor=SYSTEM)
    return before != cents


def latest_version(budget: Budget) -> BudgetVersion | None:
    return budget.versions.order_by("-number").first()


def _effective_index(budget: Budget, effective_on: datetime.date) -> int:
    from ledger.services import fiscal_months

    keys = fiscal_months(budget.fiscal_year)
    try:
        return keys.index((effective_on.year, effective_on.month))
    except ValueError as exc:
        raise BudgetError("The effective date must be in the budget's fiscal year.") from exc


@transaction.atomic
def restate(
    budget: Budget,
    *,
    annual: dict[int, int],
    new_lines: list[dict] = (),
    resolution=None,
    resolution_ref: str = "",
    effective_on: datetime.date,
    reason: str,
    increase_vote=None,
    monthly_cents: int | None = None,
    line_months: dict[int, list[int]] | None = None,
    homes=_KEEP,
    actor,
    request=None,
) -> BudgetVersion:
    """Restate an adopted budget by board resolution (D115): ``annual`` maps
    line ids to their new amount for the year. Months before the effective
    month keep their amounts; the change is spread evenly over the months
    from it on. New lines start in the effective month. A new append-only
    version records the whole budget with the resolution and reason.

    ``monthly_cents`` (owner 2026-12-15: the homeowners' monthly amount
    changes only by restating the budget, since it changes the budget's
    figures too): the new monthly {term} per home from the first month it can
    be charged (the effective month, or next month once that has begun). The
    {term} income from that month is what the amount collects, and the
    reserve contribution takes up the difference so the budget still
    balances; the amount is scheduled with the restatement's resolution.

    ``line_months`` (owner 2026-12-15: restating opens the lines as the draft
    editor does): a line's twelve months as edited. Months that have begun
    are locked as budget (owner chose 2026-12-15, accounting practice: past
    months keep what the board budgeted, never actuals), and so are months
    before the effective month. ``homes``: the homes expected to pay."""
    require(actor, "budget.adopt")
    budget = Budget.objects.select_for_update().get(pk=budget.pk)
    if budget.status != BudgetStatus.ADOPTED:
        raise BudgetError("Only an adopted budget is restated; edit the draft instead.")
    ref = (resolution_ref or "").strip()[:120]
    if resolution is None and not ref:
        raise BudgetError("A restatement needs the board resolution: choose it or type it.")
    if not (reason or "").strip():
        raise BudgetError("Say why the budget is restated.")
    start = _effective_index(budget, effective_on)
    from ledger import budget_prep, dues

    if dues.first_of(effective_on) <= dues.this_month():
        raise BudgetError(
            "Months that have begun are locked as budgeted: the restatement takes effect "
            "next month or later."
        )
    homes_changed = False
    if homes is not _KEEP:
        homes = _paying_homes(homes)
        if homes != budget.paying_homes:
            Budget.objects.filter(pk=budget.pk).update(paying_homes=homes)
            budget.refresh_from_db()
            homes_changed = True

    need_before = budget_prep.per_home(budget)["need_cents"]
    lines = {x.pk: x for x in lines_of(budget)}
    changed = 0
    token = BUDGET_RESTATING.set(True)
    try:
        for line_id, months in (line_months or {}).items():
            line = lines.get(int(line_id))
            if line is None:
                raise BudgetError("That line is not in this budget.")
            if is_rest_line(line) or (
                line.kind == LineKind.INCOME and line.income_source == IncomeSource.ASSESSMENTS
            ):
                raise BudgetError(
                    "The assessment income and the reserve contribution follow the monthly "
                    "amount: they are not typed."
                )
            months = [int(c) for c in months]
            old = line.monthly_cents()
            if len(months) != 12 or any(c < 0 for c in months):
                raise BudgetError(f"{line.name}: enter twelve months of zero or more.")
            if months[:start] != old[:start]:
                raise BudgetError(
                    f"{line.name}: months before the effective month are locked as budgeted."
                )
            if months == old:
                continue
            line.month_cents, line.annual_cents = months, sum(months)
            line.save()
            changed += 1
        for line_id, new_total in annual.items():
            line = lines.get(int(line_id))
            if line is None:
                raise BudgetError("That line is not in this budget.")
            new_total = int(new_total)
            if new_total == line.annual_cents:
                continue
            months = _restated_months(line.monthly_cents(), new_total, start)
            line.month_cents, line.annual_cents = months, sum(months)
            line.save()
            changed += 1
        for spec in new_lines or ():
            cents = int(spec["annual_cents"])
            if cents <= 0 or not str(spec.get("name", "")).strip():
                raise BudgetError("A new line needs a name and an amount.")
            kind = spec.get("kind")
            if kind not in LineKind.values:
                raise BudgetError("Choose the new line's type: income or expense.")
            if kind == LineKind.EXPENSE and spec.get("category") is None and not spec.get("role"):
                raise BudgetError("Expense lines need an expense category.")
            if kind == LineKind.INCOME and spec.get("income_source") not in IncomeSource.values:
                raise BudgetError("Income lines need an income source.")
            if kind == LineKind.INCOME:
                spec = {**spec, "category": None}
            else:
                spec = {**spec, "income_source": ""}
            months = _restated_months([0] * 12, cents, start)
            BudgetLine.objects.create(
                budget=budget,
                kind=spec["kind"],
                name=str(spec["name"]).strip()[:120],
                category=spec.get("category"),
                income_source=spec.get("income_source", ""),
                role=spec.get("role", ""),
                month_cents=months,
                annual_cents=sum(months),
            )
            changed += 1
        if monthly_cents is None and homes_changed:
            monthly_cents = dues.amount_for(effective_on.year, effective_on.month)
        if monthly_cents is not None:
            assess_ids = {
                x.pk
                for x in lines.values()
                if x.kind == LineKind.INCOME and x.income_source == IncomeSource.ASSESSMENTS
            }
            if any(int(k) in assess_ids for k in annual):
                # Review BUG-106: one way to restate the assessment at a time.
                raise BudgetError(
                    "Give the new monthly amount or a new assessment income for the year, "
                    "not both: the monthly amount sets the assessment income."
                )
            changed += _restate_amount(budget, int(monthly_cents), effective_on) + homes_changed
        elif changed:
            # Owner 2026-12-15: the amount changes only when the board names
            # it; the reserve contribution is the rest, so it takes up any
            # change in the costs from the effective month.
            _rebalance_reserve(budget, start, None)
    finally:
        BUDGET_RESTATING.reset(token)
    if not changed:
        raise BudgetError("Nothing changed: enter the new amounts.")
    problem = balance_problem(budget)
    if problem:  # 0.48.0: a restated budget balances to zero too
        raise BudgetError(
            problem.replace("Use Balance to Zero on the draft first.", "")
            + "Restate the lines so it balances (for example the reserve contribution)."
        )
    version = _version(
        budget,
        VersionKind.RESTATED,
        actor=actor,
        effective_on=effective_on,
        resolution=resolution,
        ref=ref,
        reason=reason.strip(),
    )
    record_event(
        "budget.restated",
        actor=actor,
        request=request,
        target=budget,
        metadata={
            "fiscal_year": budget.fiscal_year,
            "version": version.number,
            "lines": changed,
            "effective_on": effective_on.isoformat(),
        },
    )
    _to_reserve_plan(budget, version, actor=actor, request=request)
    # A changed need changes the monthly {term} from the effective month (D149).
    try:
        dues.schedule_from_restatement(
            budget,
            need_before=need_before,
            effective_on=effective_on,
            resolution=resolution,
            resolution_ref=ref,
            increase_vote=increase_vote,
            amount_cents=monthly_cents,
            actor=actor,
            request=request,
        )
    except dues.DuesError as exc:  # over the assessment cap: nothing is restated
        raise BudgetError(str(exc)) from exc
    return version


def _restate_amount(budget: Budget, monthly_cents: int, effective_on: datetime.date) -> int:
    """Set the {term} income from the first month the new amount is charged
    to what it collects, and move the reserve contribution by the difference
    (owner 2026-12-15). Returns how many lines changed."""
    from ledger import budget_prep, dues
    from ledger.services import fiscal_months

    if not 0 < monthly_cents <= dues.MAX_AMOUNT_CENTS:
        raise BudgetError("Enter the new monthly amount per home, above $0.00.")
    count = budget_prep.paying_homes(budget)
    if not count:
        raise BudgetError("There are no homes to charge.")
    first = dues.first_of(effective_on)
    if first <= dues.this_month():
        first = dues.add_months(dues.this_month(), 1)
    keys = fiscal_months(budget.fiscal_year)
    if (first.year, first.month) not in keys:
        raise BudgetError(
            "The budget's year is over for the monthly amount: it changes with next year's budget."
        )
    start = keys.index((first.year, first.month))
    lines = lines_of(budget)
    assess = [
        x
        for x in lines
        if x.kind == LineKind.INCOME and x.income_source == IncomeSource.ASSESSMENTS
    ]
    changed = 0
    head = assess[0] if assess else None
    if head is None:
        head = BudgetLine(
            budget=budget,
            kind=LineKind.INCOME,
            name="Assessments",
            income_source=IncomeSource.ASSESSMENTS,
            annual_cents=0,
        )
        lines.append(head)
    for line in [head, *assess[1:]]:
        months = line.monthly_cents()
        tail = [monthly_cents * count if line is head else 0] * (12 - start)
        if months[start:] != tail or line.pk is None:
            line.month_cents = months[:start] + tail
            line.annual_cents = sum(line.month_cents)
            line.save()
            changed += 1
    return changed + _rebalance_reserve(budget, start, monthly_cents)


def _rebalance_reserve(budget: Budget, start: int, monthly_cents: int | None) -> int:
    """Move the reserve contribution line, from month index ``start``, by
    what the budget is out of balance: it is the rest of the {term} (owner
    2026-12-15). Refused when it would go below zero. Returns 1 when it
    changed."""
    from core.money import format_cents
    from ledger import budget_prep, dues

    lines = lines_of(budget)
    net = summary(budget, lines)["net_total"]
    if not net:
        return 0
    reserve = next((x for x in lines if is_rest_line(x)), None)
    if reserve is None:
        reserve = BudgetLine(
            budget=budget,
            kind=LineKind.EXPENSE,
            name=RESERVE_NAME,
            role=LineRole.RESERVE_CONTRIBUTION,
            annual_cents=0,
        )
    months = reserve.monthly_cents()
    try:
        months = _restated_months(months, sum(months) + net, start)
    except BudgetError:
        months = None
    if months is None or any(c < 0 for c in months[start:]):
        need = budget_prep.per_home(budget)["needed_monthly_cents"]
        amount = monthly_cents if monthly_cents is not None else dues.current_amount() or 0
        raise BudgetError(
            f"{format_cents(amount)} a month per home does not cover the operating "
            f"costs (about {format_cents(need)} is needed): restate a higher monthly amount "
            "or lower the expenses."
        )
    reserve.month_cents, reserve.annual_cents = months, sum(months)
    reserve.save()
    return 1


def _restated_months(months: list[int], new_total: int, start: int) -> list[int]:
    kept = sum(months[:start])
    rest = new_total - kept
    if new_total < 0 or rest < 0:
        raise BudgetError(
            "The new amount is less than the months before the effective date already "
            "budget; choose an earlier effective date."
        )
    n = 12 - start
    base = rest // n
    tail = [base] * n
    tail[-1] += rest - base * n
    return months[:start] + tail


def compare(a: BudgetVersion, b: BudgetVersion) -> list[dict]:
    """Line by line: the annual amount in each version and the change."""

    def key(x):
        return x.get("line_id") or (x["kind"], x["name"])

    left = {key(x): x for x in a.lines}
    right = {key(x): x for x in b.lines}
    rows = []
    for k in list(left) + [k for k in right if k not in left]:
        x, y = left.get(k), right.get(k)
        before = x["annual_cents"] if x else 0
        after = y["annual_cents"] if y else 0
        rows.append(
            {
                "name": (y or x)["name"],
                "kind": (y or x)["kind"],
                # A line added (or gone) in the later version (owner,
                # 2026-11-30: lines added by a restatement).
                "added": x is None,
                "removed": y is None,
                "before": before,
                "after": after,
                "change": after - before,
                "months_before": x["months"] if x else [0] * 12,
                "months_after": y["months"] if y else [0] * 12,
            }
        )
    return rows


def parse_months(post, prefix: str) -> list[int] | None:
    """Twelve month amounts from a form (``<prefix>1`` .. ``<prefix>12``,
    dollars), or None when all are blank."""
    boxes = parse_month_boxes(post, prefix)
    if all(c is None for c in boxes):
        return None
    return [c or 0 for c in boxes]


def parse_month_boxes(post, prefix: str) -> list[int | None]:
    """The twelve month boxes as typed: cents, or None for a blank box."""
    from core.money import parse_cents

    raw = [(post.get(f"{prefix}{i}") or "").strip() for i in range(1, 13)]
    try:
        return [parse_cents(v) if v else None for v in raw]
    except ValueError as exc:
        raise BudgetError("Check the monthly amounts.") from exc


def today() -> datetime.date:
    return timezone.localdate()
