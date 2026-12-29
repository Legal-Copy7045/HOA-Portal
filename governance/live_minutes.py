"""Minutes from the live meeting (0.90.0, owner-approved mockup, D195).

When the chair ends the meeting the minutes are assembled (``assemble``)
from the record: the call to order, attendance with arrival times (board
members' check-ins and the QR arrivals, D196), the quorum, the previous
minutes' approval, each item (motion, vote with names and time, the
chair's notes, the outcome), the executive session (its times only),
the general minutes and the adjournment. The executive session's business
goes into a separate board-only part (``LiveMinutes.private``).

"Review and publish": the chair edits the draft, then either

* **Approve now**: each board member approves on their own device (bound to
  the text's SHA-256; an edit afterwards needs new approvals); published
  when a majority of the serving board has approved the same text; or
* **Approve at the next meeting**: the draft is filed for the board (it is
  in the next board packet), and the board approves it the same way then.

Published: the open minutes are filed in Documents (Meeting minutes, the
owners' folder, so every owner can open them), attached to the meeting and
recorded approved (``governance.services.approve_minutes``); the board-only
part is filed in the board's folder. Every owner is then sent them by their
chosen way (``community.services.owner_notice_plan``: email, or a Paper
mail letter, D55). An executive-session meeting's minutes stay board only
and are sent to nobody. Approvals are append-only; audit by ids only.
"""

from __future__ import annotations

import datetime
import hashlib
import logging
import re

from django.conf import settings
from django.db import transaction
from django.urls import reverse
from django.utils import timezone

from audit.services import record_event
from core import capacity, locks, sole_board
from core.policy import SYSTEM, can, require
from core.scoping import system_access
from governance import agenda
from governance import live_meeting as live
from governance.minutes_withheld import withhold_from_recused
from governance.models import (
    OWNER_MEETING_KINDS,
    AgendaState,
    BoardDecisionResult,
    BoardVote,
    DecisionOutcome,
    DecisionPath,
    LiveItemWork,
    LiveMinutes,
    LiveMinutesApproval,
    LiveOutcome,
    MeetingKind,
    MeetingStatus,
    MinutesApproval,
    MinutesMode,
    VoteChoice,
)

logger = logging.getLogger(__name__)

TEXT_MAX = 60000
APPROVE_RULE = "live.minutes_publish"  # its approval rule (D181, core.approval_rules)


class MinutesError(live.LiveMeetingError):
    pass


def sha256(text: str) -> str:
    return hashlib.sha256((text or "").encode()).hexdigest()


def _time(value) -> str:
    return f"{timezone.localtime(value):%-I:%M %p}" if value else ""


def _day(value) -> str:
    d = timezone.localtime(value).date() if isinstance(value, datetime.datetime) else value
    return f"{d:%B} {d.day}, {d.year}"


def _names(ids) -> dict[int, str]:
    return live._names(ids)


def minutes_of(meeting) -> LiveMinutes | None:
    return LiveMinutes.objects.filter(meeting=meeting).first()


def owners_meeting(meeting) -> bool:
    """Whether owners get these minutes (an executive session's never)."""
    return meeting.kind != MeetingKind.EXECUTIVE


# --- Assembling ----------------------------------------------------------------------------------


def _by_phone(decision) -> set[int]:
    """Whose vote the chair recorded by phone, unless they then voted on their own device:
    the last vote counts (#681)."""
    return {pk for pk, b in live.latest_ballots(decision).items() if b.how == "recorded"}


def _vote_line(decision, result) -> list[str]:
    """ "Approved 3-0 at 7:14 PM. For: A, B, C. Against: none. ..." with
    names, and the recused named as such. A question the board sent to an
    owner vote (D, owner 2026-12-17) reads "The board agreed 4-0 ... to send
    it to an owner vote", never "Approved"."""
    names = _names(list(decision.eligible) + list(decision.excluded))
    by_choice: dict[str, list[str]] = {"For": [], "Against": [], "Abstain": []}
    other: list[str] = []
    by_phone = _by_phone(decision)
    for v in (
        BoardVote.objects.unscoped("vote line: board votes")
        .filter(decision=decision)
        .order_by("pk")
    ):
        name = names.get(v.person_id, "") + (" (by phone)" if v.person_id in by_phone else "")
        word = live.CHOICES.get(v.choice)
        if word:
            by_choice[word].append(name)
        elif v.choice == VoteChoice.NOT_VOTING:
            other.append(f"{name} (present, did not vote)")
        else:
            other.append(f"{name} (absent)")
    from governance import live_chair

    score = (
        f"{result.approvals}-{result.objections}"
        f"{'-' + str(result.abstentions) if result.abstentions else ''}"
    )
    adopted = result.outcome == DecisionOutcome.ADOPTED
    if live_chair.is_owner_vote_question(decision):
        head = (
            f"The board agreed {score} at {_time(result.decided_at)} to send it to an owner vote."
            if adopted
            else f"The board did not agree ({score}, {_time(result.decided_at)}) to send it "
            "to an owner vote."
        )
    else:
        word = "Approved" if adopted else "Not approved"
        head = f"{word} {score} at {_time(result.decided_at)}."
    lines = [
        head
        + "".join(
            f" {label}: {', '.join(people) if people else 'none'}."
            for label, people in by_choice.items()
        )
    ]
    if other:
        lines.append("Also: " + "; ".join(other) + ".")
    if decision.excluded:
        lines.append(
            "Recused (own matter): "
            + ", ".join(names.get(pk, "") for pk in decision.excluded)
            + "."
        )
    if result.resolution_id:
        lines.append(f"Resolution {result.resolution.number}.")
    elif result.executive_number:
        lines.append(f"{result.executive_number}.")
    return lines


def _item_block(n, item, work, meeting, live_row, *, private_actions: bool = True) -> list[str]:
    from governance import live_chair

    lines = [f"{n}. {item.title}" + agenda.added_mark(item)]
    results = list(
        BoardDecisionResult.objects.filter(
            decision__item=item,
            decision__meeting=meeting,
            decision__path=DecisionPath.MEETING,
            outcome__in=[DecisionOutcome.ADOPTED, DecisionOutcome.FAILED],
        )
        .select_related("decision", "resolution")
        .order_by("decided_at", "pk")
    )
    for result in results:
        lines.append(f"Motion: {live_chair.motion_words(result.decision)}")
        lines += _vote_line(result.decision, result)
        if (
            item.kind == agenda.MINUTES_KIND
            and result.outcome == DecisionOutcome.ADOPTED
            and item.state == AgendaState.RECORDED
            and item.outcome_note
        ):
            lines.append(item.outcome_note.rstrip(".") + ".")
    if work is not None and work.owner_vote_id:
        lines.append(live_chair.owner_vote_line(work.owner_vote, long=True) + ".")
    procedural = item.kind == agenda.PROCEDURAL_KIND
    if work is not None and work.outcome == LiveOutcome.TABLED:
        where = (
            f"the meeting on {_day(work.tabled_to.starts_at)}"
            if work.tabled_to_id
            else "a later meeting"
        )
        lines.append(f"Tabled to {where}.")
    elif work is not None and work.outcome == LiveOutcome.NO_ACTION:
        lines.append("Done." if procedural else "No action needed.")
    elif not results and not (work and work.owner_vote_id):
        if procedural:
            if work is not None:
                lines.append("Done.")
        else:
            lines.append("Discussed." if not item.needs_decision else "No vote taken.")
    if work is not None and work.notes:
        lines.append(f"Notes: {work.notes}")
    for a in live_chair.meeting_actions(meeting):
        # An action added in executive session to a public item stays in the
        # board-only part (CodeRabbit sweep).
        if a.item_id == item.pk and (private_actions or not a.private):
            lines.append(f"Action item: {_action_text(a)}.")
    return lines


def _action_text(action) -> str:
    from core.people import display_name

    who = display_name(action.assignee) or "someone"
    return f"{action.text} ({who}, due {_day(action.due_on)})"


