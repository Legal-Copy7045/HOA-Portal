"""Capital projects (D83, optional feature "capital_projects").

A project has a budget, its funding (reserve fund, operating, a special
assessment or a mix) and a state:

    planned -> approved -> in_progress -> completed
    (planned, approved or in_progress) -> cancelled

Approval is a board decision citing the board resolution; at or above rule
``capital.second_approval_cents`` two different board members approve (the
number is fixed when approval is first asked). The manager keeps the record:
details, links to existing contracts, vendors, invoices and work orders,
progress, photos and permits. Once approved the budget changes only by
change orders (append-only, positive or negative, with a reason), each
approved by a board member other than the one who proposed it, two at or
above the same threshold.

Figures: budget (original plus approved change orders), committed (what
the linked contracts and vendors are committed to for this project, typed
when linking) and spent (payments on the linked invoices). Owners see only
the projects the board shows them: title, status, budget and spent.

``spend_by_project`` gives each project's fund and the invoices it paid,
for capital spending by project and fund; the books' statements do not show
it yet (their figures are by account and fund, 0.40.0).
"""

from __future__ import annotations

import datetime
import hashlib

from django.db import IntegrityError, transaction
from django.db.models import Sum
from django.utils import timezone

from audit import actions as audit_actions
from audit.services import record_event
from community.rules import rule
from core.policy import can, require
from operations.models import Contract, Invoice, InvoicePayment, Vendor, WorkOrder
from operations.models_options import (
    CapitalProject,
    CapitalProjectApproval,
    CapitalProjectEvent,
    CapitalProjectLink,
    ChangeOrder,
    ChangeOrderDecision,
    Funding,
    LinkKind,
    ProjectState,
)

FEATURE = "capital_projects"
FILE_LABEL = "Project file"

for _name, _text, _fields in (
    ("capital.created", "Capital project created", ("project_id", "budget_cents", "funding")),
    ("capital.updated", "Capital project details changed", ("project_id",)),
    ("capital.approval_asked", "Capital project sent for approval", ("project_id", "required")),
    ("capital.approved", "Capital project approval given", ("project_id", "approvals", "required")),
    ("capital.state_changed", "Capital project status changed", ("project_id", "from", "to")),
    (
        "capital.change_order_proposed",
        "Change order proposed",
        ("project_id", "amount_cents", "required"),
    ),
    ("capital.change_order_decided", "Change order decided", ("change_order_id", "decision")),
    ("capital.linked", "Record linked to a capital project", ("project_id", "kind")),
    ("capital.unlinked", "Record unlinked from a capital project", ("project_id", "kind")),
):
    audit_actions.register(audit_actions.ActionSpec(_name, _text, frozenset(_fields)))


class ProjectError(ValueError):
    """A refusal the page shows."""


# --- The special assessment that funds it (D75) -------------------------------------------


def special_assessment_label(project: CapitalProject) -> str:
    """The special assessment funding the project: the levy record (its
    title and number) when linked, else the reference the board typed."""
    sa = project.special_assessment
    if sa is not None:
        return f"Special assessment #{sa.pk}: {sa.title}"
    return project.special_assessment_ref


def special_assessment_url(project: CapitalProject, user) -> str | None:
    """The linked levy's page, for someone who may open it (feature on)."""
    from django.urls import reverse

    from core import features

    if project.special_assessment_id is None or not features.enabled("special_assessments"):
        return None
    if not can(user, "special_assessment.view"):
        return None
    return reverse("special_assessment_detail", args=[project.special_assessment_id])


# --- Reading -------------------------------------------------------------------------------


def _threshold() -> int:
    return rule("capital.second_approval_cents") or 0


def rule_amount(cents: int) -> int | None:
    """The amount the approval rules weigh, None while no threshold is set."""
    return abs(cents) if _threshold() else None


def projects_for_reserve_component(component_id: int) -> int:
    """How many capital projects (any state) are linked to a reserve
    component: the reserve plan keeps such a component (archive, never
    remove)."""
    return CapitalProject.objects.filter(reserve_component_id=component_id).count()


RULE = "capital.approve"  # approval rules (D181, core.approval_rules)
CHANGE_RULE = "capital.change_order"
OPEN_FOR_CHANGES = (ProjectState.APPROVED, ProjectState.IN_PROGRESS)


