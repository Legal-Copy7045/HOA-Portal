"""Act 115 of 2022 meeting rules (D-STATUTE-0.95): § 5308(d) pre-election
session, § 5308(e) recordings, § 5306(a)(6)(ii) Bylaws amendment votes and
the § 5309(a)(2) quorum fallback (15 Pa.C.S. § 5756(b))."""

import datetime

import pytest
from django.core.exceptions import PermissionDenied
from django.urls import reverse
from django.utils import timezone

from audit.models import AuditEvent
from community import services as community
from community.models import Person, Role
from community.tests.factories import LotFactory, make_member
from core.append_only import AppendOnlyError
from core.scoping import system_access
from governance import elections, statute_rules
from governance import services as gov
from governance.models import (
    CandidateSession,
    MeetingKind,
    MeetingRecording,
    QuorumAdjournment,
)
from governance.tests.helpers import window_kw

pytestmark = pytest.mark.django_db

DAY = datetime.timedelta(days=1)


def _person(user):
    with system_access("t"):
        return Person.objects.get(user=user)


def _events(name):
    return AuditEvent.objects.filter(action=name).count()


@pytest.fixture
def w():
    board = make_member(board=True, lots=[LotFactory()])
    board2 = make_member(board=True)
    owners = [make_member(lots=[LotFactory()]) for _ in range(4)]
    manager = make_member(roles=[Role.MANAGER])
    meeting = gov.create_meeting(
        title="Annual meeting",
        kind="annual",
        location="Clubhouse",
        starts_at=timezone.now() + 30 * DAY,
        actor=board,
    )
    election = elections.create_election(
        title="2027 election", seats=1, meeting=meeting, actor=board
    )
    return {
        "board": board,
        "board2": board2,
        "owners": owners,
        "manager": manager,
        "meeting": meeting,
        "e": election,
    }


def _stand(w, *users):
    out = []
    for user in users:
        out.append(elections.nominate(w["e"], person=_person(user), actor=user))
    return out


# --- § 5308(d) --------------------------------------------------------------------------


def test_a_contested_election_with_a_request_waits_for_the_session(w):
    a, b = w["owners"][:2]
    cand_a, _cand_b = _stand(w, a, b)  # two candidates, one seat
    statute_rules.request_session(w["e"], cand_a, actor=a)
    assert statute_rules.session_required(w["e"])
    with pytest.raises(elections.ElectionError, match="5308"):
        elections.open_voting(w["e"], actor=w["board"], **window_kw())
    at = timezone.now() + 2 * DAY
    statute_rules.schedule_session(w["e"], starts_at=at, location="Clubhouse", actor=w["board"])
    session = statute_rules.current_session(w["e"])
    assert session.meeting.kind == MeetingKind.SPECIAL
    assert "equal time" in session.meeting.agenda
    # Voting may not open until 7 days after the session.
    with pytest.raises(elections.ElectionError, match="7 days after"):
        elections.open_voting(w["e"], actor=w["board"], **window_kw())
    opens = at + 7 * DAY
    elections.open_voting(w["e"], actor=w["board"], opens_at=opens, closes_at=opens + 8 * DAY)
    assert _events("election.session_requested") == 1
    assert _events("election.session_scheduled") == 1


def test_no_session_is_needed_when_uncontested_or_unasked(w):
    a = w["owners"][0]
    (cand_a,) = _stand(w, a)
    statute_rules.request_session(w["e"], cand_a, actor=a)
    assert not statute_rules.session_required(w["e"])  # one candidate, one seat
    elections.open_voting(w["e"], actor=w["board"], **window_kw())


def test_an_unasked_contested_election_opens_as_before(w):
    a, b = w["owners"][:2]
    _stand(w, a, b)
    elections.open_voting(w["e"], actor=w["board"], **window_kw())


def test_only_the_candidate_or_the_board_records_a_request(w):
    a, b, c = w["owners"][:3]
    cand_a, _ = _stand(w, a, b)
    with pytest.raises(PermissionDenied):
        statute_rules.request_session(w["e"], cand_a, actor=c)
    with pytest.raises(PermissionDenied):
        statute_rules.request_session(w["e"], cand_a, actor=w["manager"])
    statute_rules.request_session(w["e"], cand_a, actor=w["board"])  # a written request
    with pytest.raises(statute_rules.StatuteError, match="already"):
        statute_rules.request_session(w["e"], cand_a, actor=a)


