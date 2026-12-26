"""Votes and elections of owners' meetings (issue #679): amendments and removals only at a
noticed owners' meeting, an election needs its quorum, a proxy holder votes on the meeting's
votes, and two-thirds is exactly two-thirds."""

import datetime
import math
from zoneinfo import ZoneInfo

import pytest
import time_machine
from django.core.exceptions import PermissionDenied
from django.db import IntegrityError, transaction
from django.urls import reverse
from django.utils import timezone

from audit.models import AuditEvent
from community import services as community
from community.models import BoardSeatNomination, Lot
from community.tests.factories import LotFactory, PersonFactory, days_ago, make_member
from core.policy import SYSTEM
from core.scoping import system_access
from governance import amendment_paper as paper
from governance import amendments, elections, live_chair, vote_types, window
from governance import services as gov
from governance.models import Ballot, Election, Meeting, Vote
from governance.tests.helpers import window_kw
from governance.tests.test_amendment_paper import _marks, _png, pw
from governance.tests.test_amendments import _after_close, _ballot, _change, _home, _open
from governance.tests.test_amendments import w as amendment_world
from governance.tests.test_live_meeting_090 import w as meeting_world

pytestmark = pytest.mark.django_db
DAY = datetime.timedelta(days=1)
ET = ZoneInfo("America/New_York")
__all__ = ["amendment_world", "meeting_world", "pw"]


def rules(board, quorum="20", passing="51"):
    community.set_rule(key="vote.quorum_percent", value=quorum, citation="Bylaws 1", actor=SYSTEM)
    community.set_rule(key="vote.pass_percent", value=passing, citation="Bylaws 2", actor=SYSTEM)


def world(homes):
    board = make_member(board=True, mfa=False)
    owners = [make_member(lots=[LotFactory()], mfa=False) for _ in range(homes)]
    rules(board)
    return board, owners


def mkvote(board, vtype="general", title="A question", opts=("For", "Against"), open_=True, **kw):
    v = gov.create_vote(
        title=title, kind="formal", options=list(opts), vote_type=vtype, actor=board, **kw
    )
    if open_:
        v = gov.open_vote(v, actor=board, **window_kw())
    return v


def cast(v, user, label="For", lot=None):
    return gov.cast_ballot(
        v, option_id=v.options.get(label=label).pk, lot_id=lot or _home(user), actor=user
    )


def close(v):
    with time_machine.travel(v.closes_at + datetime.timedelta(minutes=1), tick=False):
        return gov.close_vote(v, actor=SYSTEM, at_deadline=True)


def person(user):
    with system_access("t"):
        return user.person


def annual(board, days=30, title="Annual meeting", **kw):
    """An owners' meeting whose notice went out (``agenda`` gives it its items)."""
    kw.setdefault("agenda", "1. The question on the ballot")
    meeting = gov.create_meeting(
        title=title,
        kind="annual",
        location="Clubhouse",
        starts_at=timezone.now() + days * DAY,
        actor=board,
        **kw,
    )
    Meeting.objects.filter(pk=meeting.pk).update(notice_sent_at=timezone.now())
    meeting.refresh_from_db()
    return meeting


def test_exactly_two_thirds_removes_a_director():
    """§ 5303(f): "by a two-thirds vote of all persons present and entitled to vote"."""
    board, owners = world(12)
    v = mkvote(board, "director_removal", "Remove director Pat Example", meeting=annual(board))
    for o in owners[:8]:
        cast(v, o)
    for o in owners[8:]:
        cast(v, o, "Against")
    out = gov.results(close(v))["outcome"]
    assert out["meets_threshold"], f"8 of 12 is two-thirds; {v.rules_sentence}"


def test_two_thirds_of_42_homes_capital_improvement():
    """Declaration § 8.6: two-thirds of the votes of all Lot Owners."""
    assert vote_types.needed(67, 42, two_thirds=True) == math.ceil(42 * 2 / 3)
    # A Declaration amendment set at 67% is 67%, the Act's own words (§ 5219(a)(1)).
    assert vote_types.needed(67, 42) == 29


def test_director_removal_needs_an_owners_meeting():
    board, _ = world(3)
    with pytest.raises(gov.GovernanceError):
        mkvote(board, "director_removal", "Remove director Pat Example", meeting=None)


def test_declaration_amendment_needs_a_noticed_owners_meeting():
    board, _ = world(3)
    with pytest.raises(gov.GovernanceError):
        mkvote(board, "declaration_amendment", "Amend the Declaration, section 5.1", meeting=None)


