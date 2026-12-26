"""The day a decision is dated (issue #683): votes typed in later keep the meeting's day, a
resolution is never dated ahead, and the budget's deadlines follow the day it was adopted."""

import datetime

import pytest

from community import services as community
from community.models import OfficeHolding
from community.tests.factories import LotFactory, make_member
from core.policy import SYSTEM
from core.scoping import system_access
from governance import agenda, opcal
from governance import services as gov
from governance.models import BoardDecisionResult, Resolution
from governance.tests.test_board_agenda import _budget, _item_for, _votes
from operations.models import ComplianceItem

pytestmark = pytest.mark.django_db
UTC = datetime.UTC


def _rule(key, value, citation="t"):
    community.set_rule(key=key, value=value, citation=citation, actor=SYSTEM)


@pytest.fixture
def dec28(time_machine):
    time_machine.move_to(datetime.datetime(2027, 12, 20, 15, tzinfo=UTC))
    return time_machine


@pytest.fixture
def board(dec28):
    return [make_member(board=True, lots=[LotFactory()]) for _ in range(3)]


def _meet(by, when):
    return gov.create_meeting(
        title="Board meeting", kind="board", location="Hall", starts_at=when, actor=by
    )


MEET = datetime.datetime(2027, 12, 29, 0, 0, tzinfo=UTC)  # Dec 28, 7 PM ET
LATER = datetime.datetime(2028, 1, 4, 15, tzinfo=UTC)


def test_votes_typed_in_later_keep_the_day_the_board_voted(board, dec28):
    m = _meet(board[0], MEET)
    item = agenda.add_item(title="Repave", meeting=m, needs_decision=True, actor=board[0])
    dec28.move_to(LATER)
    m.refresh_from_db()
    agenda.record_meeting_votes(item, votes=_votes(item), actor=board[0])
    item.refresh_from_db()
    r = item.resolution
    assert (r.adopted_on, r.number) == (datetime.date(2027, 12, 28), "2027-01")


def test_a_budget_adopted_at_a_meeting_is_adopted_that_day(board, dec28):
    budget = _budget(board[0])
    m = _meet(board[0], MEET)
    item = _item_for("budget")
    agenda.send(item, path="meeting", actor=board[0])
    dec28.move_to(LATER)
    item.refresh_from_db()
    agenda.record_meeting_votes(item, votes=_votes(item), actor=board[0])
    budget.refresh_from_db()
    assert budget.status == "adopted" and m.pk
    assert budget.adopted_on == datetime.date(2027, 12, 28)


def test_a_published_private_outcome_keeps_the_meetings_day(board, dec28):
    m = _meet(board[0], MEET)
    dec28.move_to(datetime.datetime(2027, 12, 29, 1, tzinfo=UTC))
    item = agenda.add_item(
        title="Private",
        meeting=m,
        needs_decision=True,
        private=True,
        private_topic="collections",
        actor=board[0],
    )
    agenda.record_meeting_votes(item, votes=_votes(item), actor=board[0])
    gov.set_meeting_status(m, "held", actor=board[0])
    agenda.set_public_outcome(item, publish=True, text="One account to counsel.", actor=board[0])
    dec28.move_to(LATER)
    m.refresh_from_db()
    agenda.publish(m, actor=board[0])
    r = Resolution.objects.get()
    assert (r.adopted_on, r.number) == (datetime.date(2027, 12, 28), "2027-01")
    assert BoardDecisionResult.objects.get().executive_number.startswith("EX-2027-")


def _record(board, **kw):
    kw = {"kind": "policy", "title": "P", "text": "T", "votes_for": 3, "actor": board[0], **kw}
    return gov.record_resolution(**kw)


def test_a_resolution_cannot_be_adopted_in_the_future(board):
    with pytest.raises(gov.GovernanceError):
        _record(board, adopted_on=datetime.date(2072, 3, 1))


def test_an_older_policy_never_replaces_a_newer_one(board):
    new = _record(board, adopted_on=datetime.date(2027, 6, 1))
    with pytest.raises(gov.GovernanceError):
        _record(board, adopted_on=datetime.date(2019, 6, 1), supersedes=new)
    assert new in gov.in_force()


def test_an_office_that_starts_after_the_seat_ends_is_not_kept(board):
    with system_access("t"):
        p = board[1].person
        seat = p.board_seats.get()
    h = community.record_office(
        person=p, office="treasurer", start_date=datetime.date(2028, 1, 10), actor=SYSTEM
    )
    community.end_board_seat(
        seat, reason="resigned", ended_on=datetime.date(2028, 1, 1), actor=SYSTEM
    )
    with system_access("t"):
        assert not OfficeHolding.objects.active(datetime.date(2028, 2, 1)).filter(pk=h.pk).exists()


def test_manual_entry_dated_in_another_year_takes_that_years_number(board):
    a = _record(board, adopted_on=datetime.date(2027, 6, 1))
    b = _record(board, adopted_on=datetime.date(2019, 6, 1))
    c = _record(board, adopted_on=datetime.date(2019, 7, 1), supersedes=b)
    assert [a.number, b.number, c.number] == ["2027-01", "2019-01", "2019-02"]
    assert set(gov.in_force()) == {a, c}
    with pytest.raises(gov.GovernanceError):
        _record(board, adopted_on=datetime.date(2020, 1, 1), supersedes=b)


