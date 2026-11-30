"""Send for board approval: which meetings are offered (owner's report,
2026-11-30). A meeting that has already started is not offered and is named
with why; the message says the meeting must start later than now; an item
the governing rule keeps for a meeting owners may attend is never offered,
or put on, an executive session."""

from __future__ import annotations

import pytest
from django.urls import reverse

from community.tests.factories import LotFactory, make_member
from governance import agenda
from governance.models import AgendaItem
from governance.tests.test_board_agenda import (
    _budget,
    _fresh,
    _item_for,
    _meeting,
    _started,
)

pytestmark = pytest.mark.django_db


@pytest.fixture
def board():
    lots = [LotFactory(street_address=f"{n} Alpha Way") for n in (1, 2, 3)]
    return [make_member(board=True, lots=[lot]) for lot in lots]


def _page(client, user, item):
    client.force_login(user)
    _fresh(client)
    response = client.get(reverse("agenda_item", args=[item.pk]))
    assert response.status_code == 200
    return response.content.decode()


def _picker(page):
    form = page.split('data-testid="send-for-approval"', 1)[1].split("</form>", 1)[0]
    return form


def _private(by, kind):
    return agenda.add_item(
        title="Private matter",
        kind=kind,
        needs_decision=True,
        private=True,
        private_topic=agenda.allowed_topics()[0][0],
        private_reason="Fictional reason",
        actor=by,
    )


def test_a_started_meeting_is_not_offered_and_is_named(client, board):
    _budget(board[0])
    item = _item_for("budget")
    started = _started(_meeting(board[0]))
    form = _picker(_page(client, board[0], item))
    assert f'<option value="{started.pk}"' not in form
    assert "No upcoming board meeting: the meeting must start later than now." in form
    assert "No board meeting is scheduled" not in form
    skipped = form.split('data-testid="skipped-meetings"', 1)[1].split("</p>", 1)[0]
    assert started.title in skipped and "it has already started" in skipped
    # A meeting still ahead is offered, with no "Not offered" line for it.
    ahead = _meeting(board[0], days=3)
    form = _picker(_page(client, board[0], item))
    assert f'<option value="{ahead.pk}"' in form and "No upcoming board meeting" not in form


def test_an_executive_session_is_not_offered_for_an_open_meeting_kind(client, board):
    item = _private(board[0], "budget")
    assert item.kind in agenda.open_meeting_kinds()
    executive = _meeting(board[0], kind="executive")
    open_meeting = _meeting(board[0], days=6)
    form = _picker(_page(client, board[0], item))
    assert f'<option value="{executive.pk}"' not in form
    assert f'<option value="{open_meeting.pk}"' in form
    assert "it is an executive session, and this is decided at a meeting owners may attend" in form
    assert agenda.next_board_meeting(item) == open_meeting


def test_an_executive_session_is_offered_for_other_private_items(client, board):
    item = _private(board[0], "other")
    assert item.kind not in agenda.open_meeting_kinds()
    executive = _meeting(board[0], kind="executive")
    form = _picker(_page(client, board[0], item))
    assert f'<option value="{executive.pk}"' in form
    assert agenda.next_board_meeting(item) == executive


def test_the_service_refuses_an_open_meeting_item_on_an_executive_session(board):
    item = _private(board[0], "budget")
    executive = _meeting(board[0], kind="executive")
    with pytest.raises(agenda.AgendaError, match="meeting owners may attend"):
        agenda.send(item, path="meeting", meeting=executive, actor=board[0])
    item.refresh_from_db()
    assert item.meeting_id is None and item.state == "proposed"
    with pytest.raises(agenda.AgendaError, match="meeting owners may attend"):
        agenda.add_item(
            title="Adopt the budget",
            kind="budget",
            private=True,
            private_topic=agenda.allowed_topics()[0][0],
            private_reason="Fictional reason",
            meeting=executive,
            actor=board[0],
        )
    assert not AgendaItem.objects.unscoped("t").filter(title="Adopt the budget").exists()
    # A board meeting (an open meeting, even with a board-only part) takes it.
    open_meeting = _meeting(board[0], days=6)
    assert agenda.send(item, path="meeting", meeting=open_meeting, actor=board[0]) == open_meeting
