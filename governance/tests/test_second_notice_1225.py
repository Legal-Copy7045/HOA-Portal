"""What the review of #678 and #679 added: a second notice for a vote added after the first,
notices held to 60 days, an election that waits for its meeting, and votes that say who voted."""

import datetime
from zoneinfo import ZoneInfo

import pytest
import time_machine
from django.urls import reverse
from django.utils import timezone

from comms import owner_comms
from core import my_items
from core.scoping import system_access
from governance import amendments, elections, live_chair
from governance import services as gov
from governance.models import MeetingStatus
from governance.tests.helpers import window_kw
from governance.tests.test_amendments import _ballot, _change, _home, _open
from governance.tests.test_amendments import w as amendment_world
from governance.tests.test_live_meeting_090 import _client, w
from governance.tests.test_owner_votes_1225 import (
    _eclose,
    _election,
    _pick,
    annual,
    cast,
    close,
    mkvote,
    person,
    world,
)

pytestmark = pytest.mark.django_db
DAY = datetime.timedelta(days=1)
ET = ZoneInfo("America/New_York")
__all__ = ["amendment_world", "w"]


def _meeting(w, days=30):
    return gov.create_meeting(
        title="Annual meeting",
        kind="annual",
        location="Clubhouse",
        starts_at=timezone.now() + days * DAY,
        agenda="1. Budget for next year",
        actor=w["board"][0],
    )


def _send(w, meeting):
    comm = gov.draft_notice(meeting, actor=w["board"][0])
    owner_comms.approve(comm, actor=w["board"][1])
    meeting.refresh_from_db()
    # Every letter mailed the same day.
    state = owner_comms.status(comm)
    if state.release.mailing_id:
        from comms.models import MailingEvent

        with system_access("t"):
            MailingEvent.objects.create(
                mailing_id=state.release.mailing_id,
                kind="mailed",
                mailed_on=timezone.localdate(),
                recorded_by=w["board"][0],
            )
    return comm


def _removal(w, meeting):
    return gov.create_vote(
        title="Remove director Pat Example",
        kind="formal",
        options=["For", "Against"],
        vote_type="director_removal",
        meeting=meeting,
        actor=w["board"][0],
    )


def _step(w, meeting):
    page = (
        _client(w["board"][0])
        .get(reverse("meeting_detail", args=[meeting.pk]) + "?step=notice")
        .content.decode()
    )
    return page[page.index('id="ws-notice"') : page.index('id="ws-agenda"')]


def test_a_vote_added_after_the_notice_waits_for_a_second_notice(w):
    from community import services as community

    for key in ("vote.quorum_percent", "vote.pass_percent"):
        community.set_rule(key=key, value="20", citation="Bylaws 1", actor=w["board"][0])
    m = _meeting(w)
    _send(w, m)
    first = m.notice_sent_at
    assert "second notice" not in _step(w, m)
    with pytest.raises(gov.GovernanceError, match="already been sent"):
        gov.draft_notice(m, actor=w["board"][0])

    vote = _removal(w, m)
    window = window_kw()
    with pytest.raises(gov.GovernanceError, match="doesn't name it"):
        gov.open_vote(vote, actor=w["board"][0], **window)
    step = _step(w, m)
    assert 'data-testid="notice-unnamed"' in step and "Remove director Pat Example" in step
    assert 'data-testid="step-notice"' in step and "Draft a second notice</button>" in step

    with time_machine.travel(timezone.now() + DAY, tick=False):
        comm = _send(w, m)
        assert "Remove director Pat Example" in comm.body
        assert m.notice_sent_at == first  # the first notice's day stands for the rest
        assert gov.notice_given_at(m) == first
        assert gov.notice_given_at(m, [f"vote:{vote.pk}"]) > first
        step = _step(w, m)
        assert 'data-testid="notice-unnamed"' not in step
        assert 'data-testid="step-notice"' not in step
        assert gov.open_vote(vote, actor=w["board"][0], **window_kw()).status == "open"


def test_a_second_notice_too_late_does_not_open_the_vote(w):
    from community import services as community

    for key in ("vote.quorum_percent", "vote.pass_percent"):
        community.set_rule(key=key, value="20", citation="Bylaws 1", actor=w["board"][0])
    m = _meeting(w)
    _send(w, m)
    vote = _removal(w, m)
    with time_machine.travel(m.starts_at - 8 * DAY, tick=False):
        _send(w, m)
        with pytest.raises(gov.GovernanceError, match="must go out at least 10 days"):
            gov.open_vote(vote, actor=w["board"][0], **window_kw())