def test_a_withdrawn_candidates_request_lapses(w):
    a, b, c = w["owners"][:3]
    cand_a, _b, _c = _stand(w, a, b, c)
    statute_rules.request_session(w["e"], cand_a, actor=a)
    elections.withdraw_candidate(cand_a, actor=a)
    assert not statute_rules.session_required(w["e"])


def test_a_candidate_on_the_board_does_not_schedule_the_session(w):
    a = w["owners"][0]
    cand_a, _ = _stand(w, a, w["board"])
    statute_rules.request_session(w["e"], cand_a, actor=a)
    with pytest.raises(elections.ElectionError):
        statute_rules.schedule_session(
            w["e"], starts_at=timezone.now() + DAY, location="Clubhouse", actor=w["board"]
        )
    with pytest.raises(PermissionDenied):
        statute_rules.schedule_session(
            w["e"], starts_at=timezone.now() + DAY, location="Clubhouse", actor=w["manager"]
        )
    statute_rules.schedule_session(
        w["e"], starts_at=timezone.now() + DAY, location="Clubhouse", actor=w["board2"]
    )


def test_a_cancelled_session_must_be_rescheduled(w):
    a, b = w["owners"][:2]
    cand_a, _ = _stand(w, a, b)
    statute_rules.request_session(w["e"], cand_a, actor=a)
    statute_rules.schedule_session(
        w["e"], starts_at=timezone.now() + DAY, location="Clubhouse", actor=w["board"]
    )
    session = statute_rules.current_session(w["e"])
    gov.set_meeting_status(session.meeting, "cancelled", actor=w["board"])
    assert statute_rules.current_session(w["e"]) is None
    with pytest.raises(elections.ElectionError, match="Schedule"):
        elections.open_voting(
            w["e"],
            actor=w["board"],
            opens_at=timezone.now() + 9 * DAY,
            closes_at=timezone.now() + 20 * DAY,
        )
    with pytest.raises(AppendOnlyError):
        CandidateSession.objects.first().delete()


def test_election_page_offers_the_request_and_the_schedule(client, w):
    a, b = w["owners"][:2]
    cand_a, _ = _stand(w, a, b)
    client.force_login(a)
    page = client.get(reverse("election_detail", args=[w["e"].pk])).content.decode()
    assert 'data-testid="session-request"' in page
    client.post(
        reverse("election_action", args=[w["e"].pk, "sessionask"]),
        {"candidate": cand_a.pk},
    )
    client.force_login(w["board"])
    page = client.get(reverse("election_detail", args=[w["e"].pk])).content.decode()
    assert 'data-testid="session-needed"' in page
    assert 'data-testid="session-schedule"' in page
    when = timezone.localtime(timezone.now() + 3 * DAY).strftime("%Y-%m-%dT%H:%M")
    client.post(
        reverse("election_action", args=[w["e"].pk, "sessionset"]),
        {"starts_at": when, "location": "Clubhouse"},
    )
    page = client.get(reverse("election_detail", args=[w["e"].pk])).content.decode()
    assert 'data-testid="session-scheduled"' in page
    # Another owner sees the session but no request button.
    client.force_login(w["owners"][2])
    page = client.get(reverse("election_detail", args=[w["e"].pk])).content.decode()
    assert 'data-testid="session-request"' not in page
    assert 'data-testid="session-scheduled"' in page


# --- § 5308(e) --------------------------------------------------------------------------


def _past_meeting(w, kind="annual", days_ago=1):
    return gov.create_meeting(
        title=f"{kind} meeting",
        kind=kind,
        location="Clubhouse",
        starts_at=timezone.now() - days_ago * DAY,
        actor=w["board"],
    )


def test_a_recording_needs_the_announcement_and_stays_six_months(w):
    meeting = _past_meeting(w)
    with pytest.raises(statute_rules.StatuteError, match="announced"):
        statute_rules.add_recording(
            meeting, url="https://video.example/x", announced=False, actor=w["board"]
        )
    with pytest.raises(statute_rules.StatuteError, match="https"):
        statute_rules.add_recording(
            meeting, url="http://video.example/x", announced=True, actor=w["board"]
        )
    row = statute_rules.add_recording(
        meeting, url="https://video.example/x", announced=True, actor=w["board"]
    )
    day = timezone.localtime(meeting.starts_at).date()
    assert row.available_until == statute_rules.add_months(day, 6)
    assert _events("meeting.recording_added") == 1
    with pytest.raises(AppendOnlyError):
        row.delete()
    with pytest.raises(AppendOnlyError):
        MeetingRecording.objects.filter(pk=row.pk).delete()


