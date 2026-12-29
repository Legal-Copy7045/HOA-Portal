"""Approval sources for the board agenda (D124): the small registry that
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

import datetime
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field

from django.urls import reverse
from django.utils import timezone

from core import request_cache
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
    # Why the record cannot be sent for approval now ("" when it can), e.g.
    # a budget that does not balance (0.48.0); shown on the item.
    blocked: Callable[[object], str] = field(default=lambda obj: "")
    # A hash of the figures the board is asked to approve, captured when the
    # item is sent and checked again at adoption (0.48.0, BUG-003).
    fingerprint: Callable[[object], str] = field(default=lambda obj: "")
    # The item's description (the working behind a proposed figure).
    describe: Callable[[object], str] = field(default=lambda obj: "")
    # False (0.90.0): items come onto the agenda only through their own
    # area (``propose`` or a referral), never through ``sync_sources``.
    synced: bool = True
    # 0.91.0 (D204): the private topic for one record (a refund names an
    # owner, a surplus distribution does not); None: ``private_topic``.
    topic: Callable[[object], str] | None = None
    # The outcomes the chair may set for the motion to record on the item's
    # record ([(key, label)]); empty: the adoption needs no choice.
    outcomes: Callable[[object], list] = field(default=lambda obj: [])
    # Records waiting on the board now, for the suggested agenda and "Put on
    # the board agenda" (a non-synced source); read for the board.
    waiting: Callable[[], Iterable[object]] = field(default=lambda: [])
    # The record's own approval status, shown on the item (two-person steps).
    status: Callable[[object], str] = field(default=lambda obj: "")
    # The record as this user may read it on its own page (None: not theirs).
    visible: Callable[[object, int], object | None] | None = None

    def topic_for(self, obj) -> str:
        return self.topic(obj) if self.topic is not None else self.private_topic


SOURCES: dict[str, ApprovalSource] = {}


def register(source: ApprovalSource) -> ApprovalSource:
    SOURCES[source.key] = source
    return source


def source_for(item) -> ApprovalSource | None:
    return SOURCES.get(item.source_key) if item.source_key else None


def with_the_board(source_key: str, pk: int) -> bool:
    """A record of this source is out for a board decision: a written consent
    open or on a meeting's agenda waiting for its vote (its draft is frozen)."""
    from governance.models import AgendaItem, AgendaState

    return (
        AgendaItem.objects.unscoped("is it with the board")
        .filter(
            source_key=source_key,
            source_id=pk,
            state__in=(AgendaState.SENT, AgendaState.VOTING),
        )
        .exists()
    )


def blocked_reason(item) -> str:
    source = source_for(item)
    obj = source_object(item)
    if source is None or obj is None:
        return ""
    return source.blocked(obj)


def source_object(item):
    source = source_for(item)
    if source is None or item.source_id is None:
        return None
    # A page asks several things about an item's record: read it once.
    return request_cache.remember(
        f"agenda.source:{source.key}:{item.source_id}", lambda: source.get(item.source_id)
    )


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
        f"{format_cents(s['net'])}{_budget_assessment_words(budget)}."
    )


def _budget_assessment_words(budget) -> str:
    """The proposed monthly {term} the board adopts with the budget (owner
    2026-12-15: the budget and the change to the {term} are proposed
    together): ", and sets the monthly assessment at $X per home from
    January 2027 (now $Y)", or ", and keeps ... at $Y"; "" without one."""
    from community.terms import term_text
    from ledger import dues

    if budget.status != "draft":
        return ""
    amount = dues.budget_amount(budget)
    if amount <= 0:
        return ""
    term = term_text("{term}")
    preview = dues.preview_for_budget(budget)
    if preview is None:
        return f", and keeps the monthly {term} at {format_cents(amount)} per home"
    now = dues.current_amount()
    was = f" (now {format_cents(now)})" if now is not None else ""
    # Review BUG-008 (0.115): adopted after that month has begun, it starts
    # the month after adoption (dues.budget_start).
    return (
        f", and sets the monthly {term} at {format_cents(amount)} per home from "
        f"{preview['month']:%B %Y} or the month after adoption if later{was}"
    )


