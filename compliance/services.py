from __future__ import annotations

import datetime
import logging

from django.db import transaction
from django.utils import timezone

from audit.services import record_event
from community.models import CommunityProfile, Person
from community.rules import rule, rule_with_citation
from compliance.models import OwnerResponse, Violation, ViolationCategory, ViolationState
from core import conflicts, pdf
from core.models import WorkflowEvent
from core.policy import SYSTEM, require, roles_for
from core.scoping import system_access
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


def _automatic(obj, actor):
    # Never a person's step, so never shown to anyone, not even disabled.
    if actor is not SYSTEM:
        return NotForYou("The portal does this when the home is sold.")
    # Read again on the locked record: a notice sent to the buyer meanwhile stays.
    if obj.state in OWNER_OPEN_STATES and _sold_on(obj) is None:
        return "The notice was not sent to owners who have left the home."
    return None


def _upheld_and_closed(obj, actor):
    """Only a record closed as upheld has something left to put right."""
    last = (
        WorkflowEvent.objects.filter(
            workflow="violation",
            object_id=str(obj.pk),
            action__in=("uphold", "mark_cured", "put_right"),
        )
        .order_by("created_at", "pk")
        .last()
    )
    if last is not None and last.action == "uphold":
        return None
    return NotForYou("Only a record closed as upheld can be recorded as put right.")


def _keep_closing_date(obj, actor):
    """The record was closed when it was closed, not when the note was added."""
    closed = (
        WorkflowEvent.objects.filter(workflow="violation", object_id=str(obj.pk), action="close")
        .order_by("created_at", "pk")
        .last()
    )
    if closed is not None:
        obj.state_changed_at = closed.created_at
        obj.save(update_fields=["state_changed_at"])


def _visited(obj):
    """The states for the stages strip: a former owner's own time only."""
    if (steps := getattr(obj, "read_steps", None)) is not None:
        return steps
    events = list(VIOLATION.history(obj).values_list("from_state", "to_state"))
    return [events[0][0], *(to for _from, to in events)] if events else None


