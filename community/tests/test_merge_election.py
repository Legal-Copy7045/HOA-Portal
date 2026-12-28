"""A candidate's record is not merged away before the seat is recorded: the seat would go to the
hidden record (D-MERGE-ELECTION). Fictional data only."""

import pytest

from community import merges
from community.models import BoardSeatNomination, Ownership, SeatType, today
from community.services import record_ownership
from community.tests.factories import PersonFactory
from core.policy import SYSTEM
from core.scoping import system_access
from governance import elections
from governance.models import Candidate, ElectionState
from governance.tests.test_owner_votes_1225 import person, world

pytestmark = pytest.mark.django_db
WHY = "is a candidate in an election"


@pytest.fixture
def two_records():
    board, owners = world(3)
    keeper = person(owners[0])
    copy = PersonFactory(email="", display_name="Pat Example")
    with system_access("t"):
        lot = Ownership.objects.get(person=keeper).lot
    record_ownership(person=copy, lot=lot, start_date=today(), actor=SYSTEM)
    assert merges.structural_refusal(copy, keeper) == ""
    return board, copy, keeper


def test_a_candidate_is_not_merged_away_until_the_results_are_certified(two_records):
    board, copy, keeper = two_records
    election = elections.create_election(title="2027 board", seats=1, actor=board)
    waiting = merges.propose("merge", copy, keeper, actor=board)
    elections.nominate(election, person=copy, actor=board)
    assert WHY in merges._refusal_for_approval(copy, keeper, waiting)
    assert WHY in merges._elected_refusal(copy)
    assert merges._elected_refusal(keeper) == ""  # kept, it may stand
    election.__class__.objects.filter(pk=election.pk).update(state=ElectionState.CERTIFIED)
    assert merges._elected_refusal(copy) == ""


def test_one_who_withdrew_may_be_merged(two_records):
    board, copy, _keeper = two_records
    election = elections.create_election(title="2027 board", seats=1, actor=board)
    elections.nominate(election, person=copy, actor=board)
    Candidate.objects.unscoped("t").filter(election=election).update(withdrawn=True)
    assert merges._elected_refusal(copy) == ""


def test_a_seat_waiting_for_approval_holds_the_merge(two_records):
    board, copy, keeper = two_records
    BoardSeatNomination.objects.create(
        person=copy, seat_type=SeatType.values[0], term_start=today(), nominated_by=board
    )
    assert WHY in merges.structural_refusal(copy, keeper)
    with pytest.raises(merges.MergeError, match=WHY):
        merges.propose("merge", copy, keeper, actor=board)
