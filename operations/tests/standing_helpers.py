"""Turn an automation on in a test (D-STANDING), as two board members did ``days`` ago."""

from __future__ import annotations

from django.utils import timezone

from operations.standing_models import StandingApproval, StandingApprovalStep, StandingStepKind


def turn_on(kind, *, by, second, limits=None, category=None, days=40) -> StandingApproval:
    then = timezone.now() - timezone.timedelta(days=days)
    row = StandingApproval.objects.create(
        kind=kind, limits=limits or {}, category=category, proposed_by=by, proposed_at=then
    )
    StandingApprovalStep.objects.create(
        approval=row, step=StandingStepKind.APPROVED, by=second, at=then
    )
    return row
