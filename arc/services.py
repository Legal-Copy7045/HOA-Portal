from __future__ import annotations

import copy
import datetime
import logging
import re
from contextvars import ContextVar

from django.db import models, transaction
from django.utils import timezone

from arc import choices, permits
from arc.models import (
    APPEALABLE,
    OPEN_STATES,
    SEND_BACK,
    ArcRequest,
    ArcState,
    Decision,
    DecisionVote,
    Position,
    ReviewerVote,
    VoteStage,
)
from audit.services import record_event
from community.models import CommunityProfile, Lot, Person
from community.rules import rule, rule_with_citation
from core import pdf, request_cache
from core.models import WorkflowEvent
from core.policy import SYSTEM, can, require, roles_for
from core.scoping import system_access
from core.text import single_line
from core.workflow import (
    NotForYou,
    Stages,
    Transition,
    Workflow,
    WorkflowError,
    outcome,
    stage,
    you_or,
)

logger = logging.getLogger(__name__)


class ArcError(ValueError):
    pass


def _person_id(user) -> int | None:
    return None if user is SYSTEM else roles_for(user).person_id


def letter_shows_mailing_address(user, req: ArcRequest) -> bool:
    """Whether this viewer's decision letter may carry the applicant's own
    mailing address (SEC-002): the applicant, or a board member not recused
    from the request. ARC reviewers and everyone else get the home's address."""
    from core import policy

    with system_access("decision letter: applicant"):
        applicant_user = req.applicant.user_id if req.applicant_id else None
    if applicant_user and applicant_user == user.pk:
        return True
    return policy.roles_for(user).has(policy.BOARD) and not is_recused(user, req)


def recusal_lots(req: ArcRequest) -> set[int]:
    """The homes whose people are recused from ``req``: its own, the affected
    and the neighboring ones, and those the committee or the board asked. While a page is
    only read they are worked out once: My items asks for the same request several times.
    A form that is sent always reads them again (core.request_cache)."""
    if request_cache.pinned(_MANY):
        together = request_cache.remember("arc.recusal_lots_of_open", _recusal_lots_of_open)
        if req.pk in together:
            return set(together[req.pk])
    return set(request_cache.remember(f"arc.recusal_lots:{req.pk}", lambda: _recusal_lots(req)))


_MANY = "arc.recusal_many"


def expect_many_recusal_checks() -> None:
    """For My items, which asks about every open request: the first ``recusal_lots`` of
    this page reads those of all open requests, three reads in all instead of three a
    request (D-SPEED-SHARED). Only while a page is read."""
    request_cache.pin(_MANY, True)


def _recusal_lots_of_open() -> dict[int, set[int]]:
    from arc.models import OPEN_STATES, LotNeighbor, SignoffRequest, SignoffState

    with system_access("recusal check: open requests"):
        own: dict[int, int] = {}
        affected: dict[int, set[int]] = {}
        # One row for each affected home, or a single one without any.
        for pk, lot_id, other_id in ArcRequest.objects.filter(state__in=OPEN_STATES).values_list(
            "pk", "lot_id", "affected_lots"
        ):
            own[pk] = lot_id
            affected.setdefault(pk, set()).update({other_id} - {None})
        if not own:
            return {}
        neighbors: dict[int, set[int]] = {}
        for lot_id, neighbor_id in LotNeighbor.objects.unscoped(
            "is recused: neighbors"
        ).values_list("lot_id", "neighbor_id"):
            neighbors.setdefault(lot_id, set()).add(neighbor_id)
        lots = {
            pk: {lot_id} | neighbors.get(lot_id, set()) | affected[pk] for pk, lot_id in own.items()
        }
        for pk, lot_id in (
            SignoffRequest.objects.filter(
                arc_request_id__in=lots, lot__isnull=False, committee_added=True
            )
            .exclude(state=SignoffState.WITHDRAWN)
            .values_list("arc_request_id", "lot_id")
        ):
            lots[pk].add(lot_id)
    return lots


def _recusal_lots(req: ArcRequest) -> frozenset[int]:
    from arc.models import LotNeighbor

    with system_access("recusal check"):
        lots = {req.lot_id, *req.affected_lots.values_list("pk", flat=True)}
        # The lot's recorded neighbors are affected from the start, not only
        # once submitted (BUG-007): the same homes as signoffs.neighbors_of,
        # read as ids without loading the request's lot.
        lots |= set(
            LotNeighbor.objects.unscoped("is recused: neighbors")
            .filter(lot_id=req.lot_id)
            .values_list("neighbor_id", flat=True)
        )
        # Owner 2026-12-08 (D87 addendum): a home the committee or the board
        # put on the acknowledgement list is affected too, while it is still
        # asked (a withdrawn one, taken off the list, no longer recuses).
        # Only theirs (owner 2026-12-08, review 0.85.0 M2): a home the
        # applicant added is asked but recuses nobody, so an applicant cannot
        # choose who reviews their request.
        from arc.models import SignoffRequest, SignoffState

        lots |= set(
            SignoffRequest.objects.filter(
                arc_request_id=req.pk, lot__isnull=False, committee_added=True
            )
            .exclude(state=SignoffState.WITHDRAWN)
            .values_list("lot_id", flat=True)
        )
    return frozenset(lots)


def is_recused(user, req: ArcRequest, *, lots: set[int] | None = None) -> bool:
    """Applicant, or owner of the request's lot or an affected lot (CLAUDE.md);
    since D65 also anyone whose own matter it is (an account contact of the
    home, or its owner when the request was made), and since D87 the same
    for every affected and neighboring home: its owners, account contacts
    and tenants today, and whoever owned it when the request arose. A home
    on the acknowledgement list counts only if the committee or the board
    put it there (owner 2026-12-08). ``lots``: the request's homes
    (``recusal_lots``), when the caller asks about several people."""
    if user is SYSTEM:
        return False
    person_id = _person_id(user)
    if person_id is None:
        return False
    if person_id == req.applicant_id:
        return True
    from core import conflicts

    if conflicts.own_matter(user, req, hooks=False):
        return True
    lots = recusal_lots(req) if lots is None else lots
    return conflicts.party_to_lots(user, lots, conflicts.matter_date(req))


def owns_lot(user, req: ArcRequest) -> bool:
    return user is not SYSTEM and req.lot_id in roles_for(user).owned_lot_ids


def recusal_reason(user, req: ArcRequest) -> str:
    """Why ``user`` may not vote on ``req``, in the decision panel's words
    (owner 2026-12-08, 0.88.0; board and committee side only), or "" when
    they are not recused."""
    if not is_recused(user, req):
        return ""
    if _person_id(user) == req.applicant_id:
        return "Recused: the applicant"
    from core import conflicts

    with system_access("recusal reason"):
        lot_id = req.lot_id
    if conflicts.party_to_lots(user, {lot_id}, conflicts.matter_date(req)) or conflicts.own_matter(
        user, req, hooks=False
    ):
        return "Recused: owns or lives at the home"
    return "Recused: a neighboring or affected home"


def _refuse_recused(actor, req: ArcRequest, action: str, request=None, error=None) -> None:
    """Own matters (D65): a recused person's staff step, refused and audited
    before the step's transaction opens."""
    from core import conflicts

    conflicts.refuse(
        actor, req, area="arc", action=action, request=request, error=error or ArcError
    )


def _not_recused(obj, actor):
    return "You are recused from this request." if is_recused(actor, obj) else None


def _lot_owner(obj, actor):
    return None if owns_lot(actor, obj) else NotForYou("Only an owner of this home can do this.")


def _may_complete(obj, actor):
    problem = _not_recused(obj, actor)
    if problem:
        return problem
    if obj.state == ArcState.APPEAL_DECIDED:
        latest = obj.decisions.order_by("-decided_at", "-id").first()
        if latest is None or latest.outcome == ArcState.DENIED:
            return "A denied project cannot be marked complete."
    if (
        obj.state == ArcState.APPROVED_WITH_CONDITIONS
        and obj.appeal_due_on
        and timezone.localdate() <= obj.appeal_due_on
    ):
        # Closing it would end the owner's right to appeal the conditions (#684).
        return (
            f"The owner can appeal the conditions until {long_date(obj.appeal_due_on)}: mark it "
            "complete after that. The owner can mark it complete themselves any time."
        )
    return None


def _owner_may_complete(obj, actor):
    problem = _lot_owner(obj, actor)
    if problem:
        return problem
    latest = obj.decisions.order_by("-decided_at", "-id").first()
    if latest is None or latest.outcome == ArcState.DENIED:
        return "A denied project cannot be marked complete."
    return None


def _automatic_complete(obj, actor):
    if actor is not SYSTEM:
        return NotForYou("The portal does this 18 months after the approval.")
    latest = obj.decisions.order_by("-decided_at", "-id").first()
    if latest is None or latest.outcome == ArcState.DENIED:
        return "A denied project cannot be marked complete."
    return None


def _after_appeal(obj, viewer) -> str:
    """The "Next:" line once an appeal is decided: a denial is final, an
    approval is marked complete by the owner (D-ARC-COMPLETE)."""
    from core.policy import can

    latest = obj.decisions.order_by("-decided_at", "-id").first()
    if latest is None or latest.outcome == ArcState.DENIED:
        return "Nobody: the board's decision is final"
    if viewer is not None and can(viewer, "arc.view_all"):
        return "The owner: mark it complete once the work is done"
    return "You: mark your project complete once the work is done"


def _within_appeal_window(obj, actor):
    problem = _lot_owner(obj, actor)
    if problem:
        return problem
    if obj.appeal_due_on and timezone.localdate() > obj.appeal_due_on:
        return "The appeal period has ended."
    # Owner 2026-12-24: one appeal for each request (its states already allow
    # no second one; this holds whatever they become).
    if obj.decisions.filter(is_appeal=True).exists():
        return "The board already decided an appeal of this request. That decision is final."
    return None


def _start_clock(obj, actor):
    days = rule("arc.review_days")
    obj.complete_at = timezone.now()
    obj.review_due_on = (timezone.localdate() + datetime.timedelta(days=days)) if days else None
    obj.save(update_fields=["complete_at", "review_due_on"])
    _tell_reviewers(obj)


def _tell_reviewers(obj) -> None:
    """The people who may vote are emailed that a review started (#655)."""
    from arc.review_emails import tell_started

    tell_started(obj)


def _may_accept(obj, actor):
    """ "Received complete" starts the review clock. A request the board or
    the manager made from an email to the association (Inbox, 0.70.0) is
    marked so only by a board member or an ARC reviewer: the manager makes
    it but never starts its clock (owner, Dec 3)."""
    why = _not_recused(obj, actor)
    if why or actor is SYSTEM:
        return why
    if _reviews(actor):
        return None
    from comms.inbox_ui import made_from_email

    if made_from_email("arc", obj.pk):
        return "A board member or ARC reviewer marks a request made from an email complete."
    from documents.add_document import made

    if made("arc.arcrequest", obj.pk):
        return "A board member or ARC reviewer marks a request made from a paper complete."
    return None


def _mark_submitted(obj, actor):
    obj.submitted_at = timezone.now()
    obj.save(update_fields=["submitted_at"])
    _add_neighbors_as_affected(obj)


def _add_neighbors_as_affected(req) -> None:
    """The lot's recorded neighbors are affected lots: their owners are
    recused from reviewing it. Only ever adds (security review A2)."""
    from arc.signoffs import neighbors_of

    lots = neighbors_of(req.lot)
    if lots:
        with system_access("neighbors are affected lots"):
            ArcRequest.objects.unscoped("affected lots").get(pk=req.pk).affected_lots.add(*lots)


def _waiting_acknowledgements(req) -> int:
    from arc.models import SignoffRequest, SignoffState

    with system_access("acknowledgements waiting"):
        return SignoffRequest.objects.filter(arc_request=req, state=SignoffState.PENDING).count()


def _neighbor_deadline(req):
    """The neighbors' respond-by date on the stage strip (0.48.0)."""
    from arc.signoffs import deadline

    return deadline(req) if req.pk else None


def _may_submit(obj, actor):
    """Straight to the board only when no neighbor acknowledgement is waiting."""
    problem = _lot_owner(obj, actor)
    if problem:
        return problem
    if _waiting_acknowledgements(obj):
        return "Request your neighbors' acknowledgments first."
    return None


def _may_request_acknowledgements(obj, actor):
    problem = _lot_owner(obj, actor)
    if problem:
        return problem
    if not _waiting_acknowledgements(obj):
        return "There are no neighbors to ask."
    return None


def _send_acknowledgement_requests(obj, actor):
    from arc.signoffs import send_signoffs

    send_signoffs(obj, actor=actor)


def _permit_uploaded(obj, actor):
    """D119, D172: the owner submits only once a permit that counts is on file
    (not one the committee returned, not one whose scan did not pass) for
    every kind the board requires one for."""
    if actor is not SYSTEM and not owns_lot(actor, obj):
        return "Only an owner of this home can submit the permit."
    if not permit_files(obj):
        return "Upload the township permit first."
    missing = permit_gap(obj)
    if missing:
        return f"Upload the township permit for {permits.join_names(missing)} first."
    return None


def _permit_submitted(obj, actor):
    from arc.notify import notify_permit_submitted

    # The portal itself sends it on when the review time ran out (apply_deemed_approvals).
    notify_permit_submitted(obj, time_ran_out=actor is SYSTEM)


# True while the clock approves a request (apply_deemed_approvals).
_deeming: ContextVar[bool] = ContextVar("arc_deeming", default=False)


def _ask_for_permit(obj, actor):
    """Owner 2026-12-14: the owner is emailed that the committee needs the
    township permit(s) before it can approve (no decision letter), also when the
    portal settles the vote. A deemed approval pending the permit has its own
    decision letter and email, so nothing more is sent (0.108 review BUG-003)."""
    from arc.notify import notify_permit_requested

    if _deeming.get():
        return

    notify_permit_requested(obj)


def _pause_clock(obj, actor):
    """Owner 2026-12-01: while the owner revises, the review clock stops; the
    days left are kept for the rule "continue"."""
    left = None
    if obj.review_due_on:
        left = max((obj.review_due_on - timezone.localdate()).days, 0)
    obj.changes_requested_at = timezone.now()
    obj.paused_days_left = left
    obj.save(update_fields=["changes_requested_at", "paused_days_left"])
    from arc.notify import notify_changes_requested

    notify_changes_requested(obj)


def _may_resubmit(obj, actor):
    problem = _lot_owner(obj, actor)
    if problem:
        return problem
    if obj.neighbors_again and _has_neighbors(obj):
        return "The changes affect your neighbors: they are asked again first."
    return None


def _has_neighbors(req) -> bool:
    from arc.models import SignoffRequest, SignoffState

    with system_access("neighbors on a request"):
        return (
            SignoffRequest.objects.filter(arc_request=req)
            .exclude(state=SignoffState.WITHDRAWN)
            .exists()
        )


def _refer_appeal_if_short(obj, actor):
    """0.88.0 review (B1): an appeal too few board members may decide goes
    onto the board meeting's agenda when it is filed, so its first vote is
    already a vote at the meeting (with the minutes) and nobody waits for
    the nightly sweep."""
    refer_if_short(obj, VoteStage.APPEAL)


def _appeal_filed(obj, actor):
    """The board is told of the appeal (D-APPEAL-CLEAR), after it is known
    whether it goes to a board meeting."""
    from arc.appeals import tell_board

    _refer_appeal_if_short(obj, actor)
    tell_board(obj)


def _may_resubmit_neighbors(obj, actor):
    problem = _lot_owner(obj, actor)
    if problem:
        return problem
    if not obj.neighbors_again:
        return "The committee did not ask for the neighbors to be asked again."
    if not _has_neighbors(obj):
        return "No neighbors are listed for this request."
    return None


def _new_round(obj) -> None:
    obj.review_round = (obj.review_round or 1) + 1
    obj.changes_requested_at = None
    obj.referred_stage = ""
    obj.referred_at = None
    # 0.88.0 review: a new round counts its own shortfall afresh.
    obj.reviewer_short_since = None
    obj.save(
        update_fields=[
            "review_round",
            "changes_requested_at",
            "referred_stage",
            "referred_at",
            "reviewer_short_since",
        ]
    )


def _resume_clock(obj, actor):
    """Back in review: the clock restarts (default) or continues with the
    days that were left (rule ``arc.clock_on_resubmission``)."""
    mode = rule("arc.clock_on_resubmission") or "restart"
    days = rule("arc.review_days")
    if mode == "continue" and obj.paused_days_left is not None:
        due = timezone.localdate() + datetime.timedelta(days=obj.paused_days_left)
    else:
        due = (timezone.localdate() + datetime.timedelta(days=days)) if days else None
    obj.review_due_on = due
    obj.complete_at = timezone.now()
    obj.paused_days_left = None
    obj.save(update_fields=["review_due_on", "complete_at", "paused_days_left"])
    _new_round(obj)
    _tell_reviewers(obj)


