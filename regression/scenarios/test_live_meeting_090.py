"""The chair's live meeting, QR check-in and minutes (0.90.0, D195, D196),
walked by the people in a real meeting: the president chairs, the treasurer
and the secretary vote on their own devices, the director is recused on
their own home's item, the manager reads and keeps the action item, and two
owners check in with the QR code. The minutes are assembled at the end,
approved by a majority on their own devices, filed for owners and sent by
each owner's chosen way.

Each step goes through the real pages with the persona's signed-in client;
services are called only to set the scene (the meeting and its items).
"""

from __future__ import annotations

import datetime

import pytest
from django.urls import reverse
from django.utils import timezone

from regression.scenarios import personas as P

pytestmark = pytest.mark.django_db

ITEM = "Schedule the annual owners' meeting (persona)"
OWN = "Fence at the director's home (persona)"
FUNCTION = "board.live_meeting_090"


def _live(client, m, action, **data):
    return client.post(reverse("meeting_live_action", args=[m.pk, action]), data)


def _xhr(client, m, action, **data):
    return client.post(
        reverse("meeting_live_action", args=[m.pk, action]),
        data,
        HTTP_X_REQUESTED_WITH="XMLHttpRequest",
    )


def _count(model, **filters) -> int:
    from core.scoping import system_access

    with system_access("persona: count"):
        return model.objects.filter(**filters).count()


def _meeting(world):
    """A board meeting that started five minutes ago, with a public item and
    one about the director's home (scene: the board's own setup)."""
    from core.scoping import system_access
    from governance import agenda
    from governance import services as governance
    from governance.models import AgendaItem, Meeting

    m = governance.create_meeting(
        title="December board meeting (persona)",
        kind="board",
        location="Clubhouse",
        starts_at=timezone.now() + datetime.timedelta(days=5),
        actor=world.user("president"),
    )
    with system_access("persona: the meeting has started"):
        Meeting.objects.filter(pk=m.pk).update(
            starts_at=timezone.now() - datetime.timedelta(minutes=5)
        )
    m.refresh_from_db()
    item = agenda.add_item(
        title=ITEM,
        kind="other",
        meeting=m,
        needs_decision=True,
        motion_text="Moved: hold it on Tuesday, February 16, 2027, at 7 PM.",
        actor=world.user("president"),
    )
    own = agenda.add_item(
        title=OWN,
        kind="other",
        meeting=m,
        needs_decision=True,
        motion_text="Moved: approve the fence.",
        private=True,
        private_topic="personnel",
        actor=world.user("president"),
    )
    with system_access("persona: the item is about the director's home"):
        AgendaItem.objects.filter(pk=own.pk).update(subject_lot=world["director"].lot)
    own.refresh_from_db()
    return m, item, own


def _started(world, as_):
    m, item, own = _meeting(world)
    assert _live(as_("president"), m, "start").status_code == 302
    for k in P.BOARD:
        _live(as_(k), m, "check_in")
    return m, item, own


