"""The type chip of a calendar row and an event page (owner 2026-12-04).

The type is derived from fields that already exist (``Event.category``,
the committee that hosts or owns an event, a meeting's kind); nothing is
stored. Each type has a stable ``key`` (the CSS class ``type-<key>`` in
``static/css/site.css`` gives it a color; the label always travels with
the color, so color is never the only cue).
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class EventType:
    key: str
    label: str


SOCIAL = "social"
BOARD = "board"
ANNUAL = "annual"
SPECIAL = "special"
EXECUTIVE = "executive"
COMMITTEE_MEETING = "committee-meeting"
COMMITTEE = "committee"
BOARD_ONLY = "board-only"
COMMUNITY = "community"

#: Every key, in the order the legend and the contrast checks list them.
KEYS = (
    SOCIAL,
    BOARD,
    ANNUAL,
    SPECIAL,
    EXECUTIVE,
    COMMITTEE_MEETING,
    COMMITTEE,
    BOARD_ONLY,
    COMMUNITY,
)

_MEETING = {
    "board": EventType(BOARD, "Board meeting"),
    "annual": EventType(ANNUAL, "Annual meeting"),
    "special": EventType(SPECIAL, "Special meeting"),
    "executive": EventType(EXECUTIVE, "Executive session"),
    "committee": EventType(COMMITTEE_MEETING, "Committee meeting"),
}


def for_meeting(meeting) -> EventType:
    """A meeting by its kind; an unknown kind reads as a general event."""
    return _MEETING.get(meeting.kind, EventType(COMMUNITY, "Community"))


def for_event(event, meeting=None) -> EventType:
    """An event: the meeting it belongs to (by kind), a social event, a
    committee's own event (labelled with the committee's name), else a
    general community event."""
    if meeting is not None:
        return for_meeting(meeting)
    if event.category == "social":
        return EventType(SOCIAL, "Social")
    committee = None
    if event.committee_id:
        committee = event.committee
    elif event.hosted_by_id:
        committee = event.hosted_by
    if committee is not None:
        return EventType(COMMITTEE, f"Committee: {committee.name}")
    if event.audience == "board":
        return EventType(BOARD_ONLY, "Board")
    return EventType(COMMUNITY, "Community")