def _resubmit_to_neighbors(obj, actor):
    """The changes affect the neighbors: their acknowledgements are asked
    again; when all are in, the request is submitted and accepted as before
    (and the clock starts afresh then)."""
    with system_access("ask neighbors again after changes"):
        _ask_neighbors_again(obj)
    obj.neighbors_again = False
    obj.paused_days_left = None
    obj.save(update_fields=["neighbors_again", "paused_days_left"])
    _new_round(obj)
    _send_acknowledgement_requests(obj, actor)


def _automatic(obj, actor):
    return None if actor is SYSTEM else "This happens when the last acknowledgment is in."


def _portal_only(obj, actor):
    """Never a person's step, so never shown to anyone, not even disabled."""
    return None if actor is SYSTEM else NotForYou("The portal does this when the home is sold.")


# What a sale closes: everything the seller could still have withdrawn (an
# approval pending a township permit is not an approval yet), and an appeal
# still under review (review 12-28, S1: it would be decided for someone who
# has left; the decision appealed stays on record). A decided request stays decided.
SALE_CLOSES = {
    ArcState.APPEAL,
    ArcState.DRAFT,
    ArcState.NEIGHBORS,
    ArcState.SUBMITTED,
    ArcState.IN_REVIEW,
    ArcState.APPROVED_PENDING_PERMIT,
    ArcState.PERMIT_REVIEW,
    ArcState.CHANGES_REQUESTED,
}


# --- Who does the completeness check, and the review period (WD-BOARD-029, WD-BOARD-011) ---
#
# The completeness check (``arc.intake``) is open to the manager, the committee
# and the board, and stays so (every step two people can take). Presentation
# only: the "Next:" line names one of them, and only that role gets the to-do
# in My items, so nobody wonders whether they must act or wait. The manager
# when one is serving (paperwork, never a decision); else the board (owner
# 2026-12-08, 0.88.0: "If there's no manager, all Manager activities should
# default to all board members"; it was the committee before); else, when
# every board member is recused on the request, the committee.


def _acknowledgment_note(obj) -> str:
    """Owner 2026-12-14: an approval the owner has not acknowledged yet reads
    "Approved pending Homeowner Acknowledgment" on the stage strip."""
    if obj.state not in (ArcState.APPROVED, ArcState.APPROVED_WITH_CONDITIONS):
        return ""
    from arc import approval_notice

    with system_access("arc stage strip: acknowledgment"):
        waiting = approval_notice.waiting(obj)
    return "Approved pending Homeowner Acknowledgment" if waiting is not None else ""


INTAKE_WORDS = {"manager": "The manager", "arc_reviewer": "The committee", "board": "The board"}
INTAKE_STEP = "confirm the application has everything"


def _made_by_staff(req) -> bool:
    """The board or the manager made it from an email or a paper (``_may_accept``)."""
    from comms.inbox_ui import made_from_email
    from documents.add_document import made

    return request_cache.remember(
        f"arc.made_by_staff:{req.pk}",
        lambda: made_from_email("arc", req.pk) or made("arc.arcrequest", req.pk),
    )


def _reviews(user) -> bool:
    roles = roles_for(user)
    return roles.has("board") or roles.has("arc_reviewer")


def intake_role(req: ArcRequest | None = None) -> str:
    """The role (core.policy group) whose to-do the completeness check is.
    For one request, a role every holder of which is recused on it is passed
    over (the manager, then the board, then the committee), so the step never
    waits on someone who may not take it (D65)."""
    from community.models import BoardSeat, RoleAssignment
    from core import policy

    def holders():
        with system_access("arc: who checks completeness"):
            rows = (
                RoleAssignment.objects.active()
                .filter(
                    role__in=[policy.MANAGER, policy.ARC_REVIEWER],
                    person__user__isnull=False,
                    person__user__is_active=True,
                )
                .select_related("person__user")
            )
            out: dict[str, list] = {}
            for row in rows:
                out.setdefault(row.role, []).append(row.person.user)
            seats = (
                BoardSeat.objects.active()
                .filter(person__user__isnull=False, person__user__is_active=True)
                .select_related("person__user")
            )
            board = {seat.person.user.pk: seat.person.user for seat in seats}
            out[policy.BOARD] = list(board.values())
            return out

    held = request_cache.remember("arc.intake_holders", holders)
    for role in (policy.MANAGER, policy.BOARD, policy.ARC_REVIEWER):
        users = held.get(role, [])
        if req is not None:
            users = [u for u in users if not is_recused(u, req)]
            # Nor one who may never take it: a request made from a paper or an email
            # is marked complete by the board or a reviewer only (#616).
            if users and role == policy.MANAGER and _made_by_staff(req):
                users = [u for u in users if _reviews(u)]
        if users:
            return role
    return policy.BOARD


def does_intake(user, req: ArcRequest | None = None) -> bool:
    """Whether the completeness check is this person's to-do (they hold the
    acting role and the permission). Never a permission itself."""
    return can(user, "arc.intake") and intake_role(req) in roles_for(user).groups


def _intake_who(obj, viewer) -> str:
    if viewer is not None and does_intake(viewer, obj) and not is_recused(viewer, obj):
        return f"You: {INTAKE_STEP}"
    return f"{INTAKE_WORDS.get(intake_role(obj), 'The committee')}: {INTAKE_STEP}"


def review_period_words() -> str:
    """ "the 45-day review period (Declaration § 7.3)": the configured period
    and its citation, or "the review period" when none is recorded."""
    days, citation = rule_with_citation("arc.review_days")
    if not days:
        return "the review period"
    cite = f" ({citation})" if citation else ""
    return f"the {days}-day review period{cite}"


# The review queue's "Needs action" (WD-BOARD-028): every open request but a
# draft the owner has not sent yet; closed ones sit under a filter.
NEEDS_ACTION = tuple(s for s in OPEN_STATES if s != ArcState.DRAFT)


def waiting_on(req: ArcRequest) -> str:
    """Who the request is waiting on, in role words (the queue's column)."""
    state = req.state
    if state == ArcState.SUBMITTED:
        return INTAKE_WORDS.get(intake_role(req), "The committee")
    if state in (ArcState.IN_REVIEW, ArcState.APPEAL) and req.referred_stage:
        return "The board (at its meeting)"
    return WAITING_WORDS.get(state, "")


WAITING_WORDS = {
    ArcState.DRAFT: "The owner (not sent yet)",
    ArcState.NEIGHBORS: "The neighbors",
    ArcState.IN_REVIEW: "The committee",
    ArcState.CHANGES_REQUESTED: "The owner",
    ArcState.APPROVED_PENDING_PERMIT: "The owner (township permit)",
    ArcState.PERMIT_REVIEW: "The committee",
    ArcState.APPEAL: "The board",
}


def intake_task() -> str:
    """The completeness check's to-do line (WD-BOARD-011)."""
    return f"Confirm the application has everything; this starts {review_period_words()}"


ARC = Workflow(
    "arc",
    [
        Transition(
            "submit",
            {ArcState.DRAFT},
            ArcState.SUBMITTED,
            "arc.submit",
            "Submit for review",
            guard=_may_submit,
            confirm=(
                "Submit this request? It is checked for everything it needs, and "
                "then the committee's review period starts."
            ),
            after=_mark_submitted,
        ),
        Transition(
            "request_acknowledgements",
            {ArcState.DRAFT},
            ArcState.NEIGHBORS,
            "arc.submit",
            "Request neighbor acknowledgments",
            guard=_may_request_acknowledgements,
            confirm=(
                "Email your neighbors and ask them to acknowledge this project? "
                "You can't edit the request while they respond."
            ),
            after=_send_acknowledgement_requests,
        ),
        Transition(
            "acknowledged",
            {ArcState.NEIGHBORS},
            ArcState.SUBMITTED,
            "arc.submit",
            "All acknowledgments in: submitted",
            guard=_automatic,
            after=_mark_submitted,
        ),
        Transition(
            "accept",
            {ArcState.SUBMITTED},
            ArcState.IN_REVIEW,
            "arc.intake",
            "Complete: start review",
            guard=_may_accept,
            confirm=(
                "Accept this request as complete? The committee's review period "
                "starts now and the owner is told."
            ),
            after=_start_clock,
        ),
        Transition(
            "return_incomplete",
            {ArcState.SUBMITTED},
            ArcState.DRAFT,
            "arc.intake",
            "Return as incomplete",
            guard=_not_recused,
            confirm=(
                "Return this request to the owner as incomplete? They "
                "see your note and can submit again."
            ),
            note_required=True,
        ),
        Transition(
            "withdraw",
            {
                ArcState.DRAFT,
                ArcState.NEIGHBORS,
                ArcState.SUBMITTED,
                ArcState.IN_REVIEW,
                ArcState.APPROVED_PENDING_PERMIT,
                ArcState.PERMIT_REVIEW,
                ArcState.CHANGES_REQUESTED,
            },
            ArcState.WITHDRAWN,
            "arc.submit",
            "Withdraw",
            guard=_lot_owner,
            confirm="Withdraw this request? The review stops. You can start a new request later.",
        ),
        # Decisions: applied only through decide() / decide_appeal(), which also
        # write the Decision record.
        Transition(
            "approve",
            {ArcState.IN_REVIEW},
            ArcState.APPROVED,
            "arc.decide",
            "Approve",
            guard=_not_recused,
            confirm="Approve this request? The owner gets a decision letter.",
        ),
        Transition(
            "approve_with_conditions",
            {ArcState.IN_REVIEW},
            ArcState.APPROVED_WITH_CONDITIONS,
            "arc.decide",
            "Approve with conditions",
            guard=_not_recused,
            confirm="Approve with conditions? The owner gets a decision letter listing them.",
        ),
        # D119: approved pending the township permit(s) (through decide()).
        Transition(
            "approve_pending_permit",
            {ArcState.IN_REVIEW},
            ArcState.APPROVED_PENDING_PERMIT,
            "arc.decide",
            "Approve pending township permit",
            guard=_not_recused,
            confirm=(
                "Ask the owner for the township permit? It goes back to them to upload it (no "
                "approval yet); one committee member then checks it and approves."
            ),
            after=_ask_for_permit,
        ),
        Transition(
            "submit_permit",
            {ArcState.APPROVED_PENDING_PERMIT},
            ArcState.PERMIT_REVIEW,
            "arc.submit",
            "Submit all Permits",
            guard=_permit_uploaded,
            confirm=(
                "Submit your permits to the committee? A committee member checks them and "
                "approves the project, or tells you what is still needed."
            ),
            after=_permit_submitted,
        ),
        # Through decide_permit(): confirm (full approval), deny, or return.
        Transition(
            "confirm_permit",
            {ArcState.PERMIT_REVIEW},
            ArcState.APPROVED,
            "arc.decide",
            "Permit confirmed: approve",
            guard=_not_recused,
            confirm="Confirm the permit and give the full approval? The owner gets the letter.",
        ),
        Transition(
            "return_permit",
            {ArcState.PERMIT_REVIEW},
            ArcState.APPROVED_PENDING_PERMIT,
            "arc.decide",
            "Return: the permit does not match",
            guard=_not_recused,
            confirm="Return the permit to the owner? They see your reasons and upload another.",
            note_required=True,
        ),
        Transition(
            "deny_after_permit",
            {ArcState.PERMIT_REVIEW},
            ArcState.DENIED,
            "arc.decide",
            "Deny",
            guard=_not_recused,
            confirm=(
                "Deny this request? The owner gets a decision letter and can appeal to the board."
            ),
        ),
        Transition(
            "deny",
            {ArcState.IN_REVIEW},
            ArcState.DENIED,
            "arc.decide",
            "Deny",
            guard=_not_recused,
            confirm=(
                "Deny this request? The owner gets a decision letter and can appeal to the board."
            ),
        ),
        # Owner 2026-12-01: sent back for changes (through decide(), by
        # matching votes); the owner revises and resubmits the same request.
        Transition(
            "send_back",
            {ArcState.IN_REVIEW},
            ArcState.CHANGES_REQUESTED,
            "arc.decide",
            "Send back for changes",
            guard=_not_recused,
            confirm=(
                "Send this request back for changes? The owner sees your comments, revises it "
                "and resubmits; the review period stops meanwhile."
            ),
            after=_pause_clock,
        ),
        Transition(
            "resubmit",
            {ArcState.CHANGES_REQUESTED},
            ArcState.IN_REVIEW,
            "arc.submit",
            "Resubmit for review",
            guard=_may_resubmit,
            confirm="Resubmit the revised request? The committee reviews it again.",
            after=_resume_clock,
        ),
        Transition(
            "resubmit_neighbors",
            {ArcState.CHANGES_REQUESTED},
            ArcState.NEIGHBORS,
            "arc.submit",
            "Resubmit and ask the neighbors again",
            guard=_may_resubmit_neighbors,
            confirm=(
                "Resubmit the revised request? The changes affect your neighbors, so they are "
                "asked to acknowledge it again first."
            ),
            after=_resubmit_to_neighbors,
        ),
        Transition(
            "lapse",
            {ArcState.CHANGES_REQUESTED},
            ArcState.WITHDRAWN,
            "arc.submit",
            "Closed: not resubmitted in time",
            guard=_automatic,
        ),
        # Review 12-25 (#706): the home was sold while the request was open. The
        # portal closes it itself (the seller can no longer withdraw, the buyer
        # never sees it), so nothing is approved for someone who has left.
        Transition(
            "sold",
            SALE_CLOSES,
            ArcState.WITHDRAWN,
            "arc.submit",
            "Closed: the home was sold",
            guard=_portal_only,
        ),
        Transition(
            "appeal",
            APPEALABLE,
            ArcState.APPEAL,
            "arc.submit",
            "Appeal to the board",
            guard=_within_appeal_window,
            confirm=(
                "Appeal this decision to the board? You can appeal once: the board's new decision "
                "is final."
            ),
            note_required=True,
            after=_appeal_filed,
        ),
        Transition(
            "decide_appeal",
            {ArcState.APPEAL},
            ArcState.APPEAL_DECIDED,
            "arc.appeal_decide",
            "Decide appeal",
            guard=_not_recused,
            confirm="Record the board's decision on this appeal? The owner gets a letter.",
        ),
        Transition(
            "complete",
            {ArcState.APPROVED, ArcState.APPROVED_WITH_CONDITIONS, ArcState.APPEAL_DECIDED},
            ArcState.COMPLETED,
            "arc.intake",
            "Mark project complete",
            guard=_may_complete,
            confirm="Mark the project complete? This closes the request.",
        ),
        # Owner 2026-12-14 (0.108.0): the owner marks their own approved
        # project complete; the portal does it 18 months after the approval.
        Transition(
            "complete_owner",
            {ArcState.APPROVED, ArcState.APPROVED_WITH_CONDITIONS, ArcState.APPEAL_DECIDED},
            ArcState.COMPLETED,
            "arc.submit",
            "Mark my project complete",
            guard=_owner_may_complete,
            confirm=(
                "Is the work finished? Marking it complete closes the request. If it was "
                "approved with conditions, they can't be appealed after that."
            ),
        ),
        Transition(
            "auto_complete",
            {ArcState.APPROVED, ArcState.APPROVED_WITH_CONDITIONS, ArcState.APPEAL_DECIDED},
            ArcState.COMPLETED,
            "arc.intake",
            "Marked complete automatically",
            guard=_automatic_complete,
        ),
    ],
    # The stage tracker (D99): the usual way through, and how it can end early.
    stages=Stages(
        "arc.arcrequest",
        [
            stage(
                "Draft",
                ArcState.DRAFT,
                who=you_or(
                    "arc.view_all", "The owner: finish and submit it", "You: finish and submit it"
                ),
            ),
            stage(
                "Neighbor acknowledgments",
                ArcState.NEIGHBORS,
                branch=True,
                who="The neighbors: acknowledge the project",
            ),
            stage("Submitted", ArcState.SUBMITTED, who=_intake_who),
            stage("In review", ArcState.IN_REVIEW, who="The committee: decide"),
            stage(
                "Pending Homeowner Update",
                ArcState.CHANGES_REQUESTED,
                branch=True,
                who=you_or(
                    "arc.view_all",
                    "The owner: revise and resubmit",
                    "You: revise and resubmit",
                ),
            ),
            # D119: only when the committee approves pending a township permit.
            stage(
                "Pending Homeowner Update: township permit",
                ArcState.APPROVED_PENDING_PERMIT,
                branch=True,
                who=you_or(
                    "arc.view_all",
                    "The owner: upload the township permit",
                    "You: upload the township permit",
                ),
            ),
            stage(
                "Permit check",
                ArcState.PERMIT_REVIEW,
                branch=True,
                again=True,
                who="A committee member: check the permit and approve, or return it",
            ),
            stage(
                "Decided",
                ArcState.APPROVED,
                ArcState.APPROVED_WITH_CONDITIONS,
                # A denial is an outcome (below); listed here too so an appeal
                # after it shows the decision as done.
                ArcState.DENIED,
                # Owner 2026-12-14 (D-ARC-COMPLETE): the owner marks it complete.
                who=you_or(
                    "arc.view_all",
                    "The owner: mark it complete once the work is done",
                    "You: mark your project complete once the work is done",
                ),
                note=_acknowledgment_note,
            ),
            stage("Appeal", ArcState.APPEAL, branch=True, who="The board: decide the appeal"),
            stage(
                "Appeal decided",
                ArcState.APPEAL_DECIDED,
                branch=True,
                who=_after_appeal,
            ),
            stage("Completed", ArcState.COMPLETED),
        ],
        [
            outcome(
                "Denied",
                ArcState.DENIED,
                who=you_or(
                    "arc.view_all",
                    "The owner may appeal to the board",
                    "You may appeal to the board",
                ),
            ),
            outcome("Withdrawn", ArcState.WITHDRAWN),
        ],
        due=lambda obj: (
            obj.review_due_on
            if obj.state == ArcState.IN_REVIEW
            else obj.appeal_due_on
            if obj.state == ArcState.DENIED
            else _neighbor_deadline(obj)
            if obj.state == ArcState.NEIGHBORS
            else None
        ),
        labels=dict(ArcState.choices),
    ),
)
MAX_OPEN_DRAFTS = 5
DECISION_ACTIONS = {
    "approve",
    "approve_with_conditions",
    "approve_pending_permit",
    "deny",
    "decide_appeal",
    "confirm_permit",
    "return_permit",
    "deny_after_permit",
    "send_back",
    "resubmit",
    "resubmit_neighbors",
    "lapse",
    "sold",
}
# D119: the owner's permit uploads carry this label.
PERMIT_LABEL = "Township permit"
PERMIT_STATES = {ArcState.APPROVED_PENDING_PERMIT, ArcState.PERMIT_REVIEW}
# D172: the owner may upload a required permit in any open state (an appeal
# included: a full approval on appeal needs the permit on file too).
PERMIT_UPLOAD_STATES = {
    ArcState.DRAFT,
    ArcState.NEIGHBORS,
    ArcState.SUBMITTED,
    ArcState.IN_REVIEW,
    ArcState.CHANGES_REQUESTED,
    ArcState.APPROVED_PENDING_PERMIT,
    ArcState.PERMIT_REVIEW,
    ArcState.APPEAL,
}
FULL_APPROVALS = (ArcState.APPROVED, ArcState.APPROVED_WITH_CONDITIONS)