def test_a_written_consent_is_dated_the_day_of_its_last_signature(board, dec28):
    item = agenda.add_item(title="Buy a mower", needs_decision=True, actor=board[0])
    decision = agenda.send(item, path="consent", actor=board[0])
    agenda.sign(decision, approve=True, fresh=True, actor=board[0])
    dec28.move_to(datetime.datetime(2027, 12, 22, 15, tzinfo=UTC))
    for member in board[1:]:
        agenda.sign(decision, approve=True, fresh=True, actor=member)
    item.refresh_from_db()
    assert item.resolution.adopted_on == datetime.date(2027, 12, 22)


def test_the_budgets_deadlines_follow_the_day_it_was_adopted(dec28):
    """The owners' 30 days to reject it count from the adoption (68 Pa.C.S. § 5303(b))."""
    dec28.move_to(datetime.datetime(2026, 10, 5, 15, tzinfo=UTC))
    board = [make_member(board=True)]
    _rule("opcal.board_meetings", "monthly", "Bylaws")
    key = opcal.plan(2027).budget_key
    opcal.confirm(
        2027, [key, "adopted-budget", "budget-rejection"], actor=board[0], location="Hall"
    )
    opcal.budget_adopted(2028, datetime.date(2027, 11, 23), actor=board[0])
    with system_access("t"):
        rejection = ComplianceItem.objects.get(title__contains="reject the FY2028")
        send = ComplianceItem.objects.get(title__contains="adopted FY2028 budget")
    assert rejection.due_on == datetime.date(2027, 12, 23)
    assert send.due_on == datetime.date(2027, 12, 3)


@pytest.mark.parametrize(("days_late", "drafted"), [(7, False), (45, True)])
def test_a_budget_typed_in_too_late_for_the_portal_gets_its_notice_drafted(
    board, dec28, days_late, drafted
):
    """The portal sends a new budget's notice by itself only for some weeks."""
    from comms import notice_auto, owner_comms
    from operations.standing_specs import NOTICES
    from operations.tests.standing_helpers import turn_on

    turn_on(NOTICES, by=board[0], second=board[1], limits={"batch_cents": 50_00, "days_ahead": 14})

    budget = _budget(board[0])
    assert _meet(board[0], MEET).pk
    item = _item_for("budget")
    agenda.send(item, path="meeting", actor=board[0])
    dec28.move_to(MEET + datetime.timedelta(days=days_late))
    assert notice_auto.on()
    item.refresh_from_db()
    agenda.record_meeting_votes(item, votes=_votes(item), actor=board[0])
    assert (owner_comms.latest(notice_auto.BUDGET, budget.pk) is not None) == drafted


def test_a_meeting_started_live_late_decides_the_day_it_was_held(board, dec28):
    from governance.models_live import LiveMeeting

    m = _meet(board[0], MEET)
    item = agenda.add_item(title="Repave", meeting=m, needs_decision=True, actor=board[0])
    LiveMeeting.objects.create(meeting=m, started_at=LATER, started_by=board[0], chair=board[0])
    dec28.move_to(LATER + datetime.timedelta(days=2))
    m.refresh_from_db()
    agenda.record_meeting_votes(item, votes=_votes(item), actor=board[0])
    item.refresh_from_db()
    assert item.resolution.adopted_on == datetime.date(2028, 1, 4)


def test_every_record_of_a_late_started_meeting_gives_the_day_it_was_held(board, dec28):
    """#765: the vote record and the citation kept the planned day."""
    from unittest.mock import patch

    from governance import record_sources, vote_record
    from governance.models_live import LiveMeeting

    m = _meet(board[0], MEET)
    item = agenda.add_item(title="Repave", meeting=m, needs_decision=True, actor=board[0])
    LiveMeeting.objects.create(meeting=m, started_at=LATER, started_by=board[0], chair=board[0])
    dec28.move_to(LATER + datetime.timedelta(days=2))
    m.refresh_from_db()
    agenda.record_meeting_votes(item, votes=_votes(item), actor=board[0])
    decision = item.decisions.get()
    facts = vote_record.facts(decision.result)
    assert facts.decided_on == datetime.date(2028, 1, 4)
    assert "January 4, 2028" in facts.how_words
    assert agenda._citation(decision) == "Board meeting of January 4, 2028"
    told = agenda.closed_email(decision, item, decision.result.outcome, "meeting")
    assert "January 4, 2028" in str(told)
    # The decided record's own note too.
    with patch("governance.record_sources._item_for", return_value=item):
        assert "January 4, 2028" in record_sources._board_words("x.y", 1, None)
        assert "January 4, 2028" in record_sources._adopted_words("x.y", 1, 1, 2, "Bills")


def test_a_budget_too_old_once_the_weekend_is_over_is_drafted(board, dec28):
    from types import SimpleNamespace

    from governance import agenda_sources

    budget = SimpleNamespace(adopted_on=datetime.date(2027, 12, 10))
    for day, takes in ((6, True), (7, False), (8, False)):  # Thursday, Friday, Saturday
        dec28.move_to(datetime.datetime(2028, 1, day, 20, tzinfo=UTC))
        assert agenda_sources._next_run_takes(budget) is takes
