"""Operations approvals in "Decisions waiting for you" (0.48.0,
core/batch_decisions.py): invoices, reimbursements, vendor activations and
capital projects. Each choice goes through the area's own approve or
decline service with all its rules (own matters, who entered or submitted
it, the previous step, the approvals the amount and the security level
need); the one fresh confirmation for the list is ``record_all``'s.
"""

from __future__ import annotations

from core import batch_decisions
from core.scoping import system_access


def _get(model, pk, error, what):
    with system_access(f"batch decision: {what}"):
        obj = model.objects.filter(pk=pk).first()
    if obj is None:
        raise error(f"This {what} no longer exists.")
    return obj


def _invoice_version(target_id: int) -> str:
    """What an approval is of: the invoice on this expense line (D-EXPENSE-LINE)."""
    from operations.models import Invoice

    with system_access("the invoice's expense line now, compared with what the page showed"):
        line = Invoice.objects.filter(pk=target_id).values_list("category_id", flat=True).first()
    return str(line or "")


def _invoice(target_id, choice, note, actor, request, seen="") -> None:
    from operations import services
    from operations.models import Invoice

    inv = _get(Invoice, target_id, services.OperationsError, "invoice")
    if choice == batch_decisions.APPROVE:
        line = int(seen) if seen.isdigit() else None
        services.approve(inv, note=note, category_id=line, actor=actor, request=request)
    else:
        services.reject(inv, note=note, actor=actor, request=request)


def _claim_line(target_id: int) -> str:
    """The expense line an approval is for: the approver may change it (D-EXPENSE-LINE)."""
    from operations import reimbursements
    from operations.models import ReimbursementClaim

    with system_access("the claim's expense line now, compared with what the page showed"):
        claim = ReimbursementClaim.objects.select_related("category").filter(pk=target_id).first()
    return str(reimbursements.line_of(claim).pk) if claim else ""


def _reimbursement(target_id, choice, note, actor, request, seen="") -> None:
    from operations import reimbursements
    from operations.models import ReimbursementClaim

    claim = _get(ReimbursementClaim, target_id, reimbursements.ReimbursementError, "claim")
    if choice == batch_decisions.APPROVE:
        line = int(seen) if seen.isdecimal() else 0  # 0: no line, so refused
        reimbursements.approve(claim, note=note, category_id=line, actor=actor, request=request)
    else:
        reimbursements.decline(claim, note=note, actor=actor, request=request)


def _vendor_version(target_id: int) -> str:
    """What an approval is of: the submission, and the vendor's record as it is now."""
    from operations import vendor_onboarding
    from operations.models import OnboardingRound

    with system_access("the vendor's record now, compared with what the page showed"):
        rnd = OnboardingRound.objects.filter(pk=target_id).first()
    return vendor_onboarding.approved_version(rnd) if rnd else ""


def _vendor(target_id, choice, note, actor, request, seen="") -> None:
    from operations import vendor_onboarding
    from operations.models import OnboardingRound

    rnd = _get(OnboardingRound, target_id, vendor_onboarding.OnboardingError, "vendor review")
    if choice == batch_decisions.APPROVE:
        vendor_onboarding.approve(rnd, actor=actor, note=note, request=request, seen=seen)
    else:
        vendor_onboarding.decline(rnd, reason=note, actor=actor, request=request)


def _project_version(target_id: int) -> str:
    """What an approval is of: the budget and the board resolution, until approved."""
    from operations import capital_projects
    from operations.models_options import CapitalProject

    with system_access("the budget and resolution stored now, compared with what the page showed"):
        project = CapitalProject.objects.filter(pk=target_id).first()
    return capital_projects.approved_version(project) if project else ""


def _capital_project(target_id, choice, note, actor, request, seen="") -> None:
    from operations import capital_projects
    from operations.models_options import CapitalProject

    project = _get(CapitalProject, target_id, capital_projects.ProjectError, "capital project")
    capital_projects.approve(project, actor=actor, request=request, seen=seen)


batch_decisions.register(
    "invoice", _invoice, label="Invoices", object_word="Reject", version=_invoice_version
)
batch_decisions.register(
    "reimbursement",
    _reimbursement,
    label="Reimbursements",
    object_word="Decline",
    version=_claim_line,
)
batch_decisions.register(
    "vendor_activation",
    _vendor,
    label="Vendor activations",
    object_word="Decline",
    version=_vendor_version,
)
batch_decisions.register(
    "capital_project",
    _capital_project,
    label="Capital projects",
    can_object=False,
    version=_project_version,
)