# The owner revises a draft, or a request sent back for changes.
OWNER_EDIT_STATES = {ArcState.DRAFT, ArcState.CHANGES_REQUESTED}

EDITABLE_FIELDS = (
    "title",
    "description",
    "project_types",
    "project_sizes",
    "planned_start",
    "planned_completion",
    "locations",
    "location_detail",
    "materials",
)


def _clean_request_fields(
    *,
    title: str,
    description: str,
    project_types=(),
    project_sizes=None,
    planned_start=None,
    planned_completion=None,
    locations=(),
    location_detail: str = "",
    materials: str = "",
) -> dict:
    """The owner's description of the project, checked the same way when it
    is created and when a draft is edited."""
    if not (title or "").strip() or not (description or "").strip():
        raise ArcError("Describe the project.")
    if isinstance(project_types, str):
        project_types = [project_types]
    if isinstance(locations, str):
        locations = [locations]
    project_types = list(
        dict.fromkeys(str(n).strip() for n in (project_types or ()) if str(n).strip())
    )
    types = active_project_types()
    # The owner form requires a choice; here an unknown name is refused.
    if any(n not in {t.name for t in types} | {"Other"} for n in project_types):
        raise ArcError("Choose the type of project.")
    if any(c not in choices.LOCATION_CODES for c in locations or ()):
        raise ArcError("Choose where on the property.")
    if planned_start and planned_completion and planned_completion < planned_start:
        raise ArcError("Completion cannot be before the start.")
    locations = [c for c in choices.LOCATION_CODES if c in (locations or ())]
    # Sizes are kept only for a chosen kind that has a size rule; a bad
    # number is refused. A missing size is allowed here (the form asks for it).
    sizes: dict[str, str] = {}
    for name, value in (project_sizes or {}).items():
        if name not in project_types or value in (None, ""):
            continue
        size = permits.parse_size(value)
        if size is None:
            raise ArcError(f"Enter the size of the {name.lower()} as a number above zero.")
        sizes[name] = permits.show_number(size)
    rules = permit_rules()
    sizes = {
        n: v
        for n, v in sizes.items()
        if rules.get(n) and rules[n].permit_rule == permits.ABOVE_SIZE
    }
    return {
        "title": title.strip()[:200],
        "description": description.strip(),
        "project_types": [n[:60] for n in project_types],
        "project_sizes": sizes,
        "planned_start": planned_start,
        "planned_completion": planned_completion,
        "locations": locations,
        # Only kept when the owner chose "Other".
        "location_detail": " ".join((location_detail or "").split())[:200]
        if "other" in locations
        else "",
        "materials": (materials or "").strip()[:5000],
    }


def create_request(
    *,
    lot: Lot,
    title: str,
    description: str,
    project_types=(),
    project_sizes=None,
    planned_start=None,
    planned_completion=None,
    locations=(),
    location_detail: str = "",
    materials: str = "",
    actor,
    request=None,
) -> ArcRequest:
    require(actor, "arc.submit")
    if lot.pk not in roles_for(actor).owned_lot_ids:
        raise ArcError("You can only apply for a home you own.")
    fields = _clean_request_fields(
        title=title,
        description=description,
        project_types=project_types,
        project_sizes=project_sizes,
        planned_start=planned_start,
        planned_completion=planned_completion,
        locations=locations,
        location_detail=location_detail,
        materials=materials,
    )
    with system_access("create arc request"):
        applicant = Person.objects.get(user=actor)
        drafts = ArcRequest.objects.filter(applicant=applicant, state=ArcState.DRAFT).count()
    if drafts >= MAX_OPEN_DRAFTS:
        # Files are permanent: cap unsubmitted requests (re-audit of review C4).
        raise ArcError("Submit or withdraw one of your draft requests before starting another.")
    req = ArcRequest.objects.create(lot=lot, applicant=applicant, **fields)
    record_event(
        "arc.created", actor=actor, request=request, target=req, metadata={"lot_id": lot.pk}
    )
    # The lot's recorded neighbors are on the list from the start (locked).
    from arc.signoffs import prepare_signoffs

    prepare_signoffs(req, actor=actor)
    return req


def create_request_for_owner(
    *,
    person: Person,
    lot: Lot,
    title: str,
    description: str,
    project_type: str = "",
    actor,
    request=None,
) -> ArcRequest:
    """The board, an ARC reviewer or the manager makes an ARC request from an
    email to the association (Inbox, "Make it a new item", 0.70.0), in the
    name of an owner of the home. It is submitted, and waits for "Complete:
    start review" (received complete) by a board member or ARC reviewer: the
    review clock does not start here."""
    from core import conflicts

    require(actor, "arc.intake")
    require(actor, "inbox.act")
    with system_access("arc request for owner"):
        owns = lot.pk in roles_for_person(person).owned_lot_ids
    if not owns:
        raise ArcError("That person is not an owner of this home.")
    if roles_for(actor).person_id == person.pk or conflicts.shares_a_home(actor, person):
        conflicts.audit_refusal(actor, person, area="Inbox", action="new_item")
        raise ArcError(
            "This email is about your own home, so you can't make it into an item. "
            "Another board member will need to do it."
        )
    conflicts.record_own_step(
        actor, person, area="Inbox", action="new_item", request=request, household=True
    )
    fields = _clean_request_fields(
        title=title,
        description=description,
        project_types=[project_type] if project_type else [],
    )
    with transaction.atomic():
        req = ArcRequest.objects.create(
            lot=lot,
            applicant=person,
            state=ArcState.SUBMITTED,
            submitted_at=timezone.now(),
            **fields,
        )
        record_event(
            "arc.created", actor=actor, request=request, target=req, metadata={"lot_id": lot.pk}
        )
        from arc.signoffs import prepare_signoffs

        prepare_signoffs(req, actor=actor)
        _add_neighbors_as_affected(req)
    return req


def paper_form_from_inbox(email):
    """The Inbox reader's call for a held email (0.71.0): a paper ARC form
    matched by its printed reference waits on its request for a reviewer's
    check (``arc.paper``); anything else stays in the Inbox."""
    from arc import paper

    return paper.from_inbox(email)


def paper_application_for_email(email) -> dict | None:
    """When an Inbox email is a blank paper ARC application matched by its
    reference (0.71.0): the reference, the home and the person it was printed
    for, to prefill "Make it a new item". Nothing is filed until staff save
    it, confirming the owner."""
    from arc import paper, paper_sender

    scan = paper.application_for_email(email)
    if scan is None:
        return None
    ref = scan.reference
    with system_access("paper application prefill"):
        lot = scan.lot
        person = ref.person
        if person is not None and lot.pk not in roles_for_person(person).owned_lot_ids:
            person = None  # sold since it was printed: staff choose
    return {
        "reference": ref.text,
        "lot_id": lot.pk,
        "lot_label": lot.label,
        "person_id": person.pk if person is not None else None,
        "person_name": person.display_name if person is not None else "",
        "sender": paper_sender.for_application(email, lot.pk),
    }


def roles_for_person(person: Person):
    """The roles of ``person`` today (an owner without a login has none)."""
    from types import SimpleNamespace

    from community.models import Ownership

    with system_access("arc owner check"):
        lots = frozenset(
            Ownership.objects.active().filter(person=person).values_list("lot_id", flat=True)
        )
    return SimpleNamespace(owned_lot_ids=lots)


def can_edit(user, req: ArcRequest) -> bool:
    """Only an owner of the lot, and only while the request is a draft or
    was sent back for changes (owner 2026-12-01)."""
    return (
        user is not SYSTEM
        and req.state in OWNER_EDIT_STATES
        and can(user, "arc.submit")
        and owns_lot(user, req)
    )


def edit_request(req: ArcRequest, *, actor, request=None, **changes) -> ArcRequest:
    """The owner corrects their draft. The earlier wording is kept as an
    append-only revision (CLAUDE.md: keep every submitted version)."""
    from arc.models import ArcRequestRevision

    require(actor, "arc.submit")
    unknown = set(changes) - set(EDITABLE_FIELDS)
    if unknown:
        raise ArcError("Those details cannot be changed here.")
    with transaction.atomic(), system_access("edit arc draft"):
        req = ArcRequest.objects.select_for_update().get(pk=req.pk)
        if req.state not in OWNER_EDIT_STATES:
            raise ArcError("Only a draft can be edited. Withdraw it and start again if needed.")
        if not owns_lot(actor, req):
            raise ArcError("Only an owner of this home can edit the request.")
        current = {f: getattr(req, f) for f in EDITABLE_FIELDS}
        # A request from before 0.71.0 holds one value in the old columns.
        current["project_types"] = req.type_names
        current["project_sizes"] = dict(req.project_sizes or {})
        current["locations"] = req.location_codes
        fields = _clean_request_fields(**{**current, **changes})
        changed = [f for f in EDITABLE_FIELDS if fields[f] != current[f]]
        if not changed:
            return req
        ArcRequestRevision.objects.create(
            request=req, edited_by=actor, was_submitted=req.submitted_at is not None, **current
        )
        for f in changed:
            setattr(req, f, fields[f])
        req.save(update_fields=changed)
        # Neighbors acknowledged the earlier wording: after a change they are
        # asked again (review R2-002). Their earlier answers stay on record.
        # A request sent back for changes asks them again only when the
        # committee said the changes affect them (owner 2026-12-01).
        if req.state == ArcState.DRAFT:
            _ask_neighbors_again(req)
    record_event(
        "arc.edited",
        actor=actor,
        request=request,
        target=req,
        metadata={"fields": " ".join(changed)},
    )
    return req


def _ask_neighbors_again(req: ArcRequest) -> int:
    """Acknowledgements that were sent or answered go back to waiting, so the
    owner must request them again before the draft can be submitted. Earlier
    answers stay on record as SignoffResponse rows. Call inside
    system_access. Returns the number of rows reset."""
    from arc.models import SignoffRequest, SignoffState

    return (
        SignoffRequest.objects.filter(arc_request=req)
        .exclude(state=SignoffState.WITHDRAWN)
        .filter(models.Q(sent_at__isnull=False) | ~models.Q(state=SignoffState.PENDING))
        .update(
            state=SignoffState.PENDING,
            sent_at=None,
            last_emailed_at=None,
            ask_round=models.F("ask_round") + 1,
            token_hash="",  # nosec B106 - clearing an old link's hash, not a password
        )
    )


def check_plain_label(label: str) -> None:
    """Ordinary attachments may not carry the permit label (a typed label must never pass
    for a township permit on file, D172), nor a signed form's: those are never shown to
    the neighbors, so a plan under that name would be hidden from them (#712)."""
    from arc.signoff_views import SIGNED_FORM_LABELS

    typed = " ".join((label or "").split()).lower()
    if typed.startswith(PERMIT_LABEL.lower()):
        raise ArcError('Choose another description: "Township permit" is kept for permit uploads.')
    if typed in {known.lower() for known in SIGNED_FORM_LABELS}:
        raise ArcError(
            "Choose another description: that one is kept for forms your neighbors signed. "
            "Upload those under Neighbor acknowledgments."
        )


def add_owner_files(
    req: ArcRequest, uploads, *, actor, request, label: str = "", error_tags: str = ""
) -> int:
    """The lot owner adds plans or photos to their draft. Every owner path that
    adds files to a draft goes through here: new files change what the
    neighbors were shown, so acknowledgements already sent or answered are
    asked again, as for a text edit (reviews BUG-001, SEC-003, R2-001).
    Returns the number of files added."""
    from django.contrib import messages

    from arc.signoffs import hold_answers
    from documents import attachments
    from documents.validation import convert_ahead

    require(actor, "arc.submit")
    check_plain_label(label)
    uploads = list(uploads)
    convert_ahead(*uploads[: attachments.MAX_FILES_PER_UPLOAD])  # before the lock
    with transaction.atomic(), system_access("add files to arc draft"):
        hold_answers(req)  # first: an answer or an upload takes it too
        req = ArcRequest.objects.select_for_update().get(pk=req.pk)
        if req.state not in OWNER_EDIT_STATES:
            raise ArcError("The owner can add files only while the request is a draft.")
        if not owns_lot(actor, req):
            raise ArcError("Only an owner of this home can add files to the request.")
        added = attachments.attach_many(
            request, req, uploads, actor=actor, label=label, error_tags=error_tags
        )
        if added and req.state == ArcState.DRAFT and _ask_neighbors_again(req):
            messages.info(
                request,
                "The neighbors acknowledged the earlier plans. "
                "Request their acknowledgments again before you submit.",
            )
    return added


AFFECTED_LOTS_STATES = {ArcState.SUBMITTED, ArcState.IN_REVIEW, ArcState.APPEAL}