def _adopt_budget(budget, resolution, actor, request, fingerprint="") -> str:
    from ledger import services as ledger

    ledger.adopt_budget(
        budget,
        actor=actor,
        request=request,
        expected_fingerprint=fingerprint,
        resolution=resolution,
        adopted_on=resolution.adopted_on if resolution else None,
    )
    budget.refresh_from_db()
    number = f", Resolution {resolution.number}" if resolution else ""
    from comms import notice_auto

    # Adopting it approved its standard notice (D-NOTICE-AUTO). Votes typed in long
    # after the meeting that adopted it are past what the portal sends by itself.
    if notice_auto.on() and notice_auto.budget_words(budget) and _next_run_takes(budget):
        return f"Adopted{number}; the portal sends the owners' notice on the next working day"
    # The owners' notice is drafted (owner 2026-12-07): email and paper go out
    # together once a board member sends it (D-ASK).
    ledger.draft_budget_notice(budget, stage="adopted", actor=actor, request=request)
    return (
        f"Adopted{number}; the owners' notice is drafted, to check and send from its page "
        "(Owner notices)"
    )


def _next_run_takes(budget) -> bool:
    """Whether the budget is still new enough on the next working day, when the
    portal's own notices go: after a weekend it may no longer be."""
    from comms import notice_auto

    today = timezone.localdate()
    run = today + datetime.timedelta(days={4: 3, 5: 2}.get(today.weekday(), 1))
    return budget.adopted_on >= run - notice_auto.BUDGET_WITHIN


def _budget_blocked(budget) -> str:
    from ledger import budget_versions

    return budget_versions.balance_problem(budget)


def _budget_notice(budget) -> str:
    """What adopting it also sends, with the estimated cost."""
    from comms import notice_auto

    return notice_auto.budget_words(budget)


def _budget_fingerprint(budget) -> str:
    from ledger import budget_versions

    return budget_versions.fingerprint(budget)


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
        blocked=lambda b: _budget_blocked(b),
        fingerprint=lambda b: _budget_fingerprint(b),
        status=lambda b: _budget_notice(b),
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


def _reserve_fingerprint(plan) -> str:
    import hashlib
    import json

    from ledger.models import ReserveComponent

    comps = list(
        ReserveComponent.objects.filter(active=True).order_by("pk").values_list("pk", "updated_at")
    )
    plan.refresh_from_db()
    data = [plan.annual_contribution_cents, str(plan.updated_at), [[p, str(u)] for p, u in comps]]
    return hashlib.sha256(json.dumps(data).encode()).hexdigest()


def _adopt_reserves(plan, resolution, actor, request, fingerprint="") -> str:
    from ledger import reserve_plan

    if fingerprint and _reserve_fingerprint(plan) != fingerprint:
        raise ValueError(
            "The reserve plan changed after the board was asked to adopt it: send it for "
            "board approval again."
        )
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
        fingerprint=_reserve_fingerprint,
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
    return f"{number} authorizes it; two board members approve it on the contract page"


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


# --- The year-end reserve process: three resolutions (0.48.0, ledger/year_end.py) ------------


def _year_end_source(step: str, label: str, blocked, on_adopted) -> ApprovalSource:
    def pending():
        from core import features
        from ledger import year_end

        if not features.enabled("reserves"):
            return []
        return year_end.pending(step)

    def get(pk):
        from ledger import year_end

        return year_end.get(pk)

    def title(prop):
        from ledger import year_end

        return year_end.title(prop)

    def motion(prop):
        from ledger import year_end

        return year_end.motion(prop)

    def describe(prop):
        from ledger import year_end

        return year_end.working_text(prop)

    return register(
        ApprovalSource(
            key=f"year_end_{step}",
            kind="reserve_plan",
            label=label,
            pending=pending,
            get=get,
            title=title,
            motion=motion,
            url=lambda prop: reverse("reserve_plan") + "#year-end",
            on_adopted=on_adopted,
            blocked=blocked,
            fingerprint=_year_end_fingerprint,
            feature="reserves",
            describe=describe,
        )
    )


