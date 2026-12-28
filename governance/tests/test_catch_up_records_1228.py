"""Catch-up 0.218.0: minutes and private consents, disputed votes, election and budget days."""

from __future__ import annotations

import datetime
from types import SimpleNamespace

import pytest
import time_machine
from django.urls import reverse
from django.utils import timezone

from community import services as community
from community.models import OfficeHolding
from community.tests.factories import make_member
from core.policy import SYSTEM
from core.scoping import system_access
from governance import agenda, elections, live_meeting, live_minutes, opcal, window
from governance import certified_minutes as copies
from governance import services as gov
from governance.models import AgendaItem, Ballot, LiveMinutes, Meeting, Proxy
from governance.tests.test_board_agenda import _budget
from governance.tests.test_catch_up_part37 import _disputed
from governance.tests.test_catch_up_part41_records import _entered
from governance.tests.test_live_meeting_090 import _post, _running
from governance.tests.test_live_meeting_090 import w as w
from governance.tests.test_owner_votes_1225 import _home, annual, mkvote, person, world
from governance.tests.test_ownerless_homes import _empty_homes
from governance.tests.test_ownerless_homes import w as homes  # noqa: F401
from governance.tests.test_vote_record import _consent
from governance.tests.test_vote_record import board as board
from governance.tests.test_voting_window import DAY, _cast, _vote

pytestmark = pytest.mark.django_db

CONSENT = "Fictional consent about a home"


def test_a_private_consent_stays_withheld_once_an_earlier_meeting_is_marked_held(w):
    """#775 point 1: which consents the minutes are about was worked out again from the other
    meetings, so the member whose own home it was could read it afterward."""
    b = w["board"]
    item, _decision = _consent(b, private=True, title=CONSENT)
    with system_access("t"):
        AgendaItem.objects.filter(pk=item.pk).update(subject_lot=w["lots"][1])
    m, c = _running(w)
    _post(c[0], m, "end_review")
    private = LiveMinutes.objects.get(meeting=m).private
    assert CONSENT in private

    def reads(n):
        return CONSENT in live_minutes.text_for(m, b[n], private, private=True)

    assert [reads(n) for n in (0, 1, 2)] == [True, False, True]
    earlier = live_meeting.live_of(m).started_at - datetime.timedelta(microseconds=1)
    gov_meeting = gov.create_meeting(
        title="Fictional earlier meeting",
        kind="board",
        location="Hall",
        starts_at=timezone.now() + DAY,
        actor=b[0],
    )
    Meeting.objects.filter(pk=gov_meeting.pk).update(starts_at=earlier, status="held")
    assert not agenda.actions_without_meeting(m)  # they belong to the other meeting now
    assert [reads(n) for n in (0, 1, 2)] == [True, False, True]
    assert agenda.private_notes_withheld(m, b[1])
    page = c[1].get(reverse("live_minutes", args=[m.pk])).content.decode()
    assert CONSENT not in page


def test_the_last_approval_never_promises_to_publish_while_a_vote_is_disputed(w):
    """#788 point 5."""
    c, answer = _disputed(w, private=False)
    m = answer.meeting
    review = reverse("live_minutes", args=[m.pk])
    _post(c[0], m, "end_review")
    c[0].post(review, {"action": "send", "mode": "now"})
    sha = LiveMinutes.objects.get(meeting=m).sha256
    c[0].post(review, {"action": "approve", "sha": sha, "waits": "1"})
    page = c[2].get(review).content.decode()
    assert "Approve and publish" not in page and 'data-testid="minutes-disputed"' in page
    assert 'name="waits"' in page
    c[2].post(review, {"action": "approve", "sha": sha, "waits": "1"})
    minutes = LiveMinutes.objects.get(meeting=m)
    assert len(live_minutes._approvers(minutes)) == 2 and minutes.published_at is None


def test_a_page_that_said_the_approval_waits_never_publishes_once_the_dispute_is_settled(w):
    """#788 point 5: the question who gets them was not asked on that page."""
    c, answer = _disputed(w, private=False)
    m, b = answer.meeting, w["board"]
    review = reverse("live_minutes", args=[m.pk])
    _post(c[0], m, "end_review")
    c[0].post(review, {"action": "send", "mode": "now"})
    minutes = LiveMinutes.objects.get(meeting=m)
    live_minutes.approve(m, sha=minutes.sha256, actor=b[0])
    live_meeting.resolve_dispute(answer.pk, outcome="revote", actor=b[0], request=None)
    with pytest.raises(live_minutes.MinutesError, match="yours publishes"):
        live_minutes.approve(m, sha=minutes.sha256, actor=b[2], waits=True)