def _attendance_lines(meeting, live_row) -> list[str]:
    from governance import attendance_log, checkin
    from governance.models_live import AttendanceHow

    if meeting.kind == MeetingKind.COMMITTEE:
        # A committee meeting: who was there, never the board's quorum (review SIR-502).
        # Everyone the attendance log has (join link, live page, phone, QR and walk-ins
        # all log there), not only QR arrivals (review SIR-518).
        # "Added by the chair" only when that is how they first came in (review SIR-540).
        people = attendance_log.first_joins(meeting)
        if not people:
            return []
        return [
            "Present: "
            + "; ".join(
                f"{r['name']} ({_where_words(r['where'])}{_time(r['at'])}"
                f"{', added by the chair' if r['how'] == AttendanceHow.WALK_IN else ''})"
                for r in people
            )
            + "."
        ]
    day = live.board_day(meeting)
    board = live.attendance(meeting, on=day)
    present = [a for a in board if a["present"]]
    absent = [a for a in board if not a["present"]]
    # Each board member's office on the day of the meeting, never today's: a
    # bank asks who acted as what (D-MINUTES-OFFICES, owner 2026-12-23).
    offices = capacity.board_offices([a["person_id"] for a in board], day)
    joined = {r["person_id"]: r["at"] for r in attendance_log.first_joins(meeting)}
    lines = []
    if present:
        lines.append(
            "Present (board): "
            + "; ".join(
                f"{a['name']}, {offices[a['person_id']]} "
                f"({_HOW_WORDS.get(a.get('mode'), 'own device')}, "
                f"{_time(a['at'] or joined.get(a['person_id']))})"
                for a in present
            )
            + "."
        )
    if absent:
        lines.append(
            "Absent (board): "
            + "; ".join(f"{a['name']}, {offices[a['person_id']]}" for a in absent)
            + "."
        )
    board_ids = {a["person_id"] for a in board}
    if meeting.kind in OWNER_MEETING_KINDS:
        # Owners join by the join link and the live page too, not only by QR: list everyone
        # the attendance log has, as the quorum line below counts them (release review SIR-503).
        others = [
            {"name": r["name"], "at": r["at"], "walk_in": r["how"] == AttendanceHow.WALK_IN}
            for r in attendance_log.first_joins(meeting)
            if r["person_id"] not in board_ids
        ]
    else:
        others = [r for r in checkin.arrivals(meeting) if r["person_id"] not in board_ids]
    if others:
        lines.append(
            "Also present: "
            + "; ".join(
                f"{r['name']} ({_time(r['at'])}{', added by the chair' if r['walk_in'] else ''})"
                for r in others
            )
            + "."
        )
    if meeting.kind in OWNER_MEETING_KINDS:
        # An owners' meeting's quorum is of homes (review SIR-502, 2026-12-21).
        from governance import elections

        o = elections.quorum_status(meeting)
        proxy = f" ({o['by_proxy']} by proxy)" if o.get("by_proxy") else ""
        lines.append(
            f"Owners' quorum: {o['represented']} of {o['eligible']} homes represented{proxy}, "
            f"{o['needed']} needed: {'met' if o['met'] else 'not met'}."
        )
        return lines
    q = live.quorum(meeting, [p.pk for p in agenda.serving_people(day)])
    lines.append(
        f"Quorum: {q['present']} of {q['of']} serving board members present, {q['needed']} "
        f"needed: {'met' if q['met'] else 'not met'}."
    )
    return lines


# How a board member was present, in the minutes (0.100.x: QR arrivals and
# walk-ins count as present, owner 2026-12-12).
_HOW_WORDS = {
    "device": "own device",
    "phone": "by phone",
    "qr": "QR code",
    "walk_in": "added by the chair",
    "portal": "joined in the portal",
}


_WHERE_WORDS = {"online": "online, ", "room": "in the room, ", "phone": "by phone, "}


def _where_words(where: str) -> str:
    return _WHERE_WORDS.get(where or "", "")


def _previous_minutes_line(meeting) -> str:
    # 0.90.0 review B-6: the previous board meeting, never an executive
    # session (the open minutes go to owners).
    previous = agenda.previous_board_meeting(meeting, kinds=(MeetingKind.BOARD,))
    if previous is None:
        return ""
    when = _day(live.held_at(previous))
    from governance.services import minutes_approval

    approval = minutes_approval(previous)
    if approval is not None:
        return f"Minutes of the previous meeting ({when}): approved {_day(approval.approved_on)}."
    draft = minutes_of(previous)
    if draft is not None and draft.mode:
        approved = len(_approvers(draft))
        return (
            f"Minutes of the previous meeting ({when}): before the board for approval "
            f"({approved} of {len(agenda.serving_people())} approved so far)."
        )
    return f"Minutes of the previous meeting ({when}): not yet approved."


def undraft(text: str) -> str:
    """The text without the title's "(draft)" (0.90.0 review B-7): only the
    first line's, never the words "(draft)" in the body."""
    first, sep, rest = (text or "").partition("\n")
    if first.rstrip().endswith("(draft)"):
        first = first.rstrip()[: -len("(draft)")].rstrip()
    return (first + sep + rest).rstrip()


def assemble_texts(meeting) -> tuple[str, str]:
    """(open minutes, the board-only executive part) from the record."""
    from core.people import display_name
    from governance import live_chair

    live_row = live.live_of(meeting)
    if live_row is None:
        raise MinutesError("This meeting was not run live.")
    works = live_chair.works(meeting)
    whole_executive = meeting.kind == MeetingKind.EXECUTIVE
    # Owners' and committee meetings run live too (owner 2026-12-20): the
    # title names the meeting's own kind (review SIR-502).
    kind = "executive session" if whole_executive else meeting.get_kind_display().lower()
    title = f"Minutes of the {kind}, {_day(live.held_at(meeting))} (draft)"
    # Who started it called it to order; someone else may have taken the chair since (#681).
    opened = display_name(live_row.started_by) or "the chair"
    open_lines = [title, ""]
    open_lines.append(f"Called to order {_time(live_row.started_at)} by {opened}.")
    if live_row.chair_id != live_row.started_by_id:
        chair = display_name(live_row.chair) or "another board member"
        open_lines.append(f"{chair} took the chair during the meeting.")
    if meeting.location:
        open_lines.append(f"Place: {meeting.location}.")
    open_lines += _attendance_lines(meeting, live_row)
    # R2 (owner 2026-12-17): when the previous minutes are an item on this
    # agenda, that item says what the board did with them.
    has_minutes_item = any(i.kind == agenda.MINUTES_KIND for i in agenda.meeting_items(meeting))
    # Only a board meeting reports on the previous board minutes (owners' and committee
    # meetings run live too, owner 2026-12-20).
    previous = (
        ""
        if has_minutes_item or meeting.kind not in (MeetingKind.BOARD, MeetingKind.EXECUTIVE)
        else _previous_minutes_line(meeting)
    )
    if previous:
        open_lines += ["", previous]
    private_lines: list[str] = []
    # One agenda (R1, owner 2026-12-17): every item under the number it had
    # on the live screens (tabled ones too, E): private items E1, E2 in the
    # board-only part.
    rows = [r for r in agenda.numbered(meeting, board=True) if r["item"] is not None]
    for row in rows:
        item = row["item"]
        if row["private"] and not whole_executive:
            continue
        open_lines += [
            "",
            *_item_block(
                row["n"],
                item,
                works.get(item.pk),
                meeting,
                live_row,
                private_actions=whole_executive,
            ),
        ]
    if not whole_executive:
        times = live_chair.executive_times(meeting)
        if times:
            spans = "; ".join(
                f"{_time(a)} to {_time(b)}" if b else f"from {_time(a)}" for a, b in times
            )
            open_lines += [
                "",
                f"Executive session: {spans}. Its business is recorded in the board's "
                "confidential minutes.",
            ]
        for row in rows:
            item = row["item"]
            if not row["private"]:
                continue
            private_lines += [
                "",
                *_item_block(row["n"], item, works.get(item.pk), meeting, live_row),
            ]
        public_ids = {r["item"].pk for r in rows if not r["private"]}
        secret = [
            a
            for a in live_chair.meeting_actions(meeting)
            if a.private and (a.item_id is None or a.item_id in public_ids)
        ]
        # An action added in executive session to a public item stands under
        # the item's own heading, so a member recused from it does not read it
        # here either (text_for; #456).
        for row in rows:
            under = [a for a in secret if a.item_id == row["item"].pk]
            if under:
                private_lines += [
                    "",
                    f"{row['n']}. {row['item'].title}",
                    *(f"Action item (executive session): {_action_text(a)}" for a in under),
                ]
        # C-3: what the chair noted during the executive session, and its
        # action items, are the board's only.
        if live_row.private_notes:
            private_lines += ["", f"General (executive session): {live_row.private_notes}"]
        general = [a for a in secret if a.item_id is None]
        if general:
            private_lines += ["", "Action items (executive session):"]
            private_lines += [f"- {_action_text(a)}" for a in general]
        # Private written consents since the last meeting: the board's only, and whole
        # (``_SHARED_EXECUTIVE``) for a reader recused from any private item (#680).
        consents = [i for i in agenda.actions_without_meeting(meeting) if i.private]
        if consents:
            private_lines += ["", f"{PRIVATE_CONSENTS} (executive session):"]
            private_lines += [agenda.consent_line(i) for i in consents]
    for row in live_chair.owner_votes_since(meeting):
        open_lines += [
            "",
            f"Owner vote sent at the meeting of {row['meeting']}: {row['title']}. "
            f"Result: {row['result']}.",
        ]
    without = agenda.actions_without_meeting(meeting)
    public_without = [i for i in without if not i.private]
    if public_without:
        open_lines += ["", "Actions taken without a meeting since the last meeting:"]
        for item in public_without:
            open_lines.append(agenda.consent_line(item))
    # A whole executive session's box is saved as the private one; these minutes are
    # the board's only, so they have it (#512).
    noted = [live_row.general_notes, live_row.private_notes if whole_executive else ""]
    if any(noted):
        open_lines += ["", "General: " + "\n".join(n for n in noted if n)]
    loose = [
        a
        for a in live_chair.meeting_actions(meeting)
        if a.item_id is None and (whole_executive or not a.private)
    ]
    if loose:
        open_lines += ["", "Action items:"]
        for a in loose:
            open_lines.append(f"- {_action_text(a)}")
    ended = live_row.ended_at
    open_lines += ["", f"Adjourned {_time(ended)}." if ended else "Not yet adjourned."]
    private = ""
    if private_lines:
        private = "\n".join(
            [
                f"Executive session minutes, {_day(live.held_at(meeting))} (board only)",
                *private_lines,
            ]
        ).strip()
    return "\n".join(open_lines).strip()[:TEXT_MAX], private[:TEXT_MAX]