def test_add_months_clamps_to_the_month_end():
    assert statute_rules.add_months(datetime.date(2027, 8, 31), 6) == datetime.date(2028, 2, 29)
    assert statute_rules.add_months(datetime.date(2027, 3, 15), 6) == datetime.date(2027, 9, 15)


def test_only_owners_meetings_after_they_start_take_a_recording(w):
    board_meeting = _past_meeting(w, kind="board")
    with pytest.raises(statute_rules.StatuteError, match="association"):
        statute_rules.add_recording(
            board_meeting, url="https://video.example/x", announced=True, actor=w["board"]
        )
    with pytest.raises(statute_rules.StatuteError, match="started"):
        statute_rules.add_recording(
            w["meeting"], url="https://video.example/x", announced=True, actor=w["board"]
        )
    with pytest.raises(PermissionDenied):
        statute_rules.add_recording(
            _past_meeting(w), url="https://video.example/x", announced=True, actor=w["owners"][0]
        )


def test_bylaws_that_forbid_recording_turn_it_off(w):
    community.set_rule(
        key="meeting.recordings_allowed",
        value="false",
        citation="Bylaws §2.12 (test)",
        actor=w["board"],
    )
    meeting = _past_meeting(w)
    assert not statute_rules.may_record(meeting)
    with pytest.raises(statute_rules.StatuteError, match="Bylaws"):
        statute_rules.add_recording(
            meeting, url="https://video.example/x", announced=True, actor=w["board"]
        )


def test_owners_see_the_recording_and_only_the_board_adds_one(client, w):
    meeting = _past_meeting(w)
    url = reverse("meeting_recording_add", args=[meeting.pk])
    owner = w["owners"][0]
    client.force_login(owner)
    assert client.post(url, {"url": "https://video.example/x", "announced": "1"}).status_code in (
        403,
        404,
    )
    client.force_login(w["board"])
    page = client.get(reverse("meeting_detail", args=[meeting.pk])).content.decode()
    assert 'data-testid="recording-form"' in page
    client.post(url, {"url": "https://video.example/x", "announced": "1"})
    client.force_login(owner)
    page = client.get(reverse("meeting_detail", args=[meeting.pk])).content.decode()
    assert 'href="https://video.example/x"' in page
    assert 'data-testid="recording-form"' not in page


# --- § 5306(a)(6)(ii) ------------------------------------------------------------------


def _rules(board):
    for key, value in (("vote.quorum_percent", "20"), ("vote.pass_percent", "51")):
        community.set_rule(key=key, value=value, citation="Bylaws §3.1 (test)", actor=board)


def _amendment(w, meeting=None):
    _rules(w["board"])
    return gov.create_vote(
        title="Amend Bylaws §4",
        kind="formal",
        options=["Yes", "No"],
        meeting=meeting or w["meeting"],
        amends_bylaws=True,
        actor=w["board"],
    )


def _noticed(meeting, days_before):
    from governance.models import Meeting

    Meeting.objects.filter(pk=meeting.pk).update(
        notice_sent_at=meeting.starts_at - days_before * DAY
    )
    meeting.refresh_from_db()


def test_an_amendment_vote_needs_a_meeting(w):
    _rules(w["board"])
    with pytest.raises(gov.GovernanceError, match="scheduled owners' meeting"):
        gov.create_vote(
            title="Amend",
            kind="formal",
            options=["Yes", "No"],
            amends_bylaws=True,
            actor=w["board"],
        )


