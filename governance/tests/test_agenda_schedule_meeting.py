"""Board agenda: schedule a board meeting and choose its items in one step,
and add several waiting items to a scheduled meeting (owner 2026-11-30)."""

from __future__ import annotations

import datetime

import pytest
from django.urls import reverse
from django.utils import timezone

from audit.models import AuditEvent
from community.models import Role
from community.tests.factories import LotFactory, make_member
from core.scoping import system_access
from governance import agenda
from governance.models import AgendaItem, Meeting
from governance.tests.test_board_agenda import _meeting

pytestmark = pytest.mark.django_db


@pytest.fixture
def board():
    lots = [LotFactory(street_address=f"{n} Alpha Way") for n in (1, 2, 3)]
    return [make_member(board=True, lots=[lot]) for lot in lots]


def _item(by, title, **kw):
    return agenda.add_item(title=title, kind="other", actor=by, **kw)


def _private(by, title):
    return _item(
        by,
        title,
        private=True,
        private_topic=agenda.allowed_topics()[0][0],
        private_reason="Fictional reason",
    )


def _when(days=10):
    return (timezone.localtime() + datetime.timedelta(days=days)).strftime("%Y-%m-%dT19:00")


def _form(**kw):
    data = {
        "action": "schedule",
        "title": "December board meeting",
        "kind": "board",
        "starts_at": _when(),
        # D-JOIN (owner 2026-12-16): in person at a place added once (fictional).
        "attend_mode": "in_person",
        "place": "new",
        "place_name": "Community room (demo)",
        "street": "1 Example Lane",
        "town": "Exampletown",
        "zip_code": "00000",
    }
    data.update(kw)
    return data


def _chosen(meeting):
    """The meeting's items without the standard ones every new board meeting
    gets (Call to order, the previous minutes; D-ONE-AGENDA)."""
    return AgendaItem.objects.filter(meeting=meeting).exclude(kind__in=("procedural", "minutes"))


def test_schedule_a_meeting_with_the_ticked_items(client, board):
    a, b, c = (_item(board[0], t) for t in ("Pool hours", "Gate repair", "Tree removal"))
    client.force_login(board[0])
    page = client.get(reverse("board_agenda")).content.decode()
    assert 'data-testid="schedule-meeting"' in page and "Pool hours" in page
    response = client.post(reverse("board_agenda"), {**_form(), "items": [a.pk, b.pk]})
    meeting = Meeting.objects.get(title="December board meeting")
    assert response.status_code == 302
    assert response["Location"] == reverse("meeting_detail", args=[meeting.pk]) + "?step=agenda"
    with system_access("t"):
        on = set(_chosen(meeting).values_list("pk", flat=True))
        assert on == {a.pk, b.pk}
        assert AgendaItem.objects.get(pk=c.pk).meeting_id is None
        # The same audit event per item as sending each one from its page.
        assert AuditEvent.objects.filter(action="agenda.moved_to_meeting").count() == 2
        assert AuditEvent.objects.filter(action="meeting.created").count() == 1
    assert meeting.calendar_event_id is not None


def test_an_executive_session_refuses_a_public_item_and_saves_nothing(client, board):
    public = _item(board[0], "Pool hours")
    private = _private(board[0], "Confidential matter")
    client.force_login(board[0])
    page = client.get(reverse("board_agenda")).content.decode()
    assert 'data-testid="board-meeting-only"' in page
    response = client.post(
        reverse("board_agenda"),
        {**_form(kind="executive", title="Executive session"), "items": [public.pk, private.pk]},
    )
    assert response.status_code == 400
    assert "not an executive session" in response.content.decode()
    assert not Meeting.objects.filter(title="Executive session").exists()
    with system_access("t"):
        assert not AgendaItem.objects.filter(meeting__isnull=False).exists()
    # The private item alone goes on.
    response = client.post(
        reverse("board_agenda"),
        {**_form(kind="executive", title="Executive session"), "items": [private.pk]},
    )
    assert response.status_code == 302
    with system_access("t"):
        assert AgendaItem.objects.get(pk=private.pk).meeting.title == "Executive session"