@pytest.mark.scenario(FUNCTION, persona="president")
def test_a_full_meeting_from_check_in_to_published_minutes(
    world, as_, effects, django_capture_on_commit_callbacks
):
    from core.scoping import system_access
    from governance import checkin, live_meeting
    from governance.models import (
        ActionItem,
        BoardDecisionResult,
        LiveBallot,
        LiveMinutes,
        MeetingArrival,
        MinutesApproval,
    )

    m, item, own = _started(world, as_)
    chair = as_("president")
    # Two owners scan the code and sign in; the page checks them in by
    # itself (owner 2026-12-16), once each.
    code = checkin.current_code(m)
    here = reverse("meeting_here", args=[m.pk, code])
    for k in ("sole_owner", "joint_a"):
        assert "data-submit-on-load" in as_(k).get(here).content.decode()
        as_(k).post(here, {"code": code})
    as_("sole_owner").post(here, {"code": code})
    assert _count(MeetingArrival, meeting=m) == 2
    assert len(effects.audit("meeting.arrived")) == 2
    # The chair discusses the item: notes autosaved, then the board's vote.
    _live(chair, m, "item", item=item.pk)
    saved = _xhr(chair, m, "save_item", item=item.pk, notes="The Clubhouse is free that night.")
    assert saved.json()["ok"] is True
    _live(chair, m, "open_vote")
    decision = live_meeting.open_decision(m)
    for k, choice in (("president", "approve"), ("treasurer", "approve"), ("secretary", "object")):
        _live(as_(k), m, "cast", choice=choice, decision=decision.pk)
    page = as_("treasurer").get(reverse("meeting_live", args=[m.pk]) + "?part=1").content.decode()
    assert "3 of 4 voted" in page
    _live(chair, m, "close_vote")
    with system_access("persona: result"):
        result = BoardDecisionResult.objects.get(decision=decision)
    assert (result.outcome, result.approvals, result.objections) == ("adopted", 2, 1)
    # The director's own home: recused, no buttons, no ballot.
    _live(chair, m, "phase", executive="1")
    _live(chair, m, "item", item=own.pk)
    _live(chair, m, "open_vote")
    page = as_("director").get(reverse("meeting_live", args=[m.pk]) + "?part=1").content.decode()
    assert "You&#x27;re recused" in page or "You're recused" in page
    assert 'data-testid="live-vote"' not in page
    own_decision = live_meeting.open_decision(m)
    _live(as_("director"), m, "cast", choice="approve", decision=own_decision.pk)
    assert _count(LiveBallot, decision=own_decision, person=world["director"].person) == 0
    _live(chair, m, "withdraw_vote")
    _live(chair, m, "phase", executive="0")
    # A note becomes the manager's action item.
    due = (timezone.localdate() + datetime.timedelta(days=14)).isoformat()
    _live(
        chair,
        m,
        "action_add",
        text="Book a sign-in table (persona)",
        assignee=world.user("manager").pk,
        due_on=due,
    )
    assert _count(ActionItem, assignee=world.user("manager")) == 1
    # End and review: the minutes are assembled from the record.
    response = _live(chair, m, "end_review")
    assert response["Location"] == reverse("live_minutes", args=[m.pk])
    with system_access("persona: minutes"):
        minutes = LiveMinutes.objects.get(meeting=m)
    for part in (
        "Called to order",
        world["sole_owner"].person.display_name,
        "Quorum: 4 of 4",
        ITEM,
        "Approved 2-1 at",
        "Notes: The Clubhouse is free that night.",
        "Executive session:",
        "Adjourned",
    ):
        assert part in minutes.text, part
    assert OWN not in minutes.text
    # Approve now: a majority of the board approves on their own devices.
    review = reverse("live_minutes", args=[m.pk])
    chair.post(review, {"action": "send", "mode": "now"})
    with system_access("persona: minutes"):
        minutes.refresh_from_db()
    effects.mark()
    with django_capture_on_commit_callbacks(execute=True):  # the send after the commit
        for k in ("president", "treasurer", "secretary"):
            as_(k).post(review, {"action": "approve", "sha": minutes.sha256})
    with system_access("persona: minutes"):
        minutes.refresh_from_db()
        assert MinutesApproval.objects.filter(meeting=m).exists()
    assert minutes.published_at and minutes.delivered_at
    assert effects.emailed("sole_owner"), "an owner who chose email is sent the minutes"
    assert effects.audit("meeting.minutes_published")
    sent = effects.audit("meeting.minutes_sent_to_owners")[-1]
    assert sent.metadata["letters"] >= 1  # the paper owners' letters
    assert effects.mailings


@pytest.mark.scenario(FUNCTION)
@pytest.mark.parametrize("who", ["treasurer", "secretary"])
def test_a_board_member_votes_and_sees_how_many_voted_never_the_choices(world, as_, who):
    from governance import live_meeting

    m, item, _own = _started(world, as_)
    _live(as_("president"), m, "item", item=item.pk)
    _live(as_("president"), m, "open_vote")
    decision = live_meeting.open_decision(m)
    _live(as_("president"), m, "cast", choice="object", decision=decision.pk)
    _live(as_(who), m, "cast", choice="approve", decision=decision.pk)
    page = as_(who).get(reverse("meeting_live", args=[m.pk]) + "?part=1").content.decode()
    assert "The chair asks for your vote" in page and "2 of 4 voted" in page
    tally = page.split('data-testid="live-tally"')[1].split("</table>")[0]
    assert "Against" not in tally and "Voted" in tally
    mine = live_meeting.latest_ballots(decision)[world[who].person.pk]
    assert mine.choice == "approve" and mine.how == "own"


@pytest.mark.scenario(FUNCTION, persona="director")
def test_the_director_is_recused_on_their_own_home(world, as_):
    from governance import live_meeting
    from governance.models import LiveBallot

    m, _item, own = _started(world, as_)
    _live(as_("president"), m, "phase", executive="1")
    _live(as_("president"), m, "item", item=own.pk)
    _live(as_("president"), m, "open_vote")
    decision = live_meeting.open_decision(m)
    assert decision.excluded == [world["director"].person.pk]
    page = as_("director").get(reverse("meeting_live", args=[m.pk]) + "?part=1").content.decode()
    assert "recused" in page and 'data-testid="live-vote"' not in page
    _live(as_("director"), m, "cast", choice="approve", decision=decision.pk)
    assert _count(LiveBallot, decision=decision) == 0