def _clear_fix_by(obj, actor):
    obj.cure_by = None
    obj.save(update_fields=["cure_by"])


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
        # Review 12-25 (#706): the home was sold while the notice was open. The
        # notice was the former owner's, with their date: it goes back to
        # "Reported" with no date, hidden from the buyer, until the board sends
        # the new owner a notice of their own (the usual Send notice) or
        # withdraws it. Taken by the portal itself.
        Transition(
            "home_sold",
            {S.NOTICED, S.RESPONDED, S.HEARING},
            S.OPEN,
            "violation.manage",
            "Home sold: a new notice is needed",
            guard=_automatic,
            after=_clear_fix_by,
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
            # Upheld too: what the board upheld and the owner then put right is
            # recorded as fixed, and the resale certificate stops stating it.
            {S.NOTICED, S.RESPONDED, S.HEARING, S.UPHELD},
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
            confirm=(
                "Close this record? It stays in the home's history. If the notice was upheld "
                "and has been put right, mark it cured first: a record closed as upheld stays "
                "on the home's resale certificate."
            ),
        ),
        # Closed as upheld and put right afterwards: the record stays closed,
        # and the resale certificate stops stating it (0.189.2 review).
        Transition(
            "put_right",
            {S.CLOSED},
            S.CLOSED,
            "violation.decide",
            "Record as put right (board)",
            guard=_upheld_and_closed,
            after=_keep_closing_date,
            note_required=True,
            confirm=(
                "Record that this has been put right? The record stays closed, and the "
                "home's resale certificate no longer states it."
            ),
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
        visited=_visited,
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


# On a photo an owner added themselves (compliance.views.violation_photo).
OWNER_FIX_LABEL = "Owner photo of the fix"

OWNER_OPEN_STATES = (S.NOTICED, S.RESPONDED, S.HEARING)


# --- A home sold while a notice is open (review 12-25, #706) -------------------------------


def _sold_on(v: Violation) -> datetime.date | None:
    """The day the owners the notice was sent to had all left the deed, or
    None while one of them still owns the home. A notice sent after the deed
    date but before the sale was recorded was theirs too."""
    from community.services import owners_all_left

    return owners_all_left(v.lot_id, v.noticed_at) if v.noticed_at is not None else None


def home_sold(lot=None) -> int:
    """A sale was recorded (``community.services.transfer_lot``, ``lot``), or
    the daily pass (every home: a sale dated ahead or entered step by step).
    Each open notice that was sent to owners who have all left goes back to
    "Reported" with no date to fix it by, and the board is told in one line:
    the buyer is never held to a notice in the seller's name with the seller's
    date. Sending the notice again makes it the new owner's. Returns how many."""
    with system_access("violations: open notices of a sold home"):
        rows = Violation.objects.filter(state__in=OWNER_OPEN_STATES, noticed_at__isnull=False)
        if lot is not None:
            rows = rows.filter(lot_id=lot.pk)
        rows = list(rows.select_related("lot"))
    count, first_error = 0, None
    for v in rows:
        try:
            count += _restart_for_buyer(v)
        except Exception as exc:  # one bad record never holds up the others
            if lot is not None:
                raise  # part of recording this very sale
            logger.error(
                "violation.sold_failed",
                extra={"violation_id": v.pk, "exc_type": type(exc).__name__},
            )
            first_error = first_error or exc
    if first_error is not None:
        raise first_error
    return count


def _restart_for_buyer(v: Violation) -> int:
    """One open notice of a sold home back to "Reported" (1), or left alone (0)."""
    sold_on = _sold_on(v)
    if sold_on is None:
        return 0
    was = f" The earlier date to fix it by was {v.cure_by:%B %-d, %Y}." if v.cure_by else ""
    note = (
        f"The home was sold on {sold_on:%B %-d, %Y}; the notice was addressed to the "
        f"former owner.{was} Send the new owner a notice of their own, or withdraw it."
    )
    try:
        v = VIOLATION.apply(v, "home_sold", actor=SYSTEM, note=note)
    except WorkflowError:
        return 0  # a person took a step at the same moment
    transaction.on_commit(lambda v=v: _tell_board_sold(v))
    return 1


def _tell_board_sold(v: Violation) -> None:
    from comms import threads

    try:
        threads.notify_staff("violation", v, event="home_sold")
    except Exception as exc:  # mail trouble never undoes the sale
        logger.warning("violation.sold_notice_failed", extra={"exc_type": type(exc).__name__})


def former_owner_reader(user, v: Violation) -> bool:
    """Someone who owned the home once and reads the notice as their history
    (not the board or the manager, and not anyone with the home today)."""
    from core.policy import can

    if user is SYSTEM or can(user, "violation.view_all"):
        return False
    roles = roles_for(user)
    if v.lot_id in roles.lot_since:
        return False
    return any(lot_id == v.lot_id for lot_id, _start, _end in roles.former_periods)


def in_readers_time(user, v: Violation, at) -> bool:
    """A former owner reads the notice as it stood when they left: nothing the
    buyer or the board added afterwards (steps, files, the outcome). Messages
    are split the same way by ``comms.threads``. Everyone else reads all of it."""
    if at is None or not former_owner_reader(user, v):
        return True
    from comms.threads import in_owners_era

    return in_owners_era(v.lot_id, at, user)


def _restarted_at(user, v: Violation, history: list):
    """For the owners after a sale: when the seller's notice was set aside
    (steps and the seller's own files before it are not theirs to read), else
    None. The board and the manager read it all."""
    from core.policy import can

    if user is SYSTEM or can(user, "violation.view_all") or former_owner_reader(user, v):
        return None
    return max((e.created_at for e in history if e.action == "home_sold"), default=None)


def history_for(user, v: Violation) -> list:
    history = list(VIOLATION.history(v))
    restarted = _restarted_at(user, v, history)
    return [
        e
        for e in history
        if in_readers_time(user, v, e.created_at)
        and (restarted is None or e.created_at > restarted)
    ]


def readable_files(user, v: Violation, files) -> list:
    """The files ``user`` may open: a former owner those of their own time;
    the new owner not the seller's (what the board added stays, as evidence).
    Whose a file is was written down when it was added, so it does not change
    when somebody joins or leaves the board."""
    files = [f for f in files if in_readers_time(user, v, f.uploaded_at)]
    restarted = _restarted_at(user, v, list(VIOLATION.history(v)))
    if restarted is None:
        return files
    return [f for f in files if f.uploaded_at > restarted or f.label != OWNER_FIX_LABEL]


def as_it_stood(user, v: Violation, history: list) -> Violation:
    """For a former owner's page: the status when they left (the page object
    only; never saved)."""
    if former_owner_reader(user, v):
        v.state = history[-1].to_state if history else S.NOTICED
        v.read_steps = [e.to_state for e in history]  # the stages strip shows no later step
        v.cure_by = None  # the date on the record now is the new owner's, if any
        v.noticed_at = Violation.noticed_in_former_time(roles_for(user)).get(v.pk, v.noticed_at)
    elif _restarted_at(user, v, list(VIOLATION.history(v))) is not None:
        v.read_steps = [e.to_state for e in history]  # the new owner: from their own notice on
    return v


def rows_as_read(user, rows) -> list:
    """A list of notices as ``user`` reads each (``as_it_stood``): a former
    owner never sees the new owner's status or date in a list either."""
    rows = list(rows)
    return [
        as_it_stood(user, v, history_for(user, v)) if former_owner_reader(user, v) else v
        for v in rows
    ]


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


def notice_letter(v: Violation, *, reader=None) -> bytes:
    """``reader``: a former owner downloading their own time's notice again
    after the board sent the new owner one (#706): the letter as it went to
    them, never the new owner's name or date."""
    earlier = None
    if reader is not None and former_owner_reader(reader, v):
        earlier = Violation.noticed_in_former_time(roles_for(reader)).get(v.pk)
    profile = CommunityProfile.get()
    with system_access("violation notice letter"):
        lot = v.lot
    days, citation = rule_with_citation("violation.cure_days")
    _hearing_days, hearing_cite = rule_with_citation("violation.hearing_notice_days")
    from community.services import lot_letter_recipient

    # The owners of record when the notice went out (SEC-001: never later
    # owners, since a former owner may download their era's notice again).
    # The moment, not the day: a notice sent on the morning of a sale is the seller's.
    names, salutation, address = lot_letter_recipient(lot, at=earlier or v.noticed_at)
    # The date to fix it by now on the record is the new owner's, not theirs.
    cure_by = None if earlier else v.cure_by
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
    if cure_by:
        body.append(
            (
                "para",
                f"Please correct this by {cure_by:%B %-d, %Y}"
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
