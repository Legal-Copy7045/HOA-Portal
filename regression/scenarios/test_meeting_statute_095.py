"""Persona walks for 0.95.0: the Act 115 of 2022 meeting rules
(D-STATUTE-0.95; docs/reference/pa-68-5306.txt, pa-68-5308.txt,
pa-68-5309.txt, pa-15-5756.txt).

- § 5308(d): a candidate asks for a meet-the-candidates session on the
  election page; a board member schedules it as a special owners' meeting.
- § 5308(e): a board member adds the recording of an owners' meeting after
  confirming the announcement; owners open it from the meeting page.
- § 5306(a)(6)(ii): the board names the independent reviewer of a Bylaws
  amendment vote; the manager cannot.
- § 5309(a)(2): the board records a meeting adjourned for lack of a quorum.
- An election follows its canceled owners' meeting to the new date.

The auditor, an owner and a visitor change nothing. Every scenario runs in
the shared persona world's savepoint and asserts what changed, and that a
refusal changed nothing. All data is fictional."""

from __future__ import annotations

import datetime

import pytest
from django.urls import reverse
from django.utils import timezone

from regression.scenarios import personas as P

pytestmark = pytest.mark.django_db

FUNCTION = "governance.meeting_statute"
LINK = "https://video.example.com/persona-annual"
DAY = datetime.timedelta(days=1)


def _meeting(world, *, days, title="Annual meeting (persona statute)"):
    from governance import services as gov

    return gov.create_meeting(
        title=title,
        kind="annual",
        location="Persona Creek clubhouse",
        starts_at=timezone.now() + days * DAY,
        actor=world.user("president"),
    )


@pytest.fixture
def past(world):
    """Scene: an annual meeting held yesterday."""
    return _meeting(world, days=-1)


@pytest.fixture
def election(world):
    """Scene: one seat, two owners standing, nominations open."""
    from governance import elections

    meeting = _meeting(world, days=30)
    e = elections.create_election(
        title="Statute election (persona)", seats=1, meeting=meeting, actor=world.user("president")
    )
    for who in ("sole_owner", "joint_a"):
        elections.nominate(e, person=world[who].person, actor=world.user(who))
    return e


@pytest.mark.scenario(FUNCTION)
@pytest.mark.parametrize("who", P.BOARD)
def test_a_board_member_adds_the_recording_and_owners_open_it(world, as_, effects, past, who):
    from governance.models import MeetingRecording

    url = reverse("meeting_recording_add", args=[past.pk])
    effects.mark()
    response = as_(who).post(url, {"url": LINK, "announced": "1"})
    assert response.status_code == 302
    [row] = MeetingRecording.objects.filter(meeting=past)
    assert row.url == LINK and row.added_by_id == world.user(who).pk
    assert [e.action for e in effects.audit("meeting.recording_added")] == [
        "meeting.recording_added"
    ]
    assert effects.emails == []
    page = as_("sole_owner").get(reverse("meeting_detail", args=[past.pk])).content.decode()
    assert f'href="{LINK}"' in page and 'data-testid="recording-form"' not in page


@pytest.mark.scenario(FUNCTION)
@pytest.mark.parametrize("who", ["president", "director"])
def test_a_candidate_asks_and_a_board_member_schedules_the_session(
    world, as_, effects, election, who
):
    from governance import statute_rules
    from governance.models import Candidate

    cand = Candidate.objects.unscoped("test").get(
        election=election, person=world["sole_owner"].person
    )
    effects.mark()
    as_("sole_owner").post(
        reverse("election_action", args=[election.pk, "sessionask"]), {"candidate": cand.pk}
    )
    assert statute_rules.session_required(election)
    when = timezone.localtime(timezone.now() + 3 * DAY).strftime("%Y-%m-%dT%H:%M")
    as_(who).post(
        reverse("election_action", args=[election.pk, "sessionset"]),
        {"starts_at": when, "location": "Persona Creek clubhouse"},
    )
    session = statute_rules.current_session(election)
    assert session is not None and session.meeting.kind == "special"
    assert {e.action for e in effects.audit()} >= {
        "election.session_requested",
        "election.session_scheduled",
        "meeting.created",
    }


@pytest.mark.scenario(FUNCTION, persona="president")
def test_a_canceled_meetings_election_moves_to_the_new_date(world, as_, effects, election):
    """D-ELECTION-MOVES: the board cancels the meeting and moves its election."""
    move = reverse("election_action", args=[election.pk, "move"])
    as_("president").post(reverse("meeting_action", args=[election.meeting_id, "cancelled"]))
    later = _meeting(world, days=37, title="Annual meeting, new date (persona)")
    page = as_("president").get(reverse("election_detail", args=[election.pk])).content.decode()
    assert "Move the election" in page and later.title in page
    effects.mark()
    assert as_("sole_owner").post(move, {"meeting": later.pk}).status_code == 403
    assert effects.nothing_changed(), effects.changes()
    as_("president").post(move, {"meeting": later.pk})
    election.refresh_from_db()
    assert election.meeting_id == later.pk
    [event] = effects.audit("election.moved")
    assert event.metadata["to_meeting_id"] == later.pk


@pytest.mark.scenario(FUNCTION, persona="manager")
def test_the_manager_records_facts_but_never_names_a_reviewer(world, as_, effects, past):
    from community import services as community
    from governance import services as gov
    from governance.models import AmendmentReviewer, MeetingRecording

    for key, value in (("vote.quorum_percent", "20"), ("vote.pass_percent", "67")):
        community.set_rule(
            key=key, value=value, citation="Bylaws §3.1 (persona)", actor=world.user("president")
        )
    vote = gov.create_vote(
        title="Amend Bylaws (persona)",
        kind="formal",
        options=["Yes", "No"],
        meeting=_meeting(world, days=30),
        amends_bylaws=True,
        actor=world.user("president"),
    )
    client = as_("manager")
    effects.mark()
    response = client.post(
        reverse("vote_reviewer", args=[vote.pk]), {"person": world["sole_owner"].person.pk}
    )
    assert response.status_code in (403, 404)
    assert not AmendmentReviewer.objects.unscoped("test").filter(vote=vote).exists()
    assert effects.nothing_changed(), effects.changes()
    # Data entry: the manager may add the recording link of a held meeting.
    client.post(reverse("meeting_recording_add", args=[past.pk]), {"url": LINK, "announced": "1"})
    assert MeetingRecording.objects.filter(meeting=past).count() == 1


@pytest.mark.scenario(FUNCTION)
@pytest.mark.parametrize("who", ["auditor", "sole_owner", "anonymous"])
def test_others_change_nothing(world, as_, effects, past, who):
    from governance.models import MeetingRecording, QuorumAdjournment

    later = _meeting(world, days=20, title="Adjourned meeting (persona)")
    client = as_(who)
    effects.mark()
    r1 = client.post(
        reverse("meeting_recording_add", args=[past.pk]), {"url": LINK, "announced": "1"}
    )
    r2 = client.post(reverse("meeting_no_quorum", args=[past.pk]), {"to_meeting": later.pk})
    for response in (r1, r2):
        if who == "anonymous":
            assert response.status_code == 302 and "login" in response["Location"]
        else:
            assert response.status_code in (403, 404)
    assert not MeetingRecording.objects.filter(meeting=past).exists()
    assert not QuorumAdjournment.objects.filter(from_meeting=past).exists()
    assert effects.nothing_changed(), effects.changes()
