from __future__ import annotations

import copy
import datetime
import logging
import re

from django.db import transaction
from django.db.models import Q
from django.utils import timezone

from audit.services import record_event
from community.models import CommunityProfile, Person
from community.rules import rule, rule_with_citation
from compliance.models import (
    OwnerResponse,
    Violation,
    ViolationCategory,
    ViolationState,
    before_sale,
)
from core import conflicts, pdf, policy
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
    obj.sent_on = None  # the days start again once its letter goes out
    obj.notice_words_kept = True
    obj.notice_citation = (rule_with_citation("violation.cure_days")[1] or "")[:200]
    obj.hearing_citation = (rule_with_citation("violation.hearing_notice_days")[1] or "")[:200]
    obj.save(
        update_fields=[
            "noticed_at",
            "cure_by",
            "sent_on",
            "notice_words_kept",
            "notice_citation",
            "hearing_citation",
        ]
    )


def _tell_owners(event: str):
    """After a step: the home's owners with a login are emailed at once (#682;
    the letter from the page reaches the others). Written after the commit, so
    the email has the hearing's date and place. Those the mail service failed for
    are emailed by the worker later (#765)."""

    def after(obj, actor):
        if obj.noticed_at is None:
            return  # never noticed: the owner was never told of it at all

        def tell():
            from comms import threads
            from comms.tasks import send_violation_email

            with system_access("violation: tell the owners"):
                fresh = Violation.objects.select_related("lot").get(pk=obj.pk)
            for address in threads.owner_side_hashes("violation", fresh):
                if not email_owner(fresh, event, address):
                    hearing = fresh.hearing_at if event == "hearing" else None
                    when = {"hearing": hearing.isoformat()} if hearing else {}
                    send_violation_email.configure(schedule_in={"minutes": 5}).defer(
                        violation_id=obj.pk, event=event, address=address, **when
                    )

        transaction.on_commit(tell)

    return after


# The states in which each email is still true: a hearing decided meanwhile isn't announced.
_STILL = {"hearing": {S.HEARING}, "decision": {S.CURED, S.UPHELD, S.DISMISSED, S.CLOSED}}


def email_owner(violation: Violation, event: str, address: str, again: bool = False) -> bool:
    """Tell one of the home's owners, by the keyed hash of their address, of a step.
    False: the mail service did not take the email."""
    from comms import threads
    from core.email import mail_tried

    with mail_tried(again=again) as counts:
        threads.notify_owner_side("violation", violation, event=event, only=address)
    return not counts.failed


def email_owner_again(violation_id: int, event: str, address: str, hearing: str = "") -> bool:
    """The worker's try, while the step still stands and they may still see it. ``hearing``:
    the time it was set for; one moved since was emailed by itself (#810)."""
    with system_access("violation: tell the owners"):
        fresh = Violation.objects.select_related("lot").filter(pk=violation_id).first()
    if fresh is None or fresh.state not in _STILL[event]:
        return True
    if hearing and (fresh.hearing_at is None or fresh.hearing_at.isoformat() != hearing):
        return True
    return email_owner(fresh, event, address, again=True)


