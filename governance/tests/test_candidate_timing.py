"""A candidate on the board does not choose when their own election runs
(D87, finding BUG-003): opening, extending and closing voting are refused
and audited, as certifying already was; another board member does them."""

import datetime

import pytest
from django.utils import timezone

from audit.models import AuditEvent
from community.models import Person
from community.tests.factories import LotFactory, make_member
from core import conflicts
from core.scoping import system_access
from governance import elections, window
from governance import services as gov
from governance.models import Meeting
from governance.tests.helpers import allow_early_close, window_kw

pytestmark = pytest.mark.django_db


def _person(user):
    with system_access("t"):
        return Person.objects.get(user=user)


@pytest.fixture
def w():
    board = make_member(board=True)
    candidate = make_member(board=True, lots=[LotFactory()])
    other = make_member(lots=[LotFactory()])
    meeting = gov.create_meeting(
        title="Annual meeting",
        kind="annual",
        location="Clubhouse",
        starts_at=timezone.now() + datetime.timedelta(days=20),
        actor=board,
    )
    e = elections.create_election(title="2027 election", seats=1, meeting=meeting, actor=board)
    elections.nominate(e, person=_person(candidate), actor=candidate)
    elections.nominate(e, person=_person(other), actor=other)
    return {"board": board, "candidate": candidate, "e": e}


def _refused(action):
    return AuditEvent.objects.filter(
        action=conflicts.AUDIT_ACTION, metadata__area="election", metadata__action=action
    ).count()


def test_a_candidate_cannot_open_their_election(w):
    with pytest.raises(elections.ElectionError, match="candidate"):
        elections.open_voting(w["e"], actor=w["candidate"], **window_kw())
    assert _refused("open") == 1
    elections.open_voting(w["e"], actor=w["board"], **window_kw())


def test_a_candidate_cannot_extend_their_election(w):
    e = elections.open_voting(w["e"], actor=w["board"], **window_kw())
    later = e.voting_closes_at + datetime.timedelta(days=14)
    with pytest.raises(window.WindowError, match="candidate"):
        window.extend(e, closes_at=later, reason="Supporters away", actor=w["candidate"])
    assert _refused("extend") == 1
    e.refresh_from_db()
    assert e.extended_at is None
    window.extend(e, closes_at=later, reason="Ballot printing delay", actor=w["board"])


def test_a_candidate_cannot_close_their_election_early(w):
    allow_early_close(w["board"])
    e = elections.open_voting(w["e"], actor=w["board"], **window_kw())
    with pytest.raises(elections.ElectionError, match="candidate"):
        elections.close_voting(e, actor=w["candidate"], reason="Enough votes")
    assert _refused("close") == 1
    e.refresh_from_db()
    assert e.state == "voting"
    elections.close_voting(e, actor=w["board"], reason="Meeting moved")


# --- Owner, 2026-12-02 (D87 addendum): only a live nomination counts ---------------------


def _withdraw_own(w):
    from governance.models import Candidate

    own = Candidate.objects.unscoped("test").get(election=w["e"], person=_person(w["candidate"]))
    elections.withdraw_candidate(own, actor=w["candidate"])


def test_the_refusal_says_another_board_member_needs_to_act(w):
    with pytest.raises(elections.ElectionError) as exc:
        elections.open_voting(w["e"], actor=w["candidate"], **window_kw())
    assert str(exc.value) == (
        "You're a candidate in this election, so another board member needs to open, "
        "extend or close the voting."
    )


def test_a_nominee_who_has_not_answered_is_still_refused(w):
    nominee = make_member(board=True, lots=[LotFactory()])
    other = make_member(lots=[LotFactory()])
    cand = elections.nominate(w["e"], person=_person(nominee), actor=other)
    assert not cand.accepted
    with pytest.raises(elections.ElectionError, match="another board member needs to open"):
        elections.open_voting(w["e"], actor=nominee, **window_kw())
    assert _refused("open") == 1


def test_a_withdrawn_nominee_may_open_and_close(w):
    allow_early_close(w["board"])
    _withdraw_own(w)
    e = elections.open_voting(w["e"], actor=w["candidate"], **window_kw())
    later = e.voting_closes_at + datetime.timedelta(days=14)
    window.extend(e, closes_at=later, reason="Ballot printing delay", actor=w["candidate"])
    elections.close_voting(e, actor=w["candidate"], reason="Meeting moved")
    assert _refused("open") == _refused("extend") == _refused("close") == 0


def test_certifying_follows_the_same_rule(w):
    allow_early_close(w["board"])
    e = elections.open_voting(w["e"], actor=w["board"], **window_kw())
    elections.close_voting(e, actor=w["board"], reason="Meeting moved")
    with pytest.raises(elections.ElectionError) as exc:
        elections.certify(e, actor=w["candidate"])
    assert str(exc.value) == (
        "You're a candidate in this election, so another board member needs to certify the result."
    )
    assert _refused("certify") == 1


def test_a_nominee_who_declined_may_certify(w):
    nominee = make_member(board=True, lots=[LotFactory()])
    other = make_member(lots=[LotFactory()])
    cand = elections.nominate(w["e"], person=_person(nominee), actor=other)
    elections.withdraw_candidate(cand, actor=nominee)  # declined
    allow_early_close(w["board"])
    e = elections.open_voting(w["e"], actor=w["board"], **window_kw())
    elections.close_voting(e, actor=w["board"], reason="Meeting moved")
    # Without a quorum it waits for its meeting, where more homes may be represented.
    Meeting.objects.filter(pk=e.meeting_id).update(starts_at=timezone.now())
    elections.certify(e, actor=nominee)
    e.refresh_from_db()
    assert e.state == "certified" and _refused("certify") == 0