def set_affected_lots(req: ArcRequest, lots, *, actor, request=None) -> int:
    """Neighboring lots whose owners must not review this request.

    Security review 2026-11 (A2): a reviewer who owned an affected lot could
    clear the list and then decide. Now a recused person can never change it,
    changes are allowed only while the request is open, and once review has
    started lots can only be added (removing one could un-recuse someone).

    Owner 2026-12-02: an affected home with owners is also asked to
    acknowledge the project (``signoffs.ask_affected_homes``). Removing one
    withdraws its still-waiting acknowledgement asked because of this card
    (BUG-004; an answer stays on record). Returns how many homes were asked.

    BUG-002: the actor is checked against the wanted homes before anything is
    saved (adding a home they are party to would recuse them: refused, nothing
    changed), and the change, the asking and the audit event are one
    transaction; emails go after it commits.
    """
    from core import conflicts

    require(actor, "arc.intake")
    _refuse_recused(actor, req, "affected_lots", request)
    from arc.signoffs import ask_affected_homes, hold_answers, withdraw_removed_affected

    _ADD_OWN_HOME = (
        "You are part of one of those homes, so adding it would recuse you from "
        "this request. Nothing was changed: ask another committee member or the board."
    )
    with system_access("affected lots: own-matter check"):
        before = set(req.affected_lots.values_list("pk", flat=True))
    adding = {lot.pk for lot in lots} - {req.lot_id} - before
    if conflicts.party_to_lots(actor, adding, conflicts.matter_date(req)):
        # Adding a home the actor is part of would make the request their own
        # matter: refused and audited as an own-matter refusal (owner
        # 2026-12-08), before any transaction so the audit row stays.
        conflicts.audit_refusal(actor, req, area="ARC", action="affected_lots", request=request)
        raise ArcError(_ADD_OWN_HOME)

    with transaction.atomic(), system_access("set affected lots"):
        hold_answers(req)  # first: an answer or an upload takes it too
        req = ArcRequest.objects.select_for_update().get(pk=req.pk)
        if req.state not in AFFECTED_LOTS_STATES:
            raise ArcError("Affected homes can be changed only while the request is open.")
        if is_recused(actor, req):
            raise ArcError("You are recused from this request.")
        current = set(req.affected_lots.values_list("pk", flat=True))
        wanted = {lot.pk for lot in lots} - {req.lot_id}
        removed = current - wanted
        if removed and req.state != ArcState.SUBMITTED:
            raise ArcError(
                "Once review has started, affected homes can only be added. "
                "Ask the board if one was added by mistake."
            )
        if conflicts.party_to_lots(actor, wanted - current, conflicts.matter_date(req)):
            raise ArcError(_ADD_OWN_HOME)  # changed since the check above
        req.affected_lots.set(wanted)
        lots = [lot for lot in lots if lot.pk in wanted]
        asked = ask_affected_homes(
            req,
            lots,
            newly_added=[lot for lot in lots if lot.pk not in current],
            actor=actor,
            request=request,
        )
        withdrawn = withdraw_removed_affected(req, removed, actor=actor, request=request)
        record_event(
            "arc.affected_lots_set",
            actor=actor,
            request=request,
            target=req,
            metadata={
                "count": len(wanted),
                "added": " ".join(sorted(str(n) for n in wanted - current)),
                "removed": " ".join(sorted(str(n) for n in removed)),
                "asked": asked,
                "withdrawn": withdrawn,
            },
        )
    return asked


def record_position(
    req: ArcRequest, *, position: str, comment: str = "", actor, request=None
) -> ReviewerVote:
    require(actor, "arc.decide")
    _refuse_recused(actor, req, "position", request)
    with transaction.atomic():
        return _record_position(
            req, position=position, comment=comment, actor=actor, request=request
        )


def _record_position(req, *, position, comment, actor, request) -> ReviewerVote:
    with system_access("lock arc request"):
        req = ArcRequest.objects.select_for_update().get(pk=req.pk)
    if req.state != ArcState.IN_REVIEW:
        raise ArcError("Positions are recorded while a request is in review.")
    if is_recused(actor, req):
        raise ArcError("You are recused from this request.")
    if not position:
        # The form starts on "Choose..." so nothing is recorded by accident (WT-015).
        raise ArcError("Choose your position before recording it.")
    if position not in Position.values:
        raise ArcError("Unknown position.")
    vote = ReviewerVote.objects.create(
        request=req, reviewer=actor, position=position, comment=comment
    )
    record_event("arc.position_recorded", actor=actor, request=request, target=req)
    return vote


def deliberation(req: ArcRequest, user):
    """Reviewer positions, or None if this user may not see them."""
    if not can(user, "arc.view_all") or is_recused(user, req) or owns_lot(user, req):
        return None
    latest = {}
    for v in ReviewerVote.objects.filter(request=req).select_related("reviewer"):
        latest[v.reviewer_id] = v
    return list(latest.values())


def _default_citation() -> str:
    _, citation = rule_with_citation("arc.review_days")
    return citation


OUTCOME_ACTIONS = {
    ArcState.APPROVED: "approve",
    ArcState.APPROVED_WITH_CONDITIONS: "approve_with_conditions",
    ArcState.DENIED: "deny",
    ArcState.APPROVED_PENDING_PERMIT: "approve_pending_permit",
    SEND_BACK: "send_back",
}
APPEAL_OUTCOMES = (ArcState.APPROVED, ArcState.APPROVED_WITH_CONDITIONS, ArcState.DENIED)
# How a board decision made without a meeting reads where the meeting's minutes
# reference goes (0.222.0, review G3): the board agenda's ARC source writes it.
WRITTEN_CONSENT = "Written consent of the board,"


class Pending:
    """A vote recorded; the decision waits for more matching votes."""

    def __init__(
        self,
        outcome: str,
        have: int,
        need: int,
        conditions_differ: bool = False,
        applied: bool = False,
    ):
        self.outcome, self.have, self.need = outcome, have, need
        # The votes agreed and the request went back to the owner (for changes or the township
        # permit): done, though there is no Decision.
        self.applied = applied
        # BUG-001: someone chose the same outcome with different conditions.
        self.conditions_differ = conditions_differ

    def __bool__(self) -> bool:  # callers test "if decision:" for a Decision
        return False


# --- Who may decide (owner 2026-12-01) ------------------------------------------------------


def _user_ids_with(group: str) -> set[int]:
    """Logins holding a role today: the board (active seats) or the ARC
    committee (active appointments)."""
    from community.models import BoardSeat, Role, RoleAssignment
    from core import policy

    with system_access("arc deciders"):
        if group == policy.BOARD:
            qs = BoardSeat.objects.active()
        else:
            qs = RoleAssignment.objects.active().filter(role=Role.ARC_REVIEWER)
        return set(
            qs.filter(person__user__isnull=False, person__user__is_active=True).values_list(
                "person__user_id", flat=True
            )
        )


def _participants(req: ArcRequest) -> set[int]:
    """Everyone who took part in the committee's decision on this request:
    a position, a decision vote or a decision (not an appeal)."""
    with system_access("arc participants"):
        ids = set(ReviewerVote.objects.filter(request=req).values_list("reviewer_id", flat=True))
        ids |= set(
            DecisionVote.objects.filter(request=req, stage=VoteStage.REVIEW).values_list(
                "voter_id", flat=True
            )
        )
        ids |= set(
            Decision.objects.filter(
                request=req, is_appeal=False, decided_by__isnull=False
            ).values_list("decided_by_id", flat=True)
        )
    return ids


def _not_recused_ids(req: ArcRequest, ids: set[int], users: list | None = None) -> set[int]:
    """``ids`` less those recused from ``req``. ``users``: those logins, read
    once by a caller that checks many requests (their roles are worked out
    once per login object, core.policy.roles_for; D-SPEED-NAV)."""
    from django.contrib.auth import get_user_model

    if users is None:
        with system_access("arc recusal of deciders"):
            users = list(get_user_model().objects.filter(pk__in=ids))
    if not users:
        return set()
    lots = recusal_lots(req)  # once for the request, not once a reviewer
    return {u.pk for u in users if u.pk in ids and not is_recused(u, req, lots=lots)}


def committee_ids(req: ArcRequest) -> set[int]:
    """The ARC reviewers not recused: they always vote on the review of a
    request, referred to a board meeting or not, and never need a minutes
    reference (owner 2026-12-09, 0.88.0)."""
    from core import policy

    return _not_recused_ids(req, _user_ids_with(policy.ARC_REVIEWER))


def eligible_ids(req: ArcRequest, stage: str) -> set[int]:
    """Who may vote now. Review: the committee; appeal: board members who
    took no part in the original decision. Referred to a board meeting: the
    board members not recused join the committee's members not recused
    (owner 2026-12-09: a committee member's vote is never taken away by the
    referral); an appeal referred is the board's. Nobody ever counts on
    their own matter."""
    from core import policy

    if stage == VoteStage.REVIEW:
        ids = _user_ids_with(policy.ARC_REVIEWER)
        if req.referred_stage == stage:
            ids |= _user_ids_with(policy.BOARD)
        return _not_recused_ids(req, ids)
    if req.referred_stage == stage:
        return _not_recused_ids(req, _user_ids_with(policy.BOARD))
    return _not_recused_ids(req, _user_ids_with(policy.BOARD) - _participants(req))


def may_decide(user, req: ArcRequest, stage: str) -> bool:
    """Whether this one login is among ``eligible_ids``, without working out
    everybody else's recusal (My items asks for each request, so who holds
    the roles is read once a page; D-SPEED-NAV)."""
    from core import policy

    def holds(group: str) -> bool:
        return user.pk in request_cache.remember(
            f"arc.user_ids_with:{group}", lambda: _user_ids_with(group)
        )

    if stage == VoteStage.REVIEW:
        named = holds(policy.ARC_REVIEWER) or (req.referred_stage == stage and holds(policy.BOARD))
    else:
        named = holds(policy.BOARD) and (req.referred_stage == stage or not _took_part(user, req))
    return named and not is_recused(user, req)


def _took_part(user, req: ArcRequest) -> bool:
    """Whether this one login is among ``_participants``, in one read."""
    mine = ReviewerVote.objects.filter(request=req, reviewer=user).values_list("pk")
    with system_access("arc participants"):
        return mine.union(
            DecisionVote.objects.filter(
                request=req, stage=VoteStage.REVIEW, voter=user
            ).values_list("pk"),
            Decision.objects.filter(request=req, is_appeal=False, decided_by=user).values_list(
                "pk"
            ),
            all=True,
        ).exists()


def needs_meeting_reference(req: ArcRequest, stage: str, user) -> bool:
    """Whether ``user``'s vote must name the board meeting's minutes or
    resolution: only a vote cast at a board meeting the request was referred
    to, by someone who is not a committee member not recused (a board
    member voting with board powers). An ARC reviewer's vote never needs
    it (owner 2026-12-09, 0.88.0). A request this vote would refer (short
    and due) counts as referred, so the form shows the minutes field exactly
    when the vote is required to carry it (0.88.0 review, B1)."""
    if user is None or user is SYSTEM or not would_refer(req, stage):
        return False
    return not (stage == VoteStage.REVIEW and user.pk in committee_ids(req))


def _is_short(req: ArcRequest, stage: str) -> bool:
    key = "arc.approvals_required" if stage == VoteStage.REVIEW else "arc.appeal_approvals_required"
    return len(eligible_ids(req, stage)) < max(int(rule(key) or 2), 1)


def _business_days_between(start: datetime.date, end: datetime.date) -> int:
    """Weekdays after ``start`` up to and including ``end`` (0 when end <= start)."""
    days, day = 0, start
    while day < end:
        day += datetime.timedelta(days=1)
        if day.weekday() < 5:
            days += 1
    return days


def referral_date(req: ArcRequest) -> datetime.date | None:
    """The day a review still short of reviewers goes to the board meeting
    (owner 2026-12-08, 0.88.0): ``arc.refer_days_before_deadline`` business
    days (default 5) before the review deadline, never the day the review
    started. None without a deadline (then never on the first day only)."""
    if not req.review_due_on:
        return None
    n = int(rule("arc.refer_days_before_deadline") or 5)
    day = req.review_due_on
    while n > 0:
        day -= datetime.timedelta(days=1)
        if day.weekday() < 5:
            n -= 1
    started = timezone.localtime(req.complete_at).date() if req.complete_at else None
    if started is not None and day <= started:
        day = started + datetime.timedelta(days=1)
    return day


def referral_due(req: ArcRequest, stage: str, today: datetime.date | None = None) -> bool:
    """Whether a request too few may decide goes to the board meeting now.
    An appeal: at once (the board decides appeals anyway). A review: only
    near its deadline (``referral_date``); before then the board is asked
    to appoint another reviewer (``reviewer_shortfalls``, My items)."""
    if stage == VoteStage.APPEAL:
        return True
    today = today or timezone.localdate()
    when = referral_date(req)
    if when is None:
        started = timezone.localtime(req.complete_at).date() if req.complete_at else today
        return today > started
    return today >= when


def would_refer(req: ArcRequest, stage: str) -> bool:
    """True when the request is, or on the next vote would be, referred to a
    board meeting (too few people not recused may decide it, and the
    referral is due)."""
    if req.referred_stage == stage:
        return True
    return _is_short(req, stage) and referral_due(req, stage)


def track_shortfall(req: ArcRequest, stage: str) -> None:
    """Owner 2026-12-08 (0.88.0): note when a review first runs short of
    reviewers (audit ``arc.reviewer_shortfall``) and, when enough reviewers
    are back (one appointed, or no longer recused) before it was referred,
    cancel the pending referral (audit ``arc.referral_cancelled``)."""
    if stage != VoteStage.REVIEW or req.referred_stage == stage:
        return
    short = _is_short(req, stage)
    if short and req.reviewer_short_since is None:
        now = timezone.now()
        ArcRequest.objects.unscoped("arc shortfall").filter(pk=req.pk).update(
            reviewer_short_since=now
        )
        req.reviewer_short_since = now
        when = referral_date(req)
        record_event(
            "arc.reviewer_shortfall",
            actor=None,
            target=req,
            metadata={"refer_on": when.isoformat() if when else ""},
        )
    elif not short and req.reviewer_short_since is not None:
        ArcRequest.objects.unscoped("arc shortfall").filter(pk=req.pk).update(
            reviewer_short_since=None
        )
        req.reviewer_short_since = None
        record_event("arc.referral_cancelled", actor=None, target=req, metadata={"stage": stage})


def refer_when_due(req: ArcRequest, stage: str) -> bool:
    """The automatic path (a vote, the daily sweep): track the shortfall and
    refer only when the referral is due. Returns True when referred."""
    if req.referred_stage == stage:
        return True
    track_shortfall(req, stage)
    if not referral_due(req, stage):
        return False
    return refer_if_short(req, stage)


def required_votes(req: ArcRequest, stage: str) -> int:
    key = "arc.approvals_required" if stage == VoteStage.REVIEW else "arc.appeal_approvals_required"
    need = max(int(rule(key) or 2), 1)
    if req.referred_stage == stage:
        # At the board meeting: everyone not recused, up to the rule.
        return max(min(need, len(eligible_ids(req, stage))), 1)
    return need


_WITH_REFERENCE = "the ARC request with the minutes reference."
_DECIDE_BY = re.compile(r" Decide it by [^:\n]{1,40}: with no decision by then [^.\n]*\.")


def _clock_words(req: ArcRequest, stage: str) -> str:
    """The review clock keeps running while a request waits for the meeting: the agenda
    item says when it would be approved by itself (#712)."""
    if stage != VoteStage.REVIEW or not req.review_due_on or not rule("arc.deemed_approval"):
        return ""
    day = req.review_due_on
    return (
        f" Decide it by {day:%B} {day.day}, {day.year}: with no decision by then the request "
        "is approved automatically (pending any township permit)."
    )


def refer_if_short(req: ArcRequest, stage: str) -> bool:
    """Too few people may decide: the request goes onto the next board
    meeting's agenda (once). Returns True when it is (now) referred."""
    if req.referred_stage == stage:
        return True
    key = "arc.approvals_required" if stage == VoteStage.REVIEW else "arc.appeal_approvals_required"
    need = max(int(rule(key) or 2), 1)
    if len(eligible_ids(req, stage)) >= need:
        return False
    from governance import agenda

    with system_access("arc referral"):
        lot = req.lot
    what = "ARC appeal" if stage == VoteStage.APPEAL else "ARC request"
    if stage == VoteStage.APPEAL:
        # The review's own item, when the request was decided on its page: the appeal gets
        # one of its own, with its own title (#684).
        agenda.close_source_items("arc_referral", req.pk, "Decided on the request's page")
    description = (
        "Too few people who may decide this "
        + ("appeal" if stage == VoteStage.APPEAL else "request")
        + " remain (the others are recused or took part), so the board decides it at the "
        "meeting. Record the outcome on " + _WITH_REFERENCE + _clock_words(req, stage)
    )
    item = agenda.add_item(
        title=f"{what} #{req.pk}: {req.title}"[:200],
        description=description,
        kind="other",
        needs_decision=True,
        subject_lot=lot,
        # Live meeting (D195): an approval source, adopted through the ARC decision;
        # the board packet reads the request for its section (D197).
        source=("arc_referral", req.pk),
        actor=SYSTEM,
    )
    if item.description != description:
        # Sent back and referred again: the open item gets the new date (stand-in SIR-506),
        # and what the board wrote on it stays.
        agenda.renew_words(item, _DECIDE_BY, _clock_words(req, stage), after=_WITH_REFERENCE)
    ArcRequest.objects.unscoped("arc referral").filter(pk=req.pk).update(
        referred_stage=stage, referred_at=timezone.now()
    )
    req.referred_stage, req.referred_at = stage, timezone.now()
    record_event("arc.referred_to_meeting", actor=None, target=req, metadata={"stage": stage})
    return True


# --- Who may vote, and reminders (owner 2026-12-09, 0.88.0) -----------------------------------

REMIND_GAP = datetime.timedelta(hours=23)  # one reminder per voter per request a day