def test_a_bad_meeting_creates_nothing(client, board):
    a = _item(board[0], "Pool hours")
    client.force_login(board[0])
    past = (timezone.localtime() - datetime.timedelta(days=1)).strftime("%Y-%m-%dT19:00")
    response = client.post(reverse("board_agenda"), {**_form(starts_at=past), "items": [a.pk]})
    assert response.status_code == 400
    assert "still ahead" in response.content.decode()
    response = client.post(reverse("board_agenda"), {**_form(street=""), "items": [a.pk]})
    assert response.status_code == 400
    assert not Meeting.objects.exists()
    with system_access("t"):
        assert AgendaItem.objects.get(pk=a.pk).meeting_id is None


def test_unknown_or_decided_items_are_refused(client, board):
    a = _item(board[0], "Pool hours")
    client.force_login(board[0])
    response = client.post(reverse("board_agenda"), {**_form(), "items": [a.pk, 999999]})
    assert response.status_code == 400
    assert not Meeting.objects.exists()
    other = _meeting(board[0])
    agenda.send(a, path="meeting", meeting=other, actor=board[0])
    response = client.post(reverse("board_agenda"), {**_form(title="Second"), "items": [a.pk]})
    assert response.status_code == 400
    assert "already been sent or decided" in response.content.decode()
    assert not Meeting.objects.filter(title="Second").exists()


@pytest.mark.parametrize("role", ["owner", "manager", Role.AUDITOR, Role.SYSADMIN])
def test_only_the_board_schedules_from_the_agenda(client, board, role):
    a = _item(board[0], "Pool hours")
    user = make_member(lots=[LotFactory()]) if role == "owner" else make_member(roles=[role])
    client.force_login(user)
    page = client.get(reverse("board_agenda"))
    if page.status_code == 200:
        assert 'data-testid="schedule-meeting"' not in page.content.decode()
    response = client.post(reverse("board_agenda"), {**_form(), "items": [a.pk]})
    assert response.status_code in (403, 404)
    assert not Meeting.objects.exists()


def test_own_matter_is_refused(client, board):
    with system_access("t"):
        lot = board[0].person.ownerships.first().lot
    item = _private(board[1], "About a home")
    AgendaItem.objects.unscoped("t").filter(pk=item.pk).update(subject_lot=lot)
    client.force_login(board[0])
    response = client.post(reverse("board_agenda"), {**_form(), "items": [item.pk]})
    assert response.status_code == 400
    assert not Meeting.objects.exists()


def test_add_waiting_items_to_a_scheduled_meeting(client, board):
    meeting = _meeting(board[0], days=8)
    a, b = _item(board[0], "Pool hours"), _private(board[0], "Confidential matter")
    client.force_login(board[0])
    page = client.get(reverse("meeting_agenda", args=[meeting.pk]), follow=True).content.decode()
    assert 'data-testid="add-waiting-items"' in page
    url = reverse("meeting_agenda", args=[meeting.pk])
    client.post(url, {"action": "add_items", "items": [a.pk, b.pk]})
    with system_access("t"):
        assert set(_chosen(meeting).values_list("pk", flat=True)) == {
            a.pk,
            b.pk,
        }
    # An executive session shows the public item disabled and refuses it.
    executive = _meeting(board[0], days=9, kind="executive")
    c = _item(board[0], "Gate repair")
    page = client.get(reverse("meeting_agenda", args=[executive.pk]), follow=True).content.decode()
    assert 'data-testid="not-for-executive"' in page
    client.post(
        reverse("meeting_agenda", args=[executive.pk]), {"action": "add_items", "items": [c.pk]}
    )
    with system_access("t"):
        assert AgendaItem.objects.get(pk=c.pk).meeting_id is None


def test_a_started_meeting_takes_items_one_at_a_time(board):
    meeting = _meeting(board[0], days=8)
    Meeting.objects.filter(pk=meeting.pk).update(
        starts_at=timezone.now() - datetime.timedelta(minutes=5)
    )
    meeting.refresh_from_db()
    a = _item(board[0], "Pool hours")
    with pytest.raises(agenda.AgendaError, match="already started"):
        agenda.send_many_to_meeting([a.pk], meeting, actor=board[0])


def test_the_manager_cannot_add_many_items(board):
    meeting = _meeting(board[0], days=8)
    a = _item(board[0], "Pool hours")
    from django.core.exceptions import PermissionDenied

    with pytest.raises(PermissionDenied):
        agenda.send_many_to_meeting([a.pk], meeting, actor=make_member(roles=["manager"]))
