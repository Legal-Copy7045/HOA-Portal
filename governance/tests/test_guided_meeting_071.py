"""The guided meeting (0.71.0 part C, owner 2026-12-04; D-LIVE).

Start, check in (one fresh passkey or app check covers that member's votes
in that meeting on that browser session, 6 hours at most, until the meeting
ends), the chair moving item by item, amending and opening and closing the
vote, each member voting on their own device and changing it until the
close, recusal, the manager never voting, "present, did not vote",
present by phone with confirm or dispute (a dispute blocks the minutes'
approval), the executive session as a board-only phase, owners watching,
the screen-share window, the draft minutes, append-only records and the
audit."""

from __future__ import annotations

import datetime
import time
from unittest import mock

import pytest
from django.test import Client
from django.urls import reverse
from django.utils import timezone

from audit.models import AuditEvent
from community.models import Role
from community.tests.factories import LotFactory, make_member
from core import fresh_mfa
from core.append_only import AppendOnlyError
from core.scoping import system_access
from governance import agenda, live_meeting
from governance import services as governance
from governance.models import (
    AgendaItem,
    BoardDecisionResult,
    BoardVote,
    LiveBallot,
    Meeting,
    MeetingCheckIn,
    PhoneVoteAnswer,
    PhoneVoteDisputeResolution,
)

pytestmark = pytest.mark.django_db

PRIVATE_TITLE = "Zebra collections matter for 9 Quail Court"
PUBLIC_TITLE = "Repave the pool deck"


@pytest.fixture
def w():
    lots = [LotFactory(street_address=f"{n} Alpha Way") for n in (1, 2, 3)]
    board = [make_member(board=True, lots=[lot]) for lot in lots]
    return {
        "board": board,
        "lots": lots,
        "manager": make_member(roles=[Role.MANAGER]),
        "auditor": make_member(roles=[Role.AUDITOR]),
        "owner": make_member(lots=[LotFactory(street_address="7 Owner Lane")]),
    }


def _meeting(by, *, kind="board", title="Board meeting"):
    m = governance.create_meeting(
        title=title,
        kind=kind,
        location="Clubhouse",
        starts_at=timezone.now() + datetime.timedelta(days=5),
        actor=by,
    )
    Meeting.objects.filter(pk=m.pk).update(starts_at=timezone.now() - datetime.timedelta(minutes=5))
    m.refresh_from_db()
    return m


def _item(meeting, by, *, title=PUBLIC_TITLE, private=False, lot=None):
    item = agenda.add_item(
        title=title,
        kind="other",
        meeting=meeting,
        needs_decision=True,
        motion_text=f"Moved: {title}.",
        private=private,
        private_topic="collections" if private else "",
        actor=by,
    )
    if lot is not None:
        AgendaItem.objects.unscoped("t").filter(pk=item.pk).update(subject_lot=lot)
    return item


def _client(user, *, fresh=True) -> Client:
    c = Client()
    c.force_login(user)
    if fresh:
        session = c.session
        session[fresh_mfa.SESSION_KEY] = [{"method": "mfa", "type": "totp", "at": time.time()}]
        session.save()
    return c


def _post(c, m, action, **data):
    return c.post(reverse("meeting_live_action", args=[m.pk, action]), data)


def _start_with(w, *, present=3, kind="board"):
    """A started meeting with one public item, the first board member in
    the chair and ``present`` members checked in on their own clients."""
    b = w["board"]
    m = _meeting(b[0], kind=kind)
    clients = [_client(u) for u in b]
    assert _post(clients[0], m, "start").status_code == 302
    for c in clients[:present]:
        _post(c, m, "check_in")
    return m, clients


def _take_up(m, chair_client, item):
    _post(chair_client, m, "item", item=item.pk)


def _decision(m):
    return live_meeting.open_decision(m)


def _ballots():
    return LiveBallot.objects.unscoped("test").count()


# --- The whole flow -----------------------------------------------------------------------------


