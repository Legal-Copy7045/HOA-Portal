"""Reserve plan services: the board's components and settings, the live
projection, adoption (an append-only snapshot) and the CSV export.

The arithmetic is in ledger/reserves.py (pure, unit tested). Changing the
plan and adopting it are board decisions ("reserves.manage"); the manager,
auditor and board may view it ("reserves.view"); owners see only the latest
adopted snapshot's summary ("reserves.view_summary"), never board notes.
"""

from __future__ import annotations

import csv
import datetime
import io
from dataclasses import dataclass

from django.db import transaction
from django.utils import timezone

from audit.services import record_event
from community.models import CommunityProfile
from core.lists import safe_cell
from core.policy import SYSTEM, require
from ledger import reserves
from ledger.models import (
    ReserveCategory,
    ReserveComponent,
    ReservePlanSettings,
    ReserveStudySnapshot,
)

MAX_RATE_BP = 2000  # 20%: anything above is almost certainly a typing mistake
MIN_HORIZON, MAX_HORIZON = 5, 60
MAX_LIFE = 100


class ReserveError(ValueError):
    """A reserve plan change the service refuses (shown on the form)."""


def _user(actor):
    return None if actor is SYSTEM else actor


@dataclass(frozen=True)
class Balance:
    cents: int
    as_of: datetime.date | None
    source: str  # "typed", "letters" (resale certificate figure), "books" or "none"
    # Of ``cents``, held in investments at principal (0.54.0): the books'
    # reserve balance is its cash plus its investments.
    investments_cents: int = 0


def starting_balance(plan: ReservePlanSettings | None = None) -> Balance:
    """The board's typed reserve balance (what the plan starts from while
    the books are not in use: ``plan_balance``); when none is typed, the
    "reserved for capital expenditures" figure from Letters and certificates
    (the resale certificate) is used.
    """
    plan = plan or ReservePlanSettings.get()
    if plan.starting_balance_cents is not None:
        return Balance(plan.starting_balance_cents, plan.balance_as_of, "typed")
    profile = CommunityProfile.get()
    if profile.resale_reserves_cents is not None:
        return Balance(profile.resale_reserves_cents, plan.balance_as_of, "letters")
    return Balance(0, plan.balance_as_of, "none")


def plan_balance(plan: ReservePlanSettings | None = None) -> Balance:
    """The balance the projection starts from (the plan's current balance,
    percent funded): the one money source (``ledger.money.position``, D146).
    While the books are in use, the books' reserve (``source="books"``) at
    the end of the last closed month, else today; otherwise
    ``starting_balance`` (the typed figure)."""
    from ledger import money

    pos = money.position()
    if pos.from_books:
        return Balance(pos.reserve, pos.as_of, "books", pos.funds["reserve"].investments)
    return starting_balance(plan)


def start_year(plan: ReservePlanSettings) -> int:
    """The plan's first year: the year of the balance it starts from (the
    books' today, else the typed balance's date), else this year."""
    return (plan_balance(plan).as_of or timezone.localdate()).year


def active_components():
    """The components in the plan: every reserve calculation reads these
    (an archived component is never active; the filter says so twice)."""
    return ReserveComponent.objects.filter(active=True, archived_at__isnull=True)


def listed_components():
    """The Components table: everything not archived, in the plan or not."""
    return ReserveComponent.objects.filter(archived_at__isnull=True)


def archived_components():
    return ReserveComponent.objects.filter(archived_at__isnull=False).select_related("archived_by")


def current_inputs() -> tuple[reserves.PlanInputs, Balance]:
    plan = ReservePlanSettings.get()
    balance = plan_balance(plan)
    # The plan runs from the balance's own date (a balance with no date is
    # today's): never from January of that year, which would add the months
    # already in the balance again.
    as_of = balance.as_of or timezone.localdate()
    year = as_of.year
    components = tuple(
        reserves.ComponentInput(
            name=c.name,
            cost_cents=c.replacement_cost_cents,
            useful_life=c.useful_life_years,
            remaining_life=c.remaining_life(year),
            category=c.category,
        )
        for c in active_components()
    )
    inputs = reserves.PlanInputs(
        start_year=year,
        starting_balance_cents=balance.cents,
        annual_contribution_cents=plan.annual_contribution_cents,
        inflation_bp=plan.inflation_bp,
        interest_bp=plan.interest_bp,
        horizon_years=plan.horizon_years,
        components=components,
        first_month=reserves.first_month_after(as_of),
    )
    return inputs, balance