def assemble(meeting, *, actor, request=None) -> LiveMinutes:
    """Assemble the draft when the meeting ends (once; an assembled draft
    is the chair's to edit from then on)."""
    require(actor, "agenda.decide", request=request)
    existing = minutes_of(meeting)
    if existing is not None:
        return existing
    text, private = assemble_texts(meeting)
    minutes = LiveMinutes.objects.create(
        meeting=meeting, text=text, private=private, edited_by=actor
    )
    record_event(
        "meeting.minutes_assembled",
        actor=actor,
        request=request,
        target=meeting,
        metadata={"meeting_id": meeting.pk, "minutes_id": minutes.pk},
    )
    return minutes


# --- Review and approve ----------------------------------------------------------------------


def _rows(meeting) -> list[dict]:
    """The items the minutes list: the one agenda's, with those tabled to a later meeting
    under the numbers it ended with (Aikido, 0.131), also when withdrawn since."""
    items = agenda.meeting_items(meeting)
    gone = set(agenda._frozen_numbers(meeting)) - {i.pk for i in items}
    if gone:
        items += list(agenda._items().filter(pk__in=gone))
    return [r for r in agenda.numbered(meeting, board=True, items=items) if r["item"] is not None]


def _private_items(meeting) -> set[int]:
    """The items with something in the board-only part (the whole text, for an executive
    session): private ones, and public ones with an action added in executive session (#456)."""
    from governance import live_chair

    whole = meeting.kind == MeetingKind.EXECUTIVE
    return {r["item"].pk for r in _rows(meeting) if whole or r["private"]} | {
        a.item_id for a in live_chair.meeting_actions(meeting) if a.private and a.item_id
    }


def kept_from(meeting, user) -> bool:
    """A part of the board's own minutes is ``user``'s own matter: they read it with that
    part withheld (``text_for``) and never edit it, the chair included (owner
    2026-12-23). Never the sole board member (D177)."""
    if sole_board.applies(user):
        return False
    here = _private_items(meeting)
    if any(r["item"].pk in here and agenda.is_own_item(user, r["item"]) for r in _rows(meeting)):
        return True
    # A private written consent, or an item no longer listed, is only in a board-only part.
    minutes = minutes_of(meeting)
    if minutes is not None and not minutes.private and meeting.kind != MeetingKind.EXECUTIVE:
        return False
    return agenda.private_notes_withheld(meeting, user)


def _nobody_free(meeting) -> bool:
    """Every serving board member who could finish these minutes is kept from a part of them."""
    users = [p.user for p in agenda.serving_people() if p.user_id and p.user.is_active]
    return all(kept_from(meeting, u) for u in users if can(u, "minutes.adopt"))


def _chair_can_finish(live_row) -> bool:
    """The chair still serves, signs in and may adopt minutes."""
    person = agenda._person(live_row.chair)
    return (
        person is not None
        and live_row.chair.is_active
        and person.pk in {p.pk for p in agenda.serving_people()}
        and can(live_row.chair, "minutes.adopt")
    )


def _may_edit(meeting, actor) -> bool:
    """The chair who ended the meeting edits the draft (another serving
    board member if that person no longer serves, or if a private item is
    their own matter). When one is every member's, they finish the minutes as before,
    without reading or changing the board-only part (``edit``)."""
    live_row = live.live_of(meeting)
    me = agenda._person(actor)
    serving = {p.pk for p in agenda.serving_people()}
    if me is None or me.pk not in serving:
        return False
    if live_row is None:
        return False
    if live_row.chair_id == actor.pk:
        return not kept_from(meeting, actor) or _nobody_free(meeting)
    if _chair_can_finish(live_row) and (
        not kept_from(meeting, live_row.chair) or _nobody_free(meeting)
    ):
        return False
    return not kept_from(meeting, actor) or _nobody_free(meeting)


CHANGED_SINCE = (
    "The minutes changed since you opened this page, so nothing was saved. Copy what you "
    "typed, open the page again and make your change there."
)


class ChangedSince(MinutesError):
    """The page was older than the minutes: it shows what was typed again."""


def version(minutes) -> str:
    """Which text a page showed: an edit or a send from an older one is refused."""
    return (minutes.edited_at or minutes.assembled_at).isoformat()


def _refuse_older(minutes, seen) -> None:
    if seen is not None and seen != version(minutes):
        raise ChangedSince(CHANGED_SINCE)


def edit(meeting, *, text, private="", seen=None, actor, request=None) -> LiveMinutes:
    """The chair edits the draft. Approvals already given were for the old
    text: they no longer count once it changes. ``seen``: the page's ``version``.
    ``private`` None: the page had no board-only part to change. When every member is
    kept from an executive session's minutes, ``text`` is a correction added at the end."""
    require(actor, "minutes.adopt", request=request)
    if not _may_edit(meeting, actor):
        raise MinutesError("Only the chair edits the draft minutes.")
    text = (text or "").replace("\r\n", "\n").strip()[:TEXT_MAX]
    kept = kept_from(meeting, actor)
    if private is not None:
        private = private.replace("\r\n", "\n").strip()[:TEXT_MAX]
    if not text:
        raise MinutesError("The minutes can't be empty.")
    with transaction.atomic():
        locks.lock(LiveMinutes, meeting.pk)
        minutes = LiveMinutes.objects.select_for_update().filter(meeting=meeting).first()
        if minutes is None:
            raise MinutesError("End the meeting first: the minutes are assembled then.")
        if minutes.published_at:
            raise MinutesError("These minutes are published: a correction is a new version.")
        _refuse_older(minutes, seen)
        if kept or private is None:
            private = minutes.private  # never read, so never replaced
        if kept and meeting.kind == MeetingKind.EXECUTIVE:
            # One paragraph each, so nothing in one reads as the end of the minutes.
            text = f"{minutes.text}\n\n{CORRECTION} " + _BLANK_LINES.sub("\n", text)
            if len(text) > TEXT_MAX:
                raise MinutesError("The minutes are full: shorten the correction.")
        if text == minutes.text and private == minutes.private:
            return minutes
        sent = bool(minutes.sent_at)
        LiveMinutes.objects.filter(pk=minutes.pk).update(
            text=text,
            private=private,
            correction_by=_correction_authors(minutes, text, actor),
            edited_at=timezone.now(),
            edited_by=actor,
            sha256=sha256(text + "\n\n" + private) if sent else "",
        )
        minutes.refresh_from_db()
        if minutes.mode == MinutesMode.NEXT and minutes.document_id:
            # 0.90.0 review B-2: the filed draft follows every edit, so the
            # next packet carries the current text.
            _refile_draft(meeting, minutes, actor, request)
        record_event(
            "meeting.minutes_edited",
            actor=actor,
            request=request,
            target=meeting,
            metadata={"meeting_id": meeting.pk, "minutes_id": minutes.pk, "after_sent": sent},
        )
    minutes.refresh_from_db()
    return minutes