def test_an_amendment_vote_opens_only_with_notice_reviewer_and_closing_by_the_start(w):
    vote = _amendment(w)
    start = w["meeting"].starts_at
    opens, closes = timezone.now(), start
    with pytest.raises(gov.GovernanceError, match="14 days"):
        gov.open_vote(vote, opens_at=opens, closes_at=closes, actor=w["board"])
    _noticed(w["meeting"], 13)
    vote.refresh_from_db()
    with pytest.raises(gov.GovernanceError, match="14 days"):
        gov.open_vote(vote, opens_at=opens, closes_at=closes, actor=w["board"])
    _noticed(w["meeting"], 14)
    vote.refresh_from_db()
    with pytest.raises(gov.GovernanceError, match="start of the meeting"):
        gov.open_vote(vote, opens_at=opens, closes_at=start + DAY, actor=w["board"])
    with pytest.raises(gov.GovernanceError, match="reviewer"):
        gov.open_vote(vote, opens_at=opens, closes_at=closes, actor=w["board"])
    statute_rules.name_reviewer(vote, person=_person(w["owners"][3]), actor=w["board"])
    gov.open_vote(vote, opens_at=opens, closes_at=closes, actor=w["board"])
    assert _events("vote.reviewer_named") == 1


def test_the_reviewer_is_not_on_the_board_nor_the_manager(w):
    vote = _amendment(w)
    with pytest.raises(statute_rules.StatuteError, match="board member"):
        statute_rules.name_reviewer(vote, person=_person(w["board2"]), actor=w["board"])
    with pytest.raises(statute_rules.StatuteError, match="manager"):
        statute_rules.name_reviewer(vote, person=_person(w["manager"]), actor=w["board"])
    with pytest.raises(PermissionDenied):
        statute_rules.name_reviewer(vote, person=_person(w["owners"][1]), actor=w["owners"][0])
    choices = {row["pk"] for row in statute_rules.reviewer_choices()}
    assert _person(w["owners"][1]).pk in choices
    assert _person(w["board2"]).pk not in choices


def test_an_ordinary_vote_is_unchanged(w):
    _rules(w["board"])
    vote = gov.create_vote(
        title="Pool hours", kind="formal", options=["Yes", "No"], actor=w["board"]
    )
    gov.open_vote(vote, actor=w["board"], **window_kw())
    with pytest.raises(statute_rules.StatuteError):
        statute_rules.name_reviewer(vote, person=_person(w["owners"][1]), actor=w["board"])


def _closed_and_held(vote):
    """Voting has closed and the owners' meeting took place (D-AMEND-MEETING-HELD)."""
    from governance.models import Meeting, Vote

    Vote.objects.filter(pk=vote.pk).update(closes_at=timezone.now() - DAY)
    Meeting.objects.filter(pk=vote.meeting_id).update(status="held")
    vote.refresh_from_db()


def test_the_vote_page_offers_no_certificate_before_the_owners_meeting(w):
    from governance.models import Vote

    vote = _amendment(w)
    reviewer = w["owners"][3]
    statute_rules.name_reviewer(vote, person=_person(reviewer), actor=w["board"])
    Vote.objects.filter(pk=vote.pk).update(closes_at=timezone.now() - DAY)
    vote.refresh_from_db()
    context = statute_rules.amendment_context(vote, reviewer)["amendment"]
    assert not context["certify"] and "has started" in context["meeting_problem"]
    with pytest.raises(statute_rules.StatuteError, match="has started"):
        statute_rules.certify_absentee(vote, absentee_ballots=3, actor=reviewer)
    _closed_and_held(vote)
    context = statute_rules.amendment_context(vote, reviewer)["amendment"]
    assert context["certify"] and context["meeting_problem"] == ""


def test_the_reviewer_certifies_the_absentee_count_once(w):
    vote = _amendment(w)
    reviewer = w["owners"][3]
    statute_rules.name_reviewer(vote, person=_person(reviewer), actor=w["board"])
    with pytest.raises(statute_rules.StatuteError, match="after online voting closes"):
        statute_rules.certify_absentee(vote, absentee_ballots=3, actor=reviewer)
    _closed_and_held(vote)
    with pytest.raises(PermissionDenied):
        statute_rules.certify_absentee(vote, absentee_ballots=3, actor=w["owners"][0])
    cert = statute_rules.certify_absentee(vote, absentee_ballots=3, actor=reviewer)
    assert not cert.on_paper
    with pytest.raises(statute_rules.StatuteError, match="already"):
        statute_rules.certify_absentee(vote, absentee_ballots=4, actor=w["board"])
    assert _events("vote.absentee_certified") == 1