def test_a_meeting_from_start_to_adopted_resolution(w):
    b = w["board"]
    m, c = _start_with(w)
    item = _item(m, b[0])
    assert MeetingCheckIn.objects.unscoped("test").filter(meeting=m, how="device").count() == 3
    assert live_meeting.quorum(m) == {"present": 3, "of": 3, "needed": 2, "met": True}
    _take_up(m, c[0], item)
    _post(c[0], m, "amend", motion="Moved: repave the pool deck for up to $9,000.")
    _post(c[0], m, "open_vote")
    decision = _decision(m)
    assert decision.text == "Moved: repave the pool deck for up to $9,000."
    for client in c:
        _post(client, m, "cast", choice="approve", decision=decision.pk)
    # A member changes their vote until the chair closes it.
    _post(c[2], m, "cast", choice="object", decision=decision.pk)
    assert _ballots() == 4
    rows = {r.name: r.choice for r in live_meeting.live_tally(decision).rows}
    # 0.90.0 (D195): while the vote is open, who voted, never the choices.
    assert sorted(rows.values()) == ["Voted", "Voted", "Voted"]
    latest = live_meeting.latest_ballots(decision).values()
    assert sorted(live_meeting.CHOICES[b.choice] for b in latest) == ["Against", "For", "For"]
    _post(c[0], m, "close_vote")
    result = BoardDecisionResult.objects.get(decision=decision)
    assert (result.outcome, result.approvals, result.objections) == ("adopted", 2, 1)
    assert result.resolution_id
    votes = BoardVote.objects.unscoped("test").filter(decision=decision)
    assert {v.how for v in votes} == {"own"}
    # Changing after the close is refused.
    r = _post(c[2], m, "cast", choice="approve", decision=decision.pk)
    assert r.status_code == 302 and _ballots() == 4
    # Every step is audited; votes are marked as cast under the check-in.
    cast = AuditEvent.objects.filter(action="meeting.vote_cast")
    assert cast.count() == 4
    assert all(e.metadata["under_checkin"] is True for e in cast)
    for name in (
        "meeting.live_started",
        "meeting.checked_in",
        "meeting.live_item",
        "meeting.live_motion_amended",
        "meeting.vote_opened",
        "meeting.vote_closed",
    ):
        assert AuditEvent.objects.filter(action=name).exists(), name
    # End: the meeting is held; the draft minutes carry attendance and votes.
    _post(c[0], m, "end")
    m.refresh_from_db()
    assert m.status == "held"
    draft = agenda.minutes_draft(m)
    assert [a["present"] for a in draft["attendance"]] == [True, True, True]
    voted = [r for r in draft["public"] if r.get("decision")]
    assert voted[0]["decision"]["approvals"] == 2


def test_the_board_page_follows_the_chair(w):
    b = w["board"]
    m, c = _start_with(w)
    item = _item(m, b[0])
    _take_up(m, c[0], item)
    part = c[1].get(reverse("meeting_live", args=[m.pk]) + "?part=1").content.decode()
    # 0.90.0: the member's "Now discussing" card.
    assert "Now discussing" in part and PUBLIC_TITLE in part.split('data-testid="live-current"')[1]
    assert "<html" not in part
    full = c[1].get(reverse("meeting_live", args=[m.pk])).content.decode()
    assert "data-live-url" in full and "live-poll.js" in full


# --- Check-in: fresh check, session binding, expiry ----------------------------------------------


def test_check_in_needs_a_fresh_second_factor(w):
    b = w["board"]
    m = _meeting(b[0])
    chair = _client(b[0])
    _post(chair, m, "start")
    stale = _client(b[1], fresh=False)
    r = _post(stale, m, "check_in")
    assert r.status_code == 302 and "reauthenticate" in r["Location"]
    assert not MeetingCheckIn.objects.unscoped("test").filter(person=b[1].person).exists()


def _age_sign_in(c, hours) -> None:
    session = c.session
    at = time.time() - hours * 3600
    session[fresh_mfa.SESSION_KEY] = [{"method": "mfa", "type": "totp", "at": at}]
    session.save()


def test_check_in_covers_this_browser_session_only(w):
    # D-ONE-AGENDA: the open page is enough with a recent sign-in, but a
    # session without one (another browser, or after signing out) cannot
    # vote until it confirms; one session's check-in never covers another.
    b = w["board"]
    m, c = _start_with(w)
    item = _item(m, b[0])
    _take_up(m, c[0], item)
    _post(c[0], m, "open_vote")
    decision = _decision(m)
    other_device = _client(b[1], fresh=False)  # same login, another session
    _post(other_device, m, "cast", choice="approve", decision=decision.pk)
    assert not LiveBallot.objects.unscoped("test").filter(person=b[1].person).exists()
    # Signing out ends it: signing in again (no recent passkey) needs a confirm.
    c[1].logout()
    c[1].force_login(b[1])
    _post(c[1], m, "cast", choice="approve", decision=decision.pk)
    assert not LiveBallot.objects.unscoped("test").filter(person=b[1].person).exists()
    _age_sign_in(other_device, 0)
    _post(other_device, m, "confirm")
    _post(other_device, m, "cast", choice="approve", decision=decision.pk)
    assert LiveBallot.objects.unscoped("test").filter(person=b[1].person).count() == 1