def vote_stage(req: ArcRequest) -> str | None:
    if req.state == ArcState.APPEAL:
        return VoteStage.APPEAL
    if req.state == ArcState.IN_REVIEW:
        return VoteStage.REVIEW
    return None


def voters(req: ArcRequest, stage: str, *, viewer=None) -> list[dict]:
    """The decision panel's "Who can vote": everyone who may vote now (never
    a recused person), whether each has voted in this round, how they vote
    (as a committee member, or at the board meeting), and whether ``viewer``
    may remind them now (not voted, not themselves, no reminder in the last
    day)."""
    from django.contrib.auth import get_user_model

    from arc.models import VoteReminder

    eligible = eligible_ids(req, stage)
    committee = committee_ids(req) if stage == VoteStage.REVIEW else set()
    voted = {v.voter_id: v for v in votes_now(req, stage)}
    since = timezone.now() - REMIND_GAP
    with system_access("arc voters"):
        users = {u.pk: u for u in get_user_model().objects.filter(pk__in=eligible)}
        reminded = dict(
            VoteReminder.objects.filter(
                request=req, stage=stage, round=req.review_round, created_at__gt=since
            ).values_list("voter_id", "created_at")
        )
    may_remind = viewer is not None and may_send_reminders(viewer, req)
    rows = []
    for pk, user in users.items():
        vote = voted.get(pk)
        rows.append(
            {
                "user": user,
                "voted": vote is not None,
                "vote": vote,
                "as_committee": pk in committee,
                "reminded_at": reminded.get(pk),
                # B6: only someone a reminder can reach (an active login
                # with an email address).
                "can_remind": may_remind
                and vote is None
                and pk != viewer.pk
                and pk not in reminded
                and user.is_active
                and bool(user.email),
            }
        )
    rows.sort(key=lambda r: (r["voted"], not r["as_committee"], r["user"].pk))
    # Owner 2026-12-08 (0.88.0): and who cannot vote, and why (never reminded).
    from core import policy

    reviewers = _user_ids_with(policy.ARC_REVIEWER) if stage == VoteStage.REVIEW else set()
    group = set(reviewers)
    if req.referred_stage == stage or stage == VoteStage.APPEAL:
        group |= _user_ids_with(policy.BOARD)
    with system_access("arc voters"):
        others = list(get_user_model().objects.filter(pk__in=group - eligible).order_by("pk"))
    for user in others:
        why = recusal_reason(user, req)
        if not why and stage == VoteStage.APPEAL:
            why = "Took part in the original decision"
        if why:
            rows.append(
                {
                    "user": user,
                    "voted": False,
                    "vote": None,
                    # B6: a recused board member is a board member, not a
                    # committee member.
                    "as_committee": user.pk in reviewers,
                    "reminded_at": None,
                    "can_remind": False,
                    "cannot": why,
                }
            )
    return rows


def may_send_reminders(user, req: ArcRequest) -> bool:
    """Board members, ARC reviewers and the manager (``arc.intake``), never
    on a request they are recused from."""
    return can(user, "arc.intake") and not is_recused(user, req)


def remind_voter(req: ArcRequest, voter_id: int, *, actor, request=None):
    """Email one person who may vote and has not a reminder (owner
    2026-12-09): at most once a day per voter and request, never to a
    recused person or to someone who has voted, audited by ids."""
    from django.conf import settings
    from django.contrib.auth import get_user_model
    from django.urls import reverse

    from arc.models import VoteReminder
    from comms.notify import send_now
    from core.site_name import short_name
    from core.text import single_line

    require(actor, "arc.intake")
    if is_recused(actor, req):
        _refuse_recused(actor, req, "remind_voter", request, WorkflowError)
    stage = vote_stage(req)
    if stage is None:
        raise ArcError("This request is not waiting for a vote.")
    if voter_id == actor.pk:
        raise ArcError("Vote yourself instead of reminding yourself.")
    with transaction.atomic():
        locked = ArcRequest.objects.unscoped("arc remind").select_for_update().get(pk=req.pk)
        if vote_stage(locked) != stage:
            raise ArcError("This request is not waiting for a vote.")
        if voter_id not in eligible_ids(locked, stage):
            raise ArcError("That person cannot vote on this request.")
        if any(v.voter_id == voter_id for v in votes_now(locked, stage)):
            raise ArcError("They have already voted.")
        if VoteReminder.objects.filter(
            request=locked,
            voter_id=voter_id,
            stage=stage,
            round=locked.review_round,
            created_at__gt=timezone.now() - REMIND_GAP,
        ).exists():
            raise ArcError("They were reminded in the last day. Try again tomorrow.")
        with system_access("arc remind"):
            voter = get_user_model().objects.get(pk=voter_id)
            where = single_line(locked.lot.street_address)
        if not (voter.is_active and voter.email):
            raise ArcError("They have no portal login with an email address: ask them directly.")
        VoteReminder.objects.create(
            request=locked, stage=stage, round=locked.review_round, voter=voter, sent_by=actor
        )
        link = settings.PORTAL_BASE_URL + reverse("arc_detail", args=[locked.pk]) + "#vote"
        what = "appeal" if stage == VoteStage.APPEAL else "request"
        at_meeting = needs_meeting_reference(locked, stage, voter)
        send_now(
            {voter.email},
            subject=f"[{short_name()}] Your vote is needed: ARC {what} #{locked.pk}",
            body=(
                f"ARC {what} #{locked.pk} ({where}) is waiting for your vote"
                + (" at the board meeting" if at_meeting else "")
                + ". A colleague sent you this reminder.\n\n"
                f"Sign in to read it and vote:\n{link}\n\n-- \n{settings.SITE_NAME}"
            ),
            about=("arc_request", locked.pk),
        )
        record_event(
            "arc.vote_reminded",
            actor=actor,
            request=request,
            target=locked,
            metadata={"stage": stage, "round": locked.review_round, "voter_id": voter_id},
        )
    return voter


# --- Removing a plan or photo from a draft (owner 2026-12-09, 0.88.0) -------------------------


def removed_file_ids(req: ArcRequest) -> set[int]:
    from arc.models import ArcFileRemoval

    with system_access("arc removed files"):
        return set(
            ArcFileRemoval.objects.filter(request=req).values_list("attachment_id", flat=True)
        )


def removed_file_ids_for(reqs) -> set[int]:
    """``removed_file_ids`` for several requests at once (one query; the
    home's documents list, D-HOME-DOCS)."""
    from arc.models import ArcFileRemoval

    with system_access("arc removed files"):
        return set(
            ArcFileRemoval.objects.filter(request__in=[r.pk for r in reqs]).values_list(
                "attachment_id", flat=True
            )
        )


def may_remove_files(user, req: ArcRequest) -> bool:
    """Only the applicant's side (an owner of the home who may submit, as
    for editing the draft), and only while the request is a draft."""
    return req.state == ArcState.DRAFT and can(user, "arc.submit") and owns_lot(user, req)


def remove_file(req: ArcRequest, attachment_id: int, *, actor, request=None):
    """Take a plan or photo off a draft. The file is never deleted: an
    append-only ``ArcFileRemoval`` hides it from Plans and photos (and from
    the neighbors and the committee later); audited ``arc.file_removed``."""
    from arc.models import ArcFileRemoval
    from documents import attachments

    if not may_remove_files(actor, req):
        raise ArcError("Files can be removed only by the applicant, while the request is a draft.")
    with transaction.atomic():
        locked = ArcRequest.objects.unscoped("arc remove file").select_for_update().get(pk=req.pk)
        if locked.state != ArcState.DRAFT:
            raise ArcError(
                "Files can be removed only by the applicant, while the request is a draft."
            )
        found = (
            attachments.attachments_for(locked)
            .exclude(label__startswith=PERMIT_LABEL)
            .filter(pk=attachment_id)
            .first()
        )
        if found is None or attachment_id in removed_file_ids(locked):
            raise ArcError("That file is not on this request.")
        ArcFileRemoval.objects.create(request=locked, attachment=found, removed_by=actor)
        with system_access("arc remove file"):
            # What the neighbors were shown changed: as when a file is added.
            asked_again = _ask_neighbors_again(locked)
        record_event(
            "arc.file_removed",
            actor=actor,
            request=request,
            target=locked,
            metadata={"attachment_id": found.pk, "asked_again": asked_again},
        )
    found.asked_again = asked_again
    return found


def changes_requested_comments(req: ArcRequest) -> str:
    """The committee's comments for the owner when changes were requested:
    the reasons of the send-back votes that made the deciding match (each
    voter's latest vote in the current round), never a comment a reviewer
    later replaced with another vote (BUG-003)."""
    seen = []
    for v in votes_now(req, VoteStage.REVIEW):
        if v.outcome == SEND_BACK and v.reasons and v.reasons not in seen:
            seen.append(v.reasons)
    return "\n\n".join(seen)


def normalized_conditions(text: str) -> str:
    """Conditions as compared between votes (BUG-001): trimmed, whitespace
    collapsed, case-insensitive; empty means no conditions."""
    return " ".join((text or "").split()).casefold()


def votes_match(a, b) -> bool:
    """Two votes agree only on the same outcome AND the same conditions."""
    return a.outcome == b.outcome and normalized_conditions(a.conditions) == normalized_conditions(
        b.conditions
    )


def mark_condition_splits(votes: list) -> list:
    """Flag each vote (``conditions_differ``) that has the same outcome as
    another vote but different conditions, so the reviewer page can say why
    the decision still waits."""
    for v in votes:
        v.conditions_differ = any(
            o is not v and o.outcome == v.outcome and not votes_match(o, v) for o in votes
        )
    return votes


def _combined(matching: list) -> tuple[str, str, str]:
    """The decision's reasons, conditions and citation from the matching
    votes (BUG-001): every voter's reasons (each once), the conditions they
    agreed on (the first vote's wording), and the first citation unless they
    differ, then each one."""
    reasons, citations = [], []
    for v in matching:
        if v.reasons and v.reasons not in reasons:
            reasons.append(v.reasons)
        if v.citation and v.citation not in citations:
            citations.append(v.citation)
    conditions = matching[0].conditions if matching else ""
    return "\n\n".join(reasons), conditions, "; ".join(citations)[:200]


def votes_now(req: ArcRequest, stage: str) -> list:
    """The latest vote of each person in this round (oldest first)."""
    with system_access("arc votes"):
        rows = list(
            DecisionVote.objects.filter(
                request=req, stage=stage, round=req.review_round
            ).select_related("voter")
        )
    latest = {}
    for v in rows:
        latest[v.voter_id] = v
    return sorted(latest.values(), key=lambda v: (v.created_at, v.pk))


def permit_conditions(req: ArcRequest, outcome: str, conditions: str) -> str:
    """D119, D172 (owner 2026-12-12): what an approval pending the township
    permit asks the owner to upload. Left blank, it names the permits the
    board's rules require that are not on file yet (the same wording as a
    deemed approval, so votes left blank agree). When every required permit
    is already on file it is refused, so an uploaded permit is never asked
    for again: approve outright, or name the other permit still needed."""
    if outcome != ArcState.APPROVED_PENDING_PERMIT or conditions.strip():
        return conditions
    missing = permit_gap(req)
    if missing:
        return "Upload the township permit for " + permits.join_names(missing) + "."
    required = permit_required_kinds(req)
    if required:
        raise ArcError(
            f"The township permit the board requires for {permits.join_names(required)} is "
            "already on file, so you can approve outright. To ask for another permit, name it "
            'under "Township permit(s) the owner must still upload".'
        )
    raise ArcError(
        "The board's rules do not require a township permit for this project. Name the "
        'permit(s) the owner must upload under "Township permit(s) the owner must still '
        'upload", or choose another decision.'
    )


CITATION_EXAMPLE = "e.g. Declaration Article VI"


def _check_common(
    outcome, reasons, conditions, citation, *, appeal: bool, at_meeting: bool = False
) -> str:
    if outcome == ArcState.APPROVED_WITH_CONDITIONS and not conditions.strip():
        raise ArcError("State the conditions.")
    if outcome == ArcState.APPROVED_PENDING_PERMIT and not conditions.strip():
        raise ArcError(
            'Name the township permit(s) the owner must upload under "Township permit(s) '
            'the owner must still upload".'
        )
    if outcome == ArcState.DENIED and not reasons.strip():
        raise ArcError("Give the reasons for a denial.")
    if outcome == SEND_BACK and not reasons.strip():
        raise ArcError("Say what needs to change (the owner reads your comments).")
    if appeal and not reasons.strip():
        raise ArcError("Give the board's reasons.")
    citation = citation.strip()
    # Owner 2026-12-09 (0.88.0): "an ARC approval doesn't need a citation": it uses the ARC
    # rule's when there is one. A denial names the section it rests on itself: the review
    # period's section is never its ground (#684). A vote taken at a board meeting has no
    # field for one, and its letter names the meeting.
    if outcome != ArcState.DENIED:
        return citation or _default_citation()
    if not citation and not at_meeting:
        raise ArcError(f"Cite the governing section the denial rests on ({CITATION_EXAMPLE}).")
    return citation


def _vote(
    req,
    *,
    stage,
    outcome,
    reasons,
    conditions,
    citation,
    affects_neighbors,
    at_meeting,
    actor,
    request,
):
    """Record ``actor``'s vote; apply the decision when enough people not
    recused agree. Returns the Decision, or a Pending."""
    if actor is SYSTEM:
        raise ArcError("A decision needs people.")
    if is_recused(actor, req):
        _refuse_recused(actor, req, OUTCOME_ACTIONS.get(outcome, "decide"), request, WorkflowError)
    # Owner 2026-12-09 (0.88.0): one transaction from the referral to the
    # vote, so a refused vote leaves nothing behind (no referral, no agenda
    # item, no half-recorded vote) and every check reads the locked row.
    with transaction.atomic():
        locked = ArcRequest.objects.unscoped("arc vote").select_for_update().get(pk=req.pk)
        wanted = ArcState.APPEAL if stage == VoteStage.APPEAL else ArcState.IN_REVIEW
        if locked.state != wanted:
            raise ArcError("This request is not waiting for that decision.")
        was_referred = locked.referred_stage == stage
        refer_when_due(locked, stage)
        just_referred = not was_referred and locked.referred_stage == stage
        if actor.pk not in eligible_ids(locked, stage):
            if stage == VoteStage.APPEAL:
                raise ArcError(
                    "You took part in the original decision (or are recused), so other board "
                    "members decide this appeal."
                )
            raise ArcError("Only a committee member who is not recused can decide this request.")
        if needs_meeting_reference(locked, stage, actor):
            if not (at_meeting or "").strip():
                raise ArcError("Give the board meeting's minutes or resolution reference.")
        else:
            at_meeting = ""  # a committee member's vote is not a vote at a board meeting
        _require_permit_on_file(locked, outcome, appeal=stage == VoteStage.APPEAL)
        DecisionVote.objects.create(
            request=locked,
            stage=stage,
            round=locked.review_round,
            voter=actor,
            outcome=outcome,
            conditions=conditions.strip(),
            reasons=reasons.strip(),
            citation=citation[:200],
            affects_neighbors=bool(affects_neighbors) and outcome == SEND_BACK,
            at_board_meeting=(at_meeting or "").strip()[:200],
        )
        record_event(
            "arc.decision_vote",
            actor=actor,
            request=request,
            target=locked,
            metadata={"stage": stage, "outcome": outcome, "round": locked.review_round},
        )
        eligible = eligible_ids(locked, stage)
        this = DecisionVote(outcome=outcome, conditions=conditions)
        # BUG-001: votes match only on the same outcome AND the same
        # conditions; different conditions wait for another reviewer.
        matching = [
            v for v in votes_now(locked, stage) if votes_match(v, this) and v.voter_id in eligible
        ]
        need = required_votes(locked, stage)
        returned = _return_if_enough(locked, stage, need, request=request, actor=actor)
        if returned is not None:
            return returned
        if len(matching) < need and just_referred:
            # B5: the referral lowered the votes required; earlier votes
            # for another outcome may now be enough on their own.
            settled = settle_after_referral(locked, stage, request=request)
            if settled is not None:
                return settled
        if len(matching) < need:
            differ = any(
                v.outcome == outcome and not votes_match(v, this) and v.voter_id in eligible
                for v in votes_now(locked, stage)
            )
            return Pending(outcome, len(matching), need, conditions_differ=differ)
        return _apply_agreed(locked, stage, matching, need, actor=actor, request=request)