def test_budget_rejection_vote_closing_after_30_days_is_refused():
    from ledger.models import Budget

    board, _ = world(3)
    Budget.objects.create(
        fiscal_year=2027,
        status="adopted",
        adopted_on=timezone.localdate() - 28 * DAY,
        adopted_by=board,
    )
    # Closes 36 days after the board approved the budget.
    with pytest.raises(gov.GovernanceError):
        mkvote(board, "budget_rejection", "Reject the 2027 budget")


def test_proxy_holder_votes_on_the_meetings_formal_vote(client):
    board, (_x, b) = world(2)
    a = make_member(lots=[LotFactory()])
    m = annual(board)
    v = mkvote(board, "capital_improvement", "Build a pavilion", meeting=m)
    client.force_login(a)
    page = client.get(reverse("meeting_detail", args=[m.pk])).content.decode()
    assert "A proxy lets someone you trust vote for your home at this meeting." in page
    with system_access("t"):
        lot = Lot.objects.get(pk=_home(a))
    elections.grant_proxy(m, lot=lot, holder=person(b), actor=a)
    cast(v, b, lot=lot.pk)


def test_home_that_gets_an_owner_after_opening_moves_the_three_quarters():
    """§ 13.1: at least 3/4 of all Lot Owners. 5 homes, 1 ownerless at opening."""
    board, owners = world(4)
    empty = LotFactory()
    m = annual(board)
    v = mkvote(board, "declaration_amendment", "Amend the Declaration, section 5.1", meeting=m)
    assert (v.eligible_lots, v.homes_not_counted) == (4, 1)
    new = make_member(lots=[empty], since=timezone.localdate(), mfa=False)
    cast(v, owners[0])
    cast(v, owners[1])
    cast(v, new)
    cast(v, owners[2], "Against")
    cast(v, owners[3], "Against")
    r = gov.results(close(v))
    assert not r["outcome"]["meets_threshold"], "3 of 5 homes (60%) passed a 75% vote"
    assert r["outcome"]["turnout"] <= 100, r["outcome"]


def test_the_dashboard_does_not_say_passed_when_owners_said_no(client):
    board, owners = world(4)
    v = mkvote(board, title="Allow sheds?")
    for o in owners[:3]:
        cast(v, o, "Against")
    out = gov.results(close(v))["outcome"]
    assert out["voted_down"] and out["leading"] == "Against"
    viewer = make_member(board=True)
    client.force_login(viewer)
    page = client.get(reverse("home")).content.decode()
    assert "1 vote passed" not in page
    page = client.get(reverse("vote_detail", args=[v.pk])).content.decode()
    assert "the owners voted this down" in page


def test_minutes_line_when_owners_vote_a_motion_down():
    board, owners = world(4)
    v = mkvote(board, title="Allow sheds?")
    cast(v, owners[0])
    for o in owners[1:]:
        cast(v, o, "Against")
    line = live_chair.owner_vote_result(close(v))
    assert "passed" not in line.replace("not passed", ""), line


def _election(board, a, b=None, seats=1, meeting=None):
    e = elections.create_election(title="2027 board", seats=seats, meeting=meeting, actor=board)
    for u in [a] + ([b] if b else []):
        elections.nominate(e, person=person(u), actor=u)
    return elections.open_voting(e, actor=board, **window_kw())


def _pick(e, voter, *users, lot=None):
    ids = [elections.ballot_candidates(e).get(person=person(u)).pk for u in users]
    elections.cast_election_ballot(e, lot_id=lot or _home(voter), candidate_ids=ids, actor=voter)


def _eclose(e):
    with time_machine.travel(e.voting_closes_at + datetime.timedelta(minutes=1), tick=False):
        return elections.close_voting(e, actor=SYSTEM, at_deadline=True)


def test_election_without_a_quorum_elects_nobody():
    """§ 5309(a)(1): a quorum is 20% of the votes for electing the board. 1 of 10 homes voted."""
    board, owners = world(10)
    e = _election(board, owners[0], owners[1])
    _pick(e, owners[0], owners[0])
    e = _eclose(e)
    assert window.turnout(e)["quorum_met"] is False
    out = elections.certify(e, actor=board)
    e.refresh_from_db()
    assert e.quorum_met is False and not out["rows"][0]["elected"]
    with system_access("t"):
        assert not BoardSeatNomination.objects.filter(person=person(owners[0])).exists()


