"""D-ELECTION-MOVES: an election and its proxies follow their owners' meeting to a new date."""

import datetime

import pytest
import time_machine
from django.core.exceptions import PermissionDenied
from django.urls import reverse
from django.utils import timezone

from audit.models import AuditEvent
from community.models import BoardSeatNomination
from community.tests.factories import LotFactory, make_member
from core import my_items
from core.scoping import system_access
from governance import elections, statute_rules
from governance import services as gov
from governance.models import MeetingStatus, Proxy
from governance.tests.helpers import window_kw
from governance.tests.test_owner_votes_1225 import _eclose, _home, _pick, annual, person, rules

pytestmark = pytest.mark.django_db
DAY = datetime.timedelta(days=1)
HOUR = datetime.timedelta(hours=1)


@pytest.fixture
def w():
    board = make_member(board=True, mfa=True)
    owners = [make_member(lots=[LotFactory()], mfa=True) for _ in range(10)]
    rules(board)
    first = annual(board, days=30)
    e = elections.create_election(title="2027 board", seats=1, meeting=first, actor=board)
    elections.nominate(e, person=person(owners[0]), actor=owners[0])
    return {"board": board, "owners": owners, "first": first, "e": e}


def _proxy(meeting, giver, holder):
    from community.models import Lot

    with system_access("t"):
        lot = Lot.objects.get(pk=_home(giver))
    return elections.grant_proxy(meeting, lot=lot, holder=person(holder), actor=giver)


def _live(meeting):
    with system_access("t"):
        return list(Proxy.objects.filter(meeting=meeting, revoked_at__isnull=True))


def _cancel(w):
    gov.set_meeting_status(w["first"], MeetingStatus.CANCELLED, actor=w["board"])


def test_the_election_its_ballots_and_proxies_come_to_the_new_meeting(w):
    board, owners, first = w["board"], w["owners"], w["first"]
    e = elections.open_voting(w["e"], actor=board, **window_kw())
    _pick(e, owners[0], owners[0])  # 1 of 10 homes; the quorum is 2
    given = _proxy(first, owners[1], owners[3])
    _cancel(w)
    e = _eclose(e)
    q = elections.election_quorum(e)
    assert q["waiting"] and not q["met"]
    with pytest.raises(elections.ElectionError, match="Move the election"):
        elections.certify(e, actor=board)
    second = annual(board, days=37, title="Annual meeting (new date)")
    e = elections.move_to_meeting(e, second, actor=board)
    assert e.meeting_id == second.pk
    carried = _live(second)
    assert [(p.lot_id, p.holder_id, p.created_at) for p in carried] == [
        (given.lot_id, given.holder_id, given.created_at)
    ]
    event = AuditEvent.objects.get(action="election.moved")
    assert event.metadata["proxies"] == 1 and event.metadata["from_meeting_id"] == first.pk
    with time_machine.travel(second.starts_at + HOUR, tick=False):
        gov.record_attendance(second, person(owners[3]), actor=board)
        q = elections.election_quorum(e)
        assert q["met"] and q["homes"] == 3  # the ballot, the one in the room, the proxy
        gov.set_meeting_status(second, MeetingStatus.HELD, actor=board)
        out = elections.certify(e, actor=board)
    assert [r["elected"] for r in out["rows"]] == [True]
    with system_access("t"):
        assert BoardSeatNomination.objects.exists() or person(owners[0]).board_seats.exists()