def test_a_home_first_owned_between_open_voting_and_its_start_counts_on_both_sides(homes):  # noqa: F811
    """#765 point 2."""
    (empty,) = _empty_homes(1)
    now = timezone.now()
    e = elections.create_election(title="Fictional election", seats=1, actor=homes["board"])
    elections.nominate(e, person=homes["owners"][2].person, actor=homes["owners"][2])
    e = elections.open_voting(
        e, opens_at=now + 3 * DAY, closes_at=now + 11 * DAY, actor=homes["board"]
    )
    assert (e.eligible_lots, e.homes_not_counted) == (4, 1)
    with time_machine.travel(now + DAY):
        newcomer = make_member(lots=[empty])
    with time_machine.travel(now + 4 * DAY):
        candidate = elections.ballot_candidates(e).get()
        elections.cast_election_ballot(
            e, lot_id=empty.pk, candidate_ids=[candidate.pk], actor=newcomer, request=None
        )
        quorum = elections.election_quorum(e)
        turnout = window.turnout(e)
    assert (quorum["homes"], quorum["eligible"], quorum["needed"]) == (1, 5, 3)
    # The page's own total is the same one (release review SIR-601).
    assert (turnout["eligible"], turnout["not_counted"]) == (5, 0)


def test_the_sentence_on_a_vote_counts_the_homes_as_its_result_does(homes):  # noqa: F811
    """#765 point 11."""
    (empty,) = _empty_homes(1)
    vote = _vote(homes)
    assert "(2 of 4)" in vote.rules_sentence
    _cast(vote, make_member(lots=[empty]))
    assert window.turnout(vote)["eligible"] == 5
    assert "(3 of 5)" in vote.rules_sentence


@pytest.mark.usefixtures("fixed_day")
def test_the_base_calendar_counts_from_the_day_the_budget_was_adopted(board):
    """#765 point 12: adopted before the meeting planned for it."""
    community.set_rule(
        key="opcal.board_meetings", value="monthly", citation="Bylaws 3.6", actor=SYSTEM
    )
    budget = _budget(board[0])
    fy = budget.fiscal_year - 1

    def days():
        lines = {x.key: x.on for x in opcal.plan(fy).lines}
        return lines["adopted-budget"], lines["budget-rejection"]

    planned = days()
    adopted = min(planned) - datetime.timedelta(days=60)
    type(budget).objects.filter(pk=budget.pk).update(status="adopted", adopted_on=adopted)
    assert days() == (
        adopted + datetime.timedelta(days=10),
        adopted + datetime.timedelta(days=30),
    )


@pytest.fixture
def proxy_vote():
    from community.models import Lot
    from community.tests.factories import LotFactory

    by, _ = world(1)
    a, b = make_member(lots=[LotFactory()]), make_member(lots=[LotFactory()])
    m = annual(by)
    vote = mkvote(by, "capital_improvement", "Build a pavilion", meeting=m)
    with system_access("t"):
        lot = Lot.objects.get(pk=_home(a))
    elections.grant_proxy(m, lot=lot, holder=person(b), actor=a)
    return SimpleNamespace(vote=vote, lot=lot, holder=b)


def test_a_proxy_revoked_while_its_ballot_is_saved_casts_nothing(proxy_vote, monkeypatch):
    """#765 point 13: the choice of homes was read before the proxy was held."""
    read = gov.ballot_choices_for

    def then_revoked(vote, user):
        found = read(vote, user)
        with system_access("t"):
            Proxy.objects.filter(lot=proxy_vote.lot).update(revoked_at=timezone.now())
        return found

    monkeypatch.setattr(gov, "require_may_cast", lambda vote, actor: None)
    monkeypatch.setattr(gov, "ballot_choices_for", then_revoked)
    option = proxy_vote.vote.options.first()
    with pytest.raises(gov.GovernanceError, match="no longer in force"):
        gov.cast_ballot(
            proxy_vote.vote, option_id=option.pk, lot_id=proxy_vote.lot.pk, actor=proxy_vote.holder
        )
    with system_access("t"):
        assert not Ballot.objects.filter(vote=proxy_vote.vote).exists()


def test_the_offices_on_a_certified_copy_are_of_the_day_the_heading_names(board):
    """#771 point 3: approved before 0.194 at a meeting held later than planned."""
    meeting, result = _entered(board, held_after=datetime.timedelta(days=3))
    held = timezone.localdate(meeting.starts_at + datetime.timedelta(days=3))
    who = agenda._person(board[0])
    with system_access("t"):
        OfficeHolding.objects.create(person=who, office="secretary", start_date=held)
    note = live_minutes._at_meeting_words(result.decision, planned=True)
    approval = SimpleNamespace(note=note)
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(copies, "from_text", lambda *a: None)
        patch.setattr(copies, "_decision", lambda *a: result.decision)
        facts = copies.approval_facts(meeting, approval)
    assert facts.head[1] == f"Office on {held:%b} {held.day}, {held.year}"
    assert any("Secretary" in row[1] for row in facts.rows)
