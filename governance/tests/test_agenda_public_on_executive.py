"""A public item never lands on an executive session (0.53.0 full check):
the one check Send for approval already made now also guards adding an item
to a meeting, editing an item on one to public, and accepting an owner's
public topic (refused before the owner is emailed)."""

from __future__ import annotations

import pytest
from django.core import mail
from django.urls import reverse

from community.tests.factories import LotFactory, make_member
from governance import agenda
from governance.models import AgendaItem
from governance.tests.test_board_agenda import _fresh, _meeting

pytestmark = pytest.mark.django_db

WORDS = "A public item goes on an open board meeting, not an executive session."


@pytest.fixture
def board():
    lots = [LotFactory(street_address=f"{n} Alpha Way") for n in (1, 2, 3)]
    return [make_member(board=True, lots=[lot]) for lot in lots]


@pytest.fixture
def owner():
    return make_member(lots=[LotFactory(street_address="7 Owner Lane")])


def _topic():
    return agenda.allowed_topics()[0][0]


def test_add_item_refuses_a_public_item_on_an_executive_session(board):
    executive = _meeting(board[0], kind="executive")
    with pytest.raises(agenda.AgendaError, match=WORDS):
        agenda.add_item(title="Pool hours", kind="other", meeting=executive, actor=board[0])
    assert not AgendaItem.objects.unscoped("t").filter(title="Pool hours").exists()
    # Private, it goes on; public, on a board meeting.
    item = agenda.add_item(
        title="Pool contract dispute",
        kind="other",
        meeting=executive,
        private=True,
        private_topic=_topic(),
        private_reason="Fictional reason",
        actor=board[0],
    )
    assert item.meeting_id == executive.pk
    open_meeting = _meeting(board[0], days=6)
    item = agenda.add_item(title="Pool hours", kind="other", meeting=open_meeting, actor=board[0])
    assert item.meeting_id == open_meeting.pk


def test_add_item_on_the_meeting_page_is_refused_and_explained(client, board):
    executive = _meeting(board[0], kind="executive")
    client.force_login(board[0])
    _fresh(client)
    page = client.get(reverse("meeting_agenda", args=[executive.pk]), follow=True).content.decode()
    assert 'data-testid="executive-private-only"' in page
    response = client.post(
        reverse("board_agenda"),
        {"title": "Pool hours", "kind": "other", "meeting": executive.pk},
        follow=True,
    )
    assert WORDS in response.content.decode()
    assert not AgendaItem.objects.unscoped("t").filter(title="Pool hours").exists()


def test_update_item_refuses_making_an_item_on_an_executive_session_public(board):
    executive = _meeting(board[0], kind="executive")
    item = agenda.add_item(
        title="Pool contract dispute",
        kind="other",
        meeting=executive,
        private=True,
        private_topic=_topic(),
        private_reason="Fictional reason",
        actor=board[0],
    )
    with pytest.raises(agenda.AgendaError, match=WORDS):
        agenda.update_item(
            item,
            title=item.title,
            description="",
            motion_text="",
            needs_decision=False,
            private=False,
            actor=board[0],
        )
    item.refresh_from_db()
    assert item.private and item.meeting_id == executive.pk
    # Still private, the edit is saved.
    agenda.update_item(
        item,
        title="Pool contract dispute (renamed)",
        description="",
        motion_text="",
        needs_decision=False,
        private=True,
        private_topic=_topic(),
        private_reason="Fictional reason",
        actor=board[0],
    )
    item.refresh_from_db()
    assert item.title.endswith("(renamed)") and item.private


def test_accept_topic_refuses_a_public_topic_on_an_executive_session_and_emails_nobody(
    board, owner, django_capture_on_commit_callbacks
):
    req = agenda.request_topic(lot=agenda.topic_lots(owner)[0], title="Speed bumps", actor=owner)
    executive = _meeting(board[0], kind="executive")
    mail.outbox.clear()
    with (
        django_capture_on_commit_callbacks(execute=True),
        pytest.raises(agenda.AgendaError, match=WORDS),
    ):
        agenda.accept_topic(req, meeting=executive, actor=board[0])
    req.refresh_from_db()
    item = req.agenda_item
    item.refresh_from_db()
    assert req.state != "accepted" and item.meeting_id is None and not item.private
    assert not [m for m in mail.outbox if owner.email in m.to]
    # On an open board meeting it is accepted and the owner is told.
    open_meeting = _meeting(board[0], days=6)
    with django_capture_on_commit_callbacks(execute=True):
        agenda.accept_topic(req, meeting=open_meeting, actor=board[0])
    req.refresh_from_db()
    assert req.state == "accepted"
    assert any(owner.email in m.to for m in mail.outbox)


def test_accept_topic_made_private_may_go_on_an_executive_session(
    board, owner, django_capture_on_commit_callbacks
):
    req = agenda.request_topic(
        lot=agenda.topic_lots(owner)[0], title="A neighbor dispute", actor=owner
    )
    executive = _meeting(board[0], kind="executive")
    with django_capture_on_commit_callbacks(execute=True):
        agenda.accept_topic(
            req, meeting=executive, private=True, private_topic=_topic(), actor=board[0]
        )
    req.agenda_item.refresh_from_db()
    assert req.agenda_item.private and req.agenda_item.meeting_id == executive.pk


def test_a_topic_taken_off_the_meeting_is_considered_again(
    board, owner, django_capture_on_commit_callbacks
):
    """#390: the owner's page went on naming a meeting their topic was no longer on, and
    nobody told them the new date."""
    req = agenda.request_topic(lot=agenda.topic_lots(owner)[0], title="Speed bumps", actor=owner)
    first, second = _meeting(board[0], days=6), _meeting(board[0], days=20)
    agenda.accept_topic(req, meeting=first, actor=board[0])
    req.refresh_from_db()
    agenda.remove_from_meeting(req.agenda_item, actor=board[0])
    req.refresh_from_db()
    assert req.state == "considering" and req.decided_by is None
    mail.outbox.clear()
    with django_capture_on_commit_callbacks(execute=True):
        agenda.accept_topic(req, meeting=second, actor=board[0])
    req.refresh_from_db()
    assert req.state == "accepted"
    assert any(owner.email in m.to for m in mail.outbox)


def test_a_topic_sent_for_a_written_consent_is_considered_again(board, owner):
    """0.204.0 review: an accepted topic that left its meeting this way was never answered."""
    req = agenda.request_topic(lot=agenda.topic_lots(owner)[0], title="Bike rack", actor=owner)
    agenda.accept_topic(req, meeting=_meeting(board[0], days=6), actor=board[0])
    req.refresh_from_db()
    agenda.send(req.agenda_item, path="consent", motion_text="Buy a bike rack.", actor=board[0])
    req.refresh_from_db()
    assert req.state == "considering"
    # A consent that isn't adopted puts it on a meeting again, and the owner hears the date.
    item = agenda._items().get(pk=req.agenda_item_id)
    agenda._lapse_to_meeting(item, board[0], None)
    req.refresh_from_db()
    assert item.meeting is not None and req.state == "accepted"


def test_the_meeting_before_is_one_that_was_held(board):
    """#390: minutes of a meeting still to come were suggested for approval."""
    _meeting(board[0], days=5)
    last = _meeting(board[0], days=12)
    assert agenda.previous_board_meeting(last) is not None
    assert agenda.previous_board_meeting(last, held=True) is None
