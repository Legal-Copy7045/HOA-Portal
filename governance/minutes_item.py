"""The meeting's standard items (R1, R2, owner 2026-12-17).

One agenda: a new board meeting starts with "Call to order" as item 1 and,
when an earlier board meeting's minutes are not approved yet, "Approve the
minutes of the <date> meeting" as item 2 ("Previous minutes approved live
as standard item 2 every board meeting": yes). The typed agenda lines of the
New meeting form become items too (procedural: no motion), so the chair's
screen, the members', the screen share, the owners' page, the packets and
the minutes show the same numbered list. An executive session gets the call
to order only (its minutes never go to owners).

The minutes item is an approval source (``agenda_sources``): the board's
adopted vote on it at the meeting approves the previous minutes
(``live_minutes.approve_at_meeting`` for minutes from a live meeting,
``services.approve_minutes`` for attached ones) and publishes them as the
members' own approvals would. It is not a resolution of the association
(``agenda._close``). Never synced: it comes onto an agenda only here.
"""

from __future__ import annotations

import re

from django.urls import reverse
from django.utils import timezone

from core.scoping import system_access
from governance.agenda_sources import ApprovalSource, register

SOURCE_KEY = "minutes"
CALL_TO_ORDER = "Call to order"


def _day(value) -> str:
    d = timezone.localtime(value)
    return f"{d:%B} {d.day}"


def _full_day(value) -> str:
    d = timezone.localtime(value)
    return f"{d:%B} {d.day}, {d.year}"


def _held(previous):
    from governance import live_meeting

    return live_meeting.held_at(previous)


def title(previous) -> str:
    return f"Approve the minutes of the {_day(_held(previous))} meeting"


def motion(previous) -> str:
    return (
        "Moved: approve the minutes of the board meeting on "
        f"{_full_day(_held(previous))} as written."
    )


def _get(pk):
    from governance.models import Meeting

    return Meeting.objects.filter(pk=pk).first()


def _url(previous) -> str:
    from governance.models import LiveMinutes

    if LiveMinutes.objects.filter(meeting=previous).exists():
        return reverse("live_minutes", args=[previous.pk])
    return reverse("meeting_detail", args=[previous.pk]) + "?step=minutes"


def _documents(previous) -> list:
    """The draft the board reads: the minutes filed for it, or attached."""
    from governance.models import LiveMinutes

    live = LiveMinutes.objects.filter(meeting=previous).first()
    ids = []
    if live is not None and live.document_id:
        ids.append(live.document_id)
    elif previous.minutes_document_id:
        ids.append(previous.minutes_document_id)
    return ids


def approved(previous) -> bool:
    from governance.services import minutes_approval

    return minutes_approval(previous) is not None


def _blocked(previous) -> str:
    from governance.models import LiveMeeting, LiveMinutes, MeetingStatus

    if approved(previous):
        return "These minutes are already approved."
    if LiveMinutes.objects.filter(meeting=previous).exists():
        return ""
    if previous.status == MeetingStatus.CANCELLED:
        return "That meeting was canceled: withdraw this item."
    if (
        previous.status != MeetingStatus.HELD
        and not LiveMeeting.objects.filter(meeting=previous).exists()
    ):
        return "That meeting hasn't been held yet: its minutes can be approved once it has."
    if LiveMeeting.objects.filter(meeting=previous).exists():
        return "The previous meeting's minutes are not assembled yet: its chair ends it first."
    if previous.status == MeetingStatus.HELD and not previous.minutes_document_id:
        return "Attach the previous meeting's minutes first (its Minutes step)."
    return ""


def _status(previous) -> str:
    return "Approved" if approved(previous) else ""


def _decision_for(previous):
    """The board's adopted meeting vote on this previous meeting's minutes item."""
    from governance.models import (
        AgendaItem,
        BoardDecision,
        DecisionOutcome,
        DecisionPath,
    )

    items = AgendaItem.objects.unscoped("the minutes item").filter(
        source_key=SOURCE_KEY, source_id=previous.pk
    )
    return (
        BoardDecision.objects.filter(
            item__in=items,
            path=DecisionPath.MEETING,
            result__outcome=DecisionOutcome.ADOPTED,
        )
        .select_related("meeting")
        .order_by("-pk")
        .first()
    )


def _voted_version(previous, decision) -> int:
    from documents.models import DocumentVersion

    with system_access("minutes item: the version attached when the board's vote opened"):
        version = (
            DocumentVersion.objects.filter(
                document_id=previous.minutes_document_id,
                uploaded_at__lte=decision.opens_at,
            )
            .order_by("-uploaded_at", "-pk")
            .first()
        )
    if version is None:
        raise ValueError(
            "The minutes were attached after the board's vote opened, so this vote doesn't "
            "approve them: approve them from the previous meeting's Minutes step."
        )
    return version.pk