def current_projection() -> tuple[reserves.Projection, Balance]:
    inputs, balance = current_inputs()
    return reserves.analyse(inputs), balance


def latest_snapshot() -> ReserveStudySnapshot | None:
    return ReserveStudySnapshot.objects.order_by("-adopted_on", "-id").first()


# --- Board changes ------------------------------------------------------------------------


def _check_component(fields: dict) -> dict:
    name = (fields.get("name") or "").strip()
    if not name:
        raise ReserveError("Give the component a name.")
    if fields.get("category") not in ReserveCategory.values:
        raise ReserveError("Choose a category.")
    cost = fields.get("replacement_cost_cents")
    if cost is None or cost < 0:
        raise ReserveError("Enter today's replacement cost.")
    life = fields.get("useful_life_years")
    if not life or not 1 <= life <= MAX_LIFE:
        raise ReserveError(f"Useful life must be between 1 and {MAX_LIFE} years.")
    remaining = fields.get("remaining_life_years")
    last = fields.get("last_replaced_year")
    if remaining is None and last is None:
        raise ReserveError("Enter the years left, or the year it was last replaced.")
    if remaining is not None and not 0 <= remaining <= MAX_LIFE:
        raise ReserveError(f"Years left must be between 0 and {MAX_LIFE}.")
    this_year = timezone.localdate().year
    if last is not None and not 1900 <= last <= this_year:
        raise ReserveError(f"The year last replaced must be between 1900 and {this_year}.")
    return {
        "name": name[:120],
        "category": fields["category"],
        "quantity": (fields.get("quantity") or "").strip()[:60],
        "replacement_cost_cents": cost,
        "useful_life_years": life,
        "remaining_life_years": remaining,
        # "Years left (0 = due this year)" is stated as of this calendar
        # year and ages from it (BUG-007).
        "remaining_life_as_of": this_year if remaining is not None else None,
        "last_replaced_year": last,
        "notes": (fields.get("notes") or "").strip(),
        "active": bool(fields.get("active", True)),
    }


def save_component(
    component: ReserveComponent | None = None, *, actor, request=None, **fields
) -> ReserveComponent:
    require(actor, "reserves.manage")
    if component is not None and component.archived_at is not None:
        raise ReserveError("This component is archived: restore it before changing it.")
    values = _check_component(fields)
    created = component is None
    component = component or ReserveComponent()
    for key, value in values.items():
        setattr(component, key, value)
    component.updated_by = _user(actor)
    component.updated_at = timezone.now()
    component.save()
    record_event(
        "reserves.component_saved",
        actor=_user(actor),
        request=request,
        target=component,
        metadata={
            "created": created,
            "category": component.category,
            "cost_cents": component.replacement_cost_cents,
            "active": component.active,
        },
    )
    return component


# --- Archive, restore and remove -------------------------------------------------------
# The same board decision as editing a component ("reserves.manage"); no
# security level asks for a second board member to change the plan (D111),
# so one board member does it, as with editing. Adopted snapshots keep their
# own copy of the components and are never touched (append-only).


def in_an_adopted_plan(component: ReserveComponent) -> bool:
    """Whether any adopted plan included this component.

    Snapshots copy components by value (no id), so the component's own
    history says whether it was in the plan when each snapshot was made. A
    component with no history at all (loaded outside the services) counts
    as adopted when any snapshot holds a component of its name: unsure
    means keep it.
    """
    snapshots = list(ReserveStudySnapshot.objects.only("created_at", "components"))
    if not snapshots:
        return False
    history = component.history.all()
    if not history.exists():
        return any(
            c.get("name") == component.name for snap in snapshots for c in (snap.components or [])
        )
    for snap in snapshots:
        state = (
            history.filter(history_date__lte=snap.created_at)
            .order_by("-history_date", "-history_id")
            .first()
        )
        if (
            state is not None
            and state.history_type != "-"
            and state.active
            and state.archived_at is None
        ):
            return True
    return False


def spending_count(component: ReserveComponent) -> int:
    """Spending recorded against the component: capital projects linked to it
    (their payments are its spending; D83)."""
    from operations.capital_projects import projects_for_reserve_component

    return projects_for_reserve_component(component.pk)


