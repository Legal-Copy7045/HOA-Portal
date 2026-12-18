"""Catch-up fixes for meetings (owner 2026-12-18, "Get all the backlog built"):

* BUG-006 (0.133.0 branch review): a board meeting created between two scheduled
  ones takes the earlier minutes as its item 2, and the later meeting approves the
  new meeting's minutes; a canceled meeting gives its item back.
* Aikido hardening (0.133.0): a cancel reads the meeting again under its row lock
  (no second cancel or held mark on a stale copy), and no live step runs on a
  canceled meeting.
"""

from __future__ import annotations

import datetime

import pytest
from django.utils import timezone

from audit.models import AuditEvent
from governance import agenda, live_meeting, minutes_item
from governance import services as governance
from governance.models import AgendaItem, AgendaState, Meeting, MeetingStatus
from governance.tests.test_meetings_0131 import _held_with_minutes, _second_started, _start, w

pytestmark = pytest.mark.django_db
__all__ = ["w"]


def _create(by, days, title):
    return governance.create_meeting(
        title=title,
        kind="board",
        location="Library room",
        starts_at=timezone.now() + datetime.timedelta(days=days),
        actor=by,
    )


def _minutes_items(m):
    return [
        i
        for i in agenda.meeting_items(m)
        if i.kind == agenda.MINUTES_KIND and i.state != AgendaState.WITHDRAWN
    ]


def test_a_meeting_put_between_two_takes_the_earlier_minutes(w):
    b = w["board"][0]
    first, _ = _held_with_minutes(w)
    later = _create(b, 30, "February board meeting")
    [item] = _minutes_items(later)
    assert item.source_id == first.pk
    between = _create(b, 10, "Special board meeting")
    [moved] = _minutes_items(between)
    assert moved.pk == item.pk and moved.source_id == first.pk
    assert [i.position for i in agenda.meeting_items(between)][:2] == [1, 2]
    [new] = _minutes_items(later)
    assert new.source_id == between.pk
    assert new.title == minutes_item.title(between)
    assert agenda.meeting_items(later)[1].pk == new.pk
    assert AuditEvent.objects.filter(action="agenda.item_moved", metadata__item_id=item.pk).exists()


def test_canceling_the_meeting_put_between_gives_the_item_back(w):
    b = w["board"][0]
    first, _ = _held_with_minutes(w)
    later = _create(b, 30, "February board meeting")
    [item] = _minutes_items(later)
    between = _create(b, 10, "Special board meeting")
    governance.set_meeting_status(between, MeetingStatus.CANCELLED, actor=b)
    [back] = _minutes_items(later)
    assert back.pk == item.pk and back.source_id == first.pk
    stale = AgendaItem.objects.unscoped("t").get(
        source_key=minutes_item.SOURCE_KEY, source_id=between.pk
    )
    assert stale.state == AgendaState.WITHDRAWN


def test_an_item_the_board_withdrew_is_never_put_back(w):
    b = w["board"][0]
    _first, _ = _held_with_minutes(w)
    later = _create(b, 30, "February board meeting")
    [item] = _minutes_items(later)
    agenda.withdraw_item(item, actor=w["board"][1])
    _create(b, 60, "March board meeting")
    assert _minutes_items(later) == []


def test_an_item_on_a_started_meeting_stays_there(w):
    _first, second, item = _second_started(w)
    _start(w, second)
    _create(w["board"][0], 10, "January board meeting")
    item.refresh_from_db()
    assert item.meeting_id == second.pk


def test_a_cancel_reads_the_meeting_again_under_its_lock(w):
    b = w["board"][0]
    m = _create(b, 10, "January board meeting")
    stale = Meeting.objects.get(pk=m.pk)
    governance.set_meeting_status(m, MeetingStatus.CANCELLED, actor=b)
    assert stale.status == MeetingStatus.SCHEDULED  # the copy someone else still holds
    with pytest.raises(governance.GovernanceError, match="Only a scheduled meeting"):
        governance.set_meeting_status(stale, MeetingStatus.HELD, actor=w["board"][1])
    m.refresh_from_db()
    assert m.status == MeetingStatus.CANCELLED


def test_no_live_step_runs_on_a_canceled_meeting(w):
    _first, second, _item = _second_started(w)
    _start(w, second)
    Meeting.objects.filter(pk=second.pk).update(status=MeetingStatus.CANCELLED)
    with pytest.raises(live_meeting.LiveMeetingError, match="canceled"):
        live_meeting.open_vote(second, actor=w["board"][0])


def test_a_typed_minutes_line_gives_way_to_the_moved_standard_item(w):
    """Release review BUG-002: no meeting ends up with two minutes items."""
    b = w["board"][0]
    first, _ = _held_with_minutes(w)
    later = _create(b, 30, "February board meeting")
    between = governance.create_meeting(
        title="Special board meeting",
        kind="board",
        location="Library room",
        starts_at=timezone.now() + datetime.timedelta(days=10),
        agenda="1. Approve the previous minutes\n2. Snow contract",
        actor=b,
    )
    open_items = [i for i in agenda.meeting_items(between) if i.state != AgendaState.WITHDRAWN]
    minutes_like = [i for i in open_items if "minutes" in i.title.lower()]
    assert len(minutes_like) == 1 and minutes_like[0].kind == agenda.MINUTES_KIND
    assert minutes_like[0].source_id == first.pk
    assert any(i.title == "Snow contract" for i in open_items)
    assert _minutes_items(later)[0].source_id == between.pk


def test_nothing_moves_onto_a_meeting_whose_time_has_passed(w):
    """Release review BUG-003: a meeting recorded afterwards (dated in the past,
    still scheduled) does not take the next meeting's minutes item."""
    b = w["board"][0]
    first, _ = _held_with_minutes(w)
    later = _create(b, 30, "February board meeting")
    [item] = _minutes_items(later)
    recorded = _create(b, -2, "Special meeting recorded afterwards")
    items = _minutes_items(later)
    # The first meeting's item stays where it was, and the later meeting also takes the
    # recorded meeting's minutes: both come up, none is stranded.
    assert item.pk in [i.pk for i in items]
    assert {i.source_id for i in items} == {first.pk, recorded.pk}


def test_a_minutes_item_taken_off_its_meeting_still_reaches_the_next_one(w):
    """Aikido (catch-up): an open minutes item with no meeting moves to the meeting that
    approves those minutes, instead of blocking it from ever getting them."""
    b = w["board"][0]
    first, _ = _held_with_minutes(w)
    later = _create(b, 30, "February board meeting")
    [item] = _minutes_items(later)
    agenda.remove_from_meeting(item, actor=w["board"][1])
    assert _minutes_items(later) == []
    between = _create(b, 10, "Special board meeting")
    [moved] = _minutes_items(between)
    assert moved.pk == item.pk and moved.source_id == first.pk
