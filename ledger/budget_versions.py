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
from core.policy import require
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
RESERVE_NAME = "Reserve contribution (to the reserve fund)"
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
    return hashlib.sha256(json.dumps(rows, sort_keys=True).encode()).hexdigest()


def balance_problem(budget: Budget, lines=None) -> str:
    """Why the budget cannot be adopted (0.48.0, D115): operating income less
    expenses less the reserve contribution must be zero; "" when it is."""
    from core.money import format_cents

    s = summary(budget, lines)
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
    what is left (zero when balanced), per month and for the year."""
    lines = lines if lines is not None else lines_of(budget)
    income, expense, reserve = [0] * 12, [0] * 12, [0] * 12
    for line in lines:
        target = (
            income
            if line.kind == LineKind.INCOME
            else (reserve if line.role == LineRole.RESERVE_CONTRIBUTION else expense)
        )
        for i, c in enumerate(line.monthly_cents()):
            target[i] += c
    net = [income[i] - expense[i] - reserve[i] for i in range(12)]
    return {
        "income": income,
        "expense": expense,
        "reserve": reserve,
        "net": net,
        "income_total": sum(income),
        "expense_total": sum(expense),
        "reserve_total": sum(reserve),
        "net_total": sum(net),
        "balanced": sum(net) == 0,
        "month_totals": [income[i] + expense[i] + reserve[i] for i in range(12)],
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
    _draft(line.budget)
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


def remove_line(line: BudgetLine, *, actor, request=None) -> None:
    require(actor, "budget.draft")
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


def ensure_balanced(budget: Budget, *, actor, shortfall: str = "assessment", request=None):
    """Balance to Zero when the draft does not balance yet (the demo data and
    the simulation use it before adopting, 0.48.0); None when it already did."""
    if summary(budget)["balanced"]:
        return None
    return balance_to_zero(budget, shortfall=shortfall, actor=actor, request=request)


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
    actor,
    request=None,
) -> BudgetVersion:
    """Restate an adopted budget by board resolution (D115): ``annual`` maps
    line ids to their new amount for the year. Months before the effective
    month keep their amounts; the change is spread evenly over the months
    from it on. New lines start in the effective month. A new append-only
    version records the whole budget with the resolution and reason."""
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

    need_before = budget_prep.per_home(budget)["need_cents"]
    lines = {x.pk: x for x in lines_of(budget)}
    changed = 0
    token = BUDGET_RESTATING.set(True)
    try:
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
            actor=actor,
            request=request,
        )
    except dues.DuesError as exc:  # over the assessment cap: nothing is restated
        raise BudgetError(str(exc)) from exc
    return version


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