def _year_end_fingerprint(prop) -> str:
    # 0.109.0: the November sweep carries its owner credit too.
    if prop.release_cents:  # 0.111.0: the release the resolution makes
        return f"{prop.pk}:{prop.amount_cents}:{prop.credit_cents}:{prop.release_cents}"
    if prop.credit_cents:
        return f"{prop.pk}:{prop.amount_cents}:{prop.credit_cents}"
    return f"{prop.pk}:{prop.amount_cents}"


def _apply(name):
    def apply(prop, resolution, actor, request, fingerprint=""):
        from ledger import year_end

        if fingerprint and fingerprint != _year_end_fingerprint(prop):
            raise ValueError("The proposal changed after the board was asked.")
        return getattr(year_end, name)(prop, resolution, actor, request)

    return apply


def _blocked(name):
    def blocked(prop):
        from ledger import year_end

        return getattr(year_end, name)(prop) if name else ""

    return blocked


_year_end_source(
    "minimum", "Reserve target and operating minimum", _blocked(""), _apply("apply_minimum")
)
_year_end_source(
    "sweep", "November sweep and owner credit", _blocked("sweep_blocked"), _apply("apply_sweep")
)
# Retired in 0.109.0 (D-NOVEMBER): kept so earlier items still read; never applies.
_year_end_source(
    "credit",
    "Owner credit of reserve (retired)",
    _blocked("credit_blocked"),
    _apply("apply_credit"),
)


# --- 0.90.0: records the live meeting's adoption updates (D195) ---------------------------------
# Never proposed automatically (``pending`` is empty): an ARC request comes
# onto the agenda when it is referred to the board meeting
# (arc.services.refer_if_short), a records disposal when a board member puts
# it on the next meeting from Records retention.


def _arc_get(pk):
    from arc.models import ArcRequest

    return ArcRequest.objects.unscoped("agenda: arc source").filter(pk=pk).first()


def _arc_item(req):
    from governance.models import AgendaItem, AgendaState

    return (
        AgendaItem.objects.unscoped("agenda: arc item")
        .filter(source_key="arc_referral", source_id=req.pk)
        .exclude(state__in=(AgendaState.WITHDRAWN, AgendaState.RECORDED, AgendaState.NOTED))
        .order_by("-pk")
        .first()
    )


def _arc_adopted(req, resolution, actor, request, outcome: str = "") -> str:
    """The board adopted a motion on an ARC request referred to it: the ARC
    outcome the motion carries, voted For by each board member who voted For
    the motion (arc.services.record_board_meeting_votes). The outcome is the
    one sent with a written consent or typed in with a meeting's votes
    (0.222.0, review G3: every way the board decides carries over), else the
    one the chair set at the live meeting, else ``outcome`` (Apply again)."""
    from django.utils import timezone

    from arc import services as arc
    from governance.models import BoardVote, LiveItemWork, VoteChoice

    item = _arc_item(req)
    work = (
        LiveItemWork.objects.filter(item=item).order_by("-updated_at", "-pk").first()
        if item is not None
        else None
    )
    from governance.agenda import latest_decision
    from governance.live_meeting import held_at
    from governance.models import DecisionPath

    decision = latest_decision(item) if item is not None else None
    chosen = (
        (decision.record_outcome if decision is not None else "")
        or (work.record_outcome if work is not None else "")
        or outcome
    )
    if decision is None or not chosen:
        raise ValueError("Choose the ARC outcome the board decided, then apply it again.")
    with_users = (
        BoardVote.objects.unscoped("arc adopted: board votes")
        .filter(decision=decision, choice=VoteChoice.APPROVE)
        .exclude(person__user__isnull=True)
        .values_list("person__user_id", flat=True)
    )
    when = timezone.localtime(held_at(decision.meeting)) if decision.meeting_id else None
    try:
        number = decision.result.executive_number or (
            resolution.number if resolution is not None else ""
        )
    except Exception:
        number = ""
    if decision.path == DecisionPath.CONSENT:
        try:
            signed = timezone.localtime(decision.result.decided_at)
        except Exception:
            signed = timezone.localtime()
        at = f"{arc.WRITTEN_CONSENT} {signed:%B} {signed.day}, {signed.year}"
    else:
        at = "Board meeting" + (f" {when:%B} {when.day}, {when.year}" if when else "")
    at += f", {number}" if number else ""
    result = arc.record_board_meeting_votes(
        req,
        outcome=chosen,
        reasons=decision.text,
        conditions=decision.text if "conditions" in chosen else "",
        at_meeting=at,
        voter_ids=list(with_users),
        actor=actor,
        request=request,
    )
    if not result and getattr(result, "applied", False):
        return f"ARC request #{req.pk} sent back to the owner"
    if not result:
        raise ValueError(
            f"Recorded on the ARC request; it needs {result.need} matching votes "
            f"({result.have} so far)."
        )
    return f"ARC decision recorded on request #{req.pk}"


