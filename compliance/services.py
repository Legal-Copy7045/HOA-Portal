from __future__ import annotations

import datetime

from django.db import transaction
from django.utils import timezone

from audit.services import record_event
from community.models import CommunityProfile, Person
from community.rules import rule, rule_with_citation
from compliance.models import OwnerResponse, Violation, ViolationCategory, ViolationState
from core import conflicts, pdf, policy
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
    obj.notice_words_kept = True
    obj.notice_citation = (rule_with_citation("violation.cure_days")[1] or "")[:200]
    obj.hearing_citation = (rule_with_citation("violation.hearing_notice_days")[1] or "")[:200]
    obj.save(
        update_fields=[
            "noticed_at",
            "cure_by",
            "notice_words_kept",
            "notice_citation",
            "hearing_citation",
        ]
    )


def _tell_owners(event: str):
    """After a step: the home's owners with a login are emailed at once (#682;
    the letter from the page reaches the others). Written after the commit, so
    the email has the hearing's date and place."""

    def after(obj, actor):
        if obj.noticed_at is None:
            return  # never noticed: the owner was never told of it at all

        def tell():
            from comms import threads

            with system_access("violation: tell the owners"):
                fresh = Violation.objects.select_related("lot").get(pk=obj.pk)
            threads.notify_owner_side("violation", fresh, event=event)

        transaction.on_commit(tell)

    return after


def _hearing_set(obj, actor):
    # The step's own note says when and where unless ``schedule_hearing`` does.
    obj.hearing_at, obj.hearing_place = None, ""
    obj.save(update_fields=["hearing_at", "hearing_place"])
    _tell_owners("hearing")(obj, actor)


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
            confirm=(
                "Set this hearing? The home's owners with a login are emailed its date and "
                "place now. Then send the hearing letter from this page to the others."
            ),
        ),
        Transition(
            "mark_cured",
            {S.NOTICED, S.RESPONDED, S.HEARING},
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
        with system_access("owner response: the notice's state now"):
            state = Violation.objects.select_for_update().get(pk=violation.pk).state
        step = "respond_hearing" if state == S.HEARING else "respond"
        VIOLATION.apply(violation, step, actor=actor, request=request)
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


def _step(v: Violation, *actions):
    return VIOLATION.history(v).filter(action__in=actions).order_by("-created_at", "-pk").first()


def letter_moment(v: Violation, part: str = "notice") -> datetime.datetime | None:
    """When what this letter tells happened, or None while there is no such letter.
    The letter is dated and addressed as of then (SEC-001)."""
    if v.noticed_at is None or part not in LETTERS:
        return None
    if part == "notice":
        return v.noticed_at
    step = _step(v, *(("schedule_hearing",) if part == "hearing" else DECISION_WORDS))
    return step.created_at if step else None


def letters_for(v: Violation, user) -> list[str]:
    """The letters ``user`` may open: staff every one; an owner the notice, and the
    hearing's and decision's when they owned the home at the time (their own letter)."""
    parts = [p for p in LETTERS if letter_moment(v, p) is not None]
    if policy.can(user, "violation.view_all") and not conflicts.own_matter(user, v):
        return parts
    if v.lot_id in roles_for(user).account_lot_ids:
        return parts
    from community.services import letter_owner_ids

    with system_access("violation letters: whose"):
        person = Person.objects.filter(user=user).values_list("pk", flat=True).first()
        return [
            p
            for p in parts
            if p == "notice" or person in letter_owner_ids(v.lot, letter_moment(v, p))
        ]


def notice_cites(v: Violation) -> tuple[int | None, str, str]:
    """(days to fix it, that rule's citation, the hearing rule's) as they were when
    the notice went out. A notice from before they were kept shows today's citation
    only while the rule still gives the same days."""
    given = (v.cure_by - timezone.localdate(v.noticed_at)).days if v.cure_by else None
    if v.notice_words_kept:
        return given, v.notice_citation, v.hearing_citation
    days, citation = rule_with_citation("violation.cure_days")
    _hearing_days, hearing = rule_with_citation("violation.hearing_notice_days")
    return given, (citation or "") if days == given else "", hearing or ""


def _hearing_paragraphs(v: Violation) -> list:
    if v.hearing_at:
        when = [("para", f"**When:** {when_words(v.hearing_at)}")]
        when.append(("para", f"**Where:** {pdf.plain(v.hearing_place)}"))
    else:
        when = pdf.paragraphs(pdf.plain(_step(v, "schedule_hearing").note))
    return [
        (
            "normal",
            f"The board will hold a hearing about the violation notice of "
            f"{timezone.localdate(v.noticed_at):%B %-d, %Y}:",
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
    step = _step(v, *DECISION_WORDS)
    body = [
        (
            "normal",
            f"This is about the violation notice of {timezone.localdate(v.noticed_at):%B %-d, %Y}:",
        ),
        *pdf.paragraphs(pdf.plain(v.description)),
        ("para", f"**{DECISION_WORDS[step.action]}**"),
    ]
    if step.note.strip():
        body += [("normal", "**The board's words:**"), *pdf.paragraphs(pdf.plain(step.note))]
    return body


def notice_letter(v: Violation, part: str = "notice") -> bytes:
    """The notice, or (``part``) the hearing's or the decision's letter."""
    profile = CommunityProfile.get()
    moment = letter_moment(v, part) or timezone.now()
    with system_access("violation notice letter"):
        lot = v.lot
    from community.services import lot_letter_recipient

    # The owners of record when the notice went out (SEC-001: never later
    # owners, since a former owner may download their era's notice again).
    # The moment, not the day: a notice sent on the morning of a sale is the seller's.
    names, salutation, address = lot_letter_recipient(lot, at=moment)
    # House style (0.58.0): the owners at the envelope window.
    body = pdf.letter_opening(
        recipient=[pdf.plain(names), *[pdf.plain(x) for x in address]],
        date=timezone.localdate(moment),
        name=profile.legal_name,
        before_subject=[
            {
                "notice": "Notice of covenant violation",
                "hearing": "Notice of hearing",
                "decision": "Decision of the board of directors",
            }[part]
        ],
        subject=f"{v.get_category_display()}: {lot.legal_label}",
        salutation=f"Dear {pdf.plain(salutation)},",
    )
    if part == "hearing":
        body += _hearing_paragraphs(v)
    elif part == "decision":
        body += _decision_paragraphs(v)
    else:
        body += _notice_paragraphs(v)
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


def _notice_paragraphs(v: Violation) -> list:
    days, citation, hearing_cite = notice_cites(v)
    body = [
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