def test_check_in_lapses_after_six_hours(w):
    b = w["board"]
    m, c = _start_with(w)
    item = _item(m, b[0])
    _take_up(m, c[0], item)
    _post(c[0], m, "open_vote")
    decision = _decision(m)
    later = timezone.now() + datetime.timedelta(hours=6, minutes=1)
    with mock.patch("django.utils.timezone.now", return_value=later):
        _post(c[1], m, "cast", choice="approve", decision=decision.pk)
    assert not LiveBallot.objects.unscoped("test").filter(person=b[1].person).exists()
    _post(c[1], m, "cast", choice="approve", decision=decision.pk)
    assert LiveBallot.objects.unscoped("test").filter(person=b[1].person).count() == 1


def test_check_in_does_not_cover_another_meeting(w):
    b = w["board"]
    m, c = _start_with(w)
    _age_sign_in(c[1], 11)  # checked in to the first meeting; sign-in now old
    other = _meeting(b[0], title="Another meeting")
    _post(c[0], other, "start")
    _post(c[0], other, "check_in")
    _post(c[2], other, "check_in")
    item = _item(other, b[0])
    _take_up(other, c[0], item)
    _post(c[0], other, "open_vote")
    decision = _decision(other)
    # Checked in to the first meeting only.
    _post(c[1], other, "cast", choice="approve", decision=decision.pk)
    assert not LiveBallot.objects.unscoped("test").filter(person=b[1].person).exists()
    # A vote id from the other meeting is not this meeting's open vote.
    _post(c[1], m, "cast", choice="approve", decision=decision.pk)
    assert not LiveBallot.objects.unscoped("test").filter(person=b[1].person).exists()


def test_the_check_in_ends_with_the_meeting(w):
    b = w["board"]
    m, c = _start_with(w)
    _post(c[0], m, "end")
    with pytest.raises(live_meeting.LiveMeetingError):
        live_meeting.take_chair(m, actor=b[1])
    assert live_meeting._my_device_checkin(m, b[1].person, None) is None


# --- Who may vote -------------------------------------------------------------------------------


def test_a_recused_member_cannot_vote(w):
    b = w["board"]
    m, c = _start_with(w)
    item = _item(m, b[1], lot=w["lots"][0])  # the chair's own home
    _take_up(m, c[0], item)
    # The chair cannot open a vote on their own matter: another member takes the chair.
    _post(c[0], m, "open_vote")
    assert _decision(m) is None
    _post(c[1], m, "take_chair")
    _post(c[1], m, "open_vote")
    decision = _decision(m)
    assert decision.excluded == [b[0].person.pk]
    page = c[0].get(reverse("meeting_live", args=[m.pk]) + "?part=1").content.decode()
    assert "You&#x27;re recused" in page or "You're recused" in page
    _post(c[0], m, "cast", choice="approve", decision=decision.pk)
    assert not LiveBallot.objects.unscoped("test").filter(person=b[0].person).exists()
    assert AuditEvent.objects.filter(action="meeting.live_chair_taken").exists()


def test_only_the_chair_runs_the_meeting(w):
    b = w["board"]
    m, c = _start_with(w)
    item = _item(m, b[0])
    _post(c[1], m, "item", item=item.pk)
    assert live_meeting.live_of(m).current_item_id is None
    _post(c[1], m, "end")
    assert live_meeting.live_of(m).ended_at is None


def test_the_manager_reads_but_never_votes_or_checks_in(w):
    b = w["board"]
    m, c = _start_with(w)
    item = _item(m, b[0])
    _take_up(m, c[0], item)
    _post(c[0], m, "open_vote")
    decision = _decision(m)
    mgr = _client(w["manager"])
    assert mgr.get(reverse("meeting_live", args=[m.pk])).status_code == 200
    assert mgr.get(reverse("meeting_present", args=[m.pk])).status_code == 200
    assert _post(mgr, m, "check_in").status_code == 403
    assert _post(mgr, m, "cast", choice="approve", decision=decision.pk).status_code == 403
    assert _post(mgr, m, "close_vote").status_code == 403
    assert _post(mgr, m, "start").status_code == 403
    assert not MeetingCheckIn.objects.unscoped("test").filter(recorded_by=w["manager"]).exists()