def _arc_not_waiting(req) -> str:
    """Why the board can't decide this request at a meeting now, or ""."""
    from arc.services import vote_stage

    stage = vote_stage(req)
    if stage is not None and req.referred_stage == stage:
        return ""
    return "This request no longer waits for a board meeting: see its own page."


def _arc_outcomes(req) -> list:
    from arc.models import ArcState
    from arc.services import (
        APPEAL_OUTCOMES,
        FULL_APPROVALS,
        OUTCOME_ACTIONS,
        VoteStage,
        permit_gap,
        vote_stage,
    )

    if _arc_not_waiting(req):
        return []  # each would be refused when it is recorded (#568)
    labels = dict(ArcState.choices)
    # An appeal is approved or denied; anything else is refused when recorded.
    keys = list(APPEAL_OUTCOMES if vote_stage(req) == VoteStage.APPEAL else OUTCOME_ACTIONS)
    if permit_gap(req):
        # Refused when it is recorded, after the vote: never offered (#411 SIR-508).
        keys = [k for k in keys if k not in FULL_APPROVALS]
    else:  # no permit to wait for: a motion can't name another one, so this is refused too
        keys = [k for k in keys if k != ArcState.APPROVED_PENDING_PERMIT]
    return [(k, labels.get(k, k.replace("_", " ").capitalize())) for k in keys]


register(
    ApprovalSource(
        key="arc_referral",
        kind="other",
        label="ARC request referred to the board",
        pending=lambda: [],
        get=_arc_get,
        title=lambda r: f"ARC request #{r.pk}: {r.title}",
        motion=lambda r: f"Resolved, that the board decides ARC request #{r.pk}.",
        url=lambda r: reverse("arc_detail", args=[r.pk]),
        on_adopted=_arc_adopted,
        private_topic="personnel",
        synced=False,
        blocked=_arc_not_waiting,
        outcomes=_arc_outcomes,
    )
)


def _disposal_get(pk):
    from documents.models import DisposalRequest

    return DisposalRequest.objects.filter(pk=pk).first()


def _disposal_adopted(req, resolution, actor, request) -> str:
    """The board approved disposing of records past retention: the request
    moves to its own disposal step (a board member other than the proposer
    confirms it on Records retention with a fresh check, D181); nothing is
    disposed of here."""
    number = f" (Resolution {resolution.number})" if resolution else ""
    return (
        f"Approved by the board{number}; confirm disposal request #{req.pk} on Records "
        "retention (a board member other than the proposer, with a fresh check)"
    )


register(
    ApprovalSource(
        key="records_disposal",
        kind="other",
        label="Records past retention",
        pending=lambda: [],
        get=_disposal_get,
        title=lambda r: f"Dispose of records past retention (request #{r.pk})",
        motion=lambda r: (
            f"Resolved, that the board approves disposal request #{r.pk} of records past the "
            "retention schedule."
        ),
        url=lambda r: reverse("records_retention"),
        on_adopted=_disposal_adopted,
        synced=False,
    )
)


# 0.91.0 (D204): violations, invoices, disbursements, approval-rule notices
# and resale certificates (governance/record_sources.py). R2 (owner
# 2026-12-17): the previous minutes as item 2 of a board meeting.
from governance import minutes_item, record_sources  # noqa: E402,F401