def test_election_quorum_is_fixed_when_voting_opens():
    board, owners = world(10)
    e = _election(board, owners[0])
    before = window.turnout(e)["quorum_needed"]
    rules(board, quorum="50")
    assert window.turnout(e)["quorum_needed"] == before


def test_meeting_notice_names_the_proposed_amendment(amendment_world):
    """§ 5308(a): the notice "must state ... the general nature of any proposed amendment"."""
    w = amendment_world
    w["meeting"] = annual(w["board"], agenda="Vote on amending Bylaws section 3.2")
    _ballot(w)
    _s, body, _f = gov.meeting_notice_wording(w["meeting"])
    assert "amend" in body.lower(), body


def test_seven_days_across_the_march_clock_change(client):
    """Same clock time a week later, across Mar 14 2027."""
    with time_machine.travel(datetime.datetime(2027, 3, 10, 10, 0, 30, tzinfo=ET), tick=False):
        board, _ = world(2)
        closes = datetime.datetime(2027, 3, 17, 10, 1, tzinfo=ET)
        v = mkvote(board, open_=False)
        gov.open_vote(v, opens_at=timezone.now(), closes_at=closes, actor=board)


def test_recorded_instrument_of_a_move_states_both_majorities(amendment_world):
    from governance import amendment_record

    w = amendment_world
    ballot = _open(
        w,
        _ballot(
            w,
            _change(
                section="3.5", kind="move", moves_to_document="declaration", moves_to_section="7.9"
            ),
        ),
    )
    a = amendments.amendments(ballot)[0]
    for u in [w["board"], *w["owners"]]:
        amendments.cast(ballot, lot_id=_home(u), choices={a.pk: "for"}, actor=u)
    with _after_close(w):
        amendments.certify(ballot, actor=w["owners"][3])
        text = str(amendment_record.instrument_paragraphs(ballot))
    assert "4 For needed (75%" in text, [t for t in text.split("(") if "needed" in t]


@pytest.mark.parametrize(
    "pct,base,need",
    [
        (75, 44, 33),
        (75, 43, 33),
        (51, 44, 23),
        (67, 44, 30),
        (80, 44, 36),
        (20, 44, 9),
        (75, 40, 30),
        (75, 41, 31),
    ],
)
def test_thresholds(pct, base, need):
    assert vote_types.needed(pct, base) == need


@pytest.mark.parametrize("yes,passed", [(32, False), (33, True)])
def test_three_quarters_of_44(yes, passed):
    board, owners = world(44)
    v = mkvote(board, "declaration_amendment", "Amend the Declaration 5.1", meeting=annual(board))
    with system_access("t"):
        Ballot.objects.bulk_create(
            [
                Ballot(
                    vote=v,
                    option=v.options.get(label="For"),
                    person=person(o),
                    lot_id=_home(o),
                    cast_by=o,
                )
                for o in owners[:yes]
            ]
        )
    assert gov.results(close(v))["outcome"]["meets_threshold"] is passed


@pytest.mark.parametrize("why", ["revoked", "grantor_sold", "holder_sold", "replaced"])
def test_dead_proxies_cannot_vote(why):
    board, (a, b, c) = world(3)
    m = annual(board)
    e = _election(board, c, meeting=m)
    with system_access("t"):
        lot, lot_b = Lot.objects.get(pk=_home(a)), Lot.objects.get(pk=_home(b))
    p = elections.grant_proxy(m, lot=lot, holder=person(b), actor=a)
    assert lot.pk in {r["lot"].pk for r in elections.lots_actor_may_vote_for(e, b)}
    if why == "revoked":
        elections.revoke_proxy(p, actor=a)
    elif why == "replaced":
        elections.grant_proxy(m, lot=lot, holder=person(c), actor=a)
    else:
        community.transfer_lot(
            lot if why == "grantor_sold" else lot_b, new_owners=[PersonFactory()], actor=SYSTEM
        )
    with pytest.raises((elections.ElectionError, PermissionDenied)):
        _pick(e, b, c, lot=lot.pk)


def test_only_the_homes_owners_take_a_proxy_back():
    """#765: a board member could end another home's proxy, and nobody was told."""
    board, (a, b) = world(2)
    m = annual(board)
    with system_access("t"):
        lot = Lot.objects.get(pk=_home(a))
    p = elections.grant_proxy(m, lot=lot, holder=person(b), actor=a)
    for user in (board, b):
        with pytest.raises(PermissionDenied):
            elections.revoke_proxy(p, actor=user)
    p.refresh_from_db()
    assert p.revoked_at is None
    elections.revoke_proxy(p, actor=a)
    p.refresh_from_db()
    assert p.revoked_at is not None


