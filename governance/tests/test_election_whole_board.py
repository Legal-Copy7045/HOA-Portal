"""D-ALL-STAND: when every board member stands for re-election, any of them may run the
election; with one who doesn't stand, a candidate still leaves it to them (D87)."""

import datetime

import pytest
import time_machine
from django.urls import reverse
from django.utils import timezone

from audit.models import AuditEvent
from community import services as community
from community.models import BoardSeat, BoardSeatNomination, Person
from community.tests.factories import LotFactory, make_member
from core.scoping import system_access
from governance import elections, statute_rules, window
from governance.tests.helpers import window_kw
from governance.tests.test_owner_votes_1225 import _eclose, _pick, person, rules

pytestmark = pytest.mark.django_db
DAY = datetime.timedelta(days=1)


def _board(n=3):
    out = [make_member(board=True, lots=[LotFactory()], mfa=True) for _ in range(n)]
    rules(out[0])
    return out


def _election(board, stand, seats=3):
    e = elections.create_election(title="2027 board", seats=seats, actor=board[0])
    for u in stand:
        elections.nominate(e, person=person(u), actor=u)
    return e


def _last(action):
    return AuditEvent.objects.filter(action=action).order_by("-pk").first()


def test_the_whole_board_standing_can_open_extend_and_certify():
    board = _board()
    newcomer = make_member(lots=[LotFactory()])
    e = _election(board, [*board, newcomer])
    e = elections.open_voting(e, actor=board[0], **window_kw())
    assert e.state == "voting"
    assert _last("election.voting_opened").metadata["all_candidates"] is True
    window.extend(e, closes_at=e.voting_closes_at + DAY, reason="Snow", actor=board[1])
    assert _last("vote.deadline_extended").metadata["all_candidates"] is True
    for u in board:  # each votes for the first three on the ballot
        _pick(e, u, *board)
    e = _eclose(e)
    out = elections.certify(e, actor=board[0])
    assert sum(r["elected"] for r in out["rows"]) == 3
    assert _last("election.certified").metadata["all_candidates"] is True


def test_the_certifiers_own_seat_is_proposed_and_another_member_approves_it(settings):
    settings.BOARD_SEAT_SECOND_APPROVAL = True
    board = _board()
    e = _election(board, board)
    e = elections.open_voting(e, actor=board[0], **window_kw())
    for u in board:
        _pick(e, u, *board)
    e = _eclose(e)
    elections.certify(e, actor=board[0])
    with system_access("t"):
        waiting = {n.person_id: n for n in BoardSeatNomination.objects.filter(outcome="")}
    assert set(waiting) == {person(u).pk for u in board}
    own = waiting[person(board[0]).pk]
    with pytest.raises(community.CommunityError):  # never their own
        community.decide_seat_nomination(own, approve=True, actor=board[0])
    community.decide_seat_nomination(own, approve=True, actor=board[1])
    with system_access("t"):
        assert BoardSeat.objects.active().filter(person=person(board[0])).count() == 1


def test_a_candidate_still_leaves_it_to_a_member_who_does_not_stand():
    board = _board()
    e = _election(board, board[:2])
    assert not elections.whole_board_stands(e)
    with pytest.raises(elections.ElectionError, match="another board member"):
        elections.open_voting(e, actor=board[0], **window_kw())
    e = elections.open_voting(e, actor=board[2], **window_kw())
    assert "all_candidates" not in _last("election.voting_opened").metadata
    e = _eclose(e)
    with pytest.raises(elections.ElectionError, match="another board member"):
        elections.certify(e, actor=board[0])


def test_the_only_member_not_standing_has_no_login():
    board = _board()
    e = _election(board, board[:2])
    with system_access("t"):
        Person.objects.filter(pk=person(board[2]).pk).update(user=None)
    assert elections.whole_board_stands(e)
    assert elections.open_voting(e, actor=board[1], **window_kw()).state == "voting"


def test_a_candidate_never_withdraws_another_and_an_owner_gains_nothing():
    board = _board()
    owner = make_member(lots=[LotFactory()])
    e = _election(board, [*board, owner])
    rival = elections.ballot_candidates(e).get(person=person(owner))
    with pytest.raises(elections.ElectionError, match="can't take another nominee off"):
        elections.withdraw_candidate(rival, actor=board[0])
    from django.core.exceptions import PermissionDenied

    with pytest.raises(PermissionDenied):
        elections.open_voting(e, actor=owner, **window_kw())


def test_a_requested_session_can_be_scheduled_and_answers_recorded():
    board = _board()
    owner, other = (make_member(lots=[LotFactory()]) for _ in range(2))
    e = _election(board, [*board, owner])
    named = elections.nominate(e, person=person(other), actor=board[0])
    elections.remind_nominee(named, actor=board[1])
    elections.accept_nomination(named, actor=board[1])
    mine = elections.ballot_candidates(e).get(person=person(owner))
    statute_rules.request_session(e, mine, actor=owner)
    assert statute_rules.board_may_schedule(board[0], e)
    row = statute_rules.schedule_session(
        e, starts_at=timezone.now() + 5 * DAY, location="Township hall", actor=board[0]
    )
    from governance import services as gov

    gov.set_meeting_status(row.meeting, "cancelled", actor=board[1])  # to pick another day


def test_the_page_says_so_and_the_buttons_work(client):
    board = _board()
    e = _election(board, board)
    client.force_login(board[0])
    url = reverse("election_detail", args=[e.pk])
    assert 'data-testid="all-stand"' in client.get(url).content.decode()
    e = elections.open_voting(e, actor=board[0], **window_kw())
    for u in board:
        _pick(e, u, *board)
    e = _eclose(e)
    with time_machine.travel(e.voting_closes_at + DAY, tick=False):
        client.force_login(board[0])
        page = client.get(url).content.decode()
        assert "A board member who is not a candidate certifies" not in page
        client.post(reverse("election_action", args=[e.pk, "certify"]))
    e.refresh_from_db()
    assert e.state == "certified"


def test_naming_the_only_free_member_does_not_open_the_way():
    """A candidate can't get past the one who doesn't stand by nominating them (D87)."""
    board = _board()
    e = _election(board, board[:2])
    elections.nominate(e, person=person(board[2]), actor=board[0])  # never answered
    assert not elections.whole_board_stands(e)
    with pytest.raises(elections.ElectionError, match="another board member"):
        elections.open_voting(e, actor=board[0], **window_kw())
    # They decline and open it; one who never answers is off the ballot once it is open.
    with system_access("t"):
        named = e.candidates.get(person=person(board[2]))
    elections.withdraw_candidate(named, actor=board[2])
    assert elections.open_voting(e, actor=board[2], **window_kw()).state == "voting"


def test_a_member_who_never_answered_may_certify():
    board = _board(4)
    e = _election(board, board[:2])
    elections.nominate(e, person=person(board[2]), actor=board[0])
    e = elections.open_voting(e, actor=board[3], **window_kw())
    e = _eclose(e)
    elections.certify(e, actor=board[2])
    with pytest.raises(elections.ElectionError):
        elections.certify(e, actor=board[0])
