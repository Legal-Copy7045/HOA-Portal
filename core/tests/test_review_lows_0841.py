"""Release review 0.84.0 lows fixed in 0.84.1 (D177, the sole board member).
L5: a solo step re-reads the board before it is recorded. L6: a seat ended by
merging one's own duplicate is not a colleague removed. L9: the phone setup
finishes only with a usable second factor. Fictional data only."""

from __future__ import annotations

import pytest
from django.core.exceptions import PermissionDenied

from audit.models import AuditEvent
from community.models import BoardSeat, Person
from community.tests.factories import LotFactory, PersonFactory, make_member
from core import sole_board
from core.models import SoloApproval
from core.scoping import system_access
from core.tests.test_sole_board import fresh

pytestmark = pytest.mark.django_db


def _person(user) -> Person:
    with system_access("t"):
        return Person.objects.get(user=user)


def test_a_second_seat_recorded_meanwhile_stops_the_solo_step():
    lot = LotFactory()
    sole = make_member(board=True, lots=[lot])
    assert sole_board.applies(sole)
    make_member(board=True)  # seated after the check, before the step is recorded
    with pytest.raises(PermissionDenied):
        sole_board.record(sole, fresh(sole), "account.t", lot, area="account")
    assert not SoloApproval.objects.exists()
    assert not AuditEvent.objects.filter(action="sole_board.approved_alone").exists()


def test_the_sole_member_records_while_still_alone():
    lot = LotFactory()
    sole = make_member(board=True, lots=[lot])
    sole_board.record(sole, fresh(sole), "account.t", lot, area="account")
    assert SoloApproval.objects.filter(basis=sole_board.BASIS).count() == 1


def _seat_end(actor, *, person_id, kept_by=None):
    with system_access("t"):
        seat = BoardSeat.objects.first()
    meta = {"person_id": person_id, "ended_on": "", "reason": "merged"}
    if kept_by is not None:
        meta["kept_by"] = kept_by
    AuditEvent.objects.create(
        action="seat.ended",
        actor=actor,
        target_type="community.boardseat",
        target_id=str(seat.pk),
        metadata=meta,
    )


def test_merging_ones_own_duplicate_seat_keeps_the_rule():
    sole = make_member(board=True)
    me = _person(sole)
    _seat_end(sole, person_id=PersonFactory().pk, kept_by=me.pk)
    assert sole_board.applies(sole)


def test_a_colleagues_seat_ended_by_a_merge_withholds_the_rule():
    sole = make_member(board=True)
    other = PersonFactory()
    _seat_end(sole, person_id=PersonFactory().pk, kept_by=other.pk)
    assert not sole_board.applies(sole)