@pytest.mark.parametrize("who", ["owner", "auditor"])
def test_owners_and_the_auditor_cannot_open_the_board_pages(w, who):
    m, _c = _start_with(w)
    other = _client(w[who])
    assert other.get(reverse("meeting_live", args=[m.pk])).status_code == 404
    assert other.get(reverse("meeting_present", args=[m.pk])).status_code == 404
    assert _post(other, m, "check_in").status_code == 404
    assert _post(other, m, "end").status_code == 404
    assert live_meeting.live_of(m).ended_at is None


def test_no_quorum_no_vote(w):
    b = w["board"]
    m, c = _start_with(w, present=1)
    item = _item(m, b[0])
    _take_up(m, c[0], item)
    _post(c[0], m, "open_vote")
    assert _decision(m) is None


def test_present_and_not_voting_counts_for_quorum_not_the_result(w):
    b = w["board"]
    m, c = _start_with(w)
    item = _item(m, b[0])
    _take_up(m, c[0], item)
    _post(c[0], m, "open_vote")
    decision = _decision(m)
    _post(c[0], m, "cast", choice="approve", decision=decision.pk)
    _post(c[1], m, "cast", choice="abstain", decision=decision.pk)
    _post(c[0], m, "close_vote")
    result = BoardDecisionResult.objects.get(decision=decision)
    # 1 for out of 2 cast (for + abstain): not a majority of the votes cast.
    assert (result.outcome, result.not_voting, result.absent) == ("failed", 1, 0)
    assert (
        BoardVote.objects.unscoped("test").get(decision=decision, person=b[2].person).choice
        == "novote"
    )


def test_withdrawing_a_vote_counts_nothing(w):
    b = w["board"]
    m, c = _start_with(w)
    item = _item(m, b[0])
    _take_up(m, c[0], item)
    _post(c[0], m, "open_vote")
    decision = _decision(m)
    _post(c[1], m, "cast", choice="approve", decision=decision.pk)
    _post(c[0], m, "withdraw_vote")
    assert BoardDecisionResult.objects.get(decision=decision).outcome == "withdrawn"
    assert not BoardVote.objects.unscoped("test").filter(decision=decision).exists()
    item.refresh_from_db()
    assert item.state == "sent"


# --- Present by phone ---------------------------------------------------------------------------


def _phone_vote_flow(w, choice="approve"):
    b = w["board"]
    m, c = _start_with(w, present=2)
    item = _item(m, b[0])
    _post(c[0], m, "phone_present", person=b[2].person.pk)
    _take_up(m, c[0], item)
    _post(c[0], m, "open_vote")
    decision = _decision(m)
    _post(c[0], m, "cast", choice="approve", decision=decision.pk)
    _post(c[0], m, "phone_vote", person=b[2].person.pk, choice=choice, decision=decision.pk)
    _post(c[0], m, "close_vote")
    vote = BoardVote.objects.unscoped("test").get(decision=decision, person=b[2].person)
    return m, c, decision, vote


def test_the_chair_records_a_phone_vote_and_the_member_confirms(w):
    b = w["board"]
    _m, _c, _d, vote = _phone_vote_flow(w)
    assert (vote.how, vote.recorded_by_id, vote.choice) == ("recorded", b[0].pk, "approve")
    member = _client(b[2])
    page = member.get(reverse("phone_votes")).content.decode()
    assert "Confirm the votes the chair recorded for you" in page
    from core.my_items import items_for

    assert any("Confirm the votes" in i.title for i in items_for(b[2]))
    member.post(reverse("phone_votes"), {"action": "confirm", "vote": vote.pk})
    answer = PhoneVoteAnswer.objects.unscoped("test").get(vote=vote)
    assert answer.confirmed
    assert not live_meeting.phone_votes_to_answer(b[2])
    # Someone else cannot answer for the member.
    with pytest.raises(live_meeting.LiveMeetingError):
        live_meeting.answer_phone_vote(vote.pk, confirmed=True, actor=b[1])
    with pytest.raises(AppendOnlyError):
        answer.save()