def test_who_may_move_it_and_where(w):
    board, owners, e = w["board"], w["owners"], w["e"]
    second = annual(board, days=37)
    with pytest.raises(elections.ElectionError, match="only when its own meeting was canceled"):
        elections.move_to_meeting(e, second, actor=board)
    _cancel(w)
    with pytest.raises(PermissionDenied):
        elections.move_to_meeting(e, second, actor=owners[0])
    ordinary = gov.create_meeting(
        title="Board meeting",
        kind="board",
        location="Township hall",
        starts_at=timezone.now() + 40 * DAY,
        actor=board,
    )
    off = annual(board, days=50)
    gov.set_meeting_status(off, MeetingStatus.CANCELLED, actor=board)
    for wrong in (ordinary, off, w["first"]):
        with pytest.raises(elections.ElectionError, match="Choose a coming owners' meeting"):
            elections.move_to_meeting(e, wrong, actor=board)
    # A board member who stands leaves it to one who doesn't.
    standing = make_member(board=True, lots=[LotFactory()], mfa=True)
    elections.nominate(e, person=person(standing), actor=standing)
    assert not any("Choose the new meeting" in i.title for i in my_items.items_for(standing))
    with pytest.raises(elections.ElectionError, match="another board member"):
        elections.move_to_meeting(e, second, actor=standing)
    assert elections.move_to_meeting(e, second, actor=board).meeting_id == second.pk


def test_not_to_the_candidates_session_and_after_nominations_close(w):
    board, owners = w["board"], w["owners"]
    e = elections.create_election(
        title="Second election",
        seats=1,
        meeting=w["first"],
        nominations_close_at=timezone.now() + 20 * DAY,
        actor=board,
    )
    c = elections.nominate(e, person=person(owners[4]), actor=owners[4])
    statute_rules.request_session(e, c, actor=owners[4])
    statute_rules.schedule_session(
        e, starts_at=timezone.now() + 25 * DAY, location="Township hall", actor=board
    )
    early = annual(board, days=15, title="Too early")
    later = annual(board, days=40, title="Later")
    _cancel(w)
    e.refresh_from_db()
    assert elections.new_meeting_choices(e) == [later]
    assert early not in elections.new_meeting_choices(e)


def test_a_home_that_gave_or_took_back_a_proxy_for_the_new_meeting_keeps_that(w):
    board, owners, first = w["board"], w["owners"], w["first"]
    second = annual(board, days=37)
    for o in owners[1:4]:
        _proxy(first, o, owners[5])
    _proxy(second, owners[1], owners[6])
    elections.revoke_proxy(_proxy(second, owners[2], owners[6]), actor=owners[2])
    _cancel(w)
    elections.move_to_meeting(w["e"], second, actor=board)
    assert {(p.lot_id, p.holder_id) for p in _live(second)} == {
        (_home(owners[1]), person(owners[6]).pk),
        (_home(owners[3]), person(owners[5]).pk),
    }


def test_taking_a_proxy_back_at_either_meeting_ends_both(w):
    board, owners, first = w["board"], w["owners"], w["first"]
    old = _proxy(first, owners[1], owners[3])
    other = _proxy(first, owners[2], owners[3])
    second = annual(board, days=37)
    _cancel(w)
    elections.move_to_meeting(w["e"], second, actor=board)
    elections.revoke_proxy(old, actor=owners[1])
    assert [p.lot_id for p in _live(second)] == [other.lot_id]
    copy = _live(second)[0]
    with pytest.raises(PermissionDenied):
        elections.revoke_proxy(copy, actor=owners[1])
    elections.revoke_proxy(copy, actor=owners[2])
    assert not _live(first) and not _live(second)


def test_an_adjourned_meeting_takes_its_election_and_proxies_along(w):
    board, owners, first, e = w["board"], w["owners"], w["first"], w["e"]
    _proxy(first, owners[1], owners[3])
    second = annual(board, days=50)
    with time_machine.travel(first.starts_at + HOUR, tick=False):
        statute_rules.record_no_quorum(first, to_meeting=second, actor=board)
    e.refresh_from_db()
    assert e.meeting_id == second.pk and len(_live(second)) == 1


def test_an_adjournment_leaves_an_election_that_has_its_quorum(w):
    """Ballots cast online give the election a quorum the room doesn't have."""
    board, owners, first = w["board"], w["owners"], w["first"]
    e = elections.open_voting(w["e"], actor=board, **window_kw())
    for o in owners[:2]:
        _pick(e, o, owners[0])
    e = _eclose(e)
    second = annual(board, days=50)
    with time_machine.travel(first.starts_at + HOUR, tick=False):
        statute_rules.record_no_quorum(first, to_meeting=second, actor=board)
        e.refresh_from_db()
        assert e.meeting_id == first.pk
        assert elections.certify(e, actor=board)["quorum"]["met"]


