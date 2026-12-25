from __future__ import annotations

import datetime

from django.db import transaction
from django.utils import timezone

from audit.services import record_event
from community.models import CommunityProfile, Person
from community.rules import rule, rule_with_citation
from compliance.models import OwnerResponse, Violation, ViolationCategory, ViolationState
from core import conflicts, pdf
from core.policy import SYSTEM, require, roles_for
from core.scoping import system_access
from core.workflow import Stages, Transition, Workflow, outcome, stage, you_or

S = ViolationState


class ComplianceError(ValueError):
    pass


def _lot_owner(obj, actor):
    if actor is not SYSTEM and obj.lot_id in roles_for(actor).owned_lot_ids:
        return None
    return "Only an owner of this home can respond."


def _set_cure_by(obj, actor):
    days = rule("violation.cure_days")
    obj.noticed_at = timezone.now()
    obj.cure_by = timezone.localdate() + datetime.timedelta(days=days) if days else None
    obj.save(update_fields=["noticed_at", "cure_by"])


VIOLATION = Workflow(
    "violation",
    [
        Transition(
            "send_notice",
            {S.OPEN},
            S.NOTICED,
            "violation.manage",
            "Send notice",
            after=_set_cure_by,
            confirm=(
                "Record the notice? The date to fix it by starts today. Then send the "
                "letter by email or paper mail from this page: the owner gets nothing until you do."
            ),
        ),
        Transition(
            "respond",
            {S.NOTICED, S.HEARING},
            S.RESPONDED,
            "lot.view_own",
            "Owner response",
            guard=_lot_owner,
        ),
        Transition(
            "schedule_hearing",
            {S.NOTICED, S.RESPONDED},
            S.HEARING,
            "violation.manage",
            "Schedule hearing",
            note_required=True,
            confirm="Schedule a hearing? The owner sees your note with the date and place.",
        ),
        Transition(
            "mark_cured",
            {S.NOTICED, S.RESPONDED, S.HEARING},
            S.CURED,
            # A decision about the owner, after a hearing or otherwise: the
            # board's alone, never the manager's (owner decision 2026-11-26, D49).
            "violation.decide",
            "Mark cured (board)",
            confirm="Mark this as fixed? The owner is no longer asked to act.",
        ),
        Transition(
            "uphold",
            {S.HEARING, S.RESPONDED},
            S.UPHELD,
            "violation.decide",
            "Uphold the notice (board)",
            note_required=True,
            confirm=(
                "Uphold this violation? The owner is told the board's "
                "decision and any fine that follows."
            ),
        ),
        Transition(
            "dismiss",
            {S.OPEN, S.NOTICED, S.RESPONDED, S.HEARING},
            S.DISMISSED,
            "violation.decide",
            "Withdraw the notice (board)",
            note_required=True,
            confirm="Withdraw this notice? It closes with no action against the owner.",
        ),
        Transition(
            "close",
            {S.CURED, S.UPHELD},
            S.CLOSED,
            "violation.manage",
            "Close",
            confirm="Close this record? It stays in the home's history.",
        ),
    ],
    # The stage tracker (D99). "Reported" is the board's alone: owners see a
    # violation only once its notice is sent (review A7).
    stages=Stages(
        "compliance.violation",
        [
            stage(
                "Reported", S.OPEN, staff_only=True, who="The board: send the notice or dismiss it"
            ),
            stage(
                "Notice sent",
                S.NOTICED,
                who=you_or(
                    "violation.view_all", "The owner: fix it or respond", "You: fix it or respond"
                ),
            ),
            stage("Owner responded", S.RESPONDED, who="The board: decide"),
            stage("Hearing", S.HEARING, branch=True, who="The board: hold the hearing and decide"),
            stage("Decided", S.CURED, S.UPHELD, who="The board: close it"),
            stage("Closed", S.CLOSED),
        ],
        [outcome("Dismissed", S.DISMISSED)],
        due=lambda obj: obj.cure_by if obj.state == S.NOTICED else None,
        labels=dict(S.choices),
        staff_permission="violation.view_all",
    ),
)


def report(
    *, lot, category: str, description: str, observed_on=None, actor, request=None
) -> Violation:
    require(actor, "violation.manage")
    if category not in ViolationCategory.values or not description.strip():
        raise ComplianceError("Choose a category and describe what was observed.")
    v = Violation.objects.create(
        lot=lot,
        category=category,
        description=description.strip(),
        observed_on=observed_on or timezone.localdate(),
        reported_by=actor,
    )
    record_event(
        "violation.reported",
        actor=actor,
        request=request,
        target=v,
        metadata={"lot_id": lot.pk, "category": category},
    )
    return v


def respond(violation: Violation, *, text: str, actor, request=None) -> OwnerResponse:
    if not text.strip():
        raise ComplianceError("Write your response.")
    with transaction.atomic():
        VIOLATION.apply(violation, "respond", actor=actor, request=request)
        with system_access("owner response"):
            person = Person.objects.get(user=actor)
        return OwnerResponse.objects.unscoped("respond: owner responses").create(
            violation=violation, person=person, text=text.strip()
        )