def decide(
    req: ArcRequest,
    *,
    outcome: str,
    reasons: str = "",
    conditions: str = "",
    citation: str = "",
    affects_neighbors: bool = False,
    at_meeting: str = "",
    actor,
    request=None,
):
    """A committee member's decision vote (owner 2026-12-01): approve,
    approve with conditions, approve pending permit, deny, or send back for
    changes. It takes effect when ``arc.approvals_required`` people not
    recused record the same one in this round; until then a Pending is
    returned. Referred to a board meeting: board members vote, with the
    minutes reference."""
    from core import policy

    if outcome not in OUTCOME_ACTIONS:
        raise ArcError(
            "Choose approve, approve with conditions, approve pending permit, deny or send back."
        )
    if not policy.can(actor, "arc.decide"):
        # Owner 2026-12-09: a committee member always votes; a board member
        # votes only once the request is (or with this vote would be)
        # referred to a board meeting, at that meeting.
        if would_refer(req, VoteStage.REVIEW):
            require(actor, "arc.appeal_decide")
        else:
            require(actor, "arc.decide")
    conditions = permit_conditions(req, outcome, conditions)
    citation = _check_common(outcome, reasons, conditions, citation, appeal=False)
    return _vote(
        req,
        stage=VoteStage.REVIEW,
        outcome=outcome,
        reasons=reasons,
        conditions=conditions,
        citation=citation,
        affects_neighbors=affects_neighbors,
        at_meeting=at_meeting,
        actor=actor,
        request=request,
    )


def agree_with_vote(req: ArcRequest, vote_id, *, actor, request=None):
    """Vote the same outcome on the same conditions as another reviewer's
    current vote, word for word (issue 694). The words come from the stored
    vote, never from the page; a vote its reviewer has changed since is
    refused. ``decide`` makes every check a typed vote gets."""
    # Whoever may not decide learns nothing about the votes.
    from core import policy

    if not policy.can(actor, "arc.decide"):
        require(actor, "arc.appeal_decide" if would_refer(req, VoteStage.REVIEW) else "arc.decide")
    if is_recused(actor, req):
        _refuse_recused(actor, req, "decide", request, WorkflowError)
    # Under the request's lock, the one every vote takes: the vote agreed with can't be
    # replaced, nor the request sent back, between reading it and recording this one.
    with transaction.atomic():
        locked = ArcRequest.objects.unscoped("arc vote").select_for_update().get(pk=req.pk)
        vote = next(
            (v for v in votes_now(locked, VoteStage.REVIEW) if str(v.pk) == str(vote_id)), None
        )
        if vote is None or vote.voter_id == actor.pk or not vote.conditions.strip():
            raise ArcError("That vote has changed since you opened the page. Read it again.")
        return decide(
            locked, outcome=vote.outcome, conditions=vote.conditions, actor=actor, request=request
        )


def _record_decision(
    req,
    *,
    outcome,
    reasons,
    conditions,
    citation,
    actor,
    is_appeal=False,
    deemed=False,
    agreed_by=(),
    at_meeting="",
) -> Decision:
    days = rule("arc.appeal_days")
    appeal_by = (
        timezone.localdate() + datetime.timedelta(days=days)
        if days and not is_appeal and outcome in APPEALABLE
        else None
    )
    decision = Decision.objects.create(
        request=req,
        plain_appeal=True,
        appeal_by=appeal_by,
        outcome=outcome,
        reasons=reasons,
        conditions=conditions,
        citation=citation[:200],
        is_appeal=is_appeal,
        deemed=deemed,
        decided_by=None if actor is SYSTEM else actor,
        agreed_by=list(agreed_by),
        at_board_meeting=(at_meeting or "")[:200],
    )
    # D-ARC-ACK: an approval keeps the exact "About this approval" wording it
    # is sent with (the letter, the email and the request page show it).
    from arc import approval_notice

    approval_notice.record_for(decision)
    ArcRequest.objects.unscoped("decision timestamps").filter(pk=req.pk).update(
        decided_at=decision.decided_at,
        appeal_due_on=appeal_by,
    )
    from arc.notify import queue_decision_email

    queue_decision_email(decision)  # the applicant is emailed after commit
    return decision


def decide_appeal(
    req: ArcRequest,
    *,
    outcome: str,
    reasons: str,
    conditions: str = "",
    citation: str = "",
    at_meeting: str = "",
    actor,
    request=None,
):
    """A board member's vote on an appeal (owner 2026-12-01): it is decided
    when ``arc.appeal_approvals_required`` board members who took no part in
    the original decision, and are not recused, agree. Too few: the next
    board meeting."""
    if outcome not in APPEAL_OUTCOMES:
        raise ArcError("Choose the outcome of the appeal.")
    require(actor, "arc.appeal_decide")
    if outcome != ArcState.APPROVED_WITH_CONDITIONS:
        conditions = ""
    citation = _check_common(outcome, reasons, conditions, citation, appeal=True)
    return _vote(
        req,
        stage=VoteStage.APPEAL,
        outcome=outcome,
        reasons=reasons,
        conditions=conditions,
        citation=citation,
        affects_neighbors=False,
        at_meeting=at_meeting,
        actor=actor,
        request=request,
    )


def record_board_meeting_votes(
    req: ArcRequest,
    *,
    outcome: str,
    reasons: str,
    conditions: str = "",
    at_meeting: str,
    voter_ids,
    actor,
    request=None,
):
    """A board meeting adopted a motion on a request referred to it (0.90.0,
    D195): each board member who voted For the motion on their own device is
    recorded as voting for ``outcome`` at that meeting (named, with the
    minutes or resolution reference), and the decision applies when enough
    agree, exactly as if each had voted here. Returns the Decision or a
    Pending. Called by the board agenda's ARC source, as the chair."""
    stage = vote_stage(req)
    if stage is None or req.referred_stage != stage:
        raise ArcError("This request is not waiting for a board meeting's decision.")
    allowed = APPEAL_OUTCOMES if stage == VoteStage.APPEAL else tuple(OUTCOME_ACTIONS)
    if outcome not in allowed:
        raise ArcError("Choose the ARC outcome the board decided.")
    conditions = permit_conditions(req, outcome, conditions or "")
    citation = _check_common(
        outcome, reasons or "", conditions, "", appeal=stage == VoteStage.APPEAL, at_meeting=True
    )
    at_meeting = single_line(at_meeting)[:200]
    if not at_meeting:
        raise ArcError("Give the board meeting's minutes or resolution reference.")
    with transaction.atomic():
        locked = ArcRequest.objects.unscoped("arc board meeting").select_for_update().get(pk=req.pk)
        # D172 at a board meeting too (CodeRabbit sweep): no full approval
        # while a required township permit is not on file.
        _require_permit_on_file(locked, outcome, appeal=stage == VoteStage.APPEAL)
        eligible = eligible_ids(locked, stage)
        this = DecisionVote(outcome=outcome, conditions=conditions or "")
        # Someone who already voted the same way is not recorded twice; a member who changed
        # their mind at the meeting is recorded with the vote they cast there.
        already = {v.voter_id for v in votes_now(locked, stage) if votes_match(v, this)}
        recorded = 0
        for uid in sorted({int(v) for v in voter_ids}):
            if uid not in eligible or uid in already:
                continue
            DecisionVote.objects.create(
                request=locked,
                stage=stage,
                round=locked.review_round,
                voter_id=uid,
                outcome=outcome,
                conditions=(conditions or "").strip(),
                reasons=(reasons or "").strip(),
                citation=citation[:200],
                at_board_meeting=at_meeting,
            )
            recorded += 1
        record_event(
            "arc.board_meeting_votes",
            actor=actor,
            request=request,
            target=locked,
            metadata={"stage": stage, "outcome": outcome, "votes": recorded},
        )
        matching = [
            v for v in votes_now(locked, stage) if votes_match(v, this) and v.voter_id in eligible
        ]
        need = required_votes(locked, stage)
        if len(matching) < need:
            return Pending(outcome, len(matching), need)
        return _apply_agreed(locked, stage, matching, need, actor=actor, request=request)


def resubmit(req: ArcRequest, *, actor, request=None) -> ArcRequest:
    """The owner resubmits a request sent back for changes: to the neighbors
    first when the committee said the changes affect them, else straight
    back into review (the clock restarts, or continues, by the rule)."""
    action = "resubmit_neighbors" if req.neighbors_again and _has_neighbors(req) else "resubmit"
    return ARC.apply(req, action, actor=actor, request=request)


def may_resubmit(req: ArcRequest, user) -> bool:
    return req.state == ArcState.CHANGES_REQUESTED and owns_lot(user, req)


def resubmit_by(req: ArcRequest):
    """The day a request sent back closes as withdrawn if not sent again."""
    days = rule("arc.resubmit_days")
    if req.state != ArcState.CHANGES_REQUESTED or not req.changes_requested_at or not days:
        return None
    return timezone.localtime(req.changes_requested_at).date() + datetime.timedelta(days=days)


# Open requests whose decision is still the committee's (the review stage):
# waiting for neighbors, submitted, in review, or sent back for changes.
COMMITTEE_STATES = (
    ArcState.NEIGHBORS,
    ArcState.SUBMITTED,
    ArcState.IN_REVIEW,
    ArcState.CHANGES_REQUESTED,
)


def reviewer_shortfalls() -> list[tuple[ArcRequest, int, int]]:
    """Open requests fewer ARC reviewers may decide than decisions are
    required (backlog, 0.47.0 simulation): the applicant is a reviewer, the
    others own or live at the home or a neighboring one, and so on. Returns
    (request, eligible reviewers, decisions required), oldest first, so
    check_coverage and the board's My items can ask for another reviewer.
    A request already referred to a board meeting in this round is left out:
    the board decides that one at the meeting."""
    from core import policy

    need = max(int(rule("arc.approvals_required") or 2), 1)
    from django.contrib.auth import get_user_model

    with system_access("arc reviewer coverage"):
        reqs = list(
            ArcRequest.objects.filter(state__in=COMMITTEE_STATES)
            .exclude(state=ArcState.IN_REVIEW, referred_stage=VoteStage.REVIEW)
            .order_by("created_at", "pk")
        )
        if not reqs:
            return []
        reviewers = _user_ids_with(policy.ARC_REVIEWER)
        # The reviewers' logins read once for every request (D-SPEED-NAV).
        users = list(get_user_model().objects.filter(pk__in=reviewers))
    out = []
    for req in reqs:
        eligible = len(_not_recused_ids(req, reviewers, users))
        if eligible < need:
            out.append((req, eligible, need))
    return out


def refer_short_requests() -> int:
    """Requests in review or under appeal that too few people may decide go
    onto the next board meeting's agenda (once); a review only near its
    deadline, the board asked to appoint another reviewer first, and a
    pending referral cancelled when enough reviewers are back (owner
    2026-12-08, 0.88.0). Each request in its own transaction, on the locked
    row, checked again there (0.88.0 review, B4: a vote or a second sweep
    at the same moment never refers it twice); votes already cast that now
    agree in enough number decide it (B5)."""
    with system_access("arc referral sweep"):
        pks = list(
            ArcRequest.objects.filter(state__in=[ArcState.IN_REVIEW, ArcState.APPEAL]).values_list(
                "pk", flat=True
            )
        )
    count = 0
    for pk in pks:
        with transaction.atomic():
            locked = (
                ArcRequest.objects.unscoped("arc referral sweep")
                .select_for_update()
                .filter(pk=pk)
                .first()
            )
            stage = vote_stage(locked) if locked is not None else None
            if stage is None or locked.referred_stage == stage:
                continue
            if refer_when_due(locked, stage):
                count += 1
                settle_after_referral(locked, stage)
    return count


def voting_ids(req: ArcRequest, stage: str) -> set[int]:
    """Who may cast the next vote: ``eligible_ids``, except that a request
    the vote would refer to the board meeting (short and due) counts as
    referred already (0.88.0 review, B1), so the decision panel offers the
    vote to exactly those the service accepts it from."""
    if req.referred_stage != stage and would_refer(req, stage):
        saved = req.referred_stage
        req.referred_stage = stage
        try:
            return eligible_ids(req, stage)
        finally:
            req.referred_stage = saved
    return eligible_ids(req, stage)


def _counting_votes(req: ArcRequest, stage: str) -> list:
    """The votes in this round that count now: by someone who may vote, and
    carrying the minutes reference when their vote must be at the meeting."""
    eligible = eligible_ids(req, stage)
    committee = committee_ids(req) if stage == VoteStage.REVIEW else set()
    out = []
    for v in votes_now(req, stage):
        if v.voter_id not in eligible:
            continue
        at_meeting_needed = req.referred_stage == stage and v.voter_id not in committee
        if at_meeting_needed and not v.at_board_meeting:
            continue
        out.append(v)
    return out


def _enough_votes(req: ArcRequest, stage: str, need: int) -> list[list]:
    """The groups of matching votes that reach ``need``."""
    votes = _counting_votes(req, stage)
    groups = []
    for v in votes:
        if not any(votes_match(g[0], v) for g in groups):
            groups.append([o for o in votes if votes_match(o, v)])
    return [g for g in groups if len(g) >= need]


def settle_after_referral(req: ArcRequest, stage: str, *, request=None):
    """0.88.0 review (B5): a referral can lower the votes required (at the
    meeting: everyone not recused, up to the rule). Votes already cast that
    now agree in enough number decide the request (applied by the system,
    the voters named), as a new vote would have. Two different outcomes
    both reaching the number decide nothing. Returns the Decision, a Pending
    for a send-back, or None."""
    if vote_stage(req) != stage:
        return None
    need = required_votes(req, stage)
    enough = _enough_votes(req, stage, need)
    if len(enough) != 1:
        return None
    # A permit the board requires since the votes: the approval waits for it (D172). It stops
    # neither the daily job nor another reviewer's vote (stand-in SIR-502).
    try:
        _require_permit_on_file(req, enough[0][0].outcome, appeal=stage == VoteStage.APPEAL)
    except ArcError:
        return None
    return _apply_agreed(req, stage, enough[0], need, actor=SYSTEM, request=request)


RETURN_OUTCOMES = (SEND_BACK, ArcState.APPROVED_PENDING_PERMIT)


def _return_if_enough(req, stage, need, *, actor, request=None):
    """Owner 2026-12-14: in a review, ``arc.return_votes_required`` (1)
    members voting "send back for changes" or "approve pending township
    permit" return the request to the owner at once ("Pending Homeowner
    Update"); a vote to deny goes to the full committee instead (holds it
    in review) unless ``arc.deny_and_return`` is "return". Send back comes first when both were
    voted (the owner revises; the committee asks for any permit after).
    Returns a Pending once it has gone back, else None."""
    if stage != VoteStage.REVIEW:
        return None
    votes = _counting_votes(req, stage)
    want = max(1, min(int(rule("arc.return_votes_required") or 1), need))
    if (rule("arc.deny_and_return") or "wait") == "wait" and any(
        v.outcome == ArcState.DENIED for v in votes
    ):
        return None
    for wanted in RETURN_OUTCOMES:
        group = [v for v in votes if v.outcome == wanted]
        if len(group) >= want:
            return _apply_agreed(req, stage, group, want, actor=actor, request=request)
    return None


def permits_requested(req: ArcRequest) -> str:
    """The township permit(s) the committee asked the owner for: the
    conditions of this round's "approve pending township permit" votes, each
    once (a request returned for a permit before 0.108.0 keeps its
    decision's conditions)."""
    seen, out = set(), []
    for v in votes_now(req, VoteStage.REVIEW):
        if v.outcome == ArcState.APPROVED_PENDING_PERMIT and v.conditions:
            key = normalized_conditions(v.conditions)
            if key not in seen:
                seen.add(key)
                out.append(v.conditions)
    if not out:
        with system_access("arc permit conditions"):
            last = (
                req.decisions.filter(outcome=ArcState.APPROVED_PENDING_PERMIT)
                .order_by("-decided_at", "-pk")
                .first()
            )
        if last is not None and last.conditions and not permit_to_check(last):
            out.append(last.conditions)
    return " ".join(out)


def settle_returns() -> int:
    """Daily: requests in review whose votes already return them to the
    owner under the rules above (votes cast before 0.108.0, or after the
    rule changed) go back now, applied by the system with the voters named."""
    with system_access("arc return sweep"):
        pks = list(ArcRequest.objects.filter(state=ArcState.IN_REVIEW).values_list("pk", flat=True))
    count = 0
    first_error = None
    for pk in pks:
        # One request that raises is skipped (its changes rolled back) and the
        # others still go back; the job fails at the end so it is seen.
        try:
            with transaction.atomic():
                locked = (
                    ArcRequest.objects.unscoped("arc return sweep")
                    .select_for_update()
                    .filter(pk=pk, state=ArcState.IN_REVIEW)
                    .first()
                )
                if locked is None:
                    continue
                need = required_votes(locked, VoteStage.REVIEW)
                if _return_if_enough(locked, VoteStage.REVIEW, need, actor=SYSTEM) is not None:
                    count += 1
        except Exception as exc:
            logger.error(
                "arc.return_sweep_failed", extra={"request_id": pk, "error": type(exc).__name__}
            )
            first_error = first_error or exc
    if first_error is not None:
        raise first_error
    return count