def test_the_board_records_a_paper_certificate(w):
    vote = _amendment(w)
    reviewer = _person(w["owners"][3])
    statute_rules.name_reviewer(vote, person=reviewer, actor=w["board"])
    _closed_and_held(vote)
    # 0.95.0 review EXP-003: a reviewer with a login certifies themselves.
    with pytest.raises(statute_rules.StatuteError, match="themselves"):
        statute_rules.certify_absentee(vote, absentee_ballots=2, actor=w["board"])
    login = reviewer.user
    login.is_active = False
    login.save(update_fields=["is_active"])
    cert = statute_rules.certify_absentee(vote, absentee_ballots=2, actor=w["board"])
    assert cert.on_paper


def test_the_extension_cannot_pass_the_meeting_start(w):
    from governance import window

    vote = _amendment(w)
    _noticed(w["meeting"], 20)
    vote.refresh_from_db()
    statute_rules.name_reviewer(vote, person=_person(w["owners"][3]), actor=w["board"])
    start = w["meeting"].starts_at
    gov.open_vote(vote, opens_at=timezone.now(), closes_at=start - 2 * DAY, actor=w["board"])
    vote.refresh_from_db()
    with pytest.raises(window.WindowError, match="start of the meeting"):
        window.extend(vote, closes_at=start + DAY, reason="More time", actor=w["board"])
    window.extend(vote, closes_at=start, reason="More time", actor=w["board"])


# --- § 5309(a)(2) -----------------------------------------------------------------------


def _owners_meeting(w, days):
    return gov.create_meeting(
        title=f"Annual meeting ({days})",
        kind="annual",
        location="Clubhouse",
        starts_at=timezone.now() + days * DAY,
        agenda="1. Budget for next year",
        actor=w["board"],
    )


def test_two_failed_meetings_open_the_fallback(w):
    first = _past_meeting(w, days_ago=20)
    second = _past_meeting(w, days_ago=2)
    third = _owners_meeting(w, 5)
    statute_rules.record_no_quorum(first, to_meeting=second, actor=w["board"])
    assert not statute_rules.fallback(second)["applies"]
    row = statute_rules.record_no_quorum(second, to_meeting=third, actor=w["board"])
    assert row.notice_states_fallback  # 25 days since the first, notice not sent yet
    fb = statute_rules.fallback(third)
    # The notice "says so" only once it has gone out (0.95.0 review BUG-001).
    assert fb["applies"] and fb["elect"] and not fb["notice"]
    assert fb["failures"] == 2
    _subject, body, _facts = gov.meeting_notice_wording(third)
    assert "§ 5756(b)(2)" in body
    _noticed(third, 10)
    assert statute_rules.fallback(third)["notice"]
    assert _events("meeting.adjourned_no_quorum") == 2
    with pytest.raises(AppendOnlyError):
        QuorumAdjournment.objects.first().delete()


def test_short_adjournments_allow_only_the_election_quorum(w):
    first = _past_meeting(w, days_ago=3)
    second = _past_meeting(w, days_ago=1)
    third = _owners_meeting(w, 5)
    statute_rules.record_no_quorum(first, to_meeting=second, actor=w["board"])
    row = statute_rules.record_no_quorum(second, to_meeting=third, actor=w["board"])
    assert not row.notice_states_fallback  # 8 days in all
    fb = statute_rules.fallback(third)
    assert fb["elect"] and not fb["notice"]
    _subject, body, _facts = gov.meeting_notice_wording(third)
    assert "5756" not in body


def test_documents_that_say_otherwise_turn_the_fallback_off(w):
    community.set_rule(
        key="meeting.quorum_fallback",
        value="false",
        citation="Bylaws §2.8 (test)",
        actor=w["board"],
    )
    first = _past_meeting(w, days_ago=20)
    second = _past_meeting(w, days_ago=2)
    third = _owners_meeting(w, 5)
    statute_rules.record_no_quorum(first, to_meeting=second, actor=w["board"])
    statute_rules.record_no_quorum(second, to_meeting=third, actor=w["board"])
    assert not statute_rules.fallback(third)["applies"]