def test_a_dispute_keeps_the_result_and_blocks_the_minutes(w):
    b = w["board"]
    m, c, decision, vote = _phone_vote_flow(w)
    before = BoardDecisionResult.objects.get(decision=decision).outcome
    member = _client(b[2])
    member.post(
        reverse("phone_votes"),
        {"action": "dispute", "vote": vote.pk, "note": "I said against."},
    )
    answer = PhoneVoteAnswer.objects.unscoped("test").get(vote=vote)
    assert not answer.confirmed
    assert BoardDecisionResult.objects.get(decision=decision).outcome == before
    from core.my_items import items_for

    assert any("disputed" in i.title for i in items_for(b[1]))
    assert not any("disputed" in i.title for i in items_for(b[2]))
    _post(c[0], m, "end")
    with pytest.raises(governance.GovernanceError, match="disputed"):
        governance.approve_minutes(m, actor=b[1])
    # The disputing member does not settle their own dispute.
    with pytest.raises(live_meeting.LiveMeetingError):
        live_meeting.resolve_dispute(answer.pk, outcome="minutes", actor=b[2])
    _client(b[1]).post(
        reverse("phone_votes"),
        {"action": "resolve", "answer": answer.pk, "outcome": "minutes", "note": "Corrected"},
    )
    assert PhoneVoteDisputeResolution.objects.filter(answer=answer).exists()
    live_meeting.refuse_minutes_with_disputes(m, governance.GovernanceError)  # no longer raises
    assert AuditEvent.objects.filter(action="meeting.phone_vote_disputed").exists()
    assert AuditEvent.objects.filter(action="meeting.phone_dispute_resolved").exists()


def test_never_a_phone_vote_for_a_member_who_is_not_present(w):
    b = w["board"]
    m, c = _start_with(w, present=2)
    item = _item(m, b[0])
    _take_up(m, c[0], item)
    _post(c[0], m, "open_vote")
    decision = _decision(m)
    # b[2] is absent; b[1] is checked in on a device, not by phone.
    for person in (b[2].person, b[1].person):
        _post(c[0], m, "phone_vote", person=person.pk, choice="approve", decision=decision.pk)
    assert not LiveBallot.objects.unscoped("test").filter(how="recorded").exists()
    # A member checked in on their own device is never marked present by phone.
    _post(c[0], m, "phone_present", person=b[1].person.pk)
    assert b[1].person.pk not in live_meeting.phone_ids(m)
    # Only the chair records them.
    _post(c[0], m, "phone_present", person=b[2].person.pk)
    _post(c[1], m, "phone_vote", person=b[2].person.pk, choice="approve", decision=decision.pk)
    assert not LiveBallot.objects.unscoped("test").filter(how="recorded").exists()


# --- Executive session and what others see ------------------------------------------------------


def test_executive_session_is_board_only_for_owners_and_the_screen(w):
    b = w["board"]
    m, c = _start_with(w)
    public = _item(m, b[0])
    private = _item(m, b[0], title=PRIVATE_TITLE, private=True)
    # A private item only in the executive session; a public one only in the open session.
    _post(c[0], m, "item", item=private.pk)
    assert live_meeting.live_of(m).current_item_id is None
    _take_up(m, c[0], public)
    _post(c[0], m, "open_vote")
    for client in c:
        _post(client, m, "cast", choice="approve", decision=_decision(m).pk)
    _post(c[0], m, "close_vote")
    _post(c[0], m, "phase", executive="1")
    _take_up(m, c[0], private)
    _post(c[0], m, "open_vote")
    _post(c[1], m, "cast", choice="approve", decision=_decision(m).pk)
    owner = _client(w["owner"])
    watch = owner.get(reverse("meeting_live_status", args=[m.pk])).content.decode()
    assert agenda.EXECUTIVE_LINE in watch
    assert PRIVATE_TITLE not in watch and "Zebra" not in watch
    assert PUBLIC_TITLE in watch and "Adopted" in watch
    assert "<form" not in watch and "<button" not in watch
    screen = c[1].get(reverse("meeting_present", args=[m.pk])).content.decode()
    assert agenda.EXECUTIVE_LINE in screen
    assert "Zebra" not in screen
    assert 'class="sidebar"' not in screen
    for client in c:
        _post(client, m, "cast", choice="approve", decision=_decision(m).pk)
    _post(c[0], m, "close_vote")
    _post(c[0], m, "phase", executive="0")
    watch = owner.get(reverse("meeting_live_status", args=[m.pk])).content.decode()
    assert "Zebra" not in watch
    page = owner.get(reverse("meeting_detail", args=[m.pk])).content.decode()
    assert "Zebra" not in page and "live-watch" in page