def removal_block(component: ReserveComponent) -> str:
    """Why the component can only be archived, or "" when it may be removed."""
    adopted = in_an_adopted_plan(component)
    spent = spending_count(component) > 0
    if adopted and spent:
        return (
            "It was part of an adopted plan and has spending recorded against it, so it can "
            "only be archived: the records that mention it stay complete."
        )
    if adopted:
        return (
            "It was part of an adopted plan, so it can only be archived: the adopted plan "
            "keeps it and its history stays with it."
        )
    if spent:
        return (
            "A capital project's spending is recorded against it, so it can only be archived: "
            "the spending keeps its link."
        )
    return ""


def _locked(component: ReserveComponent) -> ReserveComponent:
    return ReserveComponent.objects.select_for_update().get(pk=component.pk)


@transaction.atomic
def archive_component(component: ReserveComponent, *, actor, request=None) -> ReserveComponent:
    require(actor, "reserves.manage")
    component = _locked(component)
    if component.archived_at is not None:
        raise ReserveError("This component is already archived.")
    was_active = component.active
    now = timezone.now()
    component.active = False
    component.archived_at = now
    component.archived_by = _user(actor)
    component.updated_by = _user(actor)
    component.updated_at = now
    component._history_user = _user(actor)
    component.save()
    record_event(
        "reserves.component_archived",
        actor=_user(actor),
        request=request,
        target=component,
        metadata={"component_id": component.pk, "was_in_plan": was_active},
    )
    return component


@transaction.atomic
def restore_component(component: ReserveComponent, *, actor, request=None) -> ReserveComponent:
    """Back on the Components table, out of the plan: the board decides
    whether to include it again."""
    require(actor, "reserves.manage")
    component = _locked(component)
    if component.archived_at is None:
        raise ReserveError("This component is not archived.")
    now = timezone.now()
    component.active = False
    component.archived_at = None
    component.archived_by = None
    component.updated_by = _user(actor)
    component.updated_at = now
    component._history_user = _user(actor)
    component.save()
    record_event(
        "reserves.component_restored",
        actor=_user(actor),
        request=request,
        target=component,
        metadata={"component_id": component.pk},
    )
    return component


@transaction.atomic
def remove_component(component: ReserveComponent, *, actor, request=None) -> int:
    """Remove a component entered by mistake: never in an adopted plan, no
    spending. The history keeps every version and a deletion row naming who
    removed it; the audit row names the actor and the component's id only."""
    require(actor, "reserves.manage")
    component = _locked(component)
    reason = removal_block(component)
    if reason:
        raise ReserveError(reason)
    pk, category = component.pk, component.category
    component._history_user = _user(actor)
    component._remove_mistake()
    record_event(
        "reserves.component_removed",
        actor=_user(actor),
        request=request,
        metadata={"component_id": pk, "category": category},
    )
    return pk


def save_settings(
    *,
    starting_balance_cents: int | None,
    balance_as_of: datetime.date | None,
    annual_contribution_cents: int,
    inflation_bp: int,
    interest_bp: int,
    horizon_years: int,
    actor,
    request=None,
) -> ReservePlanSettings:
    require(actor, "reserves.manage")
    if annual_contribution_cents is None or annual_contribution_cents < 0:
        raise ReserveError("Enter the annual contribution (0 if none).")
    for label, value in (("Inflation", inflation_bp), ("Interest", interest_bp)):
        if value is None or not 0 <= value <= MAX_RATE_BP:
            raise ReserveError(f"{label} must be between 0% and {MAX_RATE_BP // 100}%.")
    if not horizon_years or not MIN_HORIZON <= horizon_years <= MAX_HORIZON:
        raise ReserveError(f"The plan must cover {MIN_HORIZON} to {MAX_HORIZON} years.")
    if balance_as_of and not 1900 <= balance_as_of.year <= timezone.localdate().year + 1:
        raise ReserveError("Check the balance date.")
    plan = ReservePlanSettings.get()
    plan.starting_balance_cents = starting_balance_cents
    plan.balance_as_of = balance_as_of
    plan.annual_contribution_cents = annual_contribution_cents
    plan.inflation_bp = inflation_bp
    plan.interest_bp = interest_bp
    plan.horizon_years = horizon_years
    plan.updated_by = _user(actor)
    plan.updated_at = timezone.now()
    plan.save()
    record_event(
        "reserves.settings_saved",
        actor=_user(actor),
        request=request,
        metadata={
            "annual_contribution_cents": annual_contribution_cents,
            "inflation_bp": inflation_bp,
            "interest_bp": interest_bp,
            "horizon_years": horizon_years,
        },
    )
    return plan


