"""Aikido #6 and #27 (0.118): the sale day splits at the moment the transfer
was recorded (EXP-002, 0.109) for ARC acknowledgements and formal ballots
too. A buyer never sees a neighbor acknowledgement asked of the seller that
morning, nor how the seller voted that morning; what comes after the
transfer is the buyer's. Fictional data."""

from __future__ import annotations

import datetime
from unittest import mock

import pytest
import time_machine
from django.utils import timezone

from arc import services as arc
from arc import signoffs
from arc.models import SignoffRequest
from community import services as community
from community.models import Person
from community.tests.factories import LotFactory, make_member
from core import policy
from core.policy import SYSTEM
from core.scoping import owned_at, system_access
from governance import services as governance
from governance.models import Ballot, VoteKind
from governance.tests.helpers import window_kw

pytestmark = pytest.mark.django_db
DAY = datetime.date(2026, 11, 18)


def _at(hour, day=DAY):
    return timezone.make_aware(datetime.datetime.combine(day, datetime.time(hour)))


def _sale(lot):
    buyer = make_member()
    with (
        time_machine.travel(_at(14), tick=False),
        mock.patch("community.tasks.notify_board.defer"),
    ):
        community.transfer_lot(
            lot,
            new_owners=[buyer.person],
            transfer_date=DAY,
            contribution={"method": "exempt", "exemption": "other", "exemption_reason": "Test"},
            actor=SYSTEM,
        )
    return buyer


@pytest.fixture
def home():
    with time_machine.travel(_at(12, DAY - datetime.timedelta(days=200)), tick=False):
        lot = LotFactory(street_address="70 Sale Day Row")
        board = make_member(board=True)
        seller = make_member(lots=[lot, LotFactory(street_address="71 Kept Row")])
    return lot, board, seller


def test_owned_at_splits_the_sale_day_at_the_transfer(home):
    lot, _board, _seller = home
    buyer = _sale(lot)
    with time_machine.travel(_at(17), tick=False):
        roles = policy.roles_for(buyer)
    assert not owned_at(roles, lot.pk, _at(9))
    assert owned_at(roles, lot.pk, _at(15))
    assert owned_at(roles, lot.pk, _at(9, DAY + datetime.timedelta(days=1)))
    assert not owned_at(roles, lot.pk, _at(9, DAY - datetime.timedelta(days=1)))


def test_buyer_never_sees_the_sellers_morning_ballot(home):
    lot, board, seller = home
    with time_machine.travel(_at(8), tick=False):
        for key, value in (("vote.quorum_percent", "10"), ("vote.pass_percent", "50")):
            community.set_rule(key=key, value=value, citation="Bylaws", actor=SYSTEM)
        vote = governance.create_vote(
            title="Pond fountain?", kind=VoteKind.FORMAL, options=["Yes", "No"], actor=board
        )
        vote = governance.open_vote(vote, actor=board, **window_kw())
        yes = vote.options.first()
    with system_access("t"):
        Ballot.objects.create(
            vote=vote,
            option=yes,
            person=Person.objects.get(user=seller),
            lot=lot,
            cast_by=seller,
            cast_at=_at(9),
        )
    buyer = _sale(lot)
    with time_machine.travel(_at(17), tick=False):
        assert governance.my_ballots(vote, buyer) == []


def test_buyer_never_sees_an_acknowledgement_asked_of_the_seller_that_morning(home):
    lot, board, _seller = home
    with time_machine.travel(_at(8), tick=False):
        applicant_lot = LotFactory(street_address="72 Next Door")
        applicant = make_member(lots=[applicant_lot])
        signoffs.set_neighbors(applicant_lot, left=lot, actor=board)
        req = arc.create_request(
            lot=applicant_lot, title="Rear fence", description="4 ft", actor=applicant
        )
    with time_machine.travel(_at(9), tick=False):
        arc.ARC.apply(req, "request_acknowledgements", actor=applicant)
    with system_access("t"):
        asked = SignoffRequest.objects.get(arc_request=req, lot=lot)
        assert asked.sent_at is not None
    buyer = _sale(lot)
    with time_machine.travel(_at(17), tick=False):
        roles = policy.roles_for(buyer)
        with system_access("t"):
            seen = SignoffRequest.scope_for_owner(SignoffRequest.objects.all(), roles)
            assert asked.pk not in set(seen.values_list("pk", flat=True))
    # Control: one asked that afternoon, after the transfer, is the buyer's.
    with time_machine.travel(_at(15), tick=False):
        other_lot = LotFactory(street_address="73 Other Side")
        other = make_member(lots=[other_lot])
        signoffs.set_neighbors(other_lot, left=lot, actor=board)
        later = arc.create_request(lot=other_lot, title="Shed", description="8x10", actor=other)
        arc.ARC.apply(later, "request_acknowledgements", actor=other)
    with time_machine.travel(_at(17), tick=False), system_access("t"):
        roles = policy.roles_for(buyer)
        seen = set(
            SignoffRequest.scope_for_owner(SignoffRequest.objects.all(), roles).values_list(
                "pk", flat=True
            )
        )
        assert asked.pk not in seen
        assert SignoffRequest.objects.get(arc_request=later, lot=lot).pk in seen