def test_board_meeting_cannot_send_a_declaration_amendment_to_an_online_vote(meeting_world):
    """§ 13.1: "at a meeting of all Lot Owners after written notice of the meeting"."""
    from governance import live_meeting
    from governance.models import LiveItemWork
    from governance.tests.test_live_meeting_090 import _item, _owner_rules, _post, _running

    b = meeting_world["board"]
    _owner_rules()
    m, c = _running(meeting_world)
    item = _item(m, b[0], title="Amend the Declaration, section 5.1")
    _post(c[0], m, "item", item=item.pk)
    _post(c[0], m, "owner_vote")
    decision = live_meeting.open_decision(m)
    if decision is not None:
        for client in c:
            _post(client, m, "cast", choice="approve", decision=decision.pk)
        _post(c[0], m, "close_vote")
    work = LiveItemWork.objects.filter(meeting=m, item=item).first()
    vote = work.owner_vote if work else None
    assert vote is None, (vote.vote_type, vote.status, vote.meeting_id)


def test_a_removal_waits_for_the_meetings_notice():
    board, _ = world(3)
    m = annual(board)
    Meeting.objects.filter(pk=m.pk).update(notice_sent_at=None)
    m.refresh_from_db()
    with pytest.raises(gov.GovernanceError):
        mkvote(board, "director_removal", "Remove director Pat Example", meeting=m)


def test_a_proxy_ballot_says_so_and_the_page_offers_it(client):
    board, _ = world(1)
    a, b = make_member(lots=[LotFactory()]), make_member(lots=[LotFactory()])
    m = annual(board)
    v = mkvote(board, "capital_improvement", "Build a pavilion", meeting=m)
    with system_access("t"):
        lot = Lot.objects.get(pk=_home(a))
    elections.grant_proxy(m, lot=lot, holder=person(b), actor=a)
    client.force_login(b)
    page = client.get(reverse("vote_detail", args=[v.pk])).content.decode()
    assert f"{lot.label} (by proxy)" in page
    cast(v, b, lot=lot.pk)
    with system_access("t"):
        ballot = Ballot.objects.get(vote=v)
    assert ballot.by_proxy and ballot.lot_id == lot.pk
    event = AuditEvent.objects.filter(action="vote.ballot_cast").latest("pk")
    assert event.metadata["by_proxy"] is True
    # The owner's own ballot is refused once the proxy holder voted.
    with pytest.raises(gov.GovernanceError):
        cast(v, a, "Against")


def test_a_stranger_or_a_proxy_for_another_meeting_cannot_vote_for_the_home():
    board, (a, b, c) = world(3)
    m, other = (
        annual(board),
        annual(
            board,
            days=60,
            title="Special meeting",
        ),
    )
    v = mkvote(board, "capital_improvement", "Build a pavilion", meeting=m)
    with system_access("t"):
        lot = Lot.objects.get(pk=_home(a))
    elections.grant_proxy(other, lot=lot, holder=person(b), actor=a)
    for user in (b, c):
        with pytest.raises(gov.GovernanceError):
            cast(v, user, lot=lot.pk)


def test_a_proxy_ends_when_the_home_is_sold():
    board, (a, b) = world(2)
    m = annual(board)
    v = mkvote(board, "capital_improvement", "Build a pavilion", meeting=m)
    with system_access("t"):
        lot = Lot.objects.get(pk=_home(a))
    elections.grant_proxy(m, lot=lot, holder=person(b), actor=a)
    buyer = make_member(mfa=False)
    community.transfer_lot(lot, new_owners=[person(buyer)], actor=SYSTEM)
    with pytest.raises(gov.GovernanceError):
        cast(v, b, lot=lot.pk)


def test_the_page_warns_before_certifying_without_a_quorum(client):
    _board, owners = world(10)
    viewer = make_member(board=True)
    e = _election(viewer, owners[0], owners[1])
    _pick(e, owners[0], owners[0])
    e = _eclose(e)
    client.force_login(viewer)
    page = client.get(reverse("election_detail", args=[e.pk])).content.decode()
    assert 'data-testid="election-no-quorum"' in page and "Would be elected" not in page
    elections.certify(e, actor=viewer)
    page = client.get(reverse("election_detail", args=[e.pk])).content.decode()
    assert 'data-testid="certified-no-quorum"' in page