def test_a_candidate_leaves_the_adjournment_and_a_session_is_no_target(w):
    board, first, e = w["board"], w["first"], w["e"]
    standing = make_member(board=True, lots=[LotFactory()], mfa=True)
    c = elections.nominate(e, person=person(standing), actor=standing)
    statute_rules.request_session(e, c, actor=standing)
    session = statute_rules.schedule_session(
        e, starts_at=timezone.now() + 40 * DAY, location="Township hall", actor=board
    )
    second = annual(board, days=50)
    with time_machine.travel(first.starts_at + HOUR, tick=False):
        with pytest.raises(statute_rules.StatuteError, match="another board member"):
            statute_rules.record_no_quorum(first, to_meeting=second, actor=standing)
        with pytest.raises(statute_rules.StatuteError, match="meet-the-candidates"):
            statute_rules.record_no_quorum(first, to_meeting=session.meeting, actor=board)
    e.refresh_from_db()
    assert e.meeting_id == first.pk


def test_a_meeting_moved_to_an_earlier_day_still_names_the_proxies(w):
    _proxy(w["first"], w["owners"][1], w["owners"][3])
    sooner = annual(w["board"], days=20)
    _cancel(w)
    elections.move_to_meeting(w["e"], sooner, actor=w["board"])
    assert elections.proxies_carried_from(sooner) == w["first"]
    assert elections.proxies_carried_from(w["first"]) is None


def test_a_certified_election_stays_with_its_meeting(w):
    board, owners = w["board"], w["owners"]
    e = elections.open_voting(w["e"], actor=board, **window_kw())
    for o in owners[:3]:
        _pick(e, o, owners[0])
    _cancel(w)
    e = _eclose(e)
    assert not elections.called_off(e)  # the ballots alone are a quorum
    elections.certify(e, actor=board)
    second = annual(board, days=37)
    with pytest.raises(elections.ElectionError, match="certified"):
        elections.move_to_meeting(e, second, actor=board)
    assert not any("Choose the new meeting" in i.title for i in my_items.items_for(board))


def test_the_new_meetings_notice_names_the_election_and_the_proxies(w):
    _proxy(w["first"], w["owners"][1], w["owners"][3])
    second = annual(w["board"], days=37)
    assert "A proxy given for" not in gov.meeting_notice_wording(second)[1]
    _cancel(w)
    elections.move_to_meeting(w["e"], second, actor=w["board"])
    body = gov.meeting_notice_wording(second)[1]
    assert "Election of the board: 2027 board" in body
    assert "A proxy given for the Annual meeting of" in body


def test_pages_cancel_then_move(w, client):
    board, owners, e = w["board"], w["owners"], w["e"]
    url = reverse("election_detail", args=[e.pk])
    _proxy(w["first"], owners[1], owners[3])
    client.force_login(board)
    r = client.post(reverse("meeting_action", args=[w["first"].pk, "cancelled"]), follow=True)
    assert "move the election to it" in r.content.decode()
    assert any("Choose the new meeting" in i.title for i in my_items.items_for(board))
    assert "Schedule the new owners" in client.get(url).content.decode()
    second = annual(board, days=37, title="Annual meeting (new date)")
    page = client.get(url).content.decode()
    assert "Move the election" in page and "Annual meeting (new date)" in page
    client.force_login(owners[1])
    page = client.get(url).content.decode()
    assert "was canceled" in page and "Move the election" not in page
    move = reverse("election_action", args=[e.pk, "move"])
    assert client.post(move, {"meeting": second.pk}).status_code == 403
    client.force_login(board)
    assert client.post(move, {"meeting": "x"}).status_code == 404
    client.post(move, {"meeting": second.pk})
    e.refresh_from_db()
    assert e.meeting_id == second.pk
    assert not any("Choose the new meeting" in i.title for i in my_items.items_for(board))
    client.force_login(owners[1])
    page = client.get(reverse("meeting_detail", args=[second.pk])).content.decode()
    assert 'data-testid="proxies-carried"' in page