def send_for_approval(meeting, *, mode, seen=None, actor, request=None) -> LiveMinutes:
    """ "Approve now" (each board member approves on their own device) or
    "Approve at the next meeting" (the draft is filed for the next packet).
    The board is told; each member sees it in My items."""
    require(actor, "minutes.adopt", request=request)
    if mode not in MinutesMode.values:
        raise MinutesError("Choose: approve now, or at the next meeting.")
    if not _may_edit(meeting, actor):
        raise MinutesError("Only the chair sends the minutes for approval.")
    with transaction.atomic():
        locks.lock(LiveMinutes, meeting.pk)
        minutes = LiveMinutes.objects.select_for_update().filter(meeting=meeting).first()
        if minutes is None:
            raise MinutesError("End the meeting first: the minutes are assembled then.")
        if minutes.published_at:
            raise MinutesError("These minutes are already published.")
        _refuse_older(minutes, seen)
        LiveMinutes.objects.filter(pk=minutes.pk).update(
            mode=mode,
            sent_at=timezone.now(),
            sent_by=actor,
            sha256=sha256(minutes.text + "\n\n" + minutes.private),
        )
        minutes.refresh_from_db()
        if mode == MinutesMode.NEXT and minutes.document_id is None:
            document, private_document = _file_draft(meeting, minutes, actor, request)
            LiveMinutes.objects.filter(pk=minutes.pk).update(
                document=document, private_document=private_document
            )
            withhold_from_recused(meeting, document, private_document)
        elif mode == MinutesMode.NEXT:
            # Edits made while they were out for "approve now" never reached the filed draft.
            _refile_draft(meeting, minutes, actor, request)
        record_event(
            "meeting.minutes_sent_for_approval",
            actor=actor,
            request=request,
            target=meeting,
            metadata={"meeting_id": meeting.pk, "minutes_id": minutes.pk, "mode": mode},
        )
    minutes.refresh_from_db()
    _tell_board(meeting, minutes, actor)
    return minutes


def _tell_board(meeting, minutes, actor) -> None:
    when = _day(live.held_at(meeting))
    todo = (
        "Read them and approve on your own device; they are published when a majority of the "
        "board approves."
        if minutes.mode == MinutesMode.NOW
        else "They are in the next board packet; approve them at the next meeting."
    )
    from comms.notify import send_now

    send_now(
        [agenda._email(p) for p in agenda.serving_people() if p.user_id != actor.pk],
        subject=f"Board agenda: the minutes of the {when} meeting are ready for approval",
        body=(
            f"{agenda._who(actor)} sent the draft minutes of the meeting on {when}.\n\n"
            f"What to do: {todo}\n\nOpen the minutes:\n"
            f"{agenda._link('live_minutes', meeting.pk)}\n"
        ),
        board=True,
        area="Board agenda",
    )


def _approvers(minutes) -> set[int]:
    """Serving board members who approved the current text."""
    if not minutes.sha256:
        return set()
    serving = {p.pk for p in agenda.serving_people()}
    return {
        a.person_id
        for a in LiveMinutesApproval.objects.unscoped("approvers: minutes approvals").filter(
            minutes=minutes, sha256=minutes.sha256
        )
        if a.person_id in serving
    }


def needed() -> int:
    return len(agenda.serving_people()) // 2 + 1


def approval_hold(meeting, minutes) -> str:
    """Why these minutes can't be approved or published yet, or "".

    * A phone-vote dispute settled as "the minutes are corrected" (Aikido
      #37, owner 2026-12-16): held until the chair has edited the text since,
      and the board approves the corrected text.
    * "Approve at the next meeting" (Aikido #51, owner 2026-12-16): a hard
      gate, approved only once a later meeting has started."""
    from governance.models import DisputeOutcome, Meeting, PhoneVoteDisputeResolution

    if minutes is None:
        return ""
    with system_access("minutes: holds"):
        corrected = PhoneVoteDisputeResolution.objects.filter(
            answer__meeting=meeting,
            outcome=DisputeOutcome.MINUTES,
            resolved_at__gt=minutes.edited_at,
        ).exists()
        if corrected:
            return (
                "A disputed phone vote was settled by correcting the minutes: the chair "
                "corrects them first, then the board approves the corrected text."
            )
        if minutes.mode == MinutesMode.NEXT:
            from django.db.models import Q

            from governance.models import LiveMeeting

            # The next board meeting (an executive session too), really
            # started: held, or run live; never a committee or owners'
            # meeting, nor one whose time merely passed (0.118 review BUG-002).
            started_live = LiveMeeting.objects.values("meeting_id")
            later = (
                Meeting.objects.filter(
                    kind__in=[MeetingKind.BOARD, MeetingKind.EXECUTIVE],
                    starts_at__gt=meeting.starts_at,
                    starts_at__lte=timezone.now(),
                )
                .filter(Q(status=MeetingStatus.HELD) | Q(pk__in=started_live))
                .exclude(pk=meeting.pk)
                .exists()
            )
            if not later:
                return "These minutes are approved at the next meeting, once it has started."
    return ""


def approve(meeting, *, sha: str, actor, waits: bool = False, request=None) -> LiveMinutes:
    """A board member approves the text they read (its SHA-256 from the
    page), on their own device. Published once a majority of the serving
    board has approved the same text. ``waits``: the page said more approvals
    are still needed, so it asked nothing about publishing (D-ASK)."""
    from core import approval_rules

    require(actor, "minutes.adopt", request=request)
    approval_rules.require_fresh(APPROVE_RULE, request, error=MinutesError)
    me = agenda._person(actor)
    if me is None or me.pk not in {p.pk for p in agenda.serving_people()}:
        raise MinutesError("Only serving board members approve the minutes.")
    with transaction.atomic():
        locks.lock(LiveMinutes, meeting.pk)
        minutes = LiveMinutes.objects.filter(meeting=meeting).first()
        if minutes is None or not minutes.mode or not minutes.sha256:
            raise MinutesError("These minutes have not been sent for approval.")
        if minutes.published_at:
            raise MinutesError("These minutes are already published.")
        if sha != minutes.sha256:
            raise MinutesError(
                "The minutes changed after you opened this page: read them again, then approve."
            )
        if me.pk in _approvers(minutes):
            raise MinutesError("You have already approved these minutes.")
        hold = approval_hold(meeting, minutes)
        if hold:
            raise MinutesError(hold)
        last = len(_approvers(minutes)) + 1 >= needed()
        if waits and last and not live.open_disputes(meeting).exists():
            raise MinutesError(
                "No other approval is needed since you opened this page, so yours publishes the "
                "minutes. Read who gets them, then approve and publish."
            )
        approval = LiveMinutesApproval.objects.unscoped("approve: minutes approvals").create(
            minutes=minutes, person=me, sha256=minutes.sha256, approved_by=actor
        )
        record_event(
            "meeting.minutes_approval",
            actor=actor,
            request=request,
            target=meeting,
            metadata={
                "meeting_id": meeting.pk,
                "minutes_id": minutes.pk,
                "approval_id": approval.pk,
            },
        )
    minutes.publish_error = ""
    if len(_approvers(minutes)) >= needed():
        # 0.90.0 review B-1: the approval stands even when publishing can't
        # happen yet (a disputed phone vote): the minutes are published when
        # the dispute is settled, or with the chair's "Publish now".
        try:
            publish(meeting, actor=actor, request=request)
        except MinutesError as exc:
            minutes.publish_error = str(exc)
    error = minutes.publish_error
    minutes.refresh_from_db()
    minutes.publish_error = error
    return minutes


def ready_to_publish(minutes) -> bool:
    """A majority approved the current text, it is not yet published, and
    nothing holds it (``approval_hold``)."""
    return bool(
        minutes is not None
        and minutes.sha256
        and not minutes.published_at
        and len(_approvers(minutes)) >= needed()
        and not approval_hold(minutes.meeting, minutes)
    )