def settle_decisions() -> int:
    """Daily, before the deemed approvals: a request in review or on appeal whose votes
    already agree in enough number (the board lowered the number since they were cast) is
    decided by them, applied by the system with the voters named (#684). Without this a
    denial could turn into an automatic approval at the deadline."""
    with system_access("arc decision sweep"):
        pks = list(
            ArcRequest.objects.filter(state__in=(ArcState.IN_REVIEW, ArcState.APPEAL)).values_list(
                "pk", flat=True
            )
        )
    count = 0
    first_error = None
    for pk in pks:
        try:
            with transaction.atomic():
                locked = (
                    ArcRequest.objects.unscoped("arc decision sweep")
                    .select_for_update()
                    .filter(pk=pk)
                    .first()
                )
                stage = vote_stage(locked)
                if stage is not None and settle_after_referral(locked, stage) is not None:
                    count += 1
        except WorkflowError:
            continue  # a required permit is missing again, or a person decided meanwhile
        except Exception as exc:  # one bad record never holds up the others
            logger.error(
                "arc.decision_sweep_failed", extra={"request_id": pk, "error": type(exc).__name__}
            )
            first_error = first_error or exc
    if first_error is not None:
        raise first_error
    return count


def _apply_agreed(req, stage, matching, need, *, actor, request=None):
    """Apply the decision the ``matching`` votes agree on (BUG-001 rules)."""
    outcome = matching[0].outcome
    agreed = [v.voter_id for v in matching]
    reasons, conditions, citation = _combined(matching)
    neighbors = any(v.affects_neighbors for v in matching)
    meeting = next((v.at_board_meeting for v in matching if v.at_board_meeting), "")
    action = "decide_appeal" if stage == VoteStage.APPEAL else OUTCOME_ACTIONS[outcome]
    t = ARC.transitions[action]
    applier = actor if actor is not SYSTEM and can(actor, t.permission) else SYSTEM
    req = ARC.apply(req, action, actor=applier, note=reasons, request=request)
    if outcome == SEND_BACK:
        ArcRequest.objects.unscoped("send back").filter(pk=req.pk).update(neighbors_again=neighbors)
        # no decision letter: not a decision
        return Pending(outcome, len(matching), need, applied=True)
    if outcome == ArcState.APPROVED_PENDING_PERMIT and stage == VoteStage.REVIEW:
        # Owner 2026-12-14: waiting for the township permit is not an
        # approval: no decision, letter or appeal; the owner is asked for the
        # permit(s) and the committee approves once one member has checked it.
        return Pending(outcome, len(matching), need, applied=True)
    return _record_decision(
        req,
        outcome=outcome,
        reasons=reasons,
        conditions=conditions,
        citation=citation,
        actor=actor,
        is_appeal=stage == VoteStage.APPEAL,
        agreed_by=agreed,
        at_meeting=meeting,
    )


def lapse_unresubmitted(today: datetime.date | None = None) -> int:
    """Daily: a request sent back and not resubmitted within
    ``arc.resubmit_days`` closes as withdrawn (never denied)."""
    days = rule("arc.resubmit_days")
    if not days:
        return 0
    # Whole days: the last day the owner was told (``resubmit_by``) is theirs to the end (#684).
    first = (today or timezone.localdate()) - datetime.timedelta(days=days)
    cutoff = timezone.make_aware(datetime.datetime.combine(first, datetime.time()))
    with system_access("lapse sent-back requests"):
        stale = list(
            ArcRequest.objects.filter(
                state=ArcState.CHANGES_REQUESTED, changes_requested_at__lt=cutoff
            )
        )
    count = 0
    for req in stale:
        try:
            ARC.apply(
                req,
                "lapse",
                actor=SYSTEM,
                note=f"Not resubmitted within {days} days: closed as withdrawn.",
            )
        except WorkflowError:
            continue
        count += 1
    return count


def size_lines(req: ArcRequest, rules=None) -> list[str]:
    """The sizes the owner gave, with the unit and the board's limit, for the
    request page, the list's export and the decision letter (D172): the
    requirement rests on a number, so the people deciding see it."""
    rules = permit_rules() if rules is None else rules
    out = []
    for name, value in (req.project_sizes or {}).items():
        rule = rules.get(name)
        if rule is None or rule.permit_rule != permits.ABOVE_SIZE or not rule.permit_threshold:
            continue
        out.append(
            f"{name}: {permits.show_number(value)} {rule.permit_unit} "
            f"(a permit is needed above {permits.threshold_text(rule)})"
        )
    return out


# The owner may give or correct a size while the request is open and before a
# decision (owner 2026-12-04); a draft or a request sent back uses the edit page.
SIZE_STATES = {
    ArcState.DRAFT,
    ArcState.NEIGHBORS,
    ArcState.SUBMITTED,
    ArcState.IN_REVIEW,
    ArcState.CHANGES_REQUESTED,
}


def size_kinds(req: ArcRequest) -> list:
    """The kinds on the request that the board asks a size for."""
    rules = permit_rules()
    return [
        rules[n]
        for n in req.type_names
        if n in rules and rules[n].permit_rule == permits.ABOVE_SIZE and rules[n].permit_threshold
    ]


def set_project_sizes(req: ArcRequest, sizes: dict, *, actor, request=None) -> ArcRequest:
    """The owner gives or corrects the size of a kind the board has a size rule
    for, while the request is open and before a decision. Each change keeps
    the earlier values as an append-only revision, shown to reviewers."""
    from arc.models import ArcRequestRevision

    require(actor, "arc.submit")
    allowed = {k.name for k in size_kinds(req)}
    clean = {}
    for name, value in (sizes or {}).items():
        if value in (None, ""):
            continue
        if name not in allowed:
            raise ArcError("The board does not ask for a size for that type of project.")
        size = permits.parse_size(value)
        if size is None:
            raise ArcError(f"Enter the size of the {name.lower()} as a number above zero.")
        clean[name] = permits.show_number(size)
    with transaction.atomic(), system_access("arc project size"):
        req = ArcRequest.objects.select_for_update().get(pk=req.pk)
        if req.state not in SIZE_STATES:
            raise ArcError("The size can no longer be changed: the committee has decided.")
        if not owns_lot(actor, req):
            raise ArcError("Only an owner of this home can give the size.")
        current = dict(req.project_sizes or {})
        merged = {**current, **clean}
        if merged == current:
            return req
        ArcRequestRevision.objects.create(
            request=req,
            edited_by=actor,
            was_submitted=req.submitted_at is not None,
            title=req.title,
            description=req.description,
            project_types=req.type_names,
            project_sizes=current,
            planned_start=req.planned_start,
            planned_completion=req.planned_completion,
            locations=req.location_codes,
            location_detail=req.location_detail,
            materials=req.materials,
        )
        req.project_sizes = merged
        req.save(update_fields=["project_sizes"])
    record_event(
        "arc.size_changed",
        actor=actor,
        request=request,
        target=req,
        metadata={"kinds": " ".join(sorted(clean))},
    )
    return req


def permit_label(kind: str = "") -> str:
    """The label of a permit upload, optionally tagged with the kind it covers."""
    return f"{PERMIT_LABEL}: {kind}"[:200] if kind else PERMIT_LABEL


def permit_kind(label: str) -> str:
    """The kind a permit label is tagged with ("" = the whole request)."""
    return label[len(PERMIT_LABEL) :].lstrip(": ").strip() if label.startswith(PERMIT_LABEL) else ""


def all_permit_files(req: ArcRequest) -> list:
    """Every permit upload, whenever it was added and whatever the state:
    uploaded files stay, listed on the board side too (D172)."""
    from documents.attachments import attachments_for

    return list(
        attachments_for(req).filter(label__startswith=PERMIT_LABEL).order_by("uploaded_at", "pk")
    )


def _latest_return(req: ArcRequest):
    with system_access("arc permit returns"):
        return (
            WorkflowEvent.objects.filter(
                workflow="arc", object_id=str(req.pk), action="return_permit"
            )
            .order_by("-created_at")
            .values_list("created_at", flat=True)
            .first()
        )


def _scan_passed(attachment) -> bool:
    """The file may be opened by reviewers (one rule for every stored file)."""
    from documents.attachments import current_scan
    from documents.services import scan_allows_download

    return scan_allows_download(current_scan(attachment))


def permit_files(req: ArcRequest) -> list:
    """The permit files that count (D119, D172): everything uploaded before or
    after the first conditional approval, so an owner who uploaded early can
    send it straight away. A permit the committee returned does not count
    again (only files added after the latest return do), and a file whose scan
    did not pass is not on file, because reviewers cannot open it."""
    returned = _latest_return(req)
    return [
        f
        for f in all_permit_files(req)
        if (returned is None or f.uploaded_at >= returned) and _scan_passed(f)
    ]


def permit_required_kinds(req: ArcRequest, rules=None) -> list[str]:
    """The kinds the board's rules require a permit for now (a size rule with
    no size given counts until the size is given). Computed from the current
    rules each time, so a rule or size change takes effect at once."""
    return permit_summary(req, rules).required_names


def permit_gap(req: ArcRequest, rules=None, files=None) -> list[str]:
    """The required kinds with no permit on file. A permit upload that names
    no kind covers the whole request; one tagged with a kind covers that kind."""
    required = permit_required_kinds(req, rules)
    if not required:
        return []
    labels = [f.label for f in (permit_files(req) if files is None else files)]
    if PERMIT_LABEL in labels:
        return []
    tagged = {permit_kind(label) for label in labels}
    return [name for name in required if name not in tagged]


def permit_status(req: ArcRequest) -> dict:
    """What reviewers and the owner see: required or not, and on file or not."""
    required = permit_required_kinds(req)
    files = all_permit_files(req)
    counted = {f.pk for f in permit_files(req)}
    for f in files:
        f.counts = f.pk in counted
        f.permit_kind = permit_kind(f.label)
    missing = permit_gap(req, files=[f for f in files if f.counts]) if required else []
    return {
        "required": bool(required),
        "names": required,
        "sizes": size_lines(req),
        "files": files,
        "missing": missing,
        "on_file": bool(required) and not missing,
        "text": permits.requirement_sentence(required) if required else "",
    }


def _require_permit_on_file(
    req: ArcRequest, outcome: str, *, appeal: bool, confirming: bool = False
) -> None:
    """D172: no full approval while a required permit is not on file."""
    if outcome not in FULL_APPROVALS:
        return
    missing = permit_gap(req)
    if not missing:
        return
    names = permits.join_names(missing)
    if confirming:
        raise ArcError(
            f"The board requires a township permit for {names} and it is not on file, so the "
            "permit cannot be confirmed yet. Return it and ask the owner to upload the rest."
        )
    if appeal:
        raise ArcError(
            f"The board requires a township permit for {names} and none is on file, so the "
            "appeal cannot be approved yet. The owner can upload it on the request page; "
            "until then you can deny or wait."
        )
    raise ArcError(
        f"The board requires a township permit for {names} and none is on file, so this "
        "cannot be fully approved yet. Approve pending the township permit instead (the "
        "owner then uploads it), send it back, or deny."
    )


def add_permit_files(
    req: ArcRequest, uploads, *, actor, request, kind: str = "", error_tags: str = ""
) -> int:
    """D119, D172: the owner of the home uploads the township permit(s)
    through the normal upload path (type check, scan, private storage), in
    any open state, as permit files kept apart from the ordinary
    attachments. Outside the states where the committee asked for the permit,
    only while the board's rules require one."""
    from arc.signoffs import hold_answers
    from documents import attachments
    from documents.validation import convert_ahead

    require(actor, "arc.submit")
    uploads = list(uploads)
    convert_ahead(*uploads[: attachments.MAX_FILES_PER_UPLOAD])  # before the lock
    with transaction.atomic(), system_access("add permit to arc request"):
        hold_answers(req)  # first: an answer or an upload takes it too
        req = ArcRequest.objects.select_for_update().get(pk=req.pk)
        if req.state not in PERMIT_UPLOAD_STATES:
            raise ArcError("A permit cannot be added to a request that is closed.")
        if not owns_lot(actor, req):
            raise ArcError("Only an owner of this home can upload the permit.")
        if req.state not in PERMIT_STATES and not permit_required_kinds(req):
            raise ArcError("The board does not require a township permit for this request.")
        kind = (kind or "").strip()
        if kind and kind not in req.type_names:
            raise ArcError("Choose one of the types of project on this request.")
        added = attachments.attach_many(
            request, req, uploads, actor=actor, label=permit_label(kind), error_tags=error_tags
        )
    if added:
        record_event(
            "arc.permit_uploaded",
            actor=actor,
            request=request,
            target=req,
            metadata={"files": added, "kind_tagged": bool(kind)},
        )
    return added


def decide_permit(
    req: ArcRequest,
    *,
    outcome: str,
    reasons: str = "",
    citation: str = "",
    actor,
    request=None,
) -> Decision | None:
    """D119: the committee checks the permit. ``approved`` gives the full
    approval (a new Decision and letter), ``denied`` a denial (appealable),
    ``returned`` sends it back to the owner with the reasons (no decision:
    the conditional approval stands). Recusal and own matters as for any
    decision."""
    action = {
        ArcState.APPROVED: "confirm_permit",
        ArcState.DENIED: "deny_after_permit",
        "returned": "return_permit",
    }.get(outcome)
    if action is None:
        raise ArcError("Choose confirm, return or deny.")
    if outcome != ArcState.APPROVED and not reasons.strip():
        raise ArcError("Give the reasons (what does not match).")
    citation = citation.strip()
    # Owner 2026-12-14: confirming a permit needs no citation; a denial does, its own.
    if outcome != ArcState.DENIED:
        citation = citation or _default_citation()
    elif not citation:
        raise ArcError(f"Cite the governing section the denial rests on ({CITATION_EXAMPLE}).")
    _refuse_recused(actor, req, action, request, WorkflowError)
    # Owner 2026-12-14 (card, after the 0.108 review's BUG-001): any committee
    # member checks and confirms a submitted permit, also the one whose vote
    # asked for it (D-ARC-RETURN).
    _require_permit_on_file(req, outcome, appeal=False, confirming=True)
    with transaction.atomic():
        req = ARC.apply(req, action, actor=actor, note=reasons, request=request)
        if outcome == "returned":
            from arc.notify import notify_permit_returned

            notify_permit_returned(req)
            return None
        return _record_decision(
            req,
            outcome=outcome,
            reasons=reasons,
            conditions="",
            citation=citation,
            actor=actor,
        )


# The condition of a deemed approval whose permit is uploaded already (D-ARC-LOOK).
PERMIT_TO_CHECK = "A committee member checks the township permit you uploaded."


def permit_to_check(decision) -> bool:
    return decision.deemed and decision.conditions == PERMIT_TO_CHECK


def apply_deemed_approvals(today: datetime.date | None = None) -> int:
    """Daily: approve requests whose review clock ran out, if the Declaration says so.

    Only requests still *in review* are deemed approved. A conditional
    approval pending a township permit (D119) is a decision made within the
    review period, so the clock has been met; the permit check that follows
    is never deemed approved (the full approval needs a person to confirm
    the permit). D172: when a permit the board requires is not on file, the
    expired clock gives a deemed approval pending the permit, never a full
    one, so the requirement cannot be bypassed by waiting. D-ARC-LOOK: one
    that is on file goes to the committee's permit check, since nobody has
    looked at it yet."""
    from arc.review_emails import tell_deemed

    if not rule("arc.deemed_approval"):
        return 0
    today = today or timezone.localdate()
    _, citation = rule_with_citation("arc.deemed_approval")
    count = 0
    with system_access("deemed approvals"):
        overdue = list(ArcRequest.objects.filter(state=ArcState.IN_REVIEW, review_due_on__lt=today))
    first_error = None
    for req in overdue:
        try:
            if applicant_left(req):
                # Never an approval for someone who no longer owns the home (#706):
                # a sale recorded late or step by step is closed here instead.
                _close_sold(req, _left_on(req))
                continue
            need = required_votes(req, VoteStage.REVIEW)
            agreed = _enough_votes(req, VoteStage.REVIEW, need)
            if len(agreed) == 1 and agreed[0][0].outcome == ArcState.DENIED:
                continue  # denied by its votes: applying them failed, the next run tries again
            with transaction.atomic():
                # D172: a required permit cannot be bypassed by the clock. The
                # deemed approval then stands pending the permit; a person
                # still confirms it before the full approval.
                uploaded = permit_files(req)
                missing = permit_gap(req, files=uploaded)
                to_check = bool(uploaded) and not missing
                if to_check:
                    outcome = ArcState.APPROVED_PENDING_PERMIT
                    action, conditions = "approve_pending_permit", PERMIT_TO_CHECK
                elif missing:
                    outcome = ArcState.APPROVED_PENDING_PERMIT
                    action = "approve_pending_permit"
                    conditions = (
                        "Upload the township permit for " + permits.join_names(missing) + "."
                    )
                else:
                    outcome, action, conditions = ArcState.APPROVED, "approve", ""
                token = _deeming.set(True)
                try:
                    req = ARC.apply(
                        req, action, actor=SYSTEM, note="Deemed approved: review period expired."
                    )
                finally:
                    _deeming.reset(token)
                decision = _record_decision(
                    req,
                    outcome=outcome,
                    reasons="Review period expired.",
                    conditions=conditions,
                    citation=citation or "deemed-approval rule",
                    actor=SYSTEM,
                    deemed=True,
                )
                if to_check:
                    ARC.apply(req, "submit_permit", actor=SYSTEM)
                tell_deemed(decision)
        except WorkflowError:
            # Decided by a person in the meantime: leave it, carry on with the rest.
            continue
        except Exception as exc:  # one bad record never holds up the others
            logger.error(
                "arc.deemed_failed", extra={"arc_id": req.pk, "exc_type": type(exc).__name__}
            )
            first_error = first_error or exc
            continue
        count += 1
    if first_error is not None:
        raise first_error
    return count