def _live_minutes_of(item) -> bool:
    from governance.models import LiveMinutes

    return bool(item.source_id) and LiveMinutes.objects.filter(meeting_id=item.source_id).exists()


def recorded_votes_refusal(item) -> str:
    """Minutes written at a live meeting are published only with each
    member's approval on their own device (rule live.minutes_publish), or by
    the board's live vote at a later meeting: one member typing in everyone's
    votes never publishes them (0.133 review EXP-001)."""
    if _live_minutes_of(item):
        return (
            "These minutes were written at a live meeting: the board approves them by "
            "voting at the live meeting, or each member approves them on the Minutes step."
        )
    return ""


def _cast_live(decision) -> bool:
    """A live vote: at least one member voted on their own device (votes
    typed in afterwards are all ``how="recorded"``)."""
    from governance.models import BoardVote

    return (
        BoardVote.objects.unscoped("cast live: board votes")
        .filter(decision=decision)
        .exclude(how="recorded")
        .exists()
    )


def _adopted(previous, resolution, actor, request) -> str:
    """The board approved the previous minutes at this meeting."""
    from governance import live_minutes, services
    from governance.models import LiveMinutes

    when = _full_day(previous.starts_at)
    if approved(previous):
        return f"The minutes of the {when} meeting were already approved"
    decision = _decision_for(previous)
    if decision is None:
        raise ValueError("Only the board's vote at a meeting approves these minutes.")
    if LiveMinutes.objects.filter(meeting=previous).exists():
        if not _cast_live(decision):
            raise ValueError(
                "These minutes were written at a live meeting: only the board's live vote "
                "approves them."
            )
        live_minutes.approve_at_meeting(previous, decision=decision, actor=actor, request=request)
    else:
        services.approve_minutes(
            previous,
            note=live_minutes._at_meeting_words(decision),
            # The text the board voted on: the version attached when the vote
            # opened, refused if another came since (0.131 review BUG-001).
            version_id=_voted_version(previous, decision),
            actor=actor,
            request=request,
        )
    return f"The minutes of the {when} meeting are approved and published"


register(
    ApprovalSource(
        key=SOURCE_KEY,
        kind="minutes",
        label="Previous minutes",
        pending=lambda: [],
        get=_get,
        title=title,
        motion=motion,
        url=_url,
        on_adopted=_adopted,
        documents=_documents,
        blocked=_blocked,
        status=_status,
        synced=False,
    )
)


# --- The standard items of a new meeting --------------------------------------------------------


# Only a line that IS a standard item is left out; any other typed line
# ("Approve minutes retention policy") stays an item (Aikido, 0.133).
_CALL_TO_ORDER_LINE = re.compile(r"(meeting )?call(ed)? to order")
_MINUTES_LINE = re.compile(
    r"(approv(e|al of) (the )?((previous|prior|last) )?((meeting|month)'?s? )?minutes"
    r"|(previous|prior|last) ((meeting|month)'?s? )?minutes)"
    r"( of (the )?((previous|prior|last) meeting|meeting of .*|[a-z]+ \d.*))?"
)


def _plain(line: str) -> str:
    text = re.sub(r"[^a-z0-9' ]+", " ", line.lower().replace("\u2019", "'"))
    return re.sub(r"^(\d+|[a-z]) ", "", " ".join(text.split()))  # a list number or letter


def _is_call_to_order(line: str) -> bool:
    return bool(_CALL_TO_ORDER_LINE.fullmatch(_plain(line)))


def _is_minutes_line(line: str) -> bool:
    return bool(_MINUTES_LINE.fullmatch(_plain(line)))