def publish_now(meeting, *, actor, request=None) -> LiveMinutes:
    """ "Publish now" (B-1): the chair retries publishing minutes a majority
    already approved (held back by a dispute settled since, or a failure)."""
    require(actor, "minutes.adopt", request=request)
    if not _may_edit(meeting, actor):
        raise MinutesError("Only the chair publishes the approved minutes.")
    minutes = minutes_of(meeting)
    if not ready_to_publish(minutes):
        raise MinutesError("A majority of the board has not approved these minutes yet.")
    return publish(meeting, actor=actor, request=request)


def publish_after_dispute(meeting, *, actor, request=None) -> bool:
    """A phone-vote dispute was settled (live_meeting.resolve_dispute):
    minutes a majority already approved are published now. Whether they
    were."""
    minutes = minutes_of(meeting)
    if not ready_to_publish(minutes):
        return False
    try:
        publish(meeting, actor=actor, request=request)
    except MinutesError:
        return False
    return True


# --- Publishing ---------------------------------------------------------------------------------


def _pdf(title: str, text: str) -> bytes:
    from community.models import CommunityProfile
    from core import pdf

    parts = [*pdf.letterhead(CommunityProfile.get().legal_name)]
    for line in text.splitlines():
        parts.append(("normal", pdf.plain(line) if line.strip() else ""))
    return pdf.render(parts, title=title)


def _file_draft(meeting, minutes, actor, request):
    """The draft for the next meeting: (the open minutes, the executive
    part or None), board-only documents in Meeting minutes. The packet
    builder offers the open part as the draft to approve; the executive
    part is its own document, an executive-session document
    (documents.models.executive_session_document_ids), so the auditor and
    owners never read it and a packet carries the open part only (0.90.0
    review C-2)."""
    from documents.models import Visibility

    when = timezone.localtime(live.held_at(meeting))
    folder = agenda._folder(agenda.BOARD_FOLDER, Visibility.BOARD)
    document = agenda._file_pdf(
        _pdf(f"Draft minutes: {meeting.title}", minutes.text),
        title=f"Draft minutes: {meeting.title} ({when:%b} {when.day}, {when.year})",
        filename=f"draft-minutes-{when:%Y-%m-%d}.pdf",
        folder=folder,
        earlier=None,
        actor=actor,
        request=request,
    )
    private_document = (
        _file_private_draft(meeting, minutes.private, actor, request) if minutes.private else None
    )
    return document, private_document


def _file_private_draft(meeting, private: str, actor, request):
    from documents.models import Visibility

    when = timezone.localtime(live.held_at(meeting))
    return agenda._file_pdf(
        _pdf(f"Draft executive session minutes: {meeting.title}", private),
        title=(
            f"Draft executive session minutes: {meeting.title} ({when:%b} {when.day}, {when.year})"
        ),
        filename=f"draft-executive-minutes-{when:%Y-%m-%d}.pdf",
        folder=agenda._folder(agenda.BOARD_FOLDER, Visibility.BOARD),
        earlier=None,
        actor=actor,
        request=request,
    )


def _refile_draft(meeting, minutes, actor, request) -> None:
    """A new version of each filed draft with the edited text (B-2); the
    executive part filed now if it was empty before."""
    from documents.models import Document

    when = timezone.localtime(live.held_at(meeting))
    with system_access("live minutes: the filed draft"):
        document = Document.objects.get(pk=minutes.document_id)
        private_document = (
            Document.objects.get(pk=minutes.private_document_id)
            if minutes.private_document_id
            else None
        )
    agenda._file_pdf(
        _pdf(f"Draft minutes: {meeting.title}", minutes.text),
        title=document.title,
        filename=f"draft-minutes-{when:%Y-%m-%d}.pdf",
        folder=None,
        earlier=document,
        actor=actor,
        request=request,
    )
    # Members recused since it was filed are withheld too (0.118 Aikido PR
    # comment).
    withhold_from_recused(meeting, document, private_document)
    if not minutes.private:
        return
    if private_document is not None:
        agenda._file_pdf(
            _pdf(f"Draft executive session minutes: {meeting.title}", minutes.private),
            title=private_document.title,
            filename=f"draft-executive-minutes-{when:%Y-%m-%d}.pdf",
            folder=None,
            earlier=private_document,
            actor=actor,
            request=request,
        )
    else:
        private_document = _file_private_draft(meeting, minutes.private, actor, request)
        LiveMinutes.objects.filter(pk=minutes.pk).update(private_document=private_document)
        withhold_from_recused(meeting, private_document)


def publish(meeting, *, actor, request=None, at_meeting=None) -> LiveMinutes:
    """File, attach, record approved and send (after the majority's
    approval). Internal: called by ``approve``, ``publish_now`` and
    ``publish_after_dispute``. A refusal from the meetings service is a
    MinutesError (0.90.0 review B-1: a message, never a server error)."""
    from governance import services

    try:
        return _publish(meeting, actor=actor, request=request, at_meeting=at_meeting)
    except services.GovernanceError as exc:
        raise MinutesError(str(exc)) from exc


def _publish(meeting, *, actor, request=None, at_meeting=None) -> LiveMinutes:
    """``at_meeting``: the board's adopted vote at a later meeting (R2,
    owner 2026-12-17: the previous minutes as item 2), which approves them
    in place of each member's approval on their own device."""
    from documents.models import Visibility
    from governance import services

    with transaction.atomic():
        locks.lock(LiveMinutes, meeting.pk)
        minutes = LiveMinutes.objects.select_for_update().get(meeting=meeting)
        if minutes.published_at:
            return minutes
        approvers = _approvers(minutes)
        if at_meeting is None and len(approvers) < needed():
            raise MinutesError("A majority of the board has not approved these minutes yet.")
        live.refuse_minutes_with_disputes(meeting, MinutesError)
        hold = approval_hold(meeting, minutes)
        if hold:
            raise MinutesError(hold)
        when = timezone.localtime(live.held_at(meeting))
        text = undraft(minutes.text)
        on = timezone.localdate()
        if at_meeting is not None:
            footer = f"\n\n{_at_meeting_words(at_meeting)}"
        else:
            names = _names(approvers)
            footer = (
                f"\n\nApproved by the board on {_day(on)}: "
                + ", ".join(sorted(names.values()))
                + "."
            )
        owners = owners_meeting(meeting)
        meeting.refresh_from_db()
        if meeting.status != MeetingStatus.HELD:
            raise MinutesError("Only minutes of a held meeting can be approved.")
        title = f"Minutes: {meeting.title} ({when:%b} {when.day}, {when.year})"
        public_pdf = _pdf(title, text + footer)
        private_pdf = (
            _pdf(f"Executive session minutes: {meeting.title}", minutes.private + footer)
            if minutes.private
            else None
        )
        if owners:
            # One path (coordinator 2026-12-10): the same service as Publish,
            # so the owners' archive lists it once, with this text.
            publication = agenda.publish(
                meeting,
                actor=actor,
                request=request,
                minutes_pdf=public_pdf,
                private_pdf=private_pdf,
                minutes_text=text,
                _from_live_minutes=True,
            )
            document = publication.document
        else:
            # An executive session is never published: board-only filing.
            # Minutes already attached take the approved text as a new
            # version; no second, unlinked copy is filed (CodeRabbit sweep:
            # it escaped the executive-session and recusal exclusions).
            with system_access("live minutes: the meeting's minutes"):
                from documents.models import Document

                earlier = (
                    Document.objects.filter(pk=meeting.minutes_document_id).first()
                    if meeting.minutes_document_id
                    else None
                )
            document = agenda._file_pdf(
                public_pdf,
                title=title,
                filename=f"minutes-{when:%Y-%m-%d}.pdf",
                folder=agenda._folder(agenda.BOARD_FOLDER, Visibility.BOARD),
                earlier=earlier,
                actor=actor,
                request=request,
            )
        with system_access("live minutes: the meeting's minutes"):
            from documents import services as documents
            from documents.models import Document

            attached = (
                Document.objects.filter(pk=meeting.minutes_document_id).first()
                if meeting.minutes_document_id
                else None
            )
        if attached is None:
            services.attach_minutes(meeting, document, actor=actor, request=request)
        elif attached.pk != document.pk:
            # Minutes uploaded earlier: the approved text is their new version.
            from django.core.files.uploadedfile import SimpleUploadedFile

            documents.add_version(
                attached,
                file=SimpleUploadedFile(
                    f"minutes-{when:%Y-%m-%d}.pdf", public_pdf, content_type="application/pdf"
                ),
                note="Approved minutes from the live meeting",
                actor=actor,
                request=request,
            )
            document = attached
        if not owners:
            # Minutes attached earlier may have been filed before a member stepped aside (#597).
            withhold_from_recused(meeting, document)
        document.refresh_from_db()
        services.approve_minutes(
            meeting,
            version_id=document.current_version_id,
            live_majority=True,
            note=(
                _at_meeting_words(at_meeting)
                if at_meeting is not None
                else "Approved on each board member's own device"
            ),
            actor=actor,
            request=request,
        )
        LiveMinutes.objects.filter(pk=minutes.pk).update(
            published_at=timezone.now(), document=document
        )
        record_event(
            "meeting.minutes_published",
            actor=actor,
            request=request,
            target=meeting,
            metadata={
                "meeting_id": meeting.pk,
                "minutes_id": minutes.pk,
                "document_id": document.pk,
                "approvals": len(approvers),
                **({"decision_id": at_meeting.pk} if at_meeting is not None else {}),
            },
        )
        if owners:
            from comms import after_commit
            from comms.models import AfterCommitSend

            # Kept until every owner's copy has gone (D-SENDREC).
            after_commit.record(AfterCommitSend.MINUTES, target=minutes)
    minutes.refresh_from_db()
    return minutes