def test_recording_no_quorum_is_the_boards_and_checked(w):
    first = _past_meeting(w, days_ago=2)
    later = _owners_meeting(w, 5)
    with pytest.raises(PermissionDenied):
        statute_rules.record_no_quorum(first, to_meeting=later, actor=w["owners"][0])
    with pytest.raises(statute_rules.StatuteError, match="started"):
        statute_rules.record_no_quorum(later, to_meeting=first, actor=w["board"])
    with pytest.raises(statute_rules.StatuteError, match="later"):
        statute_rules.record_no_quorum(
            first, to_meeting=_past_meeting(w, days_ago=5), actor=w["board"]
        )
    with pytest.raises(statute_rules.StatuteError, match="owners' meetings"):
        statute_rules.record_no_quorum(
            _past_meeting(w, kind="board"), to_meeting=later, actor=w["board"]
        )
    statute_rules.record_no_quorum(first, to_meeting=later, actor=w["board"])
    with pytest.raises(statute_rules.StatuteError, match="already"):
        statute_rules.record_no_quorum(first, to_meeting=later, actor=w["board"])


def test_the_reviewer_must_still_be_independent_and_an_offered_owner(w):
    """0.95.0 review SEC-001/EXP-002/EXP-004: only an owner the page offers is
    named, and a reviewer who has since joined the board can't certify."""
    from governance.models import Vote

    vote = _amendment(w)
    outsider = make_member()  # no home: not a current owner
    with pytest.raises(statute_rules.StatuteError, match="current owner"):
        statute_rules.name_reviewer(vote, person=_person(outsider), actor=w["board"])
    reviewer = w["owners"][3]
    statute_rules.name_reviewer(vote, person=_person(reviewer), actor=w["board"])
    Vote.objects.filter(pk=vote.pk).update(closes_at=timezone.now() - DAY)
    vote.refresh_from_db()
    community.grant_role(person=_person(reviewer), role=Role.MANAGER, actor=w["board"])
    with pytest.raises(statute_rules.StatuteError, match="manager"):
        statute_rules.certify_absentee(vote, absentee_ballots=1, actor=reviewer)


def test_only_the_board_records_no_quorum_and_never_for_a_cancelled_meeting(w):
    """0.95.0 review EXP-001, BUG-004."""
    first = _past_meeting(w, days_ago=2)
    later = _owners_meeting(w, 5)
    with pytest.raises(PermissionDenied):
        statute_rules.record_no_quorum(first, to_meeting=later, actor=w["manager"])
    gov.set_meeting_status(first, "cancelled", actor=w["board"])
    with pytest.raises(statute_rules.StatuteError, match="canceled"):
        statute_rules.record_no_quorum(first, to_meeting=later, actor=w["board"])


def test_a_drafted_notice_is_never_promised_the_fallback_sentence(w):
    """0.95.0 review BUG-001: the notice keeps the words it was drafted with."""
    first = _past_meeting(w, days_ago=20)
    second = _past_meeting(w, days_ago=2)
    third = _owners_meeting(w, 5)
    statute_rules.record_no_quorum(first, to_meeting=second, actor=w["board"])
    gov.draft_notice(third, actor=w["board"])
    row = statute_rules.record_no_quorum(second, to_meeting=third, actor=w["board"])
    assert not row.notice_states_fallback
    assert not statute_rules.fallback(third)["notice"]


def test_the_session_and_an_open_amendment_vote_hold_their_meetings(w):
    """0.95.0 review BUG-002, BUG-005: a candidate doesn't cancel the session,
    nor anyone once voting is set; a meeting with an open Bylaws amendment
    vote isn't cancelled under it."""
    a, b = w["owners"][:2]
    cand_a, _ = _stand(w, a, b)
    statute_rules.request_session(w["e"], cand_a, actor=a)
    at = timezone.now() + DAY
    statute_rules.schedule_session(w["e"], starts_at=at, location="Clubhouse", actor=w["board"])
    session = statute_rules.current_session(w["e"])
    opens = at + 7 * DAY
    elections.open_voting(w["e"], actor=w["board"], opens_at=opens, closes_at=opens + 8 * DAY)
    with pytest.raises(gov.GovernanceError, match="Voting is already set"):
        gov.set_meeting_status(session.meeting, "cancelled", actor=w["board"])
    vote = _amendment(w)
    meeting = w["meeting"]
    _noticed(meeting, 20)
    statute_rules.name_reviewer(vote, person=_person(w["owners"][3]), actor=w["board"])
    gov.open_vote(
        vote, opens_at=timezone.now(), closes_at=meeting.starts_at - DAY, actor=w["board"]
    )
    with pytest.raises(gov.GovernanceError, match="only at this meeting"):
        gov.set_meeting_status(meeting, "cancelled", actor=w["board"])