def test_owners_see_now_discussing_by_their_numbering(w):
    b = w["board"]
    m, c = _start_with(w)
    _item(m, b[0], title=PRIVATE_TITLE, private=True)
    public = _item(m, b[0])
    _take_up(m, c[0], public)
    watch = _client(w["owner"]).get(reverse("meeting_live_status", args=[m.pk])).content.decode()
    assert f"Now discussing: item 2: {PUBLIC_TITLE}" in watch  # 1 is Call to order


def test_the_screen_share_window_of_an_executive_session_shows_its_items(w):
    b = w["board"]
    m, c = _start_with(w, kind="executive")
    private = _item(m, b[0], title=PRIVATE_TITLE, private=True)
    _take_up(m, c[0], private)
    _post(c[0], m, "open_vote")
    _post(c[1], m, "cast", choice="object", decision=_decision(m).pk)
    screen = c[0].get(reverse("meeting_present", args=[m.pk]) + "?part=1").content.decode()
    # 0.90.0 (D195): the count while open, never the choices.
    assert PRIVATE_TITLE in screen and "Voting: 1 of 3 voted" in screen and "Against" not in screen
    # Owners cannot open an executive session at all.
    owner = _client(w["owner"])
    assert owner.get(reverse("meeting_live_status", args=[m.pk])).status_code == 404


def test_the_screen_share_window_shows_the_open_vote_as_a_count(w):
    b = w["board"]
    m, c = _start_with(w)
    item = _item(m, b[0])
    _take_up(m, c[0], item)
    _post(c[0], m, "open_vote")
    _post(c[1], m, "cast", choice="object", decision=_decision(m).pk)
    screen = c[0].get(reverse("meeting_present", args=[m.pk]) + "?part=1").content.decode()
    # 0.90.0 (D195): how many have voted, never who chose what while open.
    name = b[1].person.display_name
    assert name not in screen and "Against" not in screen and "Voting: 1 of 3 voted" in screen
    assert "Quorum: 3 present / 2 needed" in screen
    assert "Moved: " + PUBLIC_TITLE in screen
    with system_access("t"):
        lot_label = w["lots"][1].label
    assert lot_label not in screen


# --- Records and audit --------------------------------------------------------------------------


def test_check_ins_and_ballots_are_append_only(w):
    b = w["board"]
    m, c = _start_with(w)
    item = _item(m, b[0])
    _take_up(m, c[0], item)
    _post(c[0], m, "open_vote")
    _post(c[1], m, "cast", choice="approve", decision=_decision(m).pk)
    ballot = LiveBallot.objects.unscoped("test").get()
    checkin = MeetingCheckIn.objects.unscoped("test").first()
    with pytest.raises(AppendOnlyError):
        ballot.delete()
    with pytest.raises(AppendOnlyError):
        checkin.save()
    with pytest.raises(AppendOnlyError):
        LiveBallot.objects.unscoped("test").filter(pk=ballot.pk).update(choice="object")


def test_audit_metadata_is_scalar_and_names_nobody(w):
    b = w["board"]
    m, c = _start_with(w)
    item = _item(m, b[0], title=PRIVATE_TITLE, private=True)
    _post(c[0], m, "phase", executive="1")
    _take_up(m, c[0], item)
    _post(c[0], m, "open_vote")
    _post(c[1], m, "cast", choice="approve", decision=_decision(m).pk)
    _post(c[0], m, "close_vote")
    events = AuditEvent.objects.filter(
        action__in=[
            "meeting.live_started",
            "meeting.checked_in",
            "meeting.live_phase",
            "meeting.live_item",
            "meeting.vote_opened",
            "meeting.vote_cast",
            "meeting.vote_closed",
        ]
    )
    assert events.count() >= 9
    for e in events:
        for value in e.metadata.values():
            assert isinstance(value, int | str | bool | None), (e.action, value)
        text = str(e.metadata)
        assert "Zebra" not in text and b[1].person.display_name not in text
        assert b[1].email not in text
