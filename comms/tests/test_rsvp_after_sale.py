"""After a home is sold, the seller's answer, guests and volunteer slot for a
coming event stop counting (#706): the seller can no longer change them, so
the buyer finds room and the head count is right. Fictional data."""

from __future__ import annotations

from datetime import timedelta

import pytest
from django.utils import timezone

from comms import rsvp
from comms import services as comms
from community import services as community
from community.models import Person
from community.tests.factories import LotFactory, days_ago, make_member
from core.policy import SYSTEM
from core.scoping import system_access

pytestmark = pytest.mark.django_db


def _person(user):
    with system_access("test"):
        return Person.objects.get(user=user)


def _picnic(board, days=10):
    event = comms.create_event(
        title="Spring picnic", starts_at=timezone.now() + timedelta(days=days), actor=board
    )
    rsvp.save_settings(event, enabled=True, cap=2, max_guests=1, actor=board)
    slot = rsvp.add_slot(event, title="Bring the grill", capacity=1, actor=board)
    event.refresh_from_db()
    return event, slot


@pytest.mark.parametrize("when", ["today", "backdated"])
def test_a_seller_who_said_going_no_longer_takes_a_place_or_a_volunteer_slot(when):
    board = make_member(board=True)
    lot = LotFactory()
    seller = make_member(lots=[lot])
    event, slot = _picnic(board)
    rsvp.answer(event, answer="going", guests=1, actor=seller)
    rsvp.sign_up(slot, actor=seller)
    assert rsvp.counts(event)["places_left"] == 0

    buyer = make_member()
    on = None if when == "today" else days_ago(3)
    community.transfer_lot(lot, new_owners=[_person(buyer)], transfer_date=on, actor=SYSTEM)

    with pytest.raises(Exception):  # noqa: B017 - the seller may no longer answer
        rsvp.answer(event, answer="not_going", actor=seller)
    assert rsvp.counts(event)["places_left"] == 2
    assert [v.filled for v in rsvp.slots_for(event, board)] == [0]
    assert rsvp.answers_with_names(event, board) == []  # the names and the CSV agree
    rsvp.answer(event, answer="going", actor=buyer)
    rsvp.sign_up(slot, actor=buyer)
    assert rsvp.counts(event)["going"] == 1
    assert [v.filled for v in rsvp.slots_for(event, board)] == [1]


def test_an_owner_who_stays_on_the_deed_keeps_their_place():
    board = make_member(board=True)
    lot = LotFactory()
    owner = make_member(lots=[lot])
    event, slot = _picnic(board)
    rsvp.answer(event, answer="going", guests=1, actor=owner)
    rsvp.sign_up(slot, actor=owner)
    spouse = make_member()
    community.transfer_lot(lot, new_owners=[_person(owner), _person(spouse)], actor=SYSTEM)
    assert rsvp.counts(event)["places_left"] == 0
    assert [v.filled for v in rsvp.slots_for(event, board)] == [1]


def test_an_event_that_has_started_keeps_its_count_after_a_later_sale(time_machine):
    board = make_member(board=True)
    lot = LotFactory()
    seller = make_member(lots=[lot])
    event, _slot = _picnic(board, days=2)
    rsvp.answer(event, answer="going", guests=1, actor=seller)
    time_machine.move_to(timezone.now() + timedelta(days=3))
    community.transfer_lot(lot, new_owners=[_person(make_member())], actor=SYSTEM)
    assert rsvp.tally(event)["going"] == 2