def approvals_needed(amount_cents: int, key: str = RULE) -> int:
    """Its approval rule (D181): by default one, two at or above the amount
    (no amount recorded, or 0: one)."""
    from core import approval_rules

    return approval_rules.approvals_needed(key, abs(amount_cents) if _threshold() else None)


def active_links(project: CapitalProject) -> list[CapitalProjectLink]:
    links = list(
        project.links.select_related("contract__vendor", "vendor", "invoice__vendor", "work_order")
    )
    removed = {link.removes_id for link in links if link.removes_id}
    return [link for link in links if not link.removes_id and link.pk not in removed]


def change_order_status(co: ChangeOrder) -> str:
    decisions = list(co.decisions.all())
    if any(d.decision == ChangeOrderDecision.DECLINE for d in decisions):
        return "declined"
    approvals = sum(1 for d in decisions if d.decision == ChangeOrderDecision.APPROVE)
    if approvals >= co.required_approvals:
        return "approved"
    if approvals:
        from core import approval_rules

        if approval_rules.approved_alone(co, "capital.change_order"):
            return "approved"  # alone: setup mode (D112) or as its approval rule allows
    return "pending"


def figures(project: CapitalProject, links=None) -> dict:
    links = active_links(project) if links is None else links
    approved_changes = sum(
        co.amount_cents
        for co in project.change_orders.prefetch_related("decisions")
        if change_order_status(co) == "approved"
    )
    budget = project.budget_cents + approved_changes
    committed = sum(
        link.committed_cents for link in links if link.kind in (LinkKind.CONTRACT, LinkKind.VENDOR)
    )
    invoice_ids = [link.invoice_id for link in links if link.kind == LinkKind.INVOICE]
    spent = (
        InvoicePayment.objects.filter(invoice_id__in=invoice_ids).aggregate(s=Sum("amount_cents"))[
            "s"
        ]
        or 0
    )
    return {
        "original": project.budget_cents,
        "changes": approved_changes,
        "budget": budget,
        "committed": committed,
        "spent": spent,
        "left": budget - spent,
        "spent_percent": min(100, max(0, spent * 100 // budget)) if budget > 0 else 0,
    }


def owner_summaries() -> list[dict]:
    """What owners see: the projects the board shows them, four facts each."""
    out = []
    for project in CapitalProject.objects.filter(owner_visible=True).exclude(
        state=ProjectState.CANCELLED
    ):
        f = figures(project)
        out.append(
            {
                "title": project.title,
                "status": project.get_state_display(),
                "state": project.state,
                "budget": f["budget"],
                "spent": f["spent"],
            }
        )
    return out


def owner_titles(limit: int = 3) -> tuple[list[dict], int]:
    """Our community's short list: the newest projects the board shows
    owners (title and status only) and how many there are in all."""
    shown = CapitalProject.objects.filter(owner_visible=True).exclude(state=ProjectState.CANCELLED)
    rows = [
        {"title": p.title, "status": p.get_state_display(), "state": p.state}
        for p in shown.order_by("-created_at", "-id")[:limit]
    ]
    return rows, shown.count()


def proposed_spending() -> list[dict]:
    """Capital expenditures the association has approved and not finished
    (approved or in progress): title, status and what is left of the budget,
    for the resale certificate (68 Pa.C.S. § 5407(a)(4), D147). Totals only."""
    out = []
    for project in CapitalProject.objects.filter(
        state__in=[ProjectState.APPROVED, ProjectState.IN_PROGRESS]
    ).order_by("created_at", "id"):
        f = figures(project)
        if f["left"] > 0:
            out.append(
                {
                    "title": project.title,
                    "status": project.get_state_display().lower(),
                    "left": f["left"],
                }
            )
    return out


def spend_by_project() -> list[dict]:
    """Each project's fund and the invoices it paid (capital spending by
    project and fund)."""
    out = []
    for project in CapitalProject.objects.exclude(state=ProjectState.CANCELLED):
        links = active_links(project)
        out.append(
            {
                "project_id": project.pk,
                "fund": project.funding,
                "invoice_ids": [link.invoice_id for link in links if link.invoice_id],
                "spent": figures(project, links)["spent"],
            }
        )
    return out


# --- Changes --------------------------------------------------------------------------------


def _event(project, action, actor, *, from_state="", to_state="", note=""):
    CapitalProjectEvent.objects.create(
        project=project,
        action=action,
        from_state=from_state,
        to_state=to_state,
        note=note[:2000],
        by=actor,
    )


def create(
    *,
    title: str,
    budget_cents: int,
    funding: str,
    description: str = "",
    reserve_component=None,
    special_assessment_ref: str = "",
    special_assessment=None,
    actor,
    request=None,
) -> CapitalProject:
    require(actor, "capital_project.manage")
    if not title.strip():
        raise ProjectError("Give the project a title.")
    if budget_cents is None or budget_cents <= 0:
        raise ProjectError("The budget must be more than zero.")
    if funding not in Funding.values:
        raise ProjectError("Choose how it is funded.")
    if funding == Funding.SPECIAL and not (special_assessment or special_assessment_ref.strip()):
        raise ProjectError("Name the special assessment (its resolution) that funds it.")
    with transaction.atomic():
        project = CapitalProject.objects.create(
            title=title.strip()[:200],
            description=description.strip(),
            budget_cents=budget_cents,
            funding=funding,
            reserve_component=reserve_component,
            special_assessment_ref=special_assessment_ref.strip()[:200],
            special_assessment=special_assessment,
            created_by=actor,
        )
        _event(project, "created", actor, to_state=project.state)
    record_event(
        "capital.created",
        actor=actor,
        request=request,
        target=project,
        metadata={"project_id": project.pk, "budget_cents": budget_cents, "funding": funding},
    )
    return project


EDITABLE = (
    "title",
    "description",
    "reserve_component",
    "special_assessment_ref",
    "special_assessment",
)


def update(project: CapitalProject, *, actor, request=None, **fields) -> CapitalProject:
    """Details, the owner summary toggle, progress, and (while planned) the budget."""
    require(actor, "capital_project.manage")
    with transaction.atomic():
        # As it stands now: a budget typed while the board approves the project is refused.
        project = _locked(project)
        return _update(project, actor=actor, request=request, fields=fields)


def _locked(project: CapitalProject) -> CapitalProject:
    """The caller's project read again under its row lock (inside a transaction)."""
    CapitalProject.objects.select_for_update().get(pk=project.pk)
    project.refresh_from_db()
    return project


def _update(project: CapitalProject, *, actor, request, fields) -> CapitalProject:
    if project.state == ProjectState.CANCELLED:
        raise ProjectError("A canceled project is kept as it is.")
    changed = []
    for name in EDITABLE:
        if name in fields:
            value = fields[name]
            setattr(project, name, value.strip() if isinstance(value, str) else value)
            changed.append(name)
    if "owner_visible" in fields:
        project.owner_visible = bool(fields["owner_visible"])
        changed.append("owner_visible")
    if "percent_complete" in fields and fields["percent_complete"] is not None:
        pct = int(fields["percent_complete"])
        if not 0 <= pct <= 100:
            raise ProjectError("Percent complete is between 0 and 100.")
        project.percent_complete = pct
        changed.append("percent_complete")
    if fields.get("budget_cents") is not None and fields["budget_cents"] != project.budget_cents:
        if project.state != ProjectState.PLANNED:
            raise ProjectError("Once approved, the budget changes only by a change order.")
        if fields["budget_cents"] <= 0:
            raise ProjectError("The budget must be more than zero.")
        project.budget_cents = fields["budget_cents"]
        changed.append("budget_cents")
    if not project.title.strip():
        raise ProjectError("Give the project a title.")
    with transaction.atomic():
        project.save(update_fields=changed or None)
        # The history line names what changed in words, never field names (0.110 walk).
        named = {"owner_visible": "shown to owners", "budget_cents": "budget"}
        meta = type(project)._meta
        words = [named.get(f) or str(meta.get_field(f).verbose_name) for f in changed]
        _event(project, "updated", actor, note=", ".join(words).capitalize())
    record_event(
        "capital.updated",
        actor=actor,
        request=request,
        target=project,
        metadata={"project_id": project.pk},
    )
    return project


def ask_approval(project: CapitalProject, *, resolution_ref: str, actor, request=None):
    """The manager or a board member sends a planned project to the board."""
    require(actor, "capital_project.manage")
    if project.state != ProjectState.PLANNED:
        raise ProjectError("Only a planned project goes for approval.")
    if not resolution_ref.strip():
        raise ProjectError("Give the board resolution that approves it.")
    required = approvals_needed(project.budget_cents)
    CapitalProject.objects.filter(pk=project.pk).update(
        required_approvals=max(required, project.required_approvals or 0),
        resolution_ref=resolution_ref.strip()[:200],
    )
    project.refresh_from_db()
    _event(project, "approval_asked", actor, note=project.resolution_ref)
    record_event(
        "capital.approval_asked",
        actor=actor,
        request=request,
        target=project,
        metadata={"project_id": project.pk, "required": project.required_approvals},
    )
    return project


def current_approvals(project: CapitalProject):
    return project.approvals.filter(
        budget_cents=project.budget_cents, resolution_ref=project.resolution_ref
    )


def owners_may_reject_until(project: CapitalProject) -> datetime.date | None:
    """While owners may still reject the board's approval (68 Pa.C.S. § 5303(b): notice of a
    capital expenditure promptly after it, and 30 days): the last day, else None."""
    from governance.opcal import REJECTION_DAYS

    if project.state not in (*OPEN_FOR_CHANGES, ProjectState.COMPLETED):
        return None
    # Not the last approval's day: an earlier one may complete it later (a fallback).
    approved = project.events.filter(action="approved").order_by("-at", "-id").first()
    if approved is None:
        return None
    until = timezone.localdate(approved.at) + datetime.timedelta(days=REJECTION_DAYS)
    return until if until >= timezone.localdate() else None


def approved_version(project: CapitalProject) -> str:
    """What an approval is of: the budget and the resolution."""
    text = f"{project.budget_cents}/{project.resolution_ref}"
    return hashlib.sha256(text.encode()).hexdigest()[:16]


def approve(project: CapitalProject, *, actor, request=None, seen: str = "") -> CapitalProject:
    """One board member's approval; the project is approved once it has the
    number it needs (two different members at or above the threshold).
    ``seen``: the ``approved_version`` on the page they decided on."""
    require(
        actor,
        "capital_project.approve",
        matter=project,
        second=current_approvals(project).exclude(approver=actor).exists(),
        request=request,
    )
    from core import approval_rules as _rules

    # Its approval rule's fresh check (D181; off unless the board sets it).
    _rules.require_fresh(RULE, request, error=ProjectError)
    with transaction.atomic():
        project = CapitalProject.objects.select_for_update().get(pk=project.pk)
        if project.state != ProjectState.PLANNED:
            raise ProjectError("Only a planned project can be approved.")
        if seen and seen != approved_version(project):
            raise ProjectError(
                "The budget or the resolution changed after this page opened: read the project "
                "again, then decide."
            )
        if not project.required_approvals or not project.resolution_ref:
            raise ProjectError("Send it for approval with the board resolution first.")
        from core import approval_rules

        required = max(project.required_approvals, approvals_needed(project.budget_cents))
        alone = approval_rules.fallback(RULE, actor, request, started_at=project.created_at)
        # D181 (the inventory's finding): the board member who created the
        # project no longer approves it alone below the amount, unless its
        # approval rule is set to one board member.
        proposer = project.created_by_id == actor.pk and approval_rules.needs_second(
            RULE, rule_amount(project.budget_cents)
        )
        if proposer and not alone:
            raise ProjectError(
                approval_rules.refusal(
                    RULE,
                    "You created this project; a different board member must approve it.",
                    request=request,
                    started_at=project.created_at,
                    actor=actor,
                    amount_cents=rule_amount(project.budget_cents),
                )
            )
        # The row set to one board member: its creator approves alone, with a
        # fresh check, recorded by name and emailed to the board (B4).
        by_rule = approval_rules.starter_alone(
            RULE,
            actor,
            request,
            is_starter=project.created_by_id == actor.pk and not alone,
            amount_cents=rule_amount(project.budget_cents),
            error=ProjectError,
            words="You created this project; a different board member must approve it.",
        )
        if current_approvals(project).filter(approver=actor).exists() and not alone:
            raise ProjectError(
                approval_rules.refusal(
                    RULE,
                    "You have already approved this project.",
                    request=request,
                    started_at=project.created_at,
                    starter=False,
                    actor=actor,
                )
            )
        if not current_approvals(project).filter(approver=actor).exists():
            try:
                with transaction.atomic():
                    CapitalProjectApproval.objects.create(
                        project=project,
                        approver=actor,
                        budget_cents=project.budget_cents,
                        resolution_ref=project.resolution_ref,
                    )
            except IntegrityError as exc:
                raise ProjectError("You have already approved this project.") from exc
        count = current_approvals(project).count()
        if (count < required or proposer) and alone:
            approval_rules.record_alone(
                RULE, actor, request, "capital.approve", project, basis=alone
            )
        elif by_rule and count >= required:
            approval_rules.record_alone(
                RULE, actor, request, "capital.approve", project, basis=by_rule
            )
        if count >= required or alone:
            CapitalProject.objects.filter(pk=project.pk).update(
                state=ProjectState.APPROVED, state_changed_at=timezone.now()
            )
            _event(
                project,
                "approved",
                actor,
                from_state=ProjectState.PLANNED,
                to_state=ProjectState.APPROVED,
            )
        else:
            _event(project, "approval_given", actor, note=f"{count} of {required}")
    record_event(
        "capital.approved",
        actor=actor,
        request=request,
        target=project,
        metadata={"project_id": project.pk, "approvals": count, "required": required},
    )
    project.refresh_from_db()
    return project


TRANSITIONS = {
    # action: (sources, target, permission, note required)
    "start": ({ProjectState.APPROVED}, ProjectState.IN_PROGRESS, "capital_project.manage", False),
    "complete": (
        {ProjectState.IN_PROGRESS},
        ProjectState.COMPLETED,
        "capital_project.manage",
        False,
    ),
    "cancel": (
        {ProjectState.PLANNED, ProjectState.APPROVED, ProjectState.IN_PROGRESS},
        ProjectState.CANCELLED,
        "capital_project.approve",
        True,
    ),
}


def change_state(project: CapitalProject, action: str, *, actor, note: str = "", request=None):
    if action not in TRANSITIONS:
        raise ProjectError("Unknown step.")
    sources, target, permission, note_required = TRANSITIONS[action]
    # D170 (0.60.1 review BUG-001): one board member's step, never a second
    # approval, so a narrowing of the permission applies.
    from core.workflow import waiting_since

    require(
        actor,
        permission,
        matter=project,
        since=waiting_since(project),
        second=False,
        request=request,
    )
    if note_required and not note.strip():
        raise ProjectError("Please add a note explaining this step.")
    with transaction.atomic():
        project = CapitalProject.objects.select_for_update().get(pk=project.pk)
        if project.state not in sources:
            raise ProjectError(f"Not possible while {project.get_state_display().lower()}.")
        before = project.state
        updates = {"state": target, "state_changed_at": timezone.now()}
        if target == ProjectState.COMPLETED:
            updates["percent_complete"] = 100
        CapitalProject.objects.filter(pk=project.pk).update(**updates)
        _event(project, action, actor, from_state=before, to_state=target, note=note)
    record_event(
        "capital.state_changed",
        actor=actor,
        request=request,
        target=project,
        metadata={"project_id": project.pk, "from": before, "to": target},
    )
    project.refresh_from_db()
    return project


def available_steps(project: CapitalProject, user) -> list[str]:
    return [
        action
        for action, (sources, _t, permission, _n) in TRANSITIONS.items()
        if project.state in sources and can(user, permission)
    ]


# --- Change orders -------------------------------------------------------------------------


def propose_change(
    project: CapitalProject, *, amount_cents: int, reason: str, actor, request=None
) -> ChangeOrder:
    require(actor, "capital_project.manage")
    project.refresh_from_db()
    if project.state not in OPEN_FOR_CHANGES:
        raise ProjectError(
            "Change orders are for approved projects; change a planned project's budget."
        )
    if not amount_cents:
        raise ProjectError("A change order changes the budget by some amount.")
    if not reason.strip():
        raise ProjectError("Give the reason for the change.")
    if project.budget_cents + figures(project)["changes"] + amount_cents < 0:
        raise ProjectError("The budget cannot go below zero.")
    required = approvals_needed(amount_cents, CHANGE_RULE)
    co = ChangeOrder.objects.create(
        project=project,
        amount_cents=amount_cents,
        reason=reason.strip(),
        required_approvals=required,
        proposed_by=actor,
    )
    _event(project, "change_order", actor, note=f"#{co.pk}")
    record_event(
        "capital.change_order_proposed",
        actor=actor,
        request=request,
        target=project,
        metadata={"project_id": project.pk, "amount_cents": amount_cents, "required": required},
    )
    return co


def decide_change(co: ChangeOrder, *, decision: str, actor, note: str = "", request=None) -> str:
    require(actor, "capital_project.approve", second=False)  # D170 (EXP-002)
    if decision not in (ChangeOrderDecision.APPROVE, ChangeOrderDecision.DECLINE):
        raise ProjectError("Approve or decline.")
    from core import approval_rules

    mine = co.decisions.filter(by=actor)
    # Approved before, when it needed a second: one acting alone finishes it (#533 SIR-562);
    # anybody else is refused before any sign-in check that couldn't help.
    again = decision == ChangeOrderDecision.APPROVE and mine.filter(decision=decision).exists()
    if again and not approval_rules.fallback(CHANGE_RULE, actor, request, started_at=co.created_at):
        raise ProjectError(
            approval_rules.refusal(
                CHANGE_RULE,
                "You have already decided this change order.",
                request=request,
                started_at=co.created_at,
                starter=False,
                actor=actor if change_order_status(co) == "pending" else None,
            )
        )
    if decision == ChangeOrderDecision.APPROVE:
        # Its approval rule's fresh check (D181; off unless the board sets it).
        approval_rules.require_fresh(CHANGE_RULE, request, error=ProjectError)
    starter_ok = approval_rules.starter_may_approve(CHANGE_RULE, rule_amount(co.amount_cents))
    alone = decision == ChangeOrderDecision.APPROVE and (
        approval_rules.fallback(CHANGE_RULE, actor, request, started_at=co.created_at)
    )
    if co.proposed_by_id == actor.pk and not alone and not starter_ok:
        raise ProjectError(
            approval_rules.refusal(
                CHANGE_RULE,
                "Another board member decides a change order you proposed.",
                request=request,
                started_at=co.created_at,
                actor=actor
                if decision == ChangeOrderDecision.APPROVE and change_order_status(co) == "pending"
                else None,
                amount_cents=rule_amount(co.amount_cents),
            )
        )
    by_rule = approval_rules.starter_alone(
        CHANGE_RULE,
        actor,
        request,
        is_starter=decision == ChangeOrderDecision.APPROVE
        and co.proposed_by_id == actor.pk
        and not alone,
        amount_cents=rule_amount(co.amount_cents),
        error=ProjectError,
        words="Another board member decides a change order you proposed.",
    )
    if decision == ChangeOrderDecision.DECLINE and not note.strip():
        raise ProjectError("Give the reason for declining.")
    with transaction.atomic():
        # Lock the project (append-only rows cannot be locked FOR UPDATE by
        # the runtime role, which has no UPDATE on them).
        CapitalProject.objects.select_for_update().filter(pk=co.project_id).exists()
        if change_order_status(co) != "pending":
            raise ProjectError("This change order is already decided.")
        project = CapitalProject.objects.get(pk=co.project_id)
        if project.state not in OPEN_FOR_CHANGES:
            raise ProjectError("The project is no longer open for changes.")
        if (
            decision == ChangeOrderDecision.APPROVE
            and figures(project)["budget"] + co.amount_cents < 0
        ):
            raise ProjectError(
                "With the changes approved since it was proposed, this one would take the "
                "budget below zero. Decline it and propose another amount."
            )
        try:
            with transaction.atomic():
                if not again:
                    ChangeOrderDecision.objects.create(
                        change_order=co, decision=decision, by=actor, note=note.strip()
                    )
                if alone and (
                    change_order_status(co) == "pending" or co.proposed_by_id == actor.pk
                ):
                    approval_rules.record_alone(
                        CHANGE_RULE, actor, request, "capital.change_order", co, basis=alone
                    )
                elif by_rule:
                    approval_rules.record_alone(
                        CHANGE_RULE, actor, request, "capital.change_order", co, basis=by_rule
                    )
        except IntegrityError as exc:
            raise ProjectError("You have already decided this change order.") from exc
    record_event(
        "capital.change_order_decided",
        actor=actor,
        request=request,
        target=co.project,
        metadata={"change_order_id": co.pk, "decision": decision},
    )
    return change_order_status(co)


# --- Links -----------------------------------------------------------------------------------

LINK_MODELS = {
    LinkKind.CONTRACT: Contract,
    LinkKind.VENDOR: Vendor,
    LinkKind.INVOICE: Invoice,
    LinkKind.WORK_ORDER: WorkOrder,
}


def link(
    project: CapitalProject,
    *,
    kind: str,
    object_id: int,
    committed_cents: int = 0,
    actor,
    request=None,
) -> CapitalProjectLink:
    require(actor, "capital_project.manage")
    if kind not in LINK_MODELS:
        raise ProjectError("Choose what to link.")
    from core.locks import lock

    with transaction.atomic():
        # One link of a record at a time, whichever project it goes to.
        lock("capital_project_link", f"{kind}:{object_id}")
        return _link(
            _locked(project),
            kind=kind,
            object_id=object_id,
            committed_cents=committed_cents,
            actor=actor,
            request=request,
        )


def _link(project, *, kind, object_id, committed_cents, actor, request) -> CapitalProjectLink:
    if project.state == ProjectState.CANCELLED:
        raise ProjectError("A canceled project is kept as it is.")
    obj = LINK_MODELS[kind].objects.filter(pk=object_id).first()
    if obj is None:
        raise ProjectError("That record was not found.")
    if any(getattr(lk, f"{kind}_id") == obj.pk for lk in active_links(project) if lk.kind == kind):
        raise ProjectError("It is already linked.")
    if (
        kind == LinkKind.INVOICE
        and CapitalProjectLink.objects.filter(
            kind=kind, invoice=obj, removes__isnull=True, removed_by__isnull=True
        )
        .exclude(project=project)
        .exists()
    ):
        raise ProjectError("That invoice is already linked to another project.")
    if committed_cents and kind not in (LinkKind.CONTRACT, LinkKind.VENDOR):
        raise ProjectError("Only contracts and vendors carry a committed amount.")
    if committed_cents < 0:
        raise ProjectError("The committed amount cannot be negative.")
    row = CapitalProjectLink.objects.create(
        project=project,
        kind=kind,
        committed_cents=committed_cents,
        linked_by=actor,
        **{kind: obj},
    )
    record_event(
        "capital.linked",
        actor=actor,
        request=request,
        target=project,
        metadata={"project_id": project.pk, "kind": kind},
    )
    return row


def unlink(row: CapitalProjectLink, *, actor, request=None) -> CapitalProjectLink:
    require(actor, "capital_project.manage")
    if row.removes_id or CapitalProjectLink.objects.filter(removes=row).exists():
        raise ProjectError("That link is already removed.")
    try:
        removal = CapitalProjectLink.objects.create(
            project=row.project, kind=row.kind, removes=row, linked_by=actor
        )
    except IntegrityError as exc:
        raise ProjectError("That link is already removed.") from exc
    record_event(
        "capital.unlinked",
        actor=actor,
        request=request,
        target=row.project,
        metadata={"project_id": row.project_id, "kind": row.kind},
    )
    return removal


# --- My items --------------------------------------------------------------------------------


def my_items(user) -> list:
    from django.urls import reverse

    from core import approval_rules
    from core.my_items import Item

    if not can(user, "capital_project.approve"):
        return []
    out = []
    for project in CapitalProject.objects.filter(
        state=ProjectState.PLANNED, required_approvals__isnull=False
    ):
        if current_approvals(project).filter(approver=user).exists():
            continue
        out.append(
            Item(
                "Second approvals",
                f"Approve capital project: {project.title}",
                f"Budget ${project.budget_cents // 100:,} · {project.resolution_ref}",
                reverse("capital_project_detail", args=[project.pk]),
                "warning",
                nav="capital_projects",
                icon="wrench",
                decision=("capital_project", project.pk),
                seen=approved_version(project),
            )
        )
    for co in (
        ChangeOrder.objects.filter(
            project__state__in=[ProjectState.APPROVED, ProjectState.IN_PROGRESS]
        )
        .exclude(proposed_by=user)
        .select_related("project")
        .prefetch_related("decisions")
    ):
        if change_order_status(co) != "pending":
            continue
        # Theirs again when they may finish alone what they approved (0.171.5 review).
        if any(
            d.by_id == user.pk for d in co.decisions.all()
        ) and not approval_rules.could_fall_back(CHANGE_RULE, user, started_at=co.created_at):
            continue
        sign = "+" if co.amount_cents > 0 else "-"
        out.append(
            Item(
                "Second approvals",
                f"Change order for {co.project.title}",
                f"{sign}${abs(co.amount_cents) // 100:,}: {co.reason[:80]}",
                reverse("capital_project_detail", args=[co.project_id]) + "#changes",
                "warning",
                nav="capital_projects",
                icon="wrench",
            )
        )
    return out
