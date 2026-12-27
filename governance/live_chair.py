"""The chair's live meeting (0.90.0, owner-approved mockup, D195).

Built on the guided meeting (D-LIVE, ``governance.live_meeting``): the same
``LiveMeeting``, check-ins, votes, recusal and fresh-check rules. This adds
what the chair works with while the meeting runs:

* per item: the motion (editable by the chair, as ``live_meeting.amend_motion``)
  and the chair's discussion notes, autosaved (``LiveItemWork``, a working
  record; every save audited by ids and field names only);
* "Ask the board to approve" (``live_meeting.open_vote``), "Put to an owner
  vote" (the board first approves sending the question; then an owner vote
  opens with the existing voting feature, the motion as the ballot and the
  window from the governing rules), "Table to next meeting", "No action
  needed" and "Add an item from the floor";
* the general minutes box (``LiveMeeting.general_notes``);
* the executive session's start and end times (``LivePhase``, append-only;
  the minutes give the times only);
* action items: a note becomes a task with a person and a due date
  (``ActionItem``), in that person's My items and the next board packet.

Every step takes an explicit actor and checks ``core.policy``; nobody runs
their own matter (core/conflicts.py, D65); the manager only reads.
"""

from __future__ import annotations

import datetime

from django.db import transaction
from django.utils import timezone

from audit.services import record_event
from community.rules import rule, rule_with_citation
from core import conflicts, sole_board
from core.policy import can, require
from core.text import single_line
from governance import agenda
from governance import live_meeting as live
from governance.models import (
    ActionItem,
    AgendaState,
    BoardDecisionResult,
    DecisionOutcome,
    LiveItemWork,
    LiveMeeting,
    LiveOutcome,
    LivePhase,
    MeetingStatus,
    Vote,
    VoteKind,
    VoteStatus,
)

NOTES_MAX = 20000
LiveMeetingError = live.LiveMeetingError


# --- Reading -----------------------------------------------------------------------------------


def work_for(meeting, item) -> LiveItemWork | None:
    return LiveItemWork.objects.filter(meeting=meeting, item=item).first()


def works(meeting) -> dict[int, LiveItemWork]:
    return {w.item_id: w for w in LiveItemWork.objects.filter(meeting=meeting)}


def _work_locked(meeting, item, actor) -> LiveItemWork:
    work, _ = LiveItemWork.objects.get_or_create(
        meeting=meeting, item=item, defaults={"updated_by": actor}
    )
    return LiveItemWork.objects.select_for_update().get(pk=work.pk)


def _day(value) -> str:
    d = timezone.localtime(value).date() if isinstance(value, datetime.datetime) else value
    return f"{d:%B} {d.day}, {d.year}"


def _short(value) -> str:
    d = timezone.localtime(value).date() if isinstance(value, datetime.datetime) else value
    return f"{d:%b} {d.day}, {d.year}"


OWNER_VOTE_PREFIX = agenda.OWNER_VOTE_WORDS + " "


def is_owner_vote_question(decision) -> bool:
    """The board's vote was on sending the question to owners (D, owner
    2026-12-17: never shown as the matter "Adopted")."""
    return (decision.text or "").startswith(OWNER_VOTE_PREFIX)


def motion_words(decision) -> str:
    """The motion as moved, without the owner-vote prefix."""
    text = decision.text or ""
    return text[len(OWNER_VOTE_PREFIX) :] if is_owner_vote_question(decision) else text


def owner_vote_line(vote, *, long: bool = False) -> str:
    """ "Owner vote open until Jan 9, 2027" or the result once it closed
    (``long``: "January 9, 2027", for the minutes)."""
    if vote is None:
        return ""
    if vote.status == VoteStatus.OPEN:
        when = _day(vote.closes_at) if long else _short(vote.closes_at)
        return f"Owner vote open until {when}"
    if vote.status == VoteStatus.CLOSED:
        return "Owner vote: " + owner_vote_result(vote)
    return "Owner vote prepared"


def owner_vote_result(vote) -> str:
    from governance.services import results

    r = results(vote)
    counts = ", ".join(f"{row['option'].label} {row['count']}" for row in r["rows"])
    out = r.get("outcome") or {}
    if not out:
        return counts
    if not out.get("quorum_met"):
        word = "no quorum"
    elif out.get("voted_down"):
        word = "voted down"
    elif out.get("meets_threshold"):
        word = f"{out.get('leading')} passed"
    else:
        word = "not passed"
    return f"{word} ({counts})"


def item_state(item, work, live_row) -> tuple[str, str]:
    """The item's state on the chair's and members' agenda: (label, tone)."""
    if work is not None and work.owner_vote_id:
        return owner_vote_line(work.owner_vote), "info"
    # Owner 2026-12-12: an item whose vote closed reads Approved / Not
    # approved even while it is still the chair's current item.
    decided = item.state in (AgendaState.ADOPTED, AgendaState.RECORDED, AgendaState.FAILED)
    if (
        live_row is not None
        and live_row.ended_at is None
        and live_row.current_item_id == item.pk
        and not decided
    ):
        return "Now", "info"
    if (
        work is not None
        and work.outcome == LiveOutcome.TABLED
        and item.state not in (AgendaState.ADOPTED, AgendaState.RECORDED)
    ):
        return "Tabled", "neutral"
    if work is not None and work.outcome == LiveOutcome.NO_ACTION:
        if item.kind == agenda.PROCEDURAL_KIND:
            return "Done", "success"
        return "No action", "neutral"
    if item.state in (AgendaState.ADOPTED, AgendaState.RECORDED):
        return "Approved", "success"
    if item.state == AgendaState.FAILED:
        return "Not approved", "warning"
    if item.state == AgendaState.VOTING:
        return "Voting", "info"
    if item.state == AgendaState.NOTED:
        return "Discussed", "neutral"
    return "", ""


def vote_progress(decision) -> dict:
    """How many of those asked have voted (never what they chose while the
    vote is open)."""
    ballots = live.latest_ballots(decision)
    voted = sum(1 for pk in decision.eligible if pk in ballots)
    return {"voted": voted, "of": len(decision.eligible)}