def _left_on(req: ArcRequest) -> datetime.date | None:
    """The day the home was sold: the applicant owned it and no longer does,
    and neither does anyone who owned it with them when they asked. None while
    one of them still owns it, and when the applicant never did (a request
    staff entered for someone else)."""
    from community.models import Ownership
    from community.services import owners_all_left

    with system_access("arc: has the applicant sold"):
        owned = Ownership.objects.filter(lot_id=req.lot_id, person_id=req.applicant_id).exists()
    return owners_all_left(req.lot_id, req.created_at) if owned else None


def applicant_left(req: ArcRequest) -> bool:
    """The home was sold since the applicant asked (``_left_on``)."""
    return _left_on(req) is not None


def _close_sold(req: ArcRequest, sold_on: datetime.date | None) -> bool:
    """Close one open request as withdrawn because the home was sold, and tell
    the committee in one line (after commit). False when a person got there first."""
    when = f" on {long_date(sold_on)}" if sold_on else ""
    try:
        req = ARC.apply(
            req, "sold", actor=SYSTEM, note=f"The home was sold{when}: closed as withdrawn."
        )
    except WorkflowError:
        return False

    def tell():
        from comms import threads

        try:
            threads.notify_staff("arc", req, event="home_sold")
        except Exception as exc:  # mail trouble never undoes the sale
            logger.warning("arc.sold_notice_failed", extra={"exc_type": type(exc).__name__})

    transaction.on_commit(tell)
    return True


def close_sold_requests() -> int:
    """Daily: the same for a sale that was recorded step by step, or dated
    ahead, so no page or clock is needed to notice it."""
    with system_access("arc: open requests of owners who left"):
        open_ones = list(ArcRequest.objects.filter(state__in=SALE_CLOSES))
    count, first_error = 0, None
    for req in open_ones:
        try:
            sold_on = _left_on(req)
            if sold_on is not None and _close_sold(req, sold_on):
                count += 1
        except Exception as exc:  # one bad record never holds up the others
            logger.error(
                "arc.sold_close_failed", extra={"arc_id": req.pk, "exc_type": type(exc).__name__}
            )
            first_error = first_error or exc
    if first_error is not None:
        raise first_error
    return count


def close_for_sale(lot, *, sold_on: datetime.date | None = None) -> int:
    """A home was sold (``community.services.transfer_lot``): every request an
    owner who left had open on it closes as withdrawn, by the portal itself
    (review 12-25, #706). The seller could no longer withdraw it, the buyer
    cannot see it, and an expired review clock would have approved it. Drafts
    too, so nothing stale is left behind. Returns how many were closed."""
    with system_access("arc: close the sellers' open requests"):
        open_ones = list(ArcRequest.objects.filter(lot_id=lot.pk, state__in=SALE_CLOSES))
    return sum(1 for req in open_ones if applicant_left(req) and _close_sold(req, sold_on))


NO_WORK = "Do not start this work. It has not been approved."
# Owner 2026-12-24: one appeal, then a final decision, so nothing goes round in circles.
APPEAL_FINAL = "This is the board's final decision on this request. It cannot be appealed again."


def long_date(day) -> str:
    return f"{day:%B} {day.day}, {day.year}"


def decision_letter(req: ArcRequest, decision: Decision, *, private_address: bool = False) -> bytes:
    """The decision letter. The address block is the home's street address;
    the applicant's own mailing address (D44) only with ``private_address``,
    for the applicant themselves or the board (SEC-002: never ARC
    reviewers, who get no owner contact data from their role)."""
    profile = CommunityProfile.get()
    with system_access("decision letter"):
        lot, applicant = req.lot, req.applicant
    outcome = dict(ArcState.choices)[decision.outcome]
    if private_address:
        from community.services import postal_address

        address, _source = postal_address(applicant, lot)
    else:
        from community.services import home_mailing_address

        address = home_mailing_address(lot)
    # House style (0.58.0): the applicant at the envelope window.
    body = pdf.letter_opening(
        recipient=[
            pdf.plain(applicant.display_name),
            *[pdf.plain(x) for x in (address or "").splitlines() if x.strip()],
        ],
        date=timezone.localtime(decision.decided_at).date(),
        name=profile.legal_name,
        before_subject=[
            "Architectural Review Committee"
            if not decision.is_appeal
            else "Board of Directors - appeal decision"
        ],
        subject=f"Re: {req.title} (request #{req.pk})",
        salutation=f"Dear {pdf.plain(applicant.display_name)},",
    )
    body += [
        ("para", f"Home: {pdf.plain(lot.legal_label)}"),
        *[("para", f"Size given: {pdf.plain(line)}") for line in size_lines(req)],
        (
            "para",
            f"Decision: **{outcome}**"
            + (" (deemed approval: the review period expired)" if decision.deemed else ""),
        ),
    ]
    if decision.outcome == ArcState.DENIED and decision.plain_appeal:
        # Owner 2026-12-24: every denial says so, the board's on appeal too.
        body += [("para", f"**{NO_WORK}**")]
    from arc import approval_notice

    notice = approval_notice.notice_for(decision)
    ack_box = notice is not None and notice.ack_box
    asks = ack_box and not approval_notice.covered_earlier(decision)
    if asks:
        # Owner 2026-12-24: what the owner must do comes right under the decision.
        body += [("action", approval_notice.letter_box(req))]
    appeal_box = (
        decision.plain_appeal and decision.outcome == ArcState.DENIED and not decision.is_appeal
    )
    if appeal_box:
        body += [("action", approval_notice.appeal_box(req, decision))]
    if decision.conditions:
        body += [("normal", "**Conditions:**"), *pdf.paragraphs(pdf.plain(decision.conditions))]
    if decision.reasons:
        body += [("normal", "**Reasons:**"), *pdf.paragraphs(pdf.plain(decision.reasons))]
    if permit_to_check(decision):
        body += [
            (
                "para",
                "This approval is conditional. Do not start any work yet: a committee member "
                "checks that the permit matches the project, and then sends the full approval.",
            ),
        ]
    elif decision.outcome == ArcState.APPROVED_PENDING_PERMIT:
        body += [
            (
                "para",
                "This approval is conditional. Before any work starts, upload the township "
                f"permit(s) named above on the request in the owner portal at "
                f"{pdf.portal_address()}; the committee "
                "checks that they match the approved project and then sends the full approval.",
            ),
        ]
    from arc.signoffs import answer_line, recorded_answers

    answers = recorded_answers(req)
    if answers:
        # D142: each neighbor's name and the address they acknowledged for,
        # as recorded when they signed.
        body += [("normal", "**Neighbor acknowledgments:**")]
        body += [("small", answer_line(a)) for a in answers]
        body.append(("space", ""))
    # Owner 2026-12-12 (replacing 2026-12-01): the letter never names who
    # decided; it is signed by the committee (or the board on appeal). Who
    # voted stays on the request's page and in the votes.
    if decision.at_board_meeting.startswith(WRITTEN_CONSENT):
        body += [("para", f"Board decision: {decision.at_board_meeting}")]
    elif decision.at_board_meeting:
        body += [("para", f"At the board meeting: {decision.at_board_meeting}")]
    if decision.citation:  # an approval may have none (owner 2026-12-09)
        body += [("para", f"Governing provision: {decision.citation}")]
    if notice is not None:
        # D-ARC-ACK: the wording this approval was sent with, never today's.
        body += [("normal", f"**{approval_notice.HEADING}**")]
        body += [("para", pdf.plain(p)) for p in approval_notice.paragraphs(notice.text)]
    if notice is not None and not ack_box:
        # An approval from before the box: its letter stays as it was sent.
        body += [
            (
                "para",
                "Please acknowledge this approval on the request in the owner portal at "
                f"{pdf.portal_address()} (Acknowledge Approval) before you start the work.",
            )
        ]
    if decision.plain_appeal and decision.is_appeal and decision.outcome in APPEALABLE:
        body += [("para", APPEAL_FINAL)]
    elif decision.plain_appeal and decision.outcome == ArcState.APPROVED_WITH_CONDITIONS:
        until = f" until {long_date(decision.appeal_by)}" if decision.appeal_by else ""
        body += [
            (
                "para",
                "If you disagree with the conditions, you may appeal this decision to the board, "
                f"once, through the owner portal at {pdf.portal_address()}{until}.",
            ),
        ]
    elif (
        not decision.plain_appeal
        and req.appeal_due_on
        and not decision.is_appeal
        and decision.outcome in APPEALABLE
    ):
        # A letter from before D-APPEAL-CLEAR stays as it was sent. The
        # deadline fixed when the decision was made, not today's rule.
        body += [
            (
                "para",
                f"You may appeal this decision to the board through the owner portal at "
                f"{pdf.portal_address()} until {req.appeal_due_on:%B} "
                f"{req.appeal_due_on.day}, {req.appeal_due_on.year}.",
            ),
        ]
    body += pdf.letter_closing(
        [
            "Architectural Review Committee" if not decision.is_appeal else "Board of Directors",
            profile.legal_name,
        ]
    )
    generated = f"Generated by the association's owner portal at {pdf.portal_address()}."
    body += [("gap", ""), ("small", generated)]
    # One code per letter (D-ONE-QR): the acknowledgment's, when there is one.
    box = pdf.prefer_email_box("arc_decision", qr=not (asks or appeal_box))
    # One sheet (owner 2026-12-12): tighter type when needed, and the email
    # box left out only if the letter itself would otherwise run over.
    return pdf.fit_one_page([*body, *box], title=f"ARC decision {req.pk}", drop_last=len(box))


def assert_decision_action_not_generic(action: str) -> None:
    if action in DECISION_ACTIONS:
        raise WorkflowError("Use the decision form for this step.")


# --- Project types (board-configured) ---------------------------------------------------

from arc.models import ArcProjectType  # noqa: E402


def active_project_types():
    return list(ArcProjectType.objects.filter(active=True))


def permit_rules() -> dict[str, ArcProjectType]:
    """Every kind (retired too: old requests still name them) that has a
    township permit rule, by name; a renamed kind also by the names it had,
    unless another kind (with a rule or not) has that name now. The rule under a
    former name carries that name, the one the request, its sizes and its permits have."""
    kinds = list(ArcProjectType.objects.all())
    now = {t.name for t in kinds}
    former: dict[str, ArcProjectType] = {}
    for t in kinds:  # two kinds had the name: the first, as project_type_named reads it
        for old in t.former_names:
            if old not in now:
                former.setdefault(old, t)
    return {
        **{old: _named(t, old) for old, t in former.items() if t.permit_rule},
        **{t.name: t for t in kinds if t.permit_rule},
    }


def _named(kind: ArcProjectType, name: str) -> ArcProjectType:
    """A copy to read the rule from, never saved."""
    out = copy.copy(kind)
    out.name = name
    return out


def project_type_named(name: str) -> ArcProjectType | None:
    """The kind an older or newer request names: by its name, else by one it had."""
    return (
        ArcProjectType.objects.filter(name=name).first()
        or ArcProjectType.objects.filter(former_names__contains=[name]).first()
    )


def permit_summary(req: ArcRequest, rules=None) -> permits.Summary:
    """The township permit rules applied to a request: what the board's rules
    say about the kinds and sizes on it (D172: where a permit is required, a
    full approval needs it on file)."""
    return permits.summarize(
        req.type_names, req.project_sizes, permit_rules() if rules is None else rules
    )


def with_permit_hints(rows) -> list:
    """Rows of ARC requests with their permit finding worked out once (lists)."""
    rules = permit_rules()
    rows = list(rows)
    for r in rows:
        r._permit_summary = permit_summary(r, rules)
    # D172: "Permit required" or "Permit on file", by the same rule as the vote.
    for r in rows:
        r.permit_on_file = bool(r._permit_summary.required) and not permit_gap(r, rules)
    return rows


def permit_required_ids(queryset) -> list[int]:
    """The requests in ``queryset`` the board requires a township permit for
    (a size rule with no size given counts), for the list's filter."""
    rules = permit_rules()
    if not rules:
        return []
    ids = []
    for r in queryset.select_related(None).only(
        "pk", "project_type", "project_types", "project_sizes"
    ):
        if permit_summary(r, rules).required:
            ids.append(r.pk)
    return ids


permit_likely_ids = permit_required_ids  # the 0.73.0 name


def save_project_type(
    *,
    name: str,
    guidance: str = "",
    citation: str = "",
    active: bool = True,
    sort_order: int = 100,
    permit_rule: str = "",
    permit_threshold=None,
    permit_unit: str = "",
    permit_note: str = "",
    permit_citation: str = "",
    project_type: ArcProjectType | None = None,
    actor,
    request=None,
) -> ArcProjectType:
    """Add or change a project type, with its township permit rule (only
    ``arc.configure``). Renaming keeps old requests' recorded name."""
    require(actor, "arc.configure")
    permit_rule = (permit_rule or "").strip()
    if permit_rule not in permits.RULES | {""}:
        raise ArcError("Choose whether a township permit is needed.")
    threshold = None
    if permit_rule == permits.ABOVE_SIZE:
        threshold = permits.parse_size(permit_threshold, exact=True)
        if threshold is None:
            raise ArcError(
                "Enter the size above which a permit is needed, as a number of at least 0.01 "
                "with at most two decimals."
            )
        if (permit_unit or "") not in permits.UNITS:
            raise ArcError("Choose what the size is measured in.")
    else:
        permit_unit = ""
    name = " ".join((name or "").split())[:60]
    if not name:
        raise ArcError("A project type needs a name.")
    from django.db import IntegrityError

    fields = {
        "name": name,
        "guidance": (guidance or "").strip()[:4000],
        "citation": " ".join((citation or "").split())[:200],
        "active": bool(active),
        "sort_order": max(0, min(int(sort_order or 100), 999)),
        "permit_rule": permit_rule,
        "permit_threshold": threshold,
        "permit_unit": permit_unit if permit_rule == permits.ABOVE_SIZE else "",
        "permit_note": " ".join((permit_note or "").split())[:300] if permit_rule else "",
        "permit_citation": " ".join((permit_citation or "").split())[:200] if permit_rule else "",
    }
    before = {}
    if project_type is not None:
        before = {
            "permit_rule": project_type.permit_rule or "unset",
            "permit_threshold": str(project_type.permit_threshold or ""),
            "permit_unit": project_type.permit_unit,
        }
    try:
        with transaction.atomic():
            if project_type is None:
                project_type = ArcProjectType.objects.create(**fields)
            else:
                project_type = ArcProjectType.objects.select_for_update().get(pk=project_type.pk)
                if project_type.name != name:
                    old = [n for n in project_type.former_names if n != name]
                    fields["former_names"] = [*old, project_type.name]
                ArcProjectType.objects.filter(pk=project_type.pk).update(**fields)
                project_type.refresh_from_db()
    except IntegrityError as exc:
        raise ArcError("A project type with that name already exists.") from exc
    record_event(
        "arc.project_type_saved",
        actor=actor,
        request=request,
        target=project_type,
        metadata={
            "active": project_type.active,
            "permit_rule": project_type.permit_rule or "unset",
            "permit_threshold": str(project_type.permit_threshold or ""),
            "permit_unit": project_type.permit_unit,
            # Rule settings, not personal data: what it was, so a change can be told.
            **{f"was_{k}": v for k, v in before.items()},
        },
    )
    return project_type