def add_standard_items(meeting, typed: str, *, actor, request=None) -> str:
    """Put a new board meeting's standard items and its typed agenda lines
    on its agenda (one agenda, R1/R2). Returns what stays of the typed
    agenda as the meeting's introduction: prose that is not a list.

    Called by ``services.create_meeting`` (its ``meeting.manage`` check
    stands for these steps) inside its transaction; audited per item."""
    from audit.services import record_event
    from governance import agenda
    from governance.models import AgendaItem, AgendaState, MeetingKind, MeetingStatus

    if meeting.kind not in (MeetingKind.BOARD, MeetingKind.EXECUTIVE):
        return typed
    lock_minutes_items()
    intro, lines = agenda.text_agenda(typed)
    executive = meeting.kind == MeetingKind.EXECUTIVE
    rows: list[dict] = [{"title": CALL_TO_ORDER, "kind": agenda.PROCEDURAL_KIND}]
    previous = None
    minutes_added = False
    if not executive:
        from governance.models import MeetingKind as Kinds

        previous = agenda.previous_board_meeting(meeting, kinds=(Kinds.BOARD,))
        open_item = (
            AgendaItem.objects.unscoped("minutes item: one open per meeting")
            .filter(source_key=SOURCE_KEY, source_id=previous.pk)
            .exclude(state__in=("recorded", "noted", "withdrawn"))
            .select_related("meeting")
            .first()
            if previous is not None
            else None
        )
        if (
            open_item is not None
            and open_item.meeting is not None
            and open_item.meeting.status == MeetingStatus.CANCELLED
            # Never one in Voting: a meeting with an open vote can't be
            # canceled (Aikido, 0.133), so no vote is left behind to move.
            and open_item.state in (AgendaState.SENT, AgendaState.PROPOSED)
            and not approved(previous)
        ):
            # Left on a canceled meeting (0.133 review BUG-001): this meeting
            # approves them instead, as its item 2.
            AgendaItem.objects.unscoped("minutes item: off a canceled meeting").filter(
                pk=open_item.pk
            ).update(meeting=meeting, position=2)
            rows.append({"moved": open_item})
            minutes_added = True
        elif (
            previous is not None
            and not approved(previous)
            # Already on another meeting's agenda (one open item per source,
            # D124): that meeting approves them.
            and open_item is None
        ):
            rows.append(
                {
                    "title": title(previous),
                    "kind": agenda.MINUTES_KIND,
                    "needs_decision": True,
                    "motion": motion(previous),
                    "source": (SOURCE_KEY, previous.pk),
                }
            )
            minutes_added = True
    for line in lines:
        if _is_call_to_order(line) or (_is_minutes_line(line) and minutes_added):
            continue  # already a standard item
        rows.append({"title": line, "kind": agenda.PROCEDURAL_KIND})
    user = agenda._user(actor)
    for position, row in enumerate(rows, start=1):
        if "moved" in row:
            record_event(
                "agenda.item_added",
                actor=user,
                request=request,
                target=row["moved"],
                metadata={
                    "item_id": row["moved"].pk,
                    "private": False,
                    "source": True,
                    "at_meeting": False,
                    "standard": True,
                },
            )
            continue
        source = row.get("source")
        needs = bool(row.get("needs_decision"))
        item = AgendaItem.objects.create(
            kind=row["kind"],
            title=row["title"][:200],
            meeting=meeting,
            position=position,
            needs_decision=needs,
            motion_text=row.get("motion", ""),
            private=executive,
            private_topic="other" if executive else "",
            private_reason="Executive session" if executive else "",
            source_key=source[0] if source else "",
            source_id=source[1] if source else None,
            created_by=user,
            state=AgendaState.SENT if needs else AgendaState.PROPOSED,
        )
        record_event(
            "agenda.item_added",
            actor=user,
            request=request,  # the web action that created the meeting (Aikido, 0.131)
            target=item,
            metadata={
                "item_id": item.pk,
                "private": item.private,
                "source": bool(source),
                "at_meeting": False,
                "standard": True,
            },
        )
    return intro


REFRESH_LOCK = 7_310_022  # pg advisory lock key: one minutes-item refresh at a time


def lock_minutes_items() -> None:
    """Release review BUG-004 and Aikido (catch-up): every step that reads and then
    moves or adds previous-minutes items (a new meeting's standard items, the refresh
    after a meeting is made or canceled) runs one at a time, until its transaction ends;
    each reads after the lock, so it sees what the one before it committed."""
    from django.db import connection

    with connection.cursor() as cursor:
        cursor.execute("SELECT pg_advisory_xact_lock(%s)", [REFRESH_LOCK])