def test_a_waiting_notice_that_misses_a_new_vote_is_not_sent(w):
    m = _meeting(w)
    comm = gov.draft_notice(m, actor=w["board"][0])
    _removal(w, m)
    with pytest.raises(owner_comms.CommunicationError, match="draft it again"):
        owner_comms.approve(comm, actor=w["board"][1])
    m.refresh_from_db()
    assert m.notice_sent_at is None


def test_an_owners_notice_waits_for_the_sixtieth_day(w):
    m = _meeting(w, 90)
    comm = gov.draft_notice(m, actor=w["board"][0])
    with pytest.raises(owner_comms.CommunicationError, match="at most 60 days"):
        owner_comms.approve(comm, actor=w["board"][1])
    # An hour later: 60 days back over a clock change can be the evening before.
    with time_machine.travel(m.starts_at - 60 * DAY + DAY / 24, tick=False):
        owner_comms.approve(comm, actor=w["board"][1])
    m.refresh_from_db()
    assert m.notice_sent_at is not None


def test_a_notice_that_went_out_too_early_stays_flagged(w):
    m = _meeting(w, 90)
    type(m).objects.filter(pk=m.pk).update(notice_sent_at=timezone.now())
    with time_machine.travel(m.starts_at - 20 * DAY, tick=False):
        assert "went out more than 60 days before" in _step(w, m)


def test_a_notice_sent_late_on_the_last_day_is_in_time():
    from governance import statute_rules

    board, _ = world(1)
    at = datetime.datetime(2027, 6, 28, 10, tzinfo=ET)
    with time_machine.travel(datetime.datetime(2027, 6, 14, 15, tzinfo=ET), tick=False):
        m = annual(board, title="Annual")
        type(m).objects.filter(pk=m.pk).update(starts_at=at)
        m.refresh_from_db()
        statute_rules.check_amendment_meeting(m, at)
    with time_machine.travel(datetime.datetime(2027, 6, 15, 0, 30, tzinfo=ET), tick=False):
        type(m).objects.filter(pk=m.pk).update(notice_sent_at=timezone.now())
        m.refresh_from_db()
        with pytest.raises(statute_rules.StatuteError):
            statute_rules.check_amendment_meeting(m, at)


@pytest.mark.parametrize("options", [("Reject", "Keep"), ("For", "Against")])
def test_a_budget_the_owners_reject_is_not_called_voted_down(client, options):
    board, owners = world(5)
    v = mkvote(board, "budget_rejection", "Reject the 2027 budget", opts=options)
    for o in owners[:4]:
        cast(v, o, options[0])
    v = close(v)
    outcome = gov.results(v)["outcome"]
    assert outcome["meets_threshold"] and not outcome["voted_down"]
    client.force_login(owners[0])
    page = client.get(reverse("vote_detail", args=[v.pk])).content.decode()
    assert "voted this down" not in page


def test_an_election_waits_until_its_meeting_is_marked_held():
    board, owners = world(10)
    m = annual(board, days=20)
    e = _election(board, owners[0], meeting=m)
    _pick(e, owners[1], owners[0])
    e = _eclose(e)
    with time_machine.travel(m.starts_at + datetime.timedelta(minutes=5), tick=False):
        with pytest.raises(elections.ElectionError, match="no quorum yet"):
            elections.certify(e, actor=board)
        gov.set_meeting_status(m, MeetingStatus.HELD, actor=board)
        e.refresh_from_db()
        assert elections.certify(e, actor=board)["quorum"]["met"] is False


def test_a_proxy_holder_without_a_home_finishes_a_ballot_in_two_visits(amendment_world, client):
    w = amendment_world
    ballot = _ballot(w, _change(), _change(section="4.4", heading="Meetings"))
    first, second = amendments.amendments(ballot)
    holder = w["board"]
    owner = w["owners"][0]
    elections.grant_proxy(ballot.meeting, lot=_lot(owner), holder=person(holder), actor=owner)
    ballot = _open(w, ballot)
    assert any("ballot" in i.url or "amendment" in i.url for i in my_items.items_for(holder))
    home = _home(owner)
    amendments.cast(ballot, lot_id=home, choices={first.pk: "for"}, actor=holder)
    amendments.cast(ballot, lot_id=home, choices={second.pk: "against"}, actor=holder)
    client.force_login(owner)
    page = client.get(amendments.page_url(ballot)).content.decode()
    assert "your proxy holder voted" in page and "you voted" not in page


def _lot(user):
    from community.models import Lot

    with system_access("t"):
        return Lot.objects.get(pk=_home(user))


