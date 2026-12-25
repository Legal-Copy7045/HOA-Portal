"""A board member who is elected again (D-PRACTICE-YEAR, #655 point 2): approving the
new term ends the present one that day, without a gap in access or offices."""

from __future__ import annotations

import datetime

import pytest

from audit.models import AuditEvent
from community import services
from community.models import BoardSeat, OfficeHolding, SeatEndReason
from community.tests.factories import days_ago, make_member
from core import my_items, policy
from core.scoping import system_access

pytestmark = pytest.mark.django_db


@pytest.fixture
def board(settings):
    settings.BOARD_SEAT_SECOND_APPROVAL = True
    return [make_member(board=True) for _ in range(3)]


def _elect(person, actor):
    return services.propose_board_seat(
        person=person,
        seat_type="owner_elected",
        term_start=days_ago(0),
        citation="Elected: 2027 election",
        actor=actor,
        elected=True,
    )


def _seats(person):
    with system_access("t"):
        return list(BoardSeat.objects.filter(person=person).order_by("term_start", "pk"))


def test_a_re_elected_members_new_term_is_approved(board):
    again, proposer, approver = board
    status, nomination = _elect(again.person, proposer)
    assert status == "proposed"
    services.decide_seat_nomination(nomination, approve=True, actor=approver)
    old, new = _seats(again.person)
    assert (old.ended_on, old.end_reason) == (days_ago(0), SeatEndReason.TERM_EXPIRED)
    assert new.term_start == days_ago(0) and new.ended_on is None
    again = type(again).objects.get(pk=again.pk)
    assert policy.roles_for(again).has(policy.BOARD)
    with system_access("t"):
        assert BoardSeat.objects.active().filter(person=again.person).count() == 1
    ended = AuditEvent.objects.get(action="seat.ended")
    assert ended.actor_id == approver.pk and ended.metadata["person_id"] == again.person.pk


def test_the_old_seat_stays_until_somebody_approves(board):
    again, proposer, _approver = board
    _status, nomination = _elect(again.person, proposer)
    (seat,) = _seats(again.person)
    assert seat.ended_on is None
    services.decide_seat_nomination(nomination, approve=False, actor=proposer)
    (seat,) = _seats(again.person)
    assert seat.ended_on is None


def test_two_people_are_still_needed_and_neither_is_the_member(board):
    again, proposer, _approver = board
    _status, nomination = _elect(again.person, proposer)
    for who in (proposer, again):
        with pytest.raises((services.CommunityError, services.PermissionDenied)):
            services.decide_seat_nomination(nomination, approve=True, actor=who)
    assert len(_seats(again.person)) == 1


def test_an_office_goes_on_through_the_new_term(board):
    again, proposer, approver = board
    services.record_office(
        person=again.person, office="treasurer", start_date=days_ago(5), actor=proposer
    )
    _status, nomination = _elect(again.person, proposer)
    services.decide_seat_nomination(nomination, approve=True, actor=approver)
    with system_access("t"):
        assert OfficeHolding.objects.active().filter(person=again.person).count() == 1


def test_a_new_winner_changes_nobody_elses_seat(board):
    _member, proposer, approver = board
    winner = make_member()
    _status, nomination = _elect(winner.person, proposer)
    services.decide_seat_nomination(nomination, approve=True, actor=approver)
    assert len(_seats(winner.person)) == 1
    assert not AuditEvent.objects.filter(action="seat.ended").exists()


def test_a_seat_recorded_without_approval_never_ends_another(settings):
    settings.BOARD_SEAT_SECOND_APPROVAL = False
    member, actor = make_member(board=True), make_member(board=True)
    with pytest.raises(services.CommunityError, match="End that seat first"):
        services.record_board_seat(
            person=member.person,
            seat_type="owner_elected",
            term_start=days_ago(0),
            actor=actor,
        )
    (seat,) = _seats(member.person)
    assert seat.ended_on is None


def test_a_term_that_overlaps_a_seat_already_ending_later_is_refused(board):
    again, proposer, approver = board
    with system_access("t"):
        BoardSeat.objects.filter(person=again.person).update(
            ended_on=days_ago(0) + datetime.timedelta(days=30), end_reason="resigned"
        )
    _status, nomination = _elect(again.person, proposer)
    with pytest.raises(services.CommunityError, match="choose a start day after it"):
        services.decide_seat_nomination(nomination, approve=True, actor=approver)
    assert len(_seats(again.person)) == 1


def test_whoever_approves_reads_that_the_present_term_ends(board):
    again, proposer, approver = board
    _elect(again.person, proposer)
    _elect(make_member().person, proposer)
    items = [i for i in my_items.items_for(approver) if i.title.startswith("Proposed board seat")]
    said = ["approving it ends the present term" in i.detail for i in items]
    assert sorted(said) == [False, True]


def test_approving_a_re_election_is_not_removing_a_colleague(board):
    """Review: else the approver could not act alone for 90 days once alone on the board."""
    from core import sole_board

    again, proposer, approver = board
    _status, nomination = _elect(again.person, proposer)
    services.decide_seat_nomination(nomination, approve=True, actor=approver)
    assert not sole_board.removed_a_colleague(approver)


def test_a_resignation_saved_meanwhile_is_never_written_over(board, monkeypatch):
    again, proposer, approver = board
    _status, nomination = _elect(again.person, proposer)
    with system_access("t"):
        stale = BoardSeat.objects.get(person=again.person)
        BoardSeat.objects.filter(pk=stale.pk).update(ended_on=days_ago(1), end_reason="resigned")
    monkeypatch.setattr(services, "term_before", lambda person, start: stale)
    with pytest.raises(services.CommunityError, match="just ended"):
        services.decide_seat_nomination(nomination, approve=True, actor=approver)
    (seat,) = _seats(again.person)
    assert (seat.ended_on, seat.end_reason) == (days_ago(1), "resigned")
