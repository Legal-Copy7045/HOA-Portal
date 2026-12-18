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


def title(previous) -> str:
    return f"Approve the minutes of the {_day(previous.starts_at)} meeting"


def motion(previous) -> str:
    return (
        f"Moved: approve the minutes of the board meeting on {_full_day(previous.starts_at)} "
        "as written."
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


def _is_call_to_order(line: str) -> bool:
    return "call to order" in line.lower()


def _is_minutes_line(line: str) -> bool:
    words = line.lower()
    return "minutes" in words and ("approv" in words or "previous" in words or "last" in words)


def add_standard_items(meeting, typed: str, *, actor, request=None) -> str:
    """Put a new board meeting's standard items and its typed agenda lines
    on its agenda (one agenda, R1/R2). Returns what stays of the typed
    agenda as the meeting's introduction: prose that is not a list.

    Called by ``services.create_meeting`` (its ``meeting.manage`` check
    stands for these steps) inside its transaction; audited per item."""
    from audit.services import record_event
    from governance import agenda
    from governance.models import AgendaItem, AgendaState, MeetingKind

    if meeting.kind not in (MeetingKind.BOARD, MeetingKind.EXECUTIVE):
        return typed
    intro, lines = agenda.text_agenda(typed)
    executive = meeting.kind == MeetingKind.EXECUTIVE
    rows: list[dict] = [{"title": CALL_TO_ORDER, "kind": agenda.PROCEDURAL_KIND}]
    previous = None
    minutes_added = False
    if not executive:
        from governance.models import MeetingKind as Kinds

        previous = agenda.previous_board_meeting(meeting, kinds=(Kinds.BOARD,))
        if (
            previous is not None
            and not approved(previous)
            # Already on another meeting's agenda (one open item per source,
            # D124): that meeting approves them.
            and not AgendaItem.objects.unscoped("minutes item: one open per meeting")
            .filter(source_key=SOURCE_KEY, source_id=previous.pk)
            .exclude(state__in=("recorded", "noted", "withdrawn"))
            .exists()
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