def set_budgeted_contribution(cents: int, *, fiscal_year: int, actor, request=None):
    """The adopted (or restated) budget's reserve contribution becomes the
    plan's annual contribution (D115): one figure, from the budget."""
    plan = ReservePlanSettings.get()
    if plan.annual_contribution_cents == cents:
        return plan
    plan.annual_contribution_cents = max(0, int(cents))
    plan.updated_by = _user(actor)
    plan.updated_at = timezone.now()
    plan.save()
    record_event(
        "reserves.contribution_from_budget",
        actor=_user(actor),
        request=request,
        metadata={"fiscal_year": fiscal_year, "annual_contribution_cents": cents},
    )
    return plan


@transaction.atomic
def adopt(*, actor, request=None) -> ReserveStudySnapshot:
    """Record the current plan as adopted by the board (append-only)."""
    require(actor, "reserves.manage")
    if actor is SYSTEM:
        raise ReserveError("A board member adopts the reserve plan.")
    result, balance = current_projection()
    inputs = result.inputs
    # D115: components are optional; a plan may only hold a minimum balance.
    snapshot = ReserveStudySnapshot.objects.create(
        adopted_on=timezone.localdate(),
        adopted_by=actor,
        start_year=inputs.start_year,
        horizon_years=inputs.horizon_years,
        starting_balance_cents=inputs.starting_balance_cents,
        balance_as_of=balance.as_of,
        annual_contribution_cents=inputs.annual_contribution_cents,
        inflation_bp=inputs.inflation_bp,
        interest_bp=inputs.interest_bp,
        fully_funded_cents=result.fully_funded_cents,
        percent_funded=result.percent_funded,
        needed_contribution_cents=result.needed_contribution_cents,
        total_expense_cents=result.total_expense_cents,
        lowest_end_cents=result.lowest_end_cents,
        lowest_year=result.lowest_year,
        first_negative_year=result.first_negative_year,
        components=[
            {
                "name": c.name,
                "category": c.category,
                "cost_cents": c.cost_cents,
                "useful_life": c.useful_life,
                "remaining_life": c.remaining_life,
            }
            for c in inputs.components
        ],
        next_items=[
            {"year": year, "name": name, "cents": cents} for year, name, cents in result.next_items
        ],
    )
    record_event(
        "reserves.adopted",
        actor=actor,
        request=request,
        target=snapshot,
        metadata={
            "components": len(inputs.components),
            "percent_funded": result.percent_funded,
            "needed_contribution_cents": result.needed_contribution_cents,
            "horizon_years": inputs.horizon_years,
        },
    )
    return snapshot


# --- Export -------------------------------------------------------------------------------

EXPORT_HEADER = [
    "Year",
    "Starting balance",
    "Contribution",
    "Interest",
    "Expenses",
    "Ending balance",
    "Below zero",
    "Items due",
]


def _dollars(cents: int) -> str:
    sign = "-" if cents < 0 else ""
    cents = abs(cents)
    return f"{sign}{cents // 100}.{cents % 100:02d}"


def export_csv(*, actor, request=None) -> bytes:
    require(actor, "reserves.view")
    result, _balance = current_projection()
    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow(EXPORT_HEADER)
    for row in result.rows:
        writer.writerow(
            [
                row.year,
                _dollars(row.begin_cents),
                _dollars(row.contribution_cents),
                _dollars(row.interest_cents),
                _dollars(row.expense_cents),
                _dollars(row.end_cents),
                "yes" if row.negative else "",
                safe_cell("; ".join(f"{name} {_dollars(cents)}" for name, cents in row.items)),
            ]
        )
    record_event(
        "reserves.exported",
        actor=_user(actor),
        request=request,
        metadata={"rows": len(result.rows), "start_year": result.inputs.start_year},
    )
    return buf.getvalue().encode()