# --- The chair's working steps ------------------------------------------------------------------


def _chair_running(meeting, actor, request):
    live_row = live._running(meeting)
    live._require_chair(live_row, actor, request)
    return live_row


def save_item(
    meeting,
    item_id,
    *,
    notes=None,
    motion=None,
    record_outcome=None,
    actor,
    request=None,
) -> LiveItemWork:
    """Autosave the chair's notes on an item, its motion (the current item,
    before its vote opens) and, for an ARC request referred to the board,
    the ARC outcome the motion proposes. Only what changed is saved."""
    item = live._item_on_meeting(meeting, item_id)
    agenda._refuse_own(actor, item, "live_notes", request)
    if motion is not None and motion.strip() != (item.motion_text or "").strip():
        live_row = live.live_of(meeting)
        if live_row is None or live_row.current_item_id != item.pk:
            raise LiveMeetingError(
                "Choose the item first: its motion changes while it is discussed."
            )
        live.amend_motion(meeting, motion, actor=actor, request=request)
    changed = []
    with transaction.atomic():
        _chair_running(meeting, actor, request)
        work = _work_locked(meeting, item, actor)
        if notes is not None:
            text = notes.replace("\r\n", "\n").strip()[:NOTES_MAX]
            if text != work.notes:
                work.notes = text
                changed.append("notes")
        if record_outcome is not None and record_outcome != work.record_outcome:
            # The outcome the motion records on the item's own record (an ARC
            # request, a violation, D204): only one its source offers.
            choices = {k for k, _label in outcome_choices(item)}
            if not choices:
                raise LiveMeetingError(
                    _outcomes_blocked(item) or "This item has no outcome to record on its page."
                )
            if record_outcome and record_outcome not in choices:
                raise LiveMeetingError("Choose the outcome the motion decides.")
            if work.record_outcome:  # left blank, it can still be said once
                _refuse_once_voted(item)
            work.record_outcome = record_outcome
            changed.append("record_outcome")
        if changed:
            work.updated_at, work.updated_by = timezone.now(), actor
            work.save()
            live._audit(
                "meeting.item_notes_saved",
                actor,
                request,
                meeting,
                item_id=item.pk,
                fields=",".join(changed),
            )
    return work


NOTES_WITHHELD = (
    "The executive session notes are about every private item, and one is your own matter. "
    "Another board member can take the chair and write them."
)


def save_general(meeting, text, *, private: bool | None = None, actor, request=None) -> None:
    """Autosave the general minutes (owner comments, announcements). ``private``:
    whether the box on the page was the executive session's; words typed there are
    never saved to the open minutes once that session has ended (#512 review)."""
    text = (text or "").replace("\r\n", "\n").strip()[:NOTES_MAX]
    with transaction.atomic():
        live_row = _chair_running(meeting, actor, request)
        # 0.90.0 review C-3: during the executive session the box is the
        # board-only part's, never the open minutes'.
        field = "private_notes" if live_row.executive else "general_notes"
        if private is not None and private != live_row.executive:
            raise LiveMeetingError(
                "The executive session has ended, so this was not saved. Don't add it to the "
                "general minutes, which owners read: start the executive session again, or add it "
                "to the executive part when you review the minutes."
                if private
                else "The executive session has begun, so this was not saved. Copy what you typed "
                "and add it to the general minutes after the session."
            )
        if live_row.executive and agenda.private_notes_withheld(meeting, actor):
            raise LiveMeetingError(NOTES_WITHHELD)
        if text == getattr(live_row, field):
            return
        live._touch(live_row, **{field: text})
        live._audit("meeting.general_notes_saved", actor, request, meeting)


def _current(meeting, actor, request, action):
    live._refuse_own_first(meeting, actor, request, action, current=True)
    live_row = _chair_running(meeting, actor, request)
    item = live_row.current_item
    if item is None:
        raise LiveMeetingError("Choose the item first.")
    if live.open_decision(meeting) is not None:
        raise LiveMeetingError("Close or withdraw the open vote first.")
    item = agenda._items().get(pk=item.pk)
    agenda._refuse_own(actor, item, action, request)
    return live_row, item


def table(meeting, *, actor, request=None) -> LiveItemWork:
    """Table the current item to the next meeting: it moves there when the
    meeting ends (or back to the agenda inbox, as ``move_tabled`` says)."""
    if not live.board_decides(meeting):
        # Tabled items move to the next board meeting, so an owners' or
        # committee meeting doesn't table (review SIR-503, 2026-12-21).
        raise LiveMeetingError(
            "Only a board meeting tables an item to its next meeting. Here, choose No action "
            "needed and put the item on the next meeting's agenda."
        )
    with transaction.atomic():
        live_row, item = _current(meeting, actor, request, "live_table")
        if item.state in (AgendaState.ADOPTED, AgendaState.RECORDED):
            raise LiveMeetingError("This item has already been decided.")
        work = _work_locked(meeting, item, actor)
        work.outcome, work.updated_at, work.updated_by = LiveOutcome.TABLED, timezone.now(), actor
        work.save()
        live._touch(live_row, current_item=None)
        live._audit("meeting.item_tabled", actor, request, meeting, item_id=item.pk)
    return work


def no_action(meeting, *, actor, request=None) -> LiveItemWork:
    """The current item was discussed and needs no action."""
    with transaction.atomic():
        live_row, item = _current(meeting, actor, request, "live_no_action")
        if item.state in (AgendaState.ADOPTED, AgendaState.RECORDED, AgendaState.FAILED):
            raise LiveMeetingError("This item has already been decided.")
        work = _work_locked(meeting, item, actor)
        work.outcome = LiveOutcome.NO_ACTION
        work.updated_at, work.updated_by = timezone.now(), actor
        work.save()
        agenda._set_state(item, AgendaState.NOTED, "Discussed at the meeting; no action needed")
        live._touch(live_row, current_item=None)
        live._audit("meeting.item_no_action", actor, request, meeting, item_id=item.pk)
    return work