def _at_meeting_words(decision, *, planned: bool = False) -> str:
    """ "Approved by the board at its meeting on December 16, 2026 (4-0)." (the vote's count
    from its result): the day it was held. ``planned``: as approvals before 0.194 say it."""
    when = "a later date"
    if decision.meeting_id:
        m = decision.meeting
        when = _day(m.starts_at if planned else live.held_at(m))
    result = BoardDecisionResult.objects.filter(decision=decision).first()
    score = f" ({result.approvals}-{result.objections})" if result is not None else ""
    return f"Approved by the board at its meeting on {when}{score}."


def approve_at_meeting(previous, *, decision, actor, request=None) -> LiveMinutes:
    """R2 (owner 2026-12-17): the board approved the previous meeting's
    minutes by its vote on that agenda item at a later meeting. The text
    approved is the text when the vote opened: an edit since is refused
    (the board votes again). A disputed phone vote still holds them
    (``approval_hold``). Then they are published as after each member's
    approval (filed, attached, recorded approved, sent to owners)."""
    with transaction.atomic():
        locks.lock(LiveMinutes, previous.pk)
        minutes = LiveMinutes.objects.select_for_update().filter(meeting=previous).first()
        if minutes is None:
            raise MinutesError("The previous meeting's minutes were not assembled.")
        if minutes.published_at:
            return minutes
        if minutes.edited_at > decision.opens_at:
            raise MinutesError(
                "The minutes were edited after the board's vote opened, so this vote doesn't "
                "approve them: approve the new text from the minutes page."
            )
        if not minutes.mode or not minutes.sha256:
            # Never sent: the board approved them at this meeting.
            LiveMinutes.objects.filter(pk=minutes.pk).update(
                mode=MinutesMode.NEXT,
                sent_at=minutes.sent_at or timezone.now(),
                sent_by=minutes.sent_by or actor,
                sha256=sha256(minutes.text + "\n\n" + minutes.private),
            )
        record_event(
            "meeting.minutes_approved_at_meeting",
            actor=actor,
            request=request,
            target=previous,
            metadata={
                "meeting_id": previous.pk,
                "minutes_id": minutes.pk,
                "decision_id": decision.pk,
            },
        )
        return publish(previous, actor=actor, request=request, at_meeting=decision)


def deliver_minutes(send) -> None:
    """The after-commit send of published minutes (comms.after_commit): the
    letters once, in the name of the board member who published (the newest
    approval on record whose member may still send letters; when none of them
    may, another member now serving who may, #558), then every email copy
    that has not gone yet."""
    from governance.models import MinutesApproval

    minutes = LiveMinutes.objects.get(pk=send.target_id)
    approvals = (
        MinutesApproval.objects.filter(meeting_id=minutes.meeting_id, recorded_by__isnull=False)
        .select_related("recorded_by")
        .order_by("-pk")
    )
    members = [a.recorded_by for a in approvals]
    able = [u for u in members if can(u, "mail.print")]
    if not able:
        serving = [p.user for p in agenda.serving_people() if p.user is not None]
        able = [u for u in serving if can(u, "mail.print")]
    actor = next(iter(able or members), SYSTEM)
    # Someone who did not record the approval did nothing here: the portal did (#590).
    deliver(minutes.pk, actor=actor, by_portal=actor is not SYSTEM and actor not in members)


def deliver(minutes_id: int, *, actor, by_portal: bool = False) -> dict:
    """Send the published minutes to every owner by their chosen way: email
    (official notices by email, ``owner_notice_plan``) or a Paper mail
    letter (one per home and address, D55). The letters are made once; an
    email that failed raises at the end, so the next try sends that one and
    leaves the copies that went. Letters ``actor`` may not make also raise at
    the end: they stay to do, never marked as made."""
    from community.services import owner_notice_plan

    with transaction.atomic():
        locks.lock(LiveMinutes, minutes_id)
        minutes = LiveMinutes.objects.select_related("meeting").get(pk=minutes_id)
        if not minutes.published_at:
            return {"emailed": 0, "letters": 0, "skipped": True}
        emails = sorted(
            {e for row in owner_notice_plan() if row["channel"] == "email" for e in row["emails"]}
        )
        # On a later try only who was on email the first time, got none, and takes paper now.
        first = not minutes.delivered_at
        letters, no_address = _minutes_letters(
            minutes, actor, missed=not first, by_portal=by_portal
        )
        if letters or (first and letters is not None):
            if first:
                LiveMinutes.objects.filter(pk=minutes.pk).update(delivered_at=timezone.now())
            record_event(
                "meeting.minutes_sent_to_owners",
                actor=None if actor is SYSTEM or by_portal else actor,
                target=minutes.meeting,
                metadata={
                    "meeting_id": minutes.meeting_id,
                    "minutes_id": minutes.pk,
                    "to_email": len(emails) if first else 0,  # a later try: said already
                    "letters": letters,
                    "no_address": no_address,
                    **({"in_name_of": actor.pk} if by_portal else {}),
                },
            )
    emailed = _email_minutes(minutes, emails)
    if letters is None:
        raise MinutesError("The paper copies wait for a board member who may send letters.")
    return {"emailed": emailed, "letters": letters}


def _kind_words(meeting) -> str:
    """ "board meeting", "annual meeting": what the letter and email about its minutes call it."""
    return meeting.get_kind_display().lower()


def _paper_subject(minutes) -> str:
    meeting = minutes.meeting
    return f"Minutes of the {_day(live.held_at(meeting))} {_kind_words(meeting)}"


def _approved_words(minutes) -> str:
    meeting = minutes.meeting
    which = "its meeting" if meeting.kind == MeetingKind.BOARD else f"the {_kind_words(meeting)}"
    return f"The board approved the minutes of {which} on {_day(live.held_at(meeting))}."


def _missed(minutes, groups: list[dict]) -> list[dict]:
    """The letter groups nobody of whom had these minutes yet: an owner whose email failed and
    who then changed to paper (#558). A letter already made to the same home and address, or
    an email that went to everyone in it, is enough."""
    from comms import bounces, papermail
    from comms.models import Mailing, OutgoingEmail
    from community.models import Person
    from community.services import email_on_file

    subject, body = papermail.as_kept(_paper_subject(minutes), _paper_letter(minutes))

    with system_access("minutes letters: who has them already"):
        made = Mailing.objects.filter(
            # Two meetings can fall on one day: told apart by the letter.
            subject=subject,
            body=body,
            created_at__gte=minutes.published_at,
        ).values_list("groups", flat=True)
        # Somebody entered twice and merged since: what either record got, they have (#590).
        into = dict(
            Person.objects.filter(merged_into__isnull=False).values_list("pk", "merged_into_id")
        )

        def now(pid: int) -> int:
            for _ in into:
                if pid not in into:
                    break
                pid = into[pid]
            return pid

        on_paper = {now(int(p)) for rows in made for g in rows for p in g["people"]}
        gone = OutgoingEmail.objects.filter(about=f"{MINUTES_ABOUT}:{minutes.pk}")
        emailed = {now(p) for p in gone.values_list("person_id", flat=True) if p}
        hashes = set(gone.values_list("address_hash", flat=True))
        ids = {p for g in groups for p in g["people"]} - emailed
        for person in Person.objects.filter(pk__in=ids).select_related("user"):
            address = email_on_file(person)
            if address and bounces.address_hash(address) in hashes:
                emailed.add(person.pk)
    return [
        g
        for g in groups
        if on_paper.isdisjoint(g["people"]) and not emailed.issuperset(g["people"])
    ]