OWNER_OPEN_STATES = (S.NOTICED, S.RESPONDED, S.HEARING)


def owner_may_add_photo(actor, v: Violation) -> bool:
    """An owner of the lot (on the deed, not view-only or a former owner) may
    add a photo showing the fix while the notice is open."""
    from core.policy import can

    if actor is SYSTEM or not getattr(actor, "is_authenticated", False):
        return False
    return (
        v.state in OWNER_OPEN_STATES
        and can(actor, "lot.view_own")
        and v.lot_id in roles_for(actor).owned_lot_ids
    )


def notice_letter(v: Violation) -> bytes:
    profile = CommunityProfile.get()
    with system_access("violation notice letter"):
        lot = v.lot
    days, citation = rule_with_citation("violation.cure_days")
    _hearing_days, hearing_cite = rule_with_citation("violation.hearing_notice_days")
    from community.services import lot_letter_recipient

    # The owners of record when the notice went out (SEC-001: never later
    # owners, since a former owner may download their era's notice again).
    # The moment, not the day: a notice sent on the morning of a sale is the seller's.
    names, salutation, address = lot_letter_recipient(lot, at=v.noticed_at)
    # House style (0.58.0): the owners at the envelope window.
    body = pdf.letter_opening(
        recipient=[pdf.plain(names), *[pdf.plain(x) for x in address]],
        date=timezone.localdate(),
        name=profile.legal_name,
        before_subject=["Notice of covenant violation"],
        subject=f"{v.get_category_display()}: {lot.legal_label}",
        salutation=f"Dear {pdf.plain(salutation)},",
    )
    body += [
        ("normal", f"Observed on {v.observed_on:%B %-d, %Y}:"),
        *pdf.paragraphs(pdf.plain(v.description)),
    ]
    if v.cure_by:
        body.append(
            (
                "para",
                f"Please correct this by {v.cure_by:%B %-d, %Y}"
                f"{f' ({days} days, {citation})' if citation else ''}.",
            )
        )
    body += [
        (
            "para",
            f"You may respond in writing by signing in to the owner portal at "
            f"{pdf.portal_address()}, "
            "and you may ask "
            "for a hearing before the board as provided in the governing documents"
            + (f" ({hearing_cite})" if hearing_cite else "")
            + ".",
        ),
        *pdf.letter_closing(),
        ("gap", ""),
        ("small", "No fine has been assessed by this notice."),
        # Mailed whatever the owner chose: no prefer-email box (core.pdf).
        *pdf.prefer_email_box("violation_notice"),
    ]
    return pdf.render(body, title=f"Violation notice {v.pk}")


def set_follow_up(violation: Violation, on, *, actor, request=None) -> Violation:
    """Board or manager: the date to check on this violation next."""
    require(actor, "violation.manage")
    conflicts.refuse(
        actor,
        violation,
        area="violation",
        action="follow_up",
        request=request,
        error=ComplianceError,
    )
    Violation.objects.unscoped("follow-up").filter(pk=violation.pk).update(follow_up_on=on)
    violation.follow_up_on = on
    record_event(
        "followup.set",
        actor=actor,
        request=request,
        target=violation,
        metadata={
            "kind": "violation",
            "object_id": violation.pk,
            "on": on.isoformat() if on else None,
        },
    )
    return violation


# --- The board's decision at a meeting (0.91.0, D204) ----------------------------------------

# The board's own decisions on a violation, as the chair records the motion's
# outcome at a live meeting: (workflow action, label).
BOARD_OUTCOMES = (
    ("uphold", "Uphold the notice"),
    ("mark_cured", "Mark cured"),
    ("dismiss", "Withdraw the notice"),
)
BOARD_STATES = (S.RESPONDED, S.HEARING)  # waiting on the board's decision


def waiting_on_board():
    """Violations waiting for the board's decision (the owner responded, or
    a hearing is scheduled), for the board agenda."""
    with system_access("board agenda: violations waiting on the board"):
        return list(
            Violation.objects.filter(state__in=BOARD_STATES).order_by("state_changed_at", "pk")[
                :100
            ]
        )


def board_outcomes(v: Violation) -> list[tuple[str, str]]:
    """The board decisions the violation's state allows now."""
    steps = VIOLATION.transitions
    return [(a, label) for a, label in BOARD_OUTCOMES if v.state in steps[a].sources]


def record_board_decision(
    v: Violation, *, outcome: str, note: str, actor, request=None
) -> Violation:
    """The board decided the violation at a meeting: its own workflow step
    (``violation.decide``; own matters refused there), the motion as the note
    the owner is told."""
    if outcome not in dict(board_outcomes(v)):
        raise ComplianceError("That decision does not fit the violation's state now.")
    return VIOLATION.apply(v, outcome, actor=actor, request=request, note=note)