def make_motion(meeting, motion, *, actor, request=None):
    """The chair makes the current discussion-only item a motion (an item
    added or brought forward from the floor without one): it then goes to
    the board like any other ("Ask the board to approve", seconded and
    voted on the live screen). Same people as amending a motion: the chair
    of the running meeting, never on their own matter. The item keeps its
    marks ("brought forward from the floor; not in the posted notice", or
    "added at the meeting"), so the minutes still say so. Only a board
    meeting or executive session runs live; 68 Pa.C.S. § 5308(a) (a notice
    lists the agenda) covers owners' meetings (agenda.FORWARD_NOTE)."""
    live.refuse_board_vote(meeting)
    text = (motion or "").strip()[:5000]
    if not text:
        raise LiveMeetingError("Write the motion.")
    # The own-matter refusal is audited outside the transaction.
    live._refuse_own_first(meeting, actor, request, "live_make_motion", current=True)
    with transaction.atomic():
        live_row, item = _current(meeting, actor, request, "live_make_motion")
        if item.needs_decision:
            raise LiveMeetingError("This item already has a motion.")
        if item.state not in (AgendaState.PROPOSED, AgendaState.SENT):
            raise LiveMeetingError("This item has already been decided.")
        agenda._items().filter(pk=item.pk).update(
            needs_decision=True, motion_text=text, motion_reworded=True
        )
        item.needs_decision, item.motion_text = True, text
        live._touch(live_row)
        live._audit(
            "meeting.item_made_motion",
            actor,
            request,
            meeting,
            item_id=item.pk,
            brought_forward=bool(item.brought_forward),
            added_at_meeting=bool(item.added_at_meeting),
            private=bool(item.private),
        )
    return item


def add_from_floor(meeting, *, title, motion="", actor, request=None):
    """An item raised at the meeting: on the agenda now ("added at the
    meeting"); private in the executive session, public in the open one."""
    if (motion or "").strip():
        live.refuse_board_vote(meeting)
    with transaction.atomic():
        live_row = _chair_running(meeting, actor, request)
        private = bool(live_row.executive)
        item = agenda.add_item(
            title=title,
            kind="other",
            meeting=meeting,
            needs_decision=bool((motion or "").strip()),
            motion_text=motion,
            private=private,
            private_topic="other" if private else "",
            private_reason="Raised in the executive session" if private else "",
            actor=actor,
            request=request,
        )
        live._touch(live_row)
        live._audit("meeting.item_from_floor", actor, request, meeting, item_id=item.pk)
    return item


def forward_options(meeting, user) -> dict:
    """The "Bring forward an item" page's choices (D-FORWARD): existing items
    not on this meeting (waiting, on a later meeting, left over) and the
    suggestions that make a new item; only for the chair while it runs."""
    from governance import agenda_suggest

    live_row = live.live_of(meeting)
    if (
        live_row is None
        or not live.is_running(live_row)
        or live_row.chair_id != getattr(user, "pk", None)
    ):
        return {"available": False, "items": [], "suggestions": []}
    return {
        "available": True,
        "items": agenda.forward_choices(meeting, user),
        "suggestions": agenda_suggest.suggestions(meeting, user, live=True),
        "executive": bool(live_row.executive),
    }


def bring_forward(meeting, choice, *, actor, request=None):
    """The chair brings an existing agenda item ("item:<id>") or a suggestion
    (its key) forward to the meeting under way, raised from the floor. It
    keeps its privacy (a private item is taken in the executive session);
    the minutes say it was brought forward and was not in the notice."""
    from governance import agenda_suggest

    choice = str(choice or "")
    with agenda.asking():
        live_row = _chair_running(meeting, actor, request)
        kind, _, raw = choice.partition(":")
        if kind == "item" and raw.isdigit():
            item = agenda.AgendaItem.objects.for_user(actor).filter(pk=int(raw)).first()
            if item is None:
                raise LiveMeetingError("Choose an item to bring forward.")
            item = agenda.bring_forward(item, meeting, actor=actor, request=request)
        elif choice:
            item = agenda_suggest.bring_forward(meeting, choice, actor=actor, request=request)
        else:
            raise LiveMeetingError("Choose an item to bring forward.")
        live._touch(live_row)
        live._audit(
            "meeting.item_brought_forward",
            actor,
            request,
            meeting,
            item_id=item.pk,
            from_meeting_id=item.brought_forward_from_id,
        )
    return item


FORWARD_MAX = 20  # items brought forward in one go


def bring_forward_many(meeting, choices, *, actor, request=None) -> list:
    """Several items brought forward at once (owner 2026-12-20: the chair multi-selects).
    Each goes through ``bring_forward``, the same checks and audit as one at a time, all in
    one transaction: one refusal brings none of them forward."""
    picked = []
    for choice in choices or ():
        choice = str(choice or "").strip()
        if choice and choice not in picked:
            picked.append(choice)
    if not picked:
        raise LiveMeetingError("Choose at least one item to bring forward.")
    if len(picked) > FORWARD_MAX:
        raise LiveMeetingError(f"Bring forward at most {FORWARD_MAX} items at a time.")
    with agenda.asking():
        return [bring_forward(meeting, c, actor=actor, request=request) for c in picked]


# --- Put to an owner vote -----------------------------------------------------------------------


def _refuse_once_voted(item, what: str = "the outcome it decides") -> None:
    """The members vote on the motion with its outcome: once the vote opens the
    motion and the outcome stay as they were asked (catch-up 0.173). The running meeting's row
    is locked by the caller, as it is when a vote opens."""
    state = agenda._items().values_list("state", flat=True).get(pk=item.pk)
    if state in (
        AgendaState.VOTING,
        AgendaState.ADOPTED,
        AgendaState.RECORDED,
        AgendaState.FAILED,
    ):
        said = f"The vote on this item has opened: {what} can't change now."
        if state == AgendaState.VOTING:
            said += " Withdraw the vote first if it is wrong."
        raise LiveMeetingError(said)


def owner_vote_days() -> int:
    """The owner vote's window: the shortest voting period, and at least the
    owners' notice period for a meeting when one is set (governing rules)."""
    from governance import window

    notice = rule("meeting.owner_notice_days")
    return max(window.min_open_days(), int(notice or 0), 1)