def _minutes_letters(
    minutes, actor, *, missed: bool = False, by_portal: bool = False
) -> tuple[int | None, int]:
    """The Paper mail batch for owners who take notices on paper: the letters made (None: there
    are some, and ``actor`` may not make them), and the homes left out because no address is
    known. ``missed``: a later try, only for those who had nothing yet."""
    from comms import papermail

    # A home with no address anywhere can't be mailed: it does not hold up the others.
    wanted = papermail.who_gets_paper()
    if missed:
        wanted = _missed(minutes, wanted)
    groups = [g for g in wanted if (g.get("address") or "").strip()]
    no_address = len(wanted) - len(groups)
    if no_address:
        logger.warning("live_minutes.paper_no_address", extra={"homes": no_address})
    if not groups:
        return 0, no_address
    if actor is SYSTEM or not can(actor, "mail.print"):
        return None, no_address
    mailing = papermail.create_mailing(
        actor=actor,
        defaults=papermail.source_defaults(),
        subject=_paper_subject(minutes),
        body=_paper_letter(minutes),
        groups=groups,
        by_portal=by_portal,
    )
    return mailing.letters_count, no_address


def _paper_letter(minutes) -> str:
    from comms import papermail

    text = undraft(minutes.text)
    letter = f"{_approved_words(minutes)}\n\n{text}"
    if len(letter) > papermail.MAX_BODY:
        letter = (
            letter[: papermail.MAX_BODY - 200].rsplit("\n", 1)[0]
            + "\n\n(The minutes continue: the full text is in the owner portal's "
            "Documents, or ask the board for a copy.)"
        )
    return letter


MINUTES_ABOUT = "live_minutes"


def _email_minutes(minutes, emails) -> int:
    from django.core.mail import EmailMessage

    from comms import bounces
    from comms.models import OutgoingEmail
    from core.email import NOTICE, mail_about, mail_kind
    from core.site_name import short_name

    link = settings.PORTAL_BASE_URL + reverse("document_detail", args=[minutes.document_id])
    subject = f"[{short_name()}] {_paper_subject(minutes)}"
    body = (
        f"{_approved_words(minutes)} They are below and in "
        f"Documents (sign in first):\n{link}\n\n{undraft(minutes.text)}\n\n-- \n"
        f"{settings.SITE_NAME}"
    )
    with system_access("minutes email: addresses already told"):
        gone = set(
            OutgoingEmail.objects.filter(about=f"{MINUTES_ABOUT}:{minutes.pk}").values_list(
                "address_hash", flat=True
            )
        )
    sent, not_sent, failed = 0, 0, None
    with mail_kind(NOTICE), mail_about(MINUTES_ABOUT, minutes.pk):
        for address in emails:
            if bounces.address_hash(address) in gone:
                continue
            try:
                went = EmailMessage(subject, body, None, [address]).send()
                sent += went
                not_sent += not went  # the message hold, for example, keeps one without an error
            except Exception as exc:
                failed = exc
                not_sent += 1
    if sent or not_sent:  # this try only; whom it was for is on minutes_sent_to_owners
        record_event(
            "meeting.minutes_emailed",
            actor=None,
            target=minutes.meeting,
            metadata={
                "meeting_id": minutes.meeting_id,
                "minutes_id": minutes.pk,
                "emailed": sent,
                "not_sent": not_sent,
            },
        )
    if failed is not None:
        raise failed
    return sent


# --- Reading -----------------------------------------------------------------------------------


RECUSED_LINE = (
    "You're recused: this is your own matter, so its details are withheld here, as in your packet."
)
WITHHELD_ALL = (
    "You're recused from an item of this meeting, and its part of these minutes could not be "
    "told apart from the rest, so the text is withheld here. Ask the chair."
)
# Paragraphs that start a new part of the minutes after an item's block,
# exactly as assembled. "General:" and "Action items:" are left out on
# purpose: an item's free-text notes could start a paragraph that way, so
# after a withheld item those parts stay withheld too (0.118 review BUG-004).
_SECTION_STARTS = (
    re.compile(r"^Executive session: .* Its business is recorded in the board's"),
    re.compile(r"^Owner vote sent at the meeting of .+: .+\. Result: .+\.$"),
    re.compile(r"^Actions taken without a meeting since the last meeting:$"),
    re.compile(r"^(Adjourned \d{1,2}:\d{2} [AP]M\.|Not yet adjourned\.)$"),
)


# The chair's executive session notes and action items are about every private
# item at once: withheld whole from a reader recused from any of them, as
# ``agenda.private_notes_withheld`` has it (0.168.0 review EXP-001).
# A meeting that is an executive session has them under the plain headings.
PRIVATE_CONSENTS = "Actions taken without a meeting"
_SHARED_EXECUTIVE = re.compile(
    rf"^(General|Action items|{PRIVATE_CONSENTS}) \(executive session\):"
)
_SHARED_WHOLE = re.compile(r"^(General|Action items):")


# What ``edit`` adds at the end when nobody may read the whole text.
CORRECTION = "Correction:"

_BLANK_LINES = re.compile(r"\n(?:[ \t]*\n)+")


def _shared_headings(meeting, private: bool) -> set[str]:
    """The shared headings ``assemble_texts`` gave this part, from the record."""
    from governance import live_chair

    live_row = live.live_of(meeting)
    if live_row is None:
        return set()
    out = set()
    if live_row.private_notes or (not private and live_row.general_notes):
        out.add("General")
    if any(
        a.item_id is None and (a.private or not private)
        for a in live_chair.meeting_actions(meeting)
    ):
        out.add("Action items")
    if private and agenda.private_consents_listed(meeting):
        out.add(PRIVATE_CONSENTS)
    return out


def _closing(meeting, blocks: list[str]) -> int:
    """Where the line an executive session's text ends with is (``len(blocks)``: not there):
    after it come only the corrections ``edit`` added."""
    last = max(
        (n for n, b in enumerate(blocks) if _SECTION_STARTS[-1].match(b.split("\n", 1)[0])),
        default=len(blocks),
    )
    added = all(b.startswith(CORRECTION) for b in blocks[last + 1 :])
    return last if added else len(blocks)


def _correction_blocks(meeting, text: str) -> list[str]:
    """The corrections at the end of an executive session's ``text``."""
    if meeting.kind != MeetingKind.EXECUTIVE:
        return []
    blocks = _BLANK_LINES.split(text)
    return blocks[_closing(meeting, blocks) + 1 :]


def _correction_authors(minutes, text: str, actor) -> list[int | None]:
    """Who wrote each correction of ``text`` (saved now by ``actor``): one that stands as it
    was keeps its author, a new one at the end is the actor's, and one somebody changed or
    moved is nobody's."""
    before = _correction_blocks(minutes.meeting, minutes.text)
    after = _correction_blocks(minutes.meeting, text)
    known = minutes.correction_by or []
    if len(known) != len(before):  # from before the authors were kept
        known = [None] * len(before)
        if before and not minutes.correction_by:
            known[-1] = minutes.edited_by_id  # as ``_corrections`` reads it (#622)
    out = []
    for n, block in enumerate(after):
        if n < len(before):
            out.append(known[n] if block == before[n] else None)
        else:
            out.append(actor.pk)
    return out


def _corrections(meeting, user, blocks: list[str]) -> list[str]:
    """The corrections at the end of an executive session's minutes: whoever wrote one reads
    it (#576); any other may be about a part this member is kept from, so only that it is
    there shows."""
    minutes = minutes_of(meeting)
    shown = [f"{CORRECTION}\n{RECUSED_LINE}" for _b in blocks]
    if not blocks or minutes is None:
        return shown
    authors = minutes.correction_by or []
    if len(authors) == len(blocks):
        return [b if by == user.pk else s for b, s, by in zip(blocks, shown, authors, strict=True)]
    if minutes.edited_by_id == user.pk:  # from before the authors were kept
        shown[-1] = blocks[-1]
    return shown