@pytest.mark.scenario(FUNCTION, persona="manager")
def test_the_manager_reads_shows_the_code_and_keeps_an_action_item_but_never_chairs(
    world, as_, effects
):
    from governance.models import ActionItem, LiveItemWork

    m, item, _own = _started(world, as_)
    mgr = as_("manager")
    assert mgr.get(reverse("meeting_live", args=[m.pk])).status_code == 200
    page = mgr.get(reverse("meeting_checkin", args=[m.pk])).content.decode()
    # Owner 2026-12-16: the code shows on the screen share, not this page.
    assert 'data-testid="checkin-code-note"' in page
    page = mgr.get(reverse("meeting_present", args=[m.pk])).content.decode()
    assert 'aria-label="Check-in QR code"' in page
    effects.mark()
    for action, data in (
        ("save_item", {"item": item.pk, "notes": "Manager note"}),
        ("table", {}),
        ("floor", {"title": "Manager item"}),
        ("end_review", {}),
    ):
        assert _live(mgr, m, action, **data).status_code == 403, action
    assert _count(LiveItemWork, meeting=m) == 0
    assert effects.nothing_changed(), effects.changes()
    due = (timezone.localdate() + datetime.timedelta(days=7)).isoformat()
    _live(
        as_("president"),
        m,
        "action_add",
        text="Order chairs (persona)",
        assignee=world.user("manager").pk,
        due_on=due,
    )
    from core.scoping import system_access

    with system_access("persona: action"):
        action = ActionItem.objects.get(text="Order chairs (persona)")
    assert "Order chairs (persona)" in mgr.get(reverse("my_items")).content.decode()
    mgr.post(reverse("action_item", args=[action.pk]))
    with system_access("persona: action"):
        action.refresh_from_db()
    assert action.done_by_id == world.user("manager").pk


@pytest.mark.scenario(FUNCTION)
@pytest.mark.parametrize("who", ["sole_owner", "joint_a"])
def test_an_owner_checks_in_once_and_never_reaches_the_board_pages(world, as_, effects, who):
    from governance import checkin, live_meeting
    from governance.models import MeetingArrival

    m, _item, _own = _started(world, as_)
    code = checkin.current_code(m)
    c = as_(who)
    c.post(reverse("meeting_here", args=[m.pk, code]), {"code": code})
    c.post(reverse("meeting_here", args=[m.pk, code]), {"code": code})
    assert _count(MeetingArrival, meeting=m, person=world[who].person) == 1
    effects.mark()
    assert c.get(reverse("meeting_live", args=[m.pk])).status_code == 404
    assert c.get(reverse("live_minutes", args=[m.pk])).status_code == 404
    assert c.get(reverse("meeting_checkin", args=[m.pk])).status_code == 404
    assert _live(c, m, "end_review").status_code == 404
    assert live_meeting.live_of(m).ended_at is None
    assert effects.nothing_changed(), effects.changes()
    # After the meeting ends the code is refused.
    _live(as_("president"), m, "end")
    other = "joint_b"
    as_(other).post(reverse("meeting_here", args=[m.pk, code]), {"code": code})
    assert _count(MeetingArrival, meeting=m, person=world[other].person) == 0


# --- Bring forward an item from the floor (owner 2026-12-12, D-FORWARD) ------------------------


def _later_item(world, title):
    from governance import agenda
    from governance import services as governance

    later = governance.create_meeting(
        title="January board meeting (persona)",
        kind="board",
        location="Clubhouse",
        starts_at=timezone.now() + datetime.timedelta(days=35),
        actor=world.user("president"),
    )
    item = agenda.add_item(
        title=title,
        kind="other",
        meeting=later,
        needs_decision=True,
        motion_text="Moved: replace the sign.",
        actor=world.user("president"),
    )
    return later, item


@pytest.mark.scenario(FUNCTION, persona="president")
def test_the_chair_brings_forward_an_item_from_the_next_meeting_and_the_board_votes(
    world, as_, effects
):
    from core.scoping import system_access
    from governance import live_minutes
    from governance.models import AgendaItem

    m, _item, _own = _started(world, as_)
    later, item = _later_item(world, "Replace the entrance sign (persona)")
    chair = as_("president")
    page = chair.get(reverse("meeting_live_forward", args=[m.pk])).content.decode()
    assert "Replace the entrance sign (persona)" in page and "not in the posted notice" in page
    assert _live(chair, m, "forward", choice=f"item:{item.pk}").status_code == 302
    with system_access("persona: the item"):
        item = AgendaItem.objects.get(pk=item.pk)
    assert item.meeting_id == m.pk and item.brought_forward_from_id == later.pk
    assert len(effects.audit("meeting.item_brought_forward")) == 1
    _live(chair, m, "item", item=item.pk)
    _live(chair, m, "open_vote")
    from governance import live_meeting

    decision = live_meeting.open_decision(m)
    for k in P.BOARD:
        _live(as_(k), m, "cast", choice="approve", decision=decision.pk)
    _live(chair, m, "close_vote")
    _live(chair, m, "end_review")
    text, _private = live_minutes.assemble_texts(m)
    assert "(brought forward from the floor; not in the posted notice)" in text


@pytest.mark.scenario(FUNCTION)
@pytest.mark.parametrize("who", ["treasurer", "manager", "sole_owner"])
def test_only_the_chair_brings_an_item_forward(world, as_, effects, who):
    m, _item, _own = _started(world, as_)
    _later, item = _later_item(world, "Mailbox replacement (persona)")
    effects.mark()
    r = _live(as_(who), m, "forward", choice=f"item:{item.pk}")
    assert r.status_code in (302, 403, 404)
    if who == "sole_owner":
        assert r.status_code == 404
        assert as_(who).get(reverse("meeting_live_forward", args=[m.pk])).status_code == 404
    assert effects.nothing_changed(), effects.changes()