def _owner_vote_closes(now: datetime.datetime) -> datetime.datetime:
    """When an owner vote opened now closes: its days counted on the local
    clock (a clock change in between shortens nothing), then to the next hour."""
    from governance import statute_rules

    end = statute_rules.days_before(now, -owner_vote_days()) + datetime.timedelta(hours=1)
    return end.replace(minute=0, second=0, microsecond=0)


def _owner_vote_type(item, motion: str = "") -> str:
    """The type of an owner vote sent from a live meeting: the typed matter
    its title or motion names, else General (governance/vote_types.py)."""
    from governance import vote_types

    motion = motion or item.motion_text or ""
    # The one typed matter named (several are refused in ask_owner_vote).
    return vote_types.required_type(item.title, motion) or vote_types.GENERAL


def ask_owner_vote(meeting, *, actor, request=None):
    """The board is asked to approve sending the current item's question to
    an owner vote (a board vote opens now, like "Ask the board to
    approve"); once adopted, the owner vote opens (``start_owner_vote``).
    Its approval rule's fresh check, when on, is met by the session's own
    sign-in while the meeting is live (D-LIVE-SESSION)."""
    from governance import vote_types

    basis = live.require_fresh_unless_live(
        meeting, request, rule=OWNER_VOTE_RULE, error=LiveMeetingError
    )
    require(actor, "vote.manage", request=request)
    live_row = live.live_of(meeting)
    item = live_row.current_item if live_row is not None else None
    if item is not None and item.private:
        raise LiveMeetingError("A private item can't go to an owner vote.")
    if item is not None and item.kind in (agenda.PROCEDURAL_KIND, agenda.MINUTES_KIND):
        # 0.131 review BUG-005: the page never offers it; the service refuses too.
        raise LiveMeetingError("This item can't go to an owner vote.")
    named = vote_types.named_types(item.title, item.motion_text or "") if item else []
    if len(named) > 1:
        # 0.105.0 review BUG-002: refused before the board votes, as create_vote would.
        raise LiveMeetingError(vote_types.wording_refusal(named[0], item.title, item.motion_text))
    at_meeting = next((k for k in named if k in vote_types.AT_MEETING), None)
    if at_meeting is not None:
        # An amendment (§ 5306(a)(6)(ii); Declaration § 13.1) or a removal
        # (§ 5303(f)) is voted only at a noticed owners' meeting (0.104.0
        # review BUG-001: refused before the board votes).
        what = {
            vote_types.BYLAWS: "A Bylaws amendment",
            vote_types.DECLARATION: "A Declaration amendment",
            vote_types.REMOVAL: "Removing a director",
        }[at_meeting]
        raise LiveMeetingError(
            f"{what} is voted on only at a noticed owners' meeting: create the "
            "vote on Votes and surveys for that meeting."
        )
    if item is not None:
        # The owners' 30 days to reject a budget, before the board votes on asking them.
        from governance import statute_rules

        planned = Vote(vote_type=_owner_vote_type(item))
        try:
            statute_rules.check_rejection_window(planned, _owner_vote_closes(timezone.now()))
        except statute_rules.StatuteError as exc:
            raise LiveMeetingError(str(exc)) from exc
    for key in ("vote.quorum_percent", "vote.pass_percent"):
        value, _cite = rule_with_citation(key)
        if value is None:
            raise LiveMeetingError(
                "Set the quorum and pass rules (with citations) in Community settings before "
                "sending a question to owners."
            )
    # Refused (and audited) before the transaction below, which would undo the record.
    live._refuse_own_first(meeting, actor, request, "live_open_vote", current=True)
    # Together: the board's vote never opens without the note that its adoption
    # opens an owner vote.
    with transaction.atomic():
        decision = live.open_vote(
            meeting,
            actor=actor,
            request=request,
            text_prefix=OWNER_VOTE_PREFIX,
        )
        work = _work_locked(meeting, decision.item, actor)
        work.owner_vote_asked = True
        work.updated_at, work.updated_by = timezone.now(), actor
        work.save()
        live._audit(
            "meeting.owner_vote_asked",
            actor,
            request,
            meeting,
            item_id=decision.item_id,
            decision_id=decision.pk,
            basis=basis,
        )
    return decision


OWNER_VOTE_RULE = "live.owner_vote"  # its approval rule (D181, core.approval_rules)


def asked_owner_vote(meeting, item) -> bool:
    work = work_for(meeting, item)
    return bool(work and work.owner_vote_asked and not work.owner_vote_id)


def start_owner_vote(meeting, item, decision, *, actor, request=None) -> Vote | None:
    """After the board adopted sending the question: an owner vote with the
    existing voting feature, the motion as the ballot (For, Against), opening
    now and closing after the governing rules' period. The item shows "Owner
    vote open until <date>"; the result comes back to it when it closes."""
    from governance import services

    motion = (item.motion_text or agenda.draft_motion(item)).strip()
    now = timezone.now()
    closes = _owner_vote_closes(now)
    when = timezone.localtime(meeting.starts_at)
    try:
        vote = services.create_vote(
            title=item.title,
            kind=VoteKind.FORMAL,
            options=["For", "Against"],
            # 0.104.0 review BUG-001: the type its wording names, so its own
            # threshold applies (the wording check refuses General for it).
            vote_type=_owner_vote_type(item, motion),
            description=(
                f"{motion}\n\nSent to owners by the board at its meeting on "
                f"{when:%B} {when.day}, {when.year}."
            ),
            actor=actor,
            request=request,
        )
        vote = services.open_vote(
            vote, opens_at=now, closes_at=closes, actor=actor, request=request
        )
    except services.GovernanceError as exc:
        # 0.90.0 review B-5: called inside close_vote's transaction, so the
        # close is undone with it: the vote stays open, nothing is left
        # "asked" without an owner vote.
        raise LiveMeetingError(f"The owner vote could not open: {exc}") from exc
    with transaction.atomic():
        work = _work_locked(meeting, item, actor)
        work.owner_vote, work.outcome = vote, LiveOutcome.OWNER_VOTE
        work.updated_at, work.updated_by = timezone.now(), actor
        work.save()
    agenda._set_state(item, AgendaState.ADOPTED, owner_vote_line(vote))
    live._audit(
        "meeting.owner_vote_opened",
        actor,
        request,
        meeting,
        item_id=item.pk,
        decision_id=decision.pk,
        vote_id=vote.pk,
    )
    return vote