def text_for(meeting, user, text: str, *, private: bool = False) -> str:
    """The minutes ``text`` as ``user`` may read it on the review page: an
    item that is their own matter (D65) keeps its heading, with
    ``RECUSED_LINE`` instead of its block (Aikido #12, owner 2026-12-16,
    the packet's rule D197). When an own item's heading can't be found (the
    chair rewrote it), nothing is shown (fail closed). The sole board member
    decides alone and reads it all (D177)."""
    if not text or sole_board.applies(user):
        return text
    rows = _rows(meeting)
    items = [r["item"] for r in rows]
    whole_executive = meeting.kind == MeetingKind.EXECUTIVE
    here = {r["item"].pk for r in rows if (r["private"] and not whole_executive) == private}
    if private:
        here |= _private_items(meeting)
    own = [i for i in items if i.pk in here and agenda.is_own_item(user, i)]
    pattern = _SHARED_EXECUTIVE if private else _SHARED_WHOLE if whole_executive else None
    if not own and (pattern is None or not agenda.private_notes_withheld(meeting, user)):
        return text
    heads = {
        i.pk: re.compile(rf"^{agenda.PRIVATE_MARK}?\d+\. {re.escape(i.title)}(?: \(.*\))?$")
        for i in items
    }
    own_ids = {i.pk for i in own}
    out, found, hiding, in_shared = [], set(), False, set()
    # In a whole executive session an item's own paragraph may read "General: ...": the
    # shared notes come after the last item (0.168.0 review SIR-522).
    last = heads[items[-1].pk].pattern if whole_executive and items else ""
    passed = False
    blocks = _BLANK_LINES.split(text)
    closing = _closing(meeting, blocks) if whole_executive else len(blocks)
    for n, block in enumerate(blocks):
        if n == closing:
            out += [block, *_corrections(meeting, user, blocks[n + 1 :])]
            break
        head = block.split("\n", 1)[0]
        hit = next((pk for pk, rx in heads.items() if rx.match(head)), None)
        shared = pattern.match(head) if pattern is not None else None
        if shared and last:
            shared, passed = None, True
        if shared:
            # They end the assembled text, and are free text: a paragraph that reads
            # like an item's heading never ends the hiding.
            in_shared.add(shared[1])
            out.append(shared[0] + "\n" + RECUSED_LINE)
            continue
        if in_shared:
            if hit in own_ids:
                found.add(hit)
            continue
        if hit is not None:
            last = "" if heads[hit].pattern == last else last
            hiding = hit in own_ids
            if hiding:
                found.add(hit)
                out.append(head + "\n" + RECUSED_LINE)
                continue
        elif hiding and any(rx.match(head) for rx in _SECTION_STARTS):
            hiding = False
        if not hiding:
            out.append(block)
    if pattern is not None and (
        (passed and last) or _shared_headings(meeting, private) - in_shared
    ):
        return WITHHELD_ALL  # the chair rewrote a heading
    if found != own_ids:
        return WITHHELD_ALL
    return "\n\n".join(out)


def review_context(meeting, user) -> dict:
    minutes = minutes_of(meeting)
    me = agenda._person(user)
    approvers = _approvers(minutes) if minutes is not None else set()
    plan = []
    if minutes is not None and owners_meeting(meeting):
        from comms import papermail
        from community.services import owner_notice_plan

        rows = owner_notice_plan()
        plan = {
            "emailed": sum(1 for r in rows if r["channel"] == "email"),
            "letters": len(papermail.who_gets_paper()) if can(user, "mail.print") else None,
        }
    stale = 0
    if minutes is not None and minutes.sha256:
        stale = (
            LiveMinutesApproval.objects.unscoped("review context: minutes approvals")
            .filter(minutes=minutes)
            .exclude(sha256=minutes.sha256)
            .values("person_id")
            .distinct()
            .count()
        )
    may_send = minutes is not None and _may_edit(meeting, user) and not minutes.published_at
    last = len(approvers) + 1 >= needed()  # one more approval publishes them
    # A disputed phone vote keeps them back (``ready_to_publish``).
    disputed = bool(minutes is not None and last and live.open_disputes(meeting).exists())
    # When a private item is every member's own matter, one of them finishes the open part.
    kept = may_send and kept_from(meeting, user)
    may_add = kept and meeting.kind == MeetingKind.EXECUTIVE
    may_edit = may_send and not may_add
    return {
        "minutes": minutes,
        "version": version(minutes) if may_send else "",
        "may_send": may_send,
        "may_add": may_add,
        "may_edit_private": may_edit and not kept,
        # Aikido #12: what a recused reader sees (the chair edits the whole).
        "text_shown": (
            ""
            if minutes is None
            else minutes.text
            if may_edit
            else text_for(meeting, user, minutes.text)
        ),
        "private_shown": (
            ""
            if minutes is None
            else minutes.private
            if may_edit and not kept
            else text_for(meeting, user, minutes.private, private=True)
        ),
        "may_edit": may_edit,
        "chair_recused": bool(
            minutes is not None
            and not minutes.published_at
            and (live_row := live.live_of(meeting)) is not None
            and live_row.chair_id is not None
            and kept_from(meeting, live_row.chair)
            and not _may_edit(meeting, live_row.chair)
        ),
        "approvers": sorted(_names(approvers).values()),
        "approved_by_me": me is not None and me.pk in approvers,
        "hold": approval_hold(meeting, minutes) if minutes and not minutes.published_at else "",
        "may_approve": bool(
            minutes is not None
            and minutes.sha256
            and not minutes.published_at
            and not approval_hold(meeting, minutes)
            and can(user, "minutes.adopt")
            and me is not None
            and me.pk in {p.pk for p in agenda.serving_people()}
        ),
        "needed": needed(),
        "publishes": last and not disputed,
        "disputed": disputed,
        "serving": len(agenda.serving_people()),
        "plan": plan,
        "stale": stale,
        "owners": owners_meeting(meeting),
        "private_visible": can(user, "meeting.view_executive"),
        # B-1 and B-3: the chair's retry and the assembly offered here.
        "may_publish": bool(
            ready_to_publish(minutes) and _may_edit(meeting, user) and can(user, "minutes.adopt")
        ),
        "may_assemble": minutes is None and _may_assemble(meeting, user),
    }


def _may_assemble(meeting, user) -> bool:
    live_row = live.live_of(meeting)
    return bool(
        live_row is not None
        and live_row.ended_at is not None
        and can(user, "agenda.decide")
        and _may_edit(meeting, user)
    )


def _unpublished() -> list[LiveMinutes]:
    """Read once a page: My items asks twice on most board pages."""
    from core import request_cache

    return request_cache.remember(
        "live_minutes_unpublished",
        lambda: list(
            LiveMinutes.objects.filter(published_at__isnull=True).select_related("meeting")
        ),
    )


def to_finish(user) -> list[LiveMinutes]:
    """Minutes the chair can't finish (``finish_reason``) that this board member can check
    and send (My items)."""
    if not can(user, "minutes.adopt"):
        return []
    out = []
    for minutes in _unpublished():
        if minutes.sha256:
            continue
        live_row = live.live_of(minutes.meeting)
        if (
            live_row is not None
            and live_row.chair_id not in (None, user.pk)
            and _may_edit(minutes.meeting, user)
        ):
            out.append(minutes)
    return out


def finish_reason(minutes) -> str:
    """Why another board member finishes them (``to_finish``)."""
    if _chair_can_finish(live.live_of(minutes.meeting)):
        return "A private item is the chair's own matter, so another board member does it"
    return "The chair can't finish them any more, so another board member does it"


def waiting_for(user) -> list[LiveMinutes]:
    """Minutes sent for approval that this board member has not approved
    (My items)."""
    if not can(user, "minutes.adopt"):
        return []
    waiting = [m for m in _unpublished() if m.sha256]
    if not waiting:
        return []
    me = agenda._person(user)
    if me is None or me.pk not in {p.pk for p in agenda.serving_people()}:
        return []
    out = []
    for m in waiting:
        # Held minutes (a correction first, or the next meeting) wait off the list.
        if m.mode and me.pk not in _approvers(m) and not approval_hold(m.meeting, m):
            out.append(m)
    return out


def approved_at_meeting(meeting) -> MinutesApproval | None:
    from governance.services import minutes_approval

    return minutes_approval(meeting)


__all__ = [
    "LiveItemWork",
    "approve",
    "assemble",
    "deliver",
    "edit",
    "publish",
    "publish_now",
    "review_context",
    "send_for_approval",
    "waiting_for",
]
