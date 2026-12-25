"""How an ARC request's state and due date read on a page (#722, D-OWNER-EASE).

Apart from the models on purpose: this is wording, and a change to a module the
migrations import makes every test database be built from zero."""

from __future__ import annotations

import datetime

from arc.models import ArcRequest, ArcState

APPEAL_ANSWERS = {
    ArcState.DENIED: "Appeal denied",
    ArcState.APPROVED: "Appeal approved",
    ArcState.APPROVED_WITH_CONDITIONS: "Appeal approved with conditions",
}


def _appeal_outcome(request: ArcRequest) -> str:
    """The board's answer to a decided appeal, read once per object ("" for any
    other state). A request has at most one, so few rows of a list ever ask."""
    if request.state != ArcState.APPEAL_DECIDED:
        return ""
    if not hasattr(request, "_appeal_outcome"):
        last = request.decisions.filter(is_appeal=True).order_by("-decided_at", "-id").first()
        request._appeal_outcome = last.outcome if last else ""
    return request._appeal_outcome


def label(request: ArcRequest) -> str:
    """The state in words; a decided appeal says its answer."""
    return APPEAL_ANSWERS.get(_appeal_outcome(request)) or request.state_label


def badge_state(request: ArcRequest) -> str:
    """The state whose color the label takes: a denied appeal is not green."""
    return ArcState.DENIED if _appeal_outcome(request) == ArcState.DENIED else request.state


def decision_due(request: ArcRequest) -> datetime.date | None:
    """The day a decision is due, only while the review clock runs: it stops when
    a request is sent back, and has done its work once decided."""
    return request.review_due_on if request.state == ArcState.IN_REVIEW else None