def owner_vote_closed(vote) -> None:
    """The owner vote closed (governance.services.close_vote): its result
    returns to the item (and so to the next minutes)."""
    work = LiveItemWork.objects.filter(owner_vote=vote).select_related("item").first()
    if work is None:
        return
    agenda._set_state(work.item, AgendaState.RECORDED, "Owner vote: " + owner_vote_result(vote))
    record_event(
        "meeting.owner_vote_result",
        actor=None,
        target=work.item,
        metadata={"item_id": work.item_id, "vote_id": vote.pk},
    )


def owner_votes_since(meeting) -> list[dict]:
    """Owner votes sent from earlier meetings that closed since the previous
    board meeting, up to this one (for its minutes)."""
    previous = agenda.previous_board_meeting(meeting)
    rows = LiveItemWork.objects.filter(
        owner_vote__status=VoteStatus.CLOSED,
        owner_vote__closed_at__lte=timezone.now(),
    ).exclude(meeting=meeting)
    if previous is not None:
        rows = rows.filter(owner_vote__closed_at__gt=previous.starts_at)
    out = []
    for w in rows.select_related("owner_vote", "item", "meeting").order_by("owner_vote__closed_at"):
        out.append(
            {
                "title": w.item.title,
                "meeting": _day(w.meeting.starts_at),
                "result": owner_vote_result(w.owner_vote),
            }
        )
    return out


# --- The executive session and the end ----------------------------------------------------------


def log_phase(meeting, executive: bool, actor) -> None:
    LivePhase.objects.create(meeting=meeting, executive=bool(executive), by=actor)


def executive_times(meeting) -> list[tuple]:
    """[(start, end or None)] for each executive session of an open
    meeting."""
    out, start = [], None
    for row in LivePhase.objects.filter(meeting=meeting).order_by("at", "pk"):
        if row.executive and start is None:
            start = row.at
        elif not row.executive and start is not None:
            out.append((start, row.at))
            start = None
    if start is not None:
        live_row = live.live_of(meeting)
        out.append((start, live_row.ended_at if live_row else None))
    return out


def move_tabled(meeting, *, actor, request=None) -> int:
    """At the end of the meeting, each tabled item goes to the next board
    meeting (or back to the agenda inbox when none is scheduled, or while its
    motion has a blank to fill in)."""
    moved = 0
    when = _day(meeting.starts_at)
    for work in LiveItemWork.objects.filter(meeting=meeting, outcome=LiveOutcome.TABLED):
        item = agenda._items().get(pk=work.item_id)
        if item.meeting_id != meeting.pk:
            continue
        if item.state in (AgendaState.ADOPTED, AgendaState.RECORDED):
            continue  # decided after it was tabled: a decision never moves or reopens
        nxt = agenda.next_board_meeting(item)
        if nxt is not None and nxt.pk == meeting.pk:
            nxt = None
        # The next meeting's packet prints the motion, so a blank is filled in first.
        blank = agenda.UNFINISHED.search(item.motion_text) is not None
        if blank:
            nxt = None
        agenda._items().filter(pk=item.pk).update(meeting=nxt, position=agenda._next_position(nxt))
        item.meeting = nxt
        state = (
            AgendaState.SENT if nxt is not None and item.needs_decision else AgendaState.PROPOSED
        )
        where = f"moved to the meeting on {_day(nxt.starts_at)}" if nxt else "back on the agenda"
        if blank:
            where += ", its motion still has a blank to fill in"
        agenda._set_state(item, state, f"Tabled at the meeting of {when}; {where}")
        agenda.topic_moves(item, actor, nxt)
        LiveItemWork.objects.filter(pk=work.pk).update(tabled_to=nxt)
        record_event(
            "agenda.moved_to_meeting",
            actor=actor,
            request=request,
            target=item,
            metadata={"item_id": item.pk, "meeting_id": nxt.pk if nxt else None},
        )
        moved += 1
    return moved


def end_and_review(meeting, *, actor, request=None):
    """ "End meeting and review minutes": the meeting ends (held), tabled items
    move on, and the minutes are assembled for the chair to review."""
    from governance import live_minutes

    # 0.90.0 review B-3: all or nothing.
    with transaction.atomic():
        live.end(meeting, actor=actor, request=request)
        move_tabled(meeting, actor=actor, request=request)
        return live_minutes.assemble(meeting, actor=actor, request=request)


def assemble_after_end(meeting, *, actor, request=None):
    """ "Assemble minutes" on the minutes page (B-3): a meeting that ended
    without its minutes being assembled. Tabled items move on too (once)."""
    from governance import live_minutes

    live_row = live.live_of(meeting)
    if live_row is None or live_row.ended_at is None:
        raise LiveMeetingError("End the meeting first: the minutes are assembled then.")
    if not live_minutes._may_edit(meeting, actor):
        raise LiveMeetingError("Only the chair assembles the minutes.")
    with transaction.atomic():
        move_tabled(meeting, actor=actor, request=request)
        return live_minutes.assemble(meeting, actor=actor, request=request)


# --- Action items -------------------------------------------------------------------------------


def assignee_choices() -> list[dict]:
    """Serving board members and the manager (people who run the agenda)."""
    from community.models import Person, Role, RoleAssignment
    from core.scoping import system_access

    people = [
        {"pk": p.user_id, "name": p.display_name}
        for p in agenda.serving_people()
        if p.user_id is not None
    ]
    seen = {p["pk"] for p in people}
    with system_access("action items: the manager"):
        ids = RoleAssignment.objects.active().filter(role=Role.MANAGER).values("person_id")
        for p in Person.objects.filter(pk__in=ids, user__is_active=True).order_by("pk"):
            if p.user_id not in seen:
                people.append({"pk": p.user_id, "name": p.display_name})
    return people