def test_an_election_waits_for_its_meeting_before_it_is_certified_without_a_quorum():
    board, owners = world(10)
    m = annual(board, days=30)
    e = _election(board, owners[0], owners[1], meeting=m)
    _pick(e, owners[0], owners[0])
    e = _eclose(e)
    with (
        time_machine.travel(m.starts_at - DAY, tick=False),
        pytest.raises(elections.ElectionError, match="after the meeting"),
    ):
        elections.certify(e, actor=board)
    # Homes represented at the meeting count toward the quorum.
    gov.record_attendance(m, person(owners[5]), actor=board)
    with time_machine.travel(m.starts_at + DAY, tick=False):
        out = elections.certify(e, actor=board)
    assert out["rows"][0]["elected"]


def test_the_frozen_rules_cannot_be_changed_in_the_database():
    board, owners = world(10)
    v = mkvote(board, "capital_improvement", "Build a pavilion")
    e = _election(board, owners[0])
    assert v.pass_two_thirds and e.quorum_percent == 20
    for change in (
        lambda: Vote.objects.filter(pk=v.pk).update(pass_two_thirds=False),
        lambda: Election.objects.filter(pk=e.pk).update(quorum_percent=5),
    ):
        with pytest.raises(IntegrityError), transaction.atomic():
            change()
    elections.certify(_eclose(e), actor=board)
    with pytest.raises(IntegrityError), transaction.atomic():
        Election.objects.filter(pk=e.pk).update(quorum_met=True)


def test_an_online_ballot_cast_before_the_paper_one_is_checked_counts_as_printed(pw):
    ballot = pw["ballot"]
    user = make_member(mfa=False)  # a co-owner with a login
    with system_access("t"):
        from community.models import Ownership

        Ownership.objects.create(person=person(user), lot=pw["paper_lot"], start_date=days_ago(400))
    a1, a2 = amendments.amendments(ballot)
    amendments.cast(
        ballot, lot_id=pw["paper_lot"].pk, choices={a1.pk: "against", a2.pk: "against"}, actor=user
    )
    scan = paper.add_mailed(
        ballot,
        reference=pw["ref"].text,
        uploaded=_png(),
        actor=pw["teller"],
        arrived=timezone.now(),
    )
    row = paper.check(
        scan,
        actor=pw["teller"],
        signer_id=pw["paper_person"].pk,
        signer_name="Pat Paper",
        marks=_marks(ballot, "for", "for"),
    )
    assert row.outcome == "kept"
    printed = "If your home votes online before the teller checks its paper ballot"
    words = " ".join(
        text
        for _style, text in paper.ballot_paragraphs(ballot, pw["ref"], pw["paper_lot"])
        if isinstance(text, str)
    )
    assert printed in words


def test_exactly_two_thirds_also_approves_the_special_assessment():
    """The levy asks what the vote itself asked: 8 of 12, although under 67%."""
    from ledger.special_assessments import vote_approval_problem

    board, owners = world(12)
    v = mkvote(board, "capital_improvement", "Build a pavilion for $900.00", meeting=annual(board))
    for i, o in enumerate(owners):
        cast(v, o, "For" if i < 8 else "Against")
    closed = close(v)
    ask = {"title": "Build a pavilion", "total_cents": 90000}
    assert vote_approval_problem(closed, **ask, percent=67) == ""
    assert "below the 68%" in vote_approval_problem(closed, **ask, percent=68)


def test_those_who_attend_are_a_quorum_only_once_the_meeting_was_held(monkeypatch):
    """§ 5309(a)(2) speaks of a meeting's attendance: not of one still to come."""
    board, owners = world(10)
    m = annual(board, days=30)
    e = _election(board, owners[0], owners[1], meeting=m)
    _pick(e, owners[0], owners[0])
    e = _eclose(e)
    monkeypatch.setattr(elections, "_quorum_fallback", lambda _m: {"elect": True})
    assert elections.election_quorum(e)["waiting"]
    Meeting.objects.filter(pk=m.pk).update(status="held")
    e.refresh_from_db()
    assert elections.election_quorum(Election.objects.get(pk=e.pk))["met"]


def test_seven_days_from_the_repeated_hour_of_the_november_clock_change():
    opens = datetime.datetime(2027, 11, 7, 1, 30, tzinfo=ET, fold=1)
    closes = datetime.datetime(2027, 11, 14, 1, 30, tzinfo=ET)
    with time_machine.travel(opens - DAY, tick=False):
        assert window.check_window(opens, closes) == opens
        with pytest.raises(window.WindowError, match="at least 7 days"):
            window.check_window(opens, closes - datetime.timedelta(minutes=1))