def _hearing_set(obj, actor):
    # The step's own note says when and where unless ``schedule_hearing`` does.
    obj.hearing_at, obj.hearing_place = None, ""
    obj.save(update_fields=["hearing_at", "hearing_place"])
    _tell_owners("hearing")(obj, actor)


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
    obj.cure_by, obj.sent_on, obj.hearing_at, obj.hearing_place = None, None, None, ""
    obj.save(update_fields=["cure_by", "sent_on", "hearing_at", "hearing_place"])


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
                "Record the notice? Then send the letter by email or paper mail from this page: "
                "the owner gets nothing until you do, and the days to fix it count from the day "
                "it goes out."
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
            {S.NOTICED},
            S.RESPONDED,
            "lot.view_own",
            "Owner response",
            guard=_lot_owner,
        ),
        # An answer once a hearing is set never calls the hearing off (#682).
        Transition(
            "respond_hearing",
            {S.HEARING},
            S.HEARING,
            "lot.view_own",
            "Owner response",
            guard=_lot_owner,
        ),
        Transition(
            "schedule_hearing",
            {S.NOTICED, S.RESPONDED, S.HEARING},
            S.HEARING,
            "violation.manage",
            "Schedule hearing",
            note_required=True,
            after=_hearing_set,
            formal=True,
            confirm=(
                "Set this hearing? The home's owners with a login are emailed its date and "
                "place now. Then send the hearing letter from this page to the others."
            ),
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
            after=_tell_owners("decision"),
            confirm="Mark this as fixed? The owner is told, and is no longer asked to act.",
        ),
        Transition(
            "uphold",
            {S.HEARING, S.RESPONDED},
            S.UPHELD,
            "violation.decide",
            "Uphold the notice (board)",
            note_required=True,
            after=_tell_owners("decision"),
            formal=True,
            confirm=(
                "Uphold this violation? The home's owners with a login are emailed now that the "
                "board decided, and see your note. Then send the decision letter from this page "
                "to the others."
            ),
        ),
        Transition(
            "dismiss",
            {S.OPEN, S.NOTICED, S.RESPONDED, S.HEARING},
            S.DISMISSED,
            "violation.decide",
            "Withdraw the notice (board)",
            note_required=True,
            after=_tell_owners("decision"),
            formal=True,
            confirm=(
                "Withdraw this notice? It closes with no action against the owner, who is told "
                "if the notice was sent."
            ),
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
        with system_access("owner response: the notice's state now"):
            state = Violation.objects.select_for_update().get(pk=violation.pk).state
        step = "respond_hearing" if state == S.HEARING else "respond"
        VIOLATION.apply(violation, step, actor=actor, request=request)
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
    with transaction.atomic():
        # Held while its note is written: a date changed at that moment is in it (#746).
        rows = Violation.objects.unscoped("a sold home's notice").filter(pk=v.pk)
        held = rows.select_for_update(of=("self",)).first()
        return 0 if held is None else _restart_held(held)


def _restart_held(v: Violation) -> int:
    sold_on = _sold_on(v)
    if sold_on is None:
        return 0
    was = f" The earlier date to fix it by was {v.cure_by:%B %-d, %Y}" if v.cure_by else ""
    if was:
        was += f" (letter of {v.sent_on:%B %-d, %Y})." if v.sent_on else "."
    from community.services import home_deeds

    span = home_deeds(v.lot_id).changed_at(v.noticed_at)
    if span is not None and timezone.localdate(span[2]) == sold_on:
        note = (
            f"The sale recorded for the home was changed on {sold_on:%B %-d, %Y}; the notice "
            f"was addressed to people who don't own it.{was} Send the owner a notice of their "
            "own, or withdraw it."
        )
    else:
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
    None. The board and the manager read it all. An owner who sold in turn: the
    sale to them, not their own."""
    from core.policy import can

    if user is SYSTEM or can(user, "violation.view_all"):
        return None
    return max(
        (
            e.created_at
            for e in history
            if e.action == "home_sold" and in_readers_time(user, v, e.created_at)
        ),
        default=None,
    )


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
        # The dates on the record now are the new owner's, if any.
        v.cure_by, v.sent_on, v.hearing_at, v.hearing_place = None, None, None, ""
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


def open_as_read(user, open_states):
    """The notices that are open as ``user`` reads them: for a former owner by the status
    when they left, as their pages and lists show it (#746)."""
    states = [*open_states]
    lots = {lot_id for lot_id, _start, _end in roles_for(user).former_periods}
    if not lots:
        return Q(state__in=states)
    rows = [
        v
        for v in Violation.objects.for_user(user).filter(lot_id__in=lots)
        if former_owner_reader(user, v)
    ]
    theirs = {v.pk: v.state for v in rows_as_read(user, rows)}
    still = [pk for pk, state in theirs.items() if state in states]
    return Q(pk__in=still) | (Q(state__in=states) & ~Q(pk__in=[*theirs]))


OWNER_FIX_LABEL = "Owner photo of the fix"


def other_owners_files(v, user) -> list[int]:
    """The photos of the fix that another owner added (``readable_files``): they never use up
    the room for ``user``'s own (#703)."""
    from documents.attachments import attachments_for

    added = list(attachments_for(v).filter(label=OWNER_FIX_LABEL))
    mine = {f.pk for f in readable_files(user, v, added)}
    return [f.pk for f in added if f.pk not in mine]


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


RESPOND_ACTIONS = ("respond", "respond_hearing")


def earliest_hearing() -> datetime.date:
    """The first day a hearing set today gives the owner the notice the rule asks for."""
    return timezone.localdate() + datetime.timedelta(
        days=rule("violation.hearing_notice_days") or 0
    )


def schedule_hearing(
    v: Violation, *, at: datetime.datetime | None, place: str, note: str = "", actor, request=None
) -> Violation:
    """Set the hearing (or move it): its date, time and place, with the notice the
    ``violation.hearing_notice_days`` rule asks for; the owners are told."""
    place = " ".join((place or "").split())[:200]
    if at is None or not place:
        raise ComplianceError("Give the hearing's date, time and place.")
    if at <= timezone.now():
        raise ComplianceError("The hearing must be in the future.")
    days, citation = rule_with_citation("violation.hearing_notice_days")
    if days and timezone.localdate(at) < earliest_hearing():
        first = f"{earliest_hearing():%B %-d, %Y}"
        raise ComplianceError(
            f"The owner must get at least {days} days' notice of the hearing"
            f"{f' ({citation})' if citation else ''}: choose {first} or later."
        )
    words = f"{when_words(at)}, {place}"
    with transaction.atomic():
        v = VIOLATION.apply(
            v,
            "schedule_hearing",
            actor=actor,
            request=request,
            note=f"{words}. {note.strip()}" if note.strip() else words,
        )
        v.hearing_at, v.hearing_place = at, place
        v.save(update_fields=["hearing_at", "hearing_place"])
    return v


def hearing_letter_by(v: Violation) -> datetime.date | None:
    """The last day to mail the hearing letter so that an owner without a login
    gets the notice the rule asks for; None without a coming hearing or a rule."""
    days = rule("violation.hearing_notice_days")
    if v.state != S.HEARING or v.hearing_at is None or not days:
        return None
    return timezone.localdate(v.hearing_at) - datetime.timedelta(days=days)


def when_words(at: datetime.datetime) -> str:
    return f"{timezone.localtime(at):%A, %B %-d, %Y, %-I:%M %p}"


def hearing_words(v: Violation) -> str:
    """The hearing's date and place, "" when only the step's note has them."""
    return f"{when_words(v.hearing_at)}, {v.hearing_place}" if v.hearing_at else ""


# --- Letters: the notice, the hearing and the decision ----------------------------------------

LETTERS = {
    "notice": "Violation notice",
    "hearing": "Violation hearing notice",
    "decision": "Violation decision",
}
DECISION_WORDS = {
    "uphold": "After considering it, the board upheld the notice.",
    "mark_cured": "The board marked the matter as fixed. Nothing more is asked of you.",
    "dismiss": "The board withdrew the notice. Nothing is asked of you.",
}


_EARLIER_DATE = re.compile(
    r"The earlier date to fix it by was (\w+ \d{1,2}, \d{4})"
    r"(?: \(letter of (\w+ \d{1,2}, \d{4})\))?\."
)


def _note_day(words: str | None) -> datetime.date | None:
    return datetime.datetime.strptime(words, "%B %d, %Y").date() if words else None


def _for_reader(v: Violation, reader) -> Violation:
    """The notice a former owner's letters are about: the one sent to them, with the steps
    of their own time. Once it was set aside at a sale the record's dates and words are the
    new owner's, if any; the date they were given is in that step's note (#746). Everyone
    else: the record as it is."""
    if reader is None or not former_owner_reader(reader, v):
        return v
    out = copy.copy(v)
    out.own_steps = history_for(reader, v)
    sent = Violation.noticed_in_former_time(roles_for(reader)).get(v.pk)
    if sent is None:
        return out
    later = list(
        VIOLATION.history(v)
        .filter(action__in=("home_sold", "send_notice"), created_at__gt=sent)
        .order_by("created_at", "pk")
    )
    if not later:
        heard = VIOLATION.history(v).filter(action="schedule_hearing").order_by("pk").last()
        if heard is not None and heard.pk not in {e.pk for e in out.own_steps}:
            # A co-owner stayed and the hearing was set or moved since: not theirs to read.
            out.hearing_at, out.hearing_place = None, ""
        return out
    dates = _EARLIER_DATE.search(later[0].note or "")
    out.noticed_at, out.hearing_at, out.hearing_place = sent, None, ""
    out.cure_by, out.sent_on = map(_note_day, dates.groups()) if dates else (None, None)
    if any(e.action == "send_notice" for e in later):
        # The record's words are the new notice's.
        out.notice_words_kept, out.notice_citation, out.hearing_citation = True, "", ""
    elif out.sent_on is None and days_given(out) != rule("violation.cure_days"):
        # When its letter went out isn't known, so neither are the days it gave.
        out.notice_words_kept, out.notice_citation = True, ""
    return out


def _step(v: Violation, *actions):
    """The latest such step since the home was last sold: an earlier one was
    about the seller's notice, never the one on the record now (#706)."""
    if (own := getattr(v, "own_steps", None)) is not None:  # a former owner's (``_for_reader``)
        return next((e for e in reversed(own) if e.action in actions), None)
    history = VIOLATION.history(v).order_by("-created_at", "-pk")
    step = history.filter(action__in=(*actions, "home_sold")).first()
    return step if step is not None and step.action != "home_sold" else None


def _letter_step(v: Violation, part: str):
    """The step this letter tells: never one taken after everybody the notice was
    sent to had left the home, or it would tell the buyer of the seller's matter."""
    step = _step(v, *(("schedule_hearing",) if part == "hearing" else DECISION_WORDS))
    if step is None or hasattr(v, "own_steps"):
        return step
    left = _sold_on(v)
    if left is None or before_sale(v.lot_id, step.created_at, left):
        return step
    if part == "hearing" or step.action != "mark_cured":
        return None
    # Marked cured after the sale: the letter stays the one of what was upheld before it.
    upheld = _step(v, "uphold")
    return upheld if upheld and before_sale(v.lot_id, upheld.created_at, left) else None


def letter_moment(v: Violation, part: str = "notice", *, reader=None) -> datetime.datetime | None:
    """When what this letter tells happened, or None while there is no such letter.
    The letter is dated and addressed as of then (SEC-001). ``reader``: a former owner's
    letters are those of their own time."""
    v = _for_reader(v, reader)
    if v.noticed_at is None or part not in LETTERS:
        return None
    if part == "notice":
        return v.noticed_at
    step = _letter_step(v, part)
    return step.created_at if step else None


def letters_for(v: Violation, user) -> list[str]:
    """The letters ``user`` may open: staff every one; an owner the notice, and the
    hearing's and decision's when they owned the home at the time (their own letter)."""
    v = _for_reader(v, user)
    parts = [p for p in LETTERS if letter_moment(v, p) is not None]
    if policy.can(user, "violation.view_all") and not conflicts.own_matter(user, v):
        return parts
    if v.lot_id in roles_for(user).account_lot_ids or hasattr(v, "own_steps"):
        return parts  # a former owner's: only the steps of their own time are there
    from community.services import letter_owner_ids

    with system_access("violation letters: whose"):
        person = Person.objects.filter(user=user).values_list("pk", flat=True).first()
        return [
            p
            for p in parts
            if p == "notice" or person in letter_owner_ids(v.lot, letter_moment(v, p))
        ]


def days_given(v: Violation) -> int | None:
    return (v.cure_by - v.notice_on).days if v.cure_by and v.noticed_at else None


def still_to_go(v: Violation) -> bool:
    """Its letter has not gone out yet, and the notice is still open."""
    return v.noticed_at is not None and v.sent_on is None and v.state in OWNER_OPEN_STATES


def _dates_if_sent(v: Violation, on: datetime.date) -> tuple[datetime.date, datetime.date | None]:
    """(the letter's date, the date to fix it by) when the letter goes out on ``on``."""
    on = max(on, timezone.localdate(v.noticed_at))
    days = days_given(v)
    return on, on + datetime.timedelta(days=days) if days is not None else None


def notice_went_out(
    violation_id: int, on: datetime.date | None = None, *, actor=None, prepared_at=None
) -> bool:
    """The notice's letter was emailed or mailed on ``on``: the days to fix it count from the
    first time (#400 F002). A copy sent later, or a letter printed again, changes nothing,
    and neither does one that goes out after the board decided. ``prepared_at``: when the
    mailing was made; one from before the present notice was an earlier one's (the
    seller's)."""
    with transaction.atomic(), system_access("violation: its notice went out"):
        v = Violation.objects.select_for_update().filter(pk=violation_id).first()
        if v is None or not still_to_go(v):
            return False
        if prepared_at is not None and prepared_at < v.noticed_at:
            return False
        v.sent_on, v.cure_by = _dates_if_sent(v, on or timezone.localdate())
        v.save(update_fields=["sent_on", "cure_by"])
        record_event(
            "violation.notice_went_out",
            actor=actor,
            target=v,
            metadata={
                "lot_id": v.lot_id,
                "sent_on": v.sent_on.isoformat(),
                "cure_by": v.cure_by.isoformat() if v.cure_by else None,
            },
        )
    return True


def notice_cites(v: Violation) -> tuple[int | None, str, str]:
    """(days to fix it, that rule's citation, the hearing rule's) as they were when
    the notice went out. A notice from before they were kept shows today's citation
    only while the rule still gives the same days."""
    given = days_given(v)
    if v.notice_words_kept:
        return given, v.notice_citation, v.hearing_citation
    days, citation = rule_with_citation("violation.cure_days")
    _hearing_days, hearing = rule_with_citation("violation.hearing_notice_days")
    return given, (citation or "") if days == given else "", hearing or ""


def _hearing_paragraphs(v: Violation) -> list:
    if v.hearing_at:
        when = [("para", f"**When:** {when_words(v.hearing_at)}")]
        when.append(("para", f"**Where:** {pdf.plain(v.hearing_place)}"))
        said = _letter_step(v, "hearing").note.removeprefix(hearing_words(v)).lstrip(". ")
        when += [("para", said)] if (said := pdf.plain(said)) else []
    else:
        when = pdf.paragraphs(pdf.plain(_letter_step(v, "hearing").note))
    return [
        (
            "normal",
            f"The board will hold a hearing about the violation notice of "
            f"{v.notice_on:%B %-d, %Y}:",
        ),
        *pdf.paragraphs(pdf.plain(v.description)),
        *when,
        (
            "para",
            "You may come and tell the board your side, and bring papers or photos. You may also "
            f"answer in writing before the hearing: sign in at {pdf.portal_address()}, or write "
            "to the board. Answering in writing does not cancel the hearing.",
        ),
    ]


def _decision_paragraphs(v: Violation) -> list:
    step = _letter_step(v, "decision")
    body = [
        (
            "normal",
            f"This is about the violation notice of {v.notice_on:%B %-d, %Y}:",
        ),
        *pdf.paragraphs(pdf.plain(v.description)),
        ("para", f"**{DECISION_WORDS[step.action]}**"),
    ]
    if step.note.strip():
        body += [("normal", "**The board's words:**"), *pdf.paragraphs(pdf.plain(step.note))]
    return body


def _owners_when(v: Violation, moment, reader) -> dict:
    """Whose names the letter carries, for ``lot_letter_recipient``: the owners at
    ``moment``. A former owner's letter of the days between the deed and its recording
    went to them, though the register now has the new owner from the deed's date (#746)."""
    if reader is not None and former_owner_reader(reader, v):
        from community.services import former_period_at

        period = former_period_at(roles_for(reader), v.lot_id, moment)
        if period is not None and period[1] < timezone.localdate(moment):
            start, end = period
            return {"on": max(start, end - datetime.timedelta(days=1))}
    return {"at": moment}


def notice_letter(
    v: Violation, part: str = "notice", *, reader=None, going_out: bool = False
) -> bytes:
    """The notice, or (``part``) the hearing's or the decision's letter.
    ``reader``: a former owner downloading their own time's notice again
    after the board sent the new owner one (#706): the letter as it went to
    them, with their own date, never the new owner's name or date. ``going_out``: the copy
    that is emailed or mailed; until the first has gone, it is dated today and the days
    count from today."""
    v = _for_reader(v, reader)
    profile = CommunityProfile.get()
    moment = letter_moment(v, part) or timezone.now()
    with system_access("violation notice letter"):
        lot = v.lot
    from community.services import lot_letter_recipient

    # The owners of record when the notice went out (SEC-001: never later
    # owners, since a former owner may download their era's notice again).
    # The moment, not the day: a notice sent on the morning of a sale is the seller's.
    names, _salutation, address = lot_letter_recipient(lot, **_owners_when(v, moment, reader))
    dated, cure_by = timezone.localdate(moment), v.cure_by
    if part == "notice":
        dated = v.notice_on or dated
        if going_out and still_to_go(v):
            dated, cure_by = _dates_if_sent(v, timezone.localdate())
    # House style (0.58.0): the owners at the envelope window.
    body = pdf.letter_opening(
        recipient=[pdf.plain(names), *[pdf.plain(x) for x in address]],
        date=dated,
        name=profile.legal_name,
        before_subject=[
            {
                "notice": "Notice of covenant violation",
                "hearing": "Notice of hearing",
                "decision": "Decision of the board of directors",
            }[part]
        ],
        subject=f"{v.get_category_display()}: {lot.legal_label}",
        # Everyone on the deed: the same notice goes to a co-owner at another
        # address too (#690).
        salutation=f"Dear {pdf.plain('Owner' if names == 'The Owner' else names)},",
    )
    if part == "hearing":
        body += _hearing_paragraphs(v)
    elif part == "decision":
        body += _decision_paragraphs(v)
    else:
        body += _notice_paragraphs(v, cure_by)
    small = {
        "notice": "No fine has been assessed by this notice.",
        "hearing": "No fine has been assessed.",
        "decision": "No fine is assessed by this letter.",
    }
    body += [
        *pdf.letter_closing(),
        ("gap", ""),
        ("small", small[part]),
        # Mailed whatever the owner chose: no prefer-email box (core.pdf).
        *pdf.prefer_email_box("violation_notice"),
    ]
    return pdf.render(body, title=f"{LETTERS[part]} {v.pk}")


def _notice_paragraphs(v: Violation, cure_by) -> list:
    days, citation, hearing_cite = notice_cites(v)
    body = [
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
            "or, with or without an account, by writing to "
            f"{pdf.plain(pdf.letter_contact(CommunityProfile.get())).rstrip('.')}. "
            "You may also ask "
            "for a hearing before the board as provided in the governing documents"
            + (f" ({hearing_cite})" if hearing_cite else "")
            + ".",
        ),
    ]
    return body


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