def add_action(meeting, *, item_id=None, text, assignee_id, due_on, actor, request=None):
    """A note becomes an action item: what, who (a board member or the
    manager) and by when."""
    require(actor, "meeting.action_items", request=request)
    text = single_line(text)[:300]
    if not text:
        raise LiveMeetingError("Say what needs doing.")
    try:
        assignee_id = int(assignee_id)
    except (TypeError, ValueError):
        raise LiveMeetingError("Choose who does it.") from None
    if assignee_id not in {p["pk"] for p in assignee_choices()}:
        raise LiveMeetingError("Choose who does it: a board member or the manager.")
    if not isinstance(due_on, datetime.date):
        raise LiveMeetingError("Give a due date.")
    if due_on < timezone.localdate():
        raise LiveMeetingError("The due date can't be in the past.")
    item = None
    if item_id:
        item = live._item_on_meeting(meeting, item_id)
        agenda._refuse_own(actor, item, "action_item", request)
        from accounts.models import User

        assignee = User.objects.filter(pk=assignee_id).first()
        if assignee is not None and assignee.pk != actor.pk and agenda.is_own_item(assignee, item):
            raise LiveMeetingError(
                "This item is that person's own matter: choose someone else to do it."
            )
    if meeting.status == MeetingStatus.CANCELLED:
        raise LiveMeetingError("This meeting was canceled.")
    live_row = live.live_of(meeting)
    action = ActionItem.objects.create(
        meeting=meeting,
        item=item,
        # C-3: added during the executive session (or on a private item):
        # board only, in the minutes' executive part.
        private=bool(
            (live_row is not None and live_row.executive and live_row.ended_at is None)
            or (item is not None and item.private)
        ),
        text=text,
        assignee_id=assignee_id,
        due_on=due_on,
        created_by=actor,
    )
    live._audit(
        "meeting.action_item_added",
        actor,
        request,
        meeting,
        action_id=action.pk,
        item_id=item.pk if item else None,
        assignee_id=assignee_id,
    )
    if assignee_id != actor.pk:
        _tell_assignee(action, meeting)
    return action


def _tell_assignee(action, meeting) -> None:
    """A personal email to the person it is assigned to (what, when due)."""
    from django.core.mail import send_mail

    from accounts.models import User
    from core.email import BOARD, mail_about, mail_kind
    from core.site_name import short_name

    user = User.objects.filter(pk=action.assignee_id, is_active=True).first()
    if user is None or not user.email:
        return
    # Role mail (D164): sent because of a board or manager role, so a member
    # whose role the elevation guard holds gets the notice instead of the
    # action's text, which may come from an executive session (Aikido #10).
    with mail_kind(BOARD), mail_about("action_item", action.pk):
        send_mail(
            f"[{short_name()}] An action item for you, due {_short(action.due_on)}",
            f"From the meeting on {_day(meeting.starts_at)}: {action.text}\n\nDue "
            f"{_day(action.due_on)}. Mark it done from My items (sign in first):\n"
            f"{agenda._link('my_items')}\n",
            None,
            [user.email],
            fail_silently=True,
        )


def action_is_own(user, action) -> bool:
    """The action follows an item that is ``user``'s own matter (D65): they
    neither read it nor mark it done, also when it is assigned to them."""
    subject = agenda._subject(action.item) if action.item is not None else None
    return subject is not None and conflicts.own_matter(user, subject)


def action_is_withheld(user, action) -> bool:
    """Neither shown nor listed to ``user``: their own matter, except for the
    sole board member (D177). Finishing one asks them for a fresh check;
    hiding it once that check is old would leave it open for good."""
    return action_is_own(user, action) and not sole_board.applies(user)


def finish_action(action_id, *, actor, request=None) -> ActionItem:
    """The person it is assigned to (or the board or manager) marks it done."""
    action = ActionItem.objects.filter(pk=action_id, done_at__isnull=True).first()
    if action is None:
        raise LiveMeetingError("This action item is already done.")
    if action.item is not None:
        # Also records a sole board member's own "approved alone" (D177).
        agenda._refuse_own(actor, action.item, "action_done", request)
    require(actor, "meeting.action_items", request=request)
    ActionItem.objects.filter(pk=action.pk).update(done_at=timezone.now(), done_by=actor)
    live._audit("meeting.action_item_done", actor, request, action.meeting, action_id=action.pk)
    action.refresh_from_db()
    return action


def my_actions(user) -> list[ActionItem]:
    """Open action items assigned to this login (only the board and the
    manager are ever assigned one, so nobody else is asked)."""
    if not getattr(user, "pk", None) or not can(user, "meeting.action_items"):
        return []
    rows = (
        ActionItem.objects.filter(assignee=user, done_at__isnull=True)
        .select_related("meeting", "item")
        .order_by("due_on", "pk")
    )
    return [a for a in rows if not action_is_withheld(user, a)]


def meeting_actions(meeting) -> list[ActionItem]:
    return list(
        ActionItem.objects.filter(meeting=meeting).select_related("assignee").order_by("pk")
    )


def packet_action_lines(meeting, *, member=None) -> list[str]:
    """For the next board packet: action items from earlier meetings still
    open, and those done since the previous meeting. A recused member's
    copy (``member``, D197) leaves out the action items of their own
    matters (0.90.0 review C-9)."""
    from core.people import display_name

    previous = agenda.previous_board_meeting(meeting)
    rows = ActionItem.objects.filter(meeting__starts_at__lt=meeting.starts_at).select_related(
        "assignee", "meeting", "item"
    )
    person = agenda._person(member) if member is not None else None
    lines = []
    for a in rows.order_by("due_on", "pk"):
        if person is not None and a.item is not None and agenda._is_own(person, a.item):
            continue
        done = a.done_at is not None
        if done and (previous is None or a.done_at < previous.starts_at):
            continue
        who = display_name(a.assignee) or "Someone"
        state = f"done {_short(a.done_at)}" if done else f"due {_short(a.due_on)}"
        lines.append(f"{a.text} ({who}, {state}; from {_short(a.meeting.starts_at)})")
    return lines


