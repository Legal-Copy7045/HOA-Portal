"""Approval sources for the board agenda (D123): the small registry that
keeps the agenda's coupling to other areas thin.

Each source says which of its records are waiting for a board decision
(``pending``), how such a record appears on the agenda (title, a draft
motion, its page and documents), whose matter it is (``subject``, for the
own-matter abstention), whether it is always private, and what happens when
the board adopts it (``on_adopted``, the source's own adoption point,
called through that area's services). A source another area adds later
(budget restatements, the reserve minimum) registers itself with
``register()`` and is picked up by ``governance.agenda.sync_sources``.

Sources read other apps' records (reads are allowed) and write only through
those apps' services.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable
from dataclasses import dataclass, field

from django.urls import reverse

from core.money import format_cents


@dataclass(frozen=True)
class ApprovalSource:
    key: str
    kind: str  # a community.rules.BOARD_ITEM_KINDS key (open-meeting rule, labels)
    label: str
    pending: Callable[[], Iterable[object]]
    get: Callable[[int], object | None]
    title: Callable[[object], str]
    motion: Callable[[object], str]
    url: Callable[[object], str]
    # (obj, resolution or None, actor, request) -> a short note for the item
    # ("Budget adopted"). Raise ValueError (any area's error) to leave the
    # item adopted with the reason, to be applied again.
    on_adopted: Callable[..., str]
    documents: Callable[[object], list] = field(default=lambda obj: [])
    subject: Callable[[object], object | None] = field(default=lambda obj: None)
    private_topic: str = ""  # forced private (rules.EXECUTIVE_TOPICS key)
    feature: str = ""


SOURCES: dict[str, ApprovalSource] = {}


def register(source: ApprovalSource) -> ApprovalSource:
    SOURCES[source.key] = source
    return source


def source_for(item) -> ApprovalSource | None:
    return SOURCES.get(item.source_key) if item.source_key else None


def source_object(item):
    source = source_for(item)
    if source is None or item.source_id is None:
        return None
    return source.get(item.source_id)


# --- Budgets ------------------------------------------------------------------------------


def _budgets():
    from ledger.models import Budget, BudgetStatus

    return Budget.objects.filter(status=BudgetStatus.DRAFT, lines__isnull=False).distinct()


def _budget(pk):
    from ledger.models import Budget

    return Budget.objects.filter(pk=pk).first()


def _budget_motion(budget) -> str:
    from ledger import services as ledger

    s = ledger.budget_summary(budget)
    return (
        f"Resolved, that the board adopts the {budget} as proposed: income "
        f"{format_cents(s['income'])}, expenses {format_cents(s['expense'])}, net "
        f"{format_cents(s['net'])}."
    )


def _adopt_budget(budget, resolution, actor, request) -> str:
    from ledger import services as ledger

    ledger.adopt_budget(budget, actor=actor, request=request)
    budget.refresh_from_db()
    sent = ledger.send_budget_notice(budget, stage="adopted", actor=actor, request=request)
    number = f", Resolution {resolution.number}" if resolution else ""
    paper = f"; {len(sent['paper'])} need a paper copy (budget page)" if sent["paper"] else ""
    return f"Adopted{number}; owners told ({sent['emailed']} emailed{paper})"


register(
    ApprovalSource(
        key="budget",
        kind="budget",
        label="Proposed budget",
        pending=_budgets,
        get=_budget,
        title=lambda b: f"Adopt the {b}",
        motion=_budget_motion,
        url=lambda b: reverse("budget_detail", args=[b.pk]),
        on_adopted=_adopt_budget,
    )
)


# --- Reserve plan -------------------------------------------------------------------------


def _reserve_pending():
    from core import features
    from ledger import reserve_plan
    from ledger.models import ReserveComponent, ReservePlanSettings

    if not features.enabled("reserves"):
        return []
    components = ReserveComponent.objects.filter(active=True)
    if not components.exists():
        return []
    plan = ReservePlanSettings.get()
    latest = reserve_plan.latest_snapshot()
    if latest is not None:
        changed = (
            plan.updated_at > latest.created_at
            or components.filter(updated_at__gt=latest.created_at).exists()
        )
        if not changed:
            return []
    return [plan]


def _reserve_motion(plan) -> str:
    from ledger import reserve_plan

    result, _balance = reserve_plan.current_projection()
    funded = f"{result.percent_funded}% funded, " if result.percent_funded is not None else ""
    return (
        "Resolved, that the board adopts the reserve plan as now set out on the Reserve plan "
        f"page ({funded}annual contribution {format_cents(plan.annual_contribution_cents)}, "
        f"lowest projected balance {format_cents(result.lowest_end_cents)} in "
        f"{result.lowest_year})."
    )


def _adopt_reserves(plan, resolution, actor, request) -> str:
    from ledger import reserve_plan

    reserve_plan.adopt(actor=actor, request=request)
    number = f", Resolution {resolution.number}" if resolution else ""
    return f"Reserve plan adopted{number}"


def _reserve_get(pk):
    from ledger.models import ReservePlanSettings

    return ReservePlanSettings.objects.filter(pk=pk).first()


register(
    ApprovalSource(
        key="reserve_plan",
        kind="reserve_plan",
        label="Reserve plan",
        pending=_reserve_pending,
        get=_reserve_get,
        title=lambda plan: "Adopt the reserve plan",
        motion=_reserve_motion,
        url=lambda plan: reverse("reserve_plan"),
        on_adopted=_adopt_reserves,
        feature="reserves",
    )
)


# --- Contracts above the invoice two-approver limit ---------------------------------------


def _contracts():
    from operations import services as operations
    from operations.models import Contract

    return [
        c
        for c in Contract.objects.filter(state="draft").select_related("vendor")
        if operations.contract_approvals_required(c) >= 2
    ]


def _contract(pk):
    from operations.models import Contract

    return Contract.objects.filter(pk=pk).select_related("vendor").first()


def _contract_adopted(contract, resolution, actor, request) -> str:
    # The resolution authorises the contract; its two approvals stay with
    # two different board members on the contract page (dual control).
    number = f"Resolution {resolution.number}" if resolution else "The board's decision"
    return f"{number} authorises it; two board members approve it on the contract page"


register(
    ApprovalSource(
        key="contract",
        kind="contract",
        label="Contract",
        pending=_contracts,
        get=_contract,
        title=lambda c: f"Approve the contract: {c.title}",
        motion=lambda c: (
            f"Resolved, that the board approves the contract “{c.title}”, invoices of "
            f"up to {format_cents(c.amount_cap_cents)} each, from {c.starts_on:%B %-d, %Y}."
        ),
        url=lambda c: reverse("contract_detail", args=[c.pk]),
        on_adopted=_contract_adopted,
    )
)


# --- Collection referrals to counsel (always private) ---------------------------------------


def _referrals():
    from core.scoping import system_access
    from ledger.models import CollectionCase

    with system_access("agenda: collection cases ready for counsel"):
        return list(CollectionCase.objects.filter(state="final_notice"))


def _case(pk):
    from core.scoping import system_access
    from ledger.models import CollectionCase

    with system_access("agenda: collection case"):
        return CollectionCase.objects.filter(pk=pk).select_related("lot").first()


def _refer(case, resolution, actor, request) -> str:
    from ledger import services as ledger

    ledger.COLLECTION.apply(
        case,
        "refer",
        actor=actor,
        request=request,
        note="Referred to counsel by board decision (board agenda).",
    )
    return "Referred to counsel"


register(
    ApprovalSource(
        key="collection_referral",
        kind="collection_referral",
        label="Referral to counsel",
        pending=_referrals,
        get=_case,
        # Never the address: the item is private, and the title must not
        # identify the home even to someone reading over a shoulder.
        title=lambda case: f"Refer collection case {case.pk} to counsel",
        motion=lambda case: (
            f"Resolved, that the board refers collection case {case.pk} to the association's "
            "counsel for legal collection."
        ),
        url=lambda case: reverse("collection_detail", args=[case.pk]),
        on_adopted=_refer,
        subject=lambda case: case,
        private_topic="collections",
    )
)