def refresh_later_items(*, actor, request=None) -> list:
    """Put each upcoming board meeting's previous-minutes item on the right minutes
    (0.133.0 branch review BUG-006, owner's catch-up): the item names the meeting that
    was previous when its meeting was created, so a board meeting created between two
    scheduled ones, or a canceled one, left a later meeting approving older minutes.

    For every scheduled board meeting not yet started, in date order: the minutes of
    the board meeting before it, when not approved yet, are its item 2. An open item
    for those minutes (sent or proposed, never one in a vote) still on another
    upcoming meeting moves here; none anywhere: a new one is added. An item on a
    meeting that has started or been held stays where it is. Returns the items moved
    or added. Called in the transaction that created or canceled a meeting (its
    ``meeting.manage`` check stands for these steps); audited per item."""
    from django.db.models import F
    from django.utils import timezone

    from audit.services import record_event
    from governance import agenda
    from governance.models import (
        AgendaItem,
        AgendaState,
        LiveMeeting,
        Meeting,
        MeetingKind,
        MeetingStatus,
    )

    # Release review BUG-004: one refresh at a time, so two meetings made at the same
    # moment never both add an open item for the same minutes.
    lock_minutes_items()
    # Release review BUG-003: a scheduled meeting whose time has passed (held without
    # the live page, or recorded afterwards) is not upcoming: nothing moves onto it.
    upcoming = list(
        Meeting.objects.filter(
            kind=MeetingKind.BOARD,
            status=MeetingStatus.SCHEDULED,
            starts_at__gte=timezone.now(),
        )
        .exclude(pk__in=LiveMeeting.objects.values("meeting_id"))
        .order_by("starts_at", "pk")
    )
    upcoming_ids = {m.pk for m in upcoming}
    movable = (AgendaState.SENT, AgendaState.PROPOSED)
    user = agenda._user(actor)
    changed = []

    # Minutes of a canceled meeting never exist: an open item for them on an
    # upcoming meeting is withdrawn (the meeting before it approves the right ones).
    canceled_ids = set(
        Meeting.objects.filter(status=MeetingStatus.CANCELLED).values_list("pk", flat=True)
    )
    stale = AgendaItem.objects.unscoped("minutes item: of a canceled meeting").filter(
        source_key=SOURCE_KEY,
        source_id__in=canceled_ids,
        meeting_id__in=upcoming_ids,
        state__in=movable,
    )
    for item in stale:
        agenda._set_state(item, AgendaState.WITHDRAWN, "That meeting was canceled")
        record_event(
            "agenda.item_withdrawn",
            actor=user,
            request=request,
            target=item,
            metadata={"item_id": item.pk},
        )
        changed.append(item)

    def drop_typed_line(meeting) -> None:
        # Release review BUG-002: a typed "Approve the previous minutes" line kept on
        # this meeting gives way to the standard item now coming here.
        typed = AgendaItem.objects.unscoped("minutes item: a typed minutes line").filter(
            meeting=meeting, kind=agenda.PROCEDURAL_KIND, state__in=movable
        )
        for line in typed:
            if not _is_minutes_line(line.title):
                continue
            agenda._set_state(
                line, AgendaState.WITHDRAWN, "The standard minutes item took its place"
            )
            record_event(
                "agenda.item_withdrawn",
                actor=user,
                request=request,
                target=line,
                metadata={"item_id": line.pk},
            )
            changed.append(line)

    def make_room(meeting) -> None:
        drop_typed_line(meeting)
        AgendaItem.objects.unscoped("minutes item: room for item 2").filter(
            meeting=meeting, position__gte=2
        ).update(position=F("position") + 1)

    for meeting in upcoming:
        previous = agenda.previous_board_meeting(meeting, kinds=(MeetingKind.BOARD,))
        if previous is None or approved(previous):
            continue
        current = (
            AgendaItem.objects.unscoped("minutes item: where it is")
            .filter(source_key=SOURCE_KEY, source_id=previous.pk)
            .exclude(state__in=("recorded", "noted", "withdrawn"))
            .order_by("pk")
            .first()
        )
        if current is not None and current.meeting_id == meeting.pk:
            continue
        if (
            AgendaItem.objects.unscoped("minutes item: the board's own choice")
            .filter(meeting=meeting, source_key=SOURCE_KEY, source_id=previous.pk)
            .exists()
        ):
            continue  # withdrawn or noted here by the board: never put back
        if current is not None:
            if current.state not in movable or (
                # Aikido (catch-up): an item taken off its meeting (no meeting) still moves
                # here, or no later meeting could ever take these minutes.
                current.meeting_id is not None
                and current.meeting_id not in upcoming_ids
                and current.meeting_id not in canceled_ids
            ):
                continue  # on a meeting that has started or been held, or in a vote
            make_room(meeting)
            AgendaItem.objects.unscoped("minutes item: to its meeting").filter(
                pk=current.pk
            ).update(meeting=meeting, position=2)
            record_event(
                "agenda.item_moved",
                actor=user,
                request=request,
                target=current,
                metadata={
                    "item_id": current.pk,
                    "from_meeting_id": current.meeting_id,
                    "to_meeting_id": meeting.pk,
                    "standard": True,
                },
            )
            changed.append(current)
            continue
        make_room(meeting)
        item = AgendaItem.objects.create(
            kind=agenda.MINUTES_KIND,
            title=title(previous)[:200],
            meeting=meeting,
            position=2,
            needs_decision=True,
            motion_text=motion(previous),
            source_key=SOURCE_KEY,
            source_id=previous.pk,
            created_by=user,
            state=AgendaState.SENT,
        )
        record_event(
            "agenda.item_added",
            actor=user,
            request=request,
            target=item,
            metadata={
                "item_id": item.pk,
                "private": False,
                "source": True,
                "at_meeting": False,
                "standard": True,
            },
        )
        changed.append(item)
    return changed