def results_closed(meeting) -> list:
    return list(
        BoardDecisionResult.objects.filter(
            decision__meeting=meeting,
            outcome__in=[DecisionOutcome.ADOPTED, DecisionOutcome.FAILED],
        ).select_related("decision", "decision__item")
    )


def is_live(meeting) -> bool:
    return LiveMeeting.objects.filter(meeting=meeting, ended_at__isnull=True).exists()


def can_run(user) -> bool:
    return can(user, "agenda.decide")


# --- What the pages show ------------------------------------------------------------------------


def _item_rows(meeting, live_row, *, board: bool, viewer=None) -> list[dict]:
    """The agenda with each item's state (the chair's and members' list). ``own``:
    a private item that is ``viewer``'s own matter, whose outcome isn't shown (D65)."""
    by_item = works(meeting)
    whole = meeting.kind == "executive"
    reads = agenda._reads_private(viewer)
    rows = []
    for r in live._numbered(meeting, board=board):
        item = r["item"]
        label, tone = ("", "")
        if item is not None:
            label, tone = item_state(item, by_item.get(item.pk), live_row)
        rows.append(
            {
                **r,
                "state": label,
                "tone": tone,
                "work": by_item.get(item.pk) if item else None,
                "own": item is not None and (whole or r["private"]) and not reads(item),
            }
        )
    return rows


def meeting_votes(meeting) -> list[dict]:
    """An owners' or committee meeting's own votes, elections and amendment ballots, for the
    live page (owner 2026-12-20: owners' meetings run live; owners decide through these)."""
    from django.urls import reverse

    from governance.models import Election, Vote
    from governance.models_amendments import AmendmentBallot

    rows = [
        {
            "title": v.title,
            "state": v.get_status_display(),
            "url": reverse("vote_detail", args=[v.pk]),
        }
        # An amendment question shows as its ballot below (review SIR-509).
        for v in Vote.objects.filter(meeting=meeting, amendment__isnull=True).order_by("pk")
    ]
    rows += [
        {
            "title": e.title,
            "state": e.get_state_display(),
            "url": reverse("election_detail", args=[e.pk]),
        }
        for e in Election.objects.filter(meeting=meeting).order_by("pk")
    ]
    rows += [
        {
            "title": b.title,
            "state": b.get_status_display(),
            "url": reverse("amendment_ballot", args=[b.pk]),
        }
        for b in AmendmentBallot.objects.filter(meeting=meeting).order_by("pk")
    ]
    return rows


def extend_board(out: dict, meeting, user, request) -> dict:
    """The chair's and members' extra panels on the live page (0.90.0)."""
    from governance import checkin

    out["meeting_votes"] = [] if live.board_decides(meeting) else meeting_votes(meeting)

    live_row = out.get("live")
    out["items"] = _item_rows(meeting, live_row, board=True, viewer=user)
    out["progress"] = _progress(out["items"])
    out["arrivals"] = checkin.arrivals(meeting) if checkin.applies(meeting) else []
    # Board members who arrived by QR or were added are in the Who's here
    # list itself (0.100.x); the line below it names everyone else.
    me = agenda._person(user)
    board_ids = {a["person_id"] for a in out.get("attendance") or []}
    # Aikido review (0.123.0): everyone present, the live page and the
    # portal's join link included, not only QR arrivals and walk-ins.
    rows = checkin.attendance(meeting)
    out["other_arrivals"] = [{**r, "homes": []} for r in rows if r["person_id"] not in board_ids]
    # Homeowner attendance (owner 2026-12-16): each person's home and the
    # homes represented, for the board and the manager.
    out["homes_summary"] = None
    from governance import attendance_log

    out["me_in"] = me is not None and attendance_log.is_in(meeting, me.pk)
    if checkin.may_see_homes(user, meeting):
        homes = {r["person_id"]: r["homes"] for r in rows}
        for r in out["other_arrivals"]:
            r["homes"] = homes.get(r["person_id"], [])
        if checkin.applies(meeting):
            out["homes_summary"] = checkin.homes_summary(meeting, rows)
    out["checkin_mode_qr"] = bool(
        out.get("running")
        and out.get("can_decide")
        and out.get("serving")
        and not out.get("checkin")
        and me is not None
        and any(r["person_id"] == me.pk for r in out["arrivals"])
    )
    out["exec_times"] = executive_times(meeting) if live_row is not None else []
    out["general_notes"] = (
        (live_row.private_notes if live_row.executive else live_row.general_notes)
        if live_row is not None
        else ""
    )
    out["general_private"] = bool(live_row is not None and live_row.executive)
    actions = meeting_actions(meeting)
    # The chair too reads nothing private about their own matter (owner 2026-12-23).
    shared_withheld = (
        bool(out.get("is_chair"))
        and (out["general_private"] or any(a.private for a in actions))
        and agenda.private_notes_withheld(meeting, user)
    )
    out["general_withheld"] = NOTES_WITHHELD if out["general_private"] and shared_withheld else ""
    if out["general_withheld"]:
        out["general_notes"] = ""
    out["vote_progress"] = vote_progress(out["decision"]) if out.get("decision") else None
    out["current_work"] = None
    out["current_documents"] = []
    out["record_choices"] = []
    out["current_result"] = None
    out["actions"] = [
        a
        for a in actions
        if not action_is_withheld(user, a) and not (a.private and shared_withheld)
    ]
    out["assignees"] = assignee_choices() if out.get("is_chair") else []
    out["may_owner_vote"] = False
    out["forward_note"] = agenda.FORWARD_NOTE
    out["walk_ins"] = (
        checkin.walk_in_choices(meeting)
        if out.get("is_chair") and out.get("running") and checkin.applies(meeting)
        else []
    )
    current = live_row.current_item if live_row is not None else None
    # Aikido #12 (owner 2026-12-16): a member whose own matter the current
    # item is reads its title only, as in their packet copy (D197): no
    # description, documents, motion or notes. The chair reads a public one, and runs
    # the meeting past a private one of their own (owner 2026-12-23).
    out["own_current"] = bool(
        current is not None
        and agenda.is_own_item(user, current)
        and not (out.get("is_chair") and (not current.private or sole_board.applies(user)))
    )
    # One agenda (R1): the current item's number on every screen, and the
    # private items grouped at the end (E1, E2) for the board.
    out["public_items"] = [
        r for r in out["items"] if not r.get("private") or meeting.kind == "executive"
    ]
    out["private_items"] = [
        r for r in out["items"] if r.get("private") and meeting.kind != "executive"
    ]
    out["executive_line_owner"] = agenda.EXECUTIVE_LINE
    out["current_n"] = next(
        (r["n"] for r in out["items"] if current is not None and r["item"] == current), ""
    )
    out["next_step"] = (
        next_step(meeting, live_row, out["items"], decision=out.get("decision"))
        if out.get("is_chair")
        else None
    )
    offered = live_row.offered_item if live_row is not None and out.get("is_chair") else None
    out["offered"] = (
        next((r for r in out["items"] if r["item"] == offered), None)
        if offered is not None and not live_row.executive
        else None
    )
    # C (owner 2026-12-17): the meeting may start early for discussion, but
    # votes wait for the time in the notice; the button says when.
    out["votes_open_at"] = meeting.starts_at if timezone.now() < meeting.starts_at else None
    if current is not None:
        out["current_work"] = work_for(meeting, current)
        out["current_documents"] = (
            [] if out["own_current"] else agenda.item_documents(current, user)
        )
        out["may_owner_vote"] = bool(
            out.get("is_chair")
            and current.needs_decision
            and not current.private
            and current.kind not in (agenda.PROCEDURAL_KIND, agenda.MINUTES_KIND)
        )
        out["procedural"] = current.kind == agenda.PROCEDURAL_KIND
        out["record_choices"] = outcome_choices(current)
        out["record_blocked"] = "" if out["record_choices"] else _outcomes_blocked(current)
        # Owner 2026-12-12: once the item's vote is closed here, the chair
        # sees the result read-only, not the motion box and item buttons.
        last = (
            live._closed_here(meeting, live_row)
            .filter(decision__item=current)
            .order_by("-decided_at", "-pk")
            .first()
        )
        out["current_result"] = live._result_row(last, names=False) if last else None
    return out