def test_the_owner_votes_days_are_counted_across_the_autumn_clock_change(monkeypatch):
    monkeypatch.setattr(live_chair, "owner_vote_days", lambda: 7)
    now = datetime.datetime(2026, 10, 28, 19, 30, tzinfo=ET)
    closes = live_chair._owner_vote_closes(now).astimezone(ET)
    assert closes == datetime.datetime(2026, 11, 4, 20, tzinfo=ET)


def test_a_late_budget_rejection_is_refused_before_the_board_votes(w, monkeypatch):
    from governance import live_meeting, statute_rules
    from governance.tests.test_live_meeting_090 import _item, _owner_rules, _post, _running

    _owner_rules()
    monkeypatch.setattr(statute_rules, "rejection_deadline", lambda: timezone.localdate() + 2 * DAY)
    m, c = _running(w)
    item = _item(m, w["board"][0], title="Reject the 2027 budget")
    _post(c[0], m, "item", item=item.pk)
    page = _post(c[0], m, "owner_vote")
    assert live_meeting.open_decision(m) is None, page


def test_a_notice_whose_letters_were_never_sent_is_given_again(w):
    """Closed as not sent, its letters can no longer be marked mailed."""
    from comms.models import MailingEvent

    m = _meeting(w)
    vote = _removal(w, m)
    comm = gov.draft_notice(m, actor=w["board"][0])
    owner_comms.approve(comm, actor=w["board"][1])
    m.refresh_from_db()
    mailing_id = owner_comms.status(comm).release.mailing_id
    assert mailing_id, "the world has owners who get letters"
    assert "notice-letters-waiting" in _step(w, m)
    with system_access("t"):
        MailingEvent.objects.create(
            mailing_id=mailing_id, kind="discarded", recorded_by=w["board"][0]
        )
    step = _step(w, m)
    assert "notice-letters-dropped" in step and "notice-letters-waiting" not in step
    assert "Draft a second notice</button>" in step
    page = _client(w["board"][0]).post(reverse("meeting_action", args=[m.pk, "notice"]))
    assert page.status_code == 302
    second = owner_comms.latest(gov.NOTICE_KIND, m.pk)
    assert second.pk != comm.pk
    assert 'data-testid="step-notice"' not in _step(w, m)  # one waits for its approval
    owner_comms.approve(second, actor=w["board"][1])
    with system_access("t"):
        MailingEvent.objects.create(
            mailing_id=owner_comms.status(second).release.mailing_id,
            kind="mailed",
            mailed_on=timezone.localdate(),
            recorded_by=w["board"][0],
        )
    m.refresh_from_db()
    assert gov.notice_given_at(m, [f"vote:{vote.pk}"]) is not None
    assert not gov.may_notice_again(m)


def test_the_teller_never_votes_for_another_home_by_proxy(amendment_world):
    """They read the home's paper ballot and may refuse it."""
    w = amendment_world
    ballot = _ballot(w, _change())
    (change,) = amendments.amendments(ballot)
    owner, teller = w["owners"][0], w["owners"][3]
    elections.grant_proxy(ballot.meeting, lot=_lot(owner), holder=person(teller), actor=owner)
    ballot = _open(w, ballot)
    offered = amendments.ballot_page(ballot, teller)["lots"]
    assert [lot.pk for lot in offered] == [_home(teller)]
    with pytest.raises(amendments.AmendmentError, match="can't vote by proxy"):
        amendments.cast(ballot, lot_id=_home(owner), choices={change.pk: "for"}, actor=teller)
    amendments.cast(ballot, lot_id=_home(teller), choices={change.pk: "for"}, actor=teller)
    amendments.cast(ballot, lot_id=_home(owner), choices={change.pk: "against"}, actor=owner)


def test_a_notice_drafted_before_the_list_was_kept_is_drafted_again(w, monkeypatch):
    """A draft from before 0.191.0 can't show that it names the vote."""
    m = _meeting(w)
    _removal(w, m)
    subject, body, facts = gov.meeting_notice_wording(m)
    facts.pop("matters")
    monkeypatch.setattr(gov, "meeting_notice_wording", lambda _m: (subject, body, facts))
    comm = gov.draft_notice(m, actor=w["board"][0])
    with pytest.raises(owner_comms.CommunicationError, match="draft it again"):
        owner_comms.approve(comm, actor=w["board"][1])


def test_the_second_notices_unmailed_letters_are_still_asked_for(w):
    from governance import meeting_workspace

    m = _meeting(w)
    _send(w, m)
    _removal(w, m)
    comm = gov.draft_notice(m, actor=w["board"][0])
    owner_comms.approve(comm, actor=w["board"][1])
    m.refresh_from_db()
    rule = meeting_workspace.notice_rule(m)
    waits = bool(owner_comms.status(comm).release.mailing_id)
    assert not rule["unnamed"] and rule["letters_waiting"] is waits