def outcome_choices(item) -> list:
    """[(key, label)] the chair may set for the motion to record on the
    item's own record (an ARC request's outcome, a violation's decision);
    empty for any other item (D195, D204)."""
    from governance import agenda_sources

    source = agenda_sources.source_for(item)
    obj = agenda_sources.source_object(item) if source is not None else None
    return list(source.outcomes(obj)) if obj is not None else []


def _outcomes_blocked(item) -> str:
    """Why an item whose motion records an outcome offers none now, or ""."""
    from governance import agenda_sources

    source = agenda_sources.source_for(item)
    if source is None or source.key != "arc_referral":
        return ""
    return agenda_sources.blocked_reason(item)


HANDLED = ("Approved", "Not approved", "Discussed", "No action", "Tabled", "Done")


def handled(row) -> bool:
    """The item's outcome is in (an owner vote sent counts)."""
    return row["state"] in HANDLED or row["state"].startswith("Owner vote")


def next_step(meeting, live_row, rows, *, decision=None) -> dict | None:
    """The chair's big Next button (A, owner 2026-12-17): once the current
    item has its outcome (or none is chosen), the next item not handled
    yet, in agenda order from the current one. A private item from the open
    session reads "Start the executive session and take E1" (F); a public
    one from the executive session "End the executive session and take 5".
    When every item is handled: "All items handled: End meeting and review
    minutes". None while a vote is open or the current item is still open."""
    if live_row is None or live_row.ended_at is not None or decision is not None:
        return None
    items = [r for r in rows if r["item"] is not None]
    current = live_row.current_item_id
    here = next((k for k, r in enumerate(items) if r["item"].pk == current), None)
    if here is not None and not handled(items[here]):
        return None
    after = items[here + 1 :] + items[: here + 1] if here is not None else items
    nxt = next((r for r in after if not handled(r) and r["item"].pk != current), None)
    if nxt is None:
        return {"kind": "end"}
    whole = meeting.kind == "executive"
    kind = "item"
    if not whole and nxt["item"].private and not live_row.executive:
        kind = "exec_start"
    elif not whole and not nxt["item"].private and live_row.executive:
        kind = "exec_end"
    return {"kind": kind, "row": nxt}


def _progress(rows) -> dict:
    items = [r for r in rows if r["item"] is not None]
    done = sum(1 for r in items if handled(r))
    now = sum(1 for r in items if r["state"] in ("Now", "Voting"))
    approved = sum(1 for r in items if r["state"] == "Approved" and not r.get("own"))
    return {
        "approved": approved,
        "done": done,
        "now": now,
        "to_go": max(len(items) - done - now, 0),
        "total": len(items),
    }


def extend_present(out: dict, meeting, user=None) -> dict:
    """The screen-share window: each item's state, the vote count (never
    the choices while open) and the check-in code."""
    from django.conf import settings
    from django.urls import reverse

    from governance import checkin

    live_row = out.get("live")
    board = meeting.kind == "executive"
    out["items"] = _item_rows(meeting, live_row, board=board, viewer=user)
    decision = live.open_decision(meeting) if out.get("running") else None
    out["vote_progress"] = (
        vote_progress(decision) if decision is not None and out.get("tally") is not None else None
    )
    out["qr"] = None
    out["checked_in"] = 0
    if checkin.is_open(meeting):
        url = settings.PORTAL_BASE_URL + reverse(
            "meeting_here", args=[meeting.pk, checkin.current_code(meeting)]
        )
        out["qr"] = {"svg": checkin.qr_svg(url)}
    out["homes"] = None
    if checkin.applies(meeting):
        out["checked_in"] = len(checkin.arrived_person_ids(meeting))
        if not board:
            # Owner 2026-12-16: the screen shows counts only, never names.
            out["homes"] = checkin.homes_summary(meeting)
    return out
