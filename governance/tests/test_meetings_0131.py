"""Meetings made easier to run (0.131, owner 2026-12-17, "Make meetings easier
to run"; decisions R1, R2, A-F and the sign-in rule).

* One agenda (R1): typed lines become items; public items 1, 2, 3; private
  items grouped at the end as E1, E2 for the board only; the same numbers on
  the live page, the screen share, the owners' page, the packets and the
  minutes; an item tabled to a later meeting keeps its number in these
  minutes (E).
* The previous minutes as standard item 2 (R2): the board's adopted vote at
  the meeting approves and publishes them; no resolution of the association.
* The big Next button (A); a private item from the open session offers to
  start the executive session and take it (F).
* Votes wait for the noticed time (C).
* A question sent to owners reads "Sent to an owner vote", never "Adopted" (D).
* Open page = can vote: no "I'm here" step; the sign-in must last to the
  planned end plus an hour, else the page asks for it before the meeting
  starts (owner 2026-12-17, "I don't want to disrupt the flow of a meeting
  with signing").
"""

from __future__ import annotations

import datetime
import re
import time

import pytest
from django.db import connection
from django.db.migrations.executor import MigrationExecutor
from django.test import Client
from django.urls import reverse
from django.utils import timezone

from audit.models import AuditEvent
from community.models import Role
from community.tests.factories import LotFactory, make_member
from core import fresh_mfa
from governance import agenda, live_chair, live_meeting, live_minutes, minutes_item
from governance import services as governance
from governance.models import (
    AgendaItem,
    AgendaState,
    LiveMeeting,
    LiveMinutes,
    Meeting,
    MeetingCheckIn,
    MinutesApproval,
    Resolution,
)

pytestmark = pytest.mark.django_db


@pytest.fixture
def w():
    lots = [LotFactory(street_address=f"{n} Birch Way") for n in (1, 2, 3)]
    board = [make_member(board=True, lots=[lot]) for lot in lots]
    owner_lot = LotFactory(street_address="9 Owner Lane")
    return {
        "board": board,
        "lots": lots,
        "manager": make_member(roles=[Role.MANAGER]),
        "owner": make_member(lots=[owner_lot]),
    }


def _meeting(by, *, kind="board", agenda_text="", ago=5, title="Board meeting"):
    m = governance.create_meeting(
        title=title,
        kind=kind,
        location="Library room",
        starts_at=timezone.now() + datetime.timedelta(days=5),
        agenda=agenda_text,
        actor=by,
    )
    Meeting.objects.filter(pk=m.pk).update(
        starts_at=timezone.now() - datetime.timedelta(minutes=ago)
    )
    m.refresh_from_db()
    return m


def _item(meeting, by, *, title, private=False, needs=True):
    return agenda.add_item(
        title=title,
        kind="other",
        meeting=meeting,
        needs_decision=needs,
        motion_text=f"Moved: {title}." if needs else "",
        private=private,
        private_topic="collections" if private else "",
        actor=by,
    )


def _client(user, *, signed_in_hours_ago: float = 0) -> Client:
    c = Client()
    c.force_login(user)
    session = c.session
    session[fresh_mfa.SESSION_KEY] = [
        {"method": "mfa", "type": "totp", "at": time.time() - signed_in_hours_ago * 3600}
    ]
    session.save()
    return c


def _post(c, m, action, **data):
    return c.post(reverse("meeting_live_action", args=[m.pk, action]), data)


def _page(c, m):
    return c.get(reverse("meeting_live", args=[m.pk]))


def _start(w, m):
    clients = [_client(u) for u in w["board"]]
    assert _post(clients[0], m, "start").status_code == 302
    for c in clients:
        _page(c, m)  # open page = present and able to vote
    return clients


def _vote(m, clients, item, choice="approve"):
    _post(clients[0], m, "take", item=item.pk)
    _post(clients[0], m, "open_vote")
    decision = live_meeting.open_decision(m)
    assert decision is not None
    for c in clients:
        _post(c, m, "cast", choice=choice, decision=decision.pk)
    _post(clients[0], m, "close_vote")
    return decision


def _labels(m, *, board=True):
    return [(r["n"], r["title"]) for r in agenda.numbered(m, board=board)]


# --- One agenda (R1) ------------------------------------------------------------------------------


def test_typed_lines_become_items_after_the_call_to_order(w):
    typed = "1. Call to order\n2. Treasurer's report\n3. Open forum"
    m = _meeting(w["board"][0], agenda_text=typed)
    items = agenda.meeting_items(m)
    assert [i.title for i in items] == ["Call to order", "Treasurer's report", "Open forum"]
    assert {i.kind for i in items} == {agenda.PROCEDURAL_KIND}
    assert not any(i.needs_decision for i in items)
    m.refresh_from_db()
    assert m.agenda == ""  # no second list of typed lines


def test_prose_stays_as_the_introduction(w):
    text = "We meet in the library this month."
    m = _meeting(w["board"][0], agenda_text=text)
    m.refresh_from_db()
    assert m.agenda == text
    assert [i.title for i in agenda.meeting_items(m)] == ["Call to order"]


def test_owners_meetings_keep_their_typed_agenda(w):
    m = _meeting(w["board"][0], kind="annual", agenda_text="1. Budget\n2. Elections")
    m.refresh_from_db()
    assert m.agenda == "1. Budget\n2. Elections"
    assert agenda.meeting_items(m) == []


def test_private_items_are_grouped_at_the_end_as_e1_e2(w):
    b = w["board"][0]
    m = _meeting(b)
    _item(m, b, title="Snow contract")
    _item(m, b, title="Payment plan", private=True)
    _item(m, b, title="Pond repair")
    _item(m, b, title="Violation hearing", private=True)
    assert _labels(m) == [
        ("1", "Call to order"),
        ("2", "Snow contract"),
        ("3", "Pond repair"),
        ("E1", "Payment plan"),
        ("E2", "Violation hearing"),
    ]
    # Owners: the same numbers, no private item at all.
    assert _labels(m, board=False) == [
        ("1", "Call to order"),
        ("2", "Snow contract"),
        ("3", "Pond repair"),
    ]
    lines = agenda.packet_agenda_lines(m, board=True)
    assert "E1. Payment plan [Private: executive session]" in lines
    owner_lines = agenda.packet_agenda_lines(m, board=False)
    assert not any("Payment plan" in line for line in owner_lines)
    assert owner_lines[-1] == agenda.EXECUTIVE_LINE


def test_an_executive_session_numbers_its_items_for_the_board_only(w):
    b = w["board"][0]
    m = _meeting(b, kind="executive")
    _item(m, b, title="Counsel's advice", private=True)
    assert _labels(m) == [("1", "Call to order"), ("2", "Counsel's advice")]
    assert agenda.numbered(m, board=False) == []


def test_moving_an_item_stays_within_its_group(w):
    b = w["board"][0]
    m = governance.create_meeting(
        title="Board meeting",
        kind="board",
        location="Library room",
        starts_at=timezone.now() + datetime.timedelta(days=5),
        actor=b,
    )
    one = _item(m, b, title="One")
    _item(m, b, title="Secret", private=True)
    two = _item(m, b, title="Two")
    agenda.move(two, up=True, actor=b)
    assert [t for _n, t in _labels(m)] == ["Call to order", "Two", "One", "Secret"]
    agenda.move(one, up=False, actor=b)  # already last of the public group
    assert [t for _n, t in _labels(m)] == ["Call to order", "Two", "One", "Secret"]


def test_the_live_page_and_screen_share_show_the_same_numbers(w):
    b = w["board"][0]
    m = _meeting(b)
    _item(m, b, title="Snow contract")
    _item(m, b, title="Payment plan", private=True)
    clients = _start(w, m)
    page = _page(clients[0], m).content.decode()
    assert "2. Snow contract" in page
    assert "E1. Payment plan" in page
    assert 'data-testid="live-exec-group"' in page
    share = clients[0].get(reverse("meeting_present", args=[m.pk])).content.decode()
    assert "Snow contract" in share
    assert "Payment plan" not in share


# --- The big Next button (A) and the private item's offer (F) ------------------------------------


def test_next_button_after_each_outcome_then_end(w):
    b = w["board"][0]
    m = _meeting(b)
    first = _item(m, b, title="Snow contract")
    clients = _start(w, m)
    call = agenda.meeting_items(m)[0]
    # Nothing chosen yet: Next offers item 1.
    page = _page(clients[0], m).content.decode()
    assert "Next: 1. Call to order" in page
    _post(clients[0], m, "take", item=call.pk)
    page = _page(clients[0], m).content.decode()
    assert 'data-testid="live-next-button"' not in page  # the current item is still open
    assert ">Done</button>" in page  # a procedural item is "Done", not "No action needed"
    _post(clients[0], m, "no_action")
    page = _page(clients[0], m).content.decode()
    assert "Next: 2. Snow contract" in page
    # On a phone the page's order is what shows: Next comes before the agenda (0.207.0).
    assert page.index('data-testid="live-next-button"') < page.index('id="live-agenda"')
    assert '<a href="#live-agenda">agenda</a>' in page
    _vote(m, clients, first)
    page = _page(clients[0], m).content.decode()
    assert 'data-testid="live-next-end"' in page
    assert "All items handled." in page
    # Members never get the chair's Next button.
    assert 'data-testid="live-next' not in _page(clients[1], m).content.decode()


def test_a_private_item_offers_to_start_the_executive_session(w):
    b = w["board"][0]
    m = _meeting(b)
    secret = _item(m, b, title="Payment plan", private=True)
    clients = _start(w, m)
    _post(clients[0], m, "item", item=secret.pk)
    row = live_meeting.live_of(m)
    assert row.offered_item_id == secret.pk and not row.executive
    page = _page(clients[0], m).content.decode()
    assert 'data-testid="live-offer"' in page
    assert "Start the executive session and take this item" in page
    _post(clients[0], m, "offer_cancel")
    assert live_meeting.live_of(m).offered_item_id is None
    _post(clients[0], m, "item", item=secret.pk)
    _post(clients[0], m, "take", item=secret.pk)
    row = live_meeting.live_of(m)
    assert row.executive and row.current_item_id == secret.pk and row.offered_item_id is None
    assert live_chair.executive_times(m)  # the minutes give its times


def test_next_from_the_open_session_to_a_private_item_reads_start_the_executive_session(w):
    b = w["board"][0]
    m = _meeting(b)
    _item(m, b, title="Payment plan", private=True)
    clients = _start(w, m)
    call = agenda.meeting_items(m)[0]
    _post(clients[0], m, "take", item=call.pk)
    _post(clients[0], m, "no_action")
    page = _page(clients[0], m).content.decode()
    assert "Start the executive session and take E1. Payment plan" in page


def test_only_the_chair_takes_an_item(w):
    b = w["board"][0]
    m = _meeting(b)
    item = _item(m, b, title="Snow contract")
    clients = _start(w, m)
    _post(clients[1], m, "take", item=item.pk)
    assert live_meeting.live_of(m).current_item_id is None
    owner = _client(w["owner"])
    assert _post(owner, m, "take", item=item.pk).status_code == 404
    assert _post(owner, m, "offer_cancel").status_code == 404


def test_an_owner_never_reads_a_private_title_on_the_owners_page(w):
    b = w["board"][0]
    m = _meeting(b)
    _item(m, b, title="Payment plan", private=True)
    _start(w, m)
    page = _client(w["owner"]).get(reverse("meeting_detail", args=[m.pk])).content.decode()
    assert "Payment plan" not in page
    assert agenda.EXECUTIVE_LINE in page
    assert _client(w["owner"]).get(reverse("meeting_live", args=[m.pk])).status_code == 404


# --- Votes wait for the noticed time (C) ---------------------------------------------------------


def test_votes_wait_for_the_time_in_the_notice(w):
    b = w["board"][0]
    m = _meeting(b, ago=-20)  # starts in 20 minutes; started early
    item = _item(m, b, title="Snow contract")
    clients = _start(w, m)
    _post(clients[0], m, "take", item=item.pk)
    page = _page(clients[0], m).content.decode()
    assert 'data-testid="live-votes-wait"' in page
    assert "Votes open at" in page and "You can discuss now." in page
    _post(clients[0], m, "open_vote")
    assert live_meeting.open_decision(m) is None


# --- Open page = can vote ------------------------------------------------------------------------


def test_opening_the_page_is_enough_to_vote(w):
    b = w["board"][0]
    m = _meeting(b)
    item = _item(m, b, title="Snow contract")
    clients = _start(w, m)
    assert MeetingCheckIn.objects.unscoped("test").filter(meeting=m).count() == 3
    page = _page(clients[1], m).content.decode()
    assert "I&#x27;m here" not in page and 'data-testid="live-checkin"' not in page
    assert 'data-testid="live-vote-covered"' in page
    decision = _vote(m, clients, item)
    assert decision.result.approvals == 3
    row = MeetingCheckIn.objects.unscoped("test").filter(meeting=m).first()
    assert row.basis == live_meeting.SIGN_IN
    assert row.expires_at == live_meeting.votes_until(m)
    event = AuditEvent.objects.filter(action="meeting.checked_in").first()
    assert event.metadata["automatic"] is True


def test_a_session_that_lost_its_token_is_covered_again_on_the_next_refresh(w):
    # The chair's intermittent loss on the PR walk (0.123): the next poll heals it.
    b = w["board"][0]
    m = _meeting(b)
    item = _item(m, b, title="Snow contract")
    clients = _start(w, m)
    session = clients[0].session
    session[live_meeting.SESSION_KEY] = {}
    session.save()
    for _ in range(3):
        clients[0].get(reverse("meeting_live", args=[m.pk]) + "?part=1")
    decision = _vote(m, clients, item)
    assert decision.result.approvals == 3


def test_a_vote_heals_a_lost_token_too(w):
    b = w["board"][0]
    m = _meeting(b)
    item = _item(m, b, title="Snow contract")
    clients = _start(w, m)
    _post(clients[0], m, "take", item=item.pk)
    _post(clients[0], m, "open_vote")
    session = clients[1].session
    session[live_meeting.SESSION_KEY] = {}
    session.save()
    decision = live_meeting.open_decision(m)
    _post(clients[1], m, "cast", choice="approve", decision=decision.pk)
    assert live_meeting.latest_ballots(decision).get(agenda._person(w["board"][1]).pk)


def test_an_old_sign_in_is_asked_for_before_the_meeting_not_during_it(w):
    b = w["board"][0]
    m = _meeting(b, ago=-30)  # in 30 minutes
    old = _client(w["board"][1], signed_in_hours_ago=11.5)
    page = _page(old, m).content.decode()
    assert 'data-testid="live-confirm"' in page  # asked now, before the start
    fresh = _client(w["board"][2])
    assert 'data-testid="live-confirm"' not in _page(fresh, m).content.decode()


def test_an_old_sign_in_cannot_vote_until_confirmed(w):
    b = w["board"][0]
    m = _meeting(b)
    item = _item(m, b, title="Snow contract")
    chair = _client(b)
    _post(chair, m, "start")
    old = _client(w["board"][1], signed_in_hours_ago=11.5)
    assert 'data-testid="live-confirm"' in _page(old, m).content.decode()
    assert (
        not MeetingCheckIn.objects.unscoped("test")
        .filter(meeting=m, person=agenda._person(w["board"][1]))
        .exists()
    )
    _post(chair, m, "take", item=item.pk)
    _post(chair, m, "open_vote")
    decision = live_meeting.open_decision(m)
    _post(old, m, "cast", choice="approve", decision=decision.pk)
    assert agenda._person(w["board"][1]).pk not in live_meeting.latest_ballots(decision)
    # Confirmed with a fresh check: covered at once.
    session = old.session
    session[fresh_mfa.SESSION_KEY] = [{"method": "mfa", "type": "totp", "at": time.time()}]
    session.save()
    _post(old, m, "confirm")
    _post(old, m, "cast", choice="approve", decision=decision.pk)
    assert agenda._person(w["board"][1]).pk in live_meeting.latest_ballots(decision)


def test_sign_in_coverage_runs_to_the_planned_end_plus_an_hour(w, rf):
    b = w["board"][0]
    m = _meeting(b)
    until = live_meeting.votes_until(m)
    assert until == m.ends_at_or_default + datetime.timedelta(hours=1)
    request = rf.get("/")
    request.user = b
    request.session = {}
    assert not live_meeting.sign_in_covers(m, request)
    request.session[fresh_mfa.SESSION_KEY] = [{"method": "mfa", "type": "totp", "at": time.time()}]
    assert live_meeting.sign_in_covers(m, request)
    assert not live_meeting.sign_in_covers(m, request, now=until)


def test_the_manager_and_owners_never_get_a_check_in(w):
    b = w["board"][0]
    m = _meeting(b)
    _start(w, m)
    manager = _client(w["manager"])
    _page(manager, m)
    assert (
        not MeetingCheckIn.objects.unscoped("test")
        .filter(meeting=m, person=agenda._person(w["manager"]))
        .exists()
    )


# --- Owner votes (D) -----------------------------------------------------------------------------


def test_a_question_sent_to_owners_never_reads_adopted(w, settings):
    from community import services as community

    for key, value in (("vote.quorum_percent", "20"), ("vote.pass_percent", "50")):
        community.set_rule(key=key, value=value, citation="Bylaws 3.1 (demo)", actor=w["board"][0])
    b = w["board"][0]
    m = _meeting(b)
    item = _item(m, b, title="Trash can storage rule")
    clients = _start(w, m)
    _post(clients[0], m, "take", item=item.pk)
    _post(clients[0], m, "owner_vote")
    decision = live_meeting.open_decision(m)
    assert decision is not None
    for c in clients:
        _post(c, m, "cast", choice="approve", decision=decision.pk)
    _post(clients[0], m, "close_vote")
    page = _page(clients[0], m).content.decode()
    assert 'data-testid="live-owner-vote-sent"' in page
    assert "Sent to an owner vote" in page
    assert 'data-testid="live-owner-vote-link"' in page
    assert "Vote closed: Adopted" not in page
    rows = live_meeting.public_view(m)["results"]
    assert rows[0]["outcome"] == "Sent to an owner vote"
    assert not rows[0]["motion"].startswith(live_chair.OWNER_VOTE_PREFIX)
    live_chair.end_and_review(m, actor=b)
    text = LiveMinutes.objects.get(meeting=m).text
    assert "The board agreed 3-0" in text and "to send it to an owner vote" in text
    assert "Owner vote open until" in text


# --- Minutes: every item with its number (E) and the previous minutes (R2) -----------------------


def test_minutes_keep_tabled_items_under_their_number(w):
    b = w["board"][0]
    m = _meeting(b)
    _item(m, b, title="Snow contract")
    later = _item(m, b, title="Fence rule")
    secret = _item(m, b, title="Payment plan", private=True)
    governance.create_meeting(
        title="Next board meeting",
        kind="board",
        location="Library room",
        starts_at=timezone.now() + datetime.timedelta(days=30),
        actor=b,
    )
    clients = _start(w, m)
    _post(clients[0], m, "take", item=later.pk)
    _post(clients[0], m, "table")
    _post(clients[0], m, "take", item=secret.pk)
    _post(clients[0], m, "table")
    live_chair.end_and_review(m, actor=b)
    later.refresh_from_db()
    assert later.meeting_id != m.pk  # moved to the next meeting
    minutes = LiveMinutes.objects.get(meeting=m)
    assert re.search(r"^3\. Fence rule.*\nTabled to the meeting on", minutes.text, re.M)
    assert "1. Call to order" in minutes.text
    assert re.search(r"^E1\. Payment plan.*\nTabled to", minutes.private, re.M)
    assert "Payment plan" not in minutes.text
    assert LiveMeeting.objects.get(meeting=m).agenda_numbers[str(later.pk)] == "3"


def _held_with_minutes(w):
    b = w["board"][0]
    first = _meeting(b, ago=60 * 24 * 30, title="November board meeting")
    clients = _start(w, first)
    live_chair.end_and_review(first, actor=b)
    return first, clients


def test_the_previous_minutes_are_item_2_and_the_vote_approves_them(w):
    b = w["board"][0]
    first, _ = _held_with_minutes(w)
    second = governance.create_meeting(
        title="December board meeting",
        kind="board",
        location="Library room",
        starts_at=timezone.now() + datetime.timedelta(days=5),
        actor=b,
    )
    rows = _labels(second)
    assert rows[0] == ("1", "Call to order")
    assert rows[1] == ("2", minutes_item.title(first))
    item = agenda.meeting_items(second)[1]
    assert item.kind == agenda.MINUTES_KIND and item.needs_decision
    Meeting.objects.filter(pk=second.pk).update(
        starts_at=timezone.now() - datetime.timedelta(minutes=5)
    )
    second.refresh_from_db()
    resolutions = Resolution.objects.count()
    clients = _start(w, second)
    decision = _vote(second, clients, item)
    assert decision.result.outcome == "adopted"
    assert Resolution.objects.count() == resolutions  # not a resolution
    assert MinutesApproval.objects.filter(meeting=first).exists()
    lm = LiveMinutes.objects.get(meeting=first)
    assert lm.published_at is not None
    item.refresh_from_db()
    assert item.state == AgendaState.RECORDED
    assert "approved and published" in item.outcome_note
    live_chair.end_and_review(second, actor=b)
    text = LiveMinutes.objects.get(meeting=second).text
    assert "2. " + minutes_item.title(first) in text
    assert "Approved 3-0" in text and "approved and published." in text
    assert "Minutes of the previous meeting" not in text  # said by item 2 instead


def test_minutes_edited_after_the_vote_opened_are_not_approved(w):
    b = w["board"][0]
    first, _ = _held_with_minutes(w)
    second = _meeting(b, ago=5, title="December board meeting")
    item = next(i for i in agenda.meeting_items(second) if i.kind == agenda.MINUTES_KIND)
    clients = _start(w, second)
    _post(clients[0], second, "take", item=item.pk)
    _post(clients[0], second, "open_vote")
    LiveMinutes.objects.filter(meeting=first).update(edited_at=timezone.now())
    decision = live_meeting.open_decision(second)
    for c in clients:
        _post(c, second, "cast", choice="approve", decision=decision.pk)
    _post(clients[0], second, "close_vote")
    item.refresh_from_db()
    assert item.state == AgendaState.ADOPTED
    assert "Not yet applied" in item.outcome_note
    assert not MinutesApproval.objects.filter(meeting=first).exists()


def test_no_minutes_item_without_a_previous_meeting_or_when_approved(w):
    b = w["board"][0]
    m = _meeting(b)
    assert not [i for i in agenda.meeting_items(m) if i.kind == agenda.MINUTES_KIND]
    ex = _meeting(b, kind="executive", ago=1)
    assert not [i for i in agenda.meeting_items(ex) if i.kind == agenda.MINUTES_KIND]


def test_a_typed_minutes_line_is_not_doubled(w):
    b = w["board"][0]
    _held_with_minutes(w)
    m = governance.create_meeting(
        title="December board meeting",
        kind="board",
        location="Library room",
        starts_at=timezone.now() + datetime.timedelta(days=5),
        agenda="1. Call to order\n2. Approve last month's minutes\n3. Treasurer's report",
        actor=b,
    )
    titles = [i.title for i in agenda.meeting_items(m)]
    assert titles[0] == "Call to order" and titles[2] == "Treasurer's report"
    assert len(titles) == 3 and titles[1].startswith("Approve the minutes of the")


def test_new_records_are_audited_by_ids_only(w):
    b = w["board"][0]
    m = _meeting(b)
    secret = _item(m, b, title="Payment plan", private=True)
    clients = _start(w, m)
    _post(clients[0], m, "item", item=secret.pk)
    _post(clients[0], m, "take", item=secret.pk)
    for action in ("meeting.live_item_offered", "meeting.live_item", "meeting.checked_in"):
        event = AuditEvent.objects.filter(action=action).first()
        assert event is not None, action
        for value in event.metadata.values():
            assert isinstance(value, (int, bool, str, type(None)))
            assert "Payment plan" not in str(value)


# --- The data step for meetings already scheduled ------------------------------------------------


def test_scheduled_meetings_typed_lines_become_items(w):
    from importlib import import_module

    b = w["board"][0]
    m = governance.create_meeting(
        title="Board meeting",
        kind="board",
        location="Library room",
        starts_at=timezone.now() + datetime.timedelta(days=5),
        actor=b,
    )
    extra = _item(m, b, title="Snow contract")
    # As made before this release: typed lines and no standard items.
    AgendaItem.objects.unscoped("t").filter(meeting=m, kind=agenda.PROCEDURAL_KIND).delete()
    Meeting.objects.filter(pk=m.pk).update(agenda="1. Treasurer's report\n2. Open forum")
    held = governance.create_meeting(
        title="Old meeting",
        kind="board",
        location="Library room",
        starts_at=timezone.now() + datetime.timedelta(days=2),
        actor=b,
    )
    Meeting.objects.filter(pk=held.pk).update(agenda="1. Kept as typed", status="held")
    state = MigrationExecutor(connection).loader.project_state(
        ("governance", "0051_typed_agenda_items")
    )
    module = import_module("governance.migrations.0051_typed_agenda_items")
    module.forwards(state.apps, None)
    m.refresh_from_db()
    assert m.agenda == ""
    # The earlier meeting made later puts its minutes on this one (BUG-006, catch-up).
    assert [i.title for i in agenda.meeting_items(m) if i.kind != agenda.MINUTES_KIND] == [
        "Call to order",
        "Treasurer's report",
        "Open forum",
        extra.title,
    ]
    held.refresh_from_db()
    assert held.agenda == "1. Kept as typed"
    assert live_minutes  # the module the minutes come from (imported above)


# --- Review fixes (0.131 security review) ---------------------------------------------------------


def _held_with_attached_minutes(w, settings):
    from documents import services as documents
    from documents.tests.helpers import pdf as pdf_upload

    settings.STORAGES = {
        **settings.STORAGES,
        "default": {"BACKEND": "django.core.files.storage.InMemoryStorage"},
    }
    b = w["board"][0]
    first = governance.create_meeting(
        title="November board meeting",
        kind="board",
        location="Library room",
        starts_at=timezone.now() - datetime.timedelta(days=30),
        actor=b,
    )
    governance.set_meeting_status(first, "held", actor=b)
    doc = documents.create_document(
        title="November minutes (draft)",
        category="minutes",
        visibility="owners",
        file=pdf_upload("november.pdf"),
        actor=b,
    )
    governance.attach_minutes(first, doc, actor=b)
    return first, doc


def test_attached_minutes_are_approved_as_voted_never_a_later_version(w, settings):
    # BUG-001 / SEC-001: a version published while the vote is open is not
    # what the board approved.
    from documents import services as documents
    from documents.tests.helpers import pdf as pdf_upload

    b = w["board"][0]
    first, doc = _held_with_attached_minutes(w, settings)
    second = _meeting(b, ago=5, title="December board meeting")
    item = next(i for i in agenda.meeting_items(second) if i.kind == agenda.MINUTES_KIND)
    clients = _start(w, second)
    _post(clients[0], second, "take", item=item.pk)
    _post(clients[0], second, "open_vote")
    decision = live_meeting.open_decision(second)
    documents.add_version(doc, file=pdf_upload("november-2.pdf"), actor=w["manager"])
    for c in clients:
        _post(c, second, "cast", choice="approve", decision=decision.pk)
    _post(clients[0], second, "close_vote")
    item.refresh_from_db()
    assert item.state == AgendaState.ADOPTED and "Not yet applied" in item.outcome_note
    assert not MinutesApproval.objects.filter(meeting=first).exists()


def test_attached_minutes_unchanged_during_the_vote_are_approved(w, settings):
    b = w["board"][0]
    first, doc = _held_with_attached_minutes(w, settings)
    second = _meeting(b, ago=5, title="December board meeting")
    item = next(i for i in agenda.meeting_items(second) if i.kind == agenda.MINUTES_KIND)
    clients = _start(w, second)
    _vote(second, clients, item)
    approval = MinutesApproval.objects.get(meeting=first)
    doc.refresh_from_db()
    assert approval.version_id == doc.current_version_id


def test_a_held_or_canceled_meeting_is_never_covered_by_the_sign_in(w, rf):
    # SEC-002 / BUG-004 (0.106.0 EXP-004 kept).
    b = w["board"][0]
    m = _meeting(b)
    request = rf.get("/")
    request.user = b
    request.session = {
        fresh_mfa.SESSION_KEY: [{"method": "mfa", "type": "totp", "at": time.time()}]
    }
    assert live_meeting.sign_in_covers(m, request)
    for status in ("held", "cancelled"):
        Meeting.objects.filter(pk=m.pk).update(status=status)
        m.refresh_from_db()
        assert not live_meeting.sign_in_covers(m, request)


def test_a_fresh_check_in_never_lasts_past_six_hours_from_the_check(w):
    # EXP-001: a planned end days away does not stretch it.
    b = w["board"][0]
    m = _meeting(b)
    Meeting.objects.filter(pk=m.pk).update(ends_at=timezone.now() + datetime.timedelta(days=3))
    m.refresh_from_db()
    clients = [_client(u) for u in w["board"]]
    _post(clients[0], m, "start")
    _post(clients[1], m, "confirm")
    row = MeetingCheckIn.objects.unscoped("test").get(meeting=m, person=w["board"][1].person)
    limit = timezone.now() + datetime.timedelta(hours=live_meeting.CHECKIN_HOURS, minutes=1)
    assert row.expires_at <= limit


def test_a_narrowed_check_in_permission_gives_no_automatic_check_in(w, monkeypatch):
    # EXP-002: the open page honors meeting.check_in, not only agenda.decide.
    b = w["board"]
    m = _meeting(b[0])
    clients = [_client(u) for u in b]
    _post(clients[0], m, "start")
    real = live_meeting.can

    def narrowed(user, action, *a, **k):
        if action == "meeting.check_in" and user.pk == b[1].pk:
            return False
        return real(user, action, *a, **k)

    monkeypatch.setattr(live_meeting, "can", narrowed)
    _page(clients[1], m)
    assert (
        not MeetingCheckIn.objects.unscoped("test").filter(meeting=m, person=b[1].person).exists()
    )


def test_minutes_and_procedural_items_never_go_to_an_owner_vote(w):
    # BUG-005: refused by the service, not only hidden.
    b = w["board"][0]
    m = _meeting(b)
    clients = _start(w, m)
    call = agenda.meeting_items(m)[0]
    _post(clients[0], m, "take", item=call.pk)
    with pytest.raises(live_meeting.LiveMeetingError):
        live_chair.ask_owner_vote(m, actor=b)


def test_a_tabled_private_item_made_public_later_stays_off_this_meetings_owner_agenda(w):
    # EXP-003: the E label it ended with keeps it private here.
    b = w["board"][0]
    m = _meeting(b)
    secret = _item(m, b, title="Payment plan", private=True)
    governance.create_meeting(
        title="Next board meeting",
        kind="board",
        location="Library room",
        starts_at=timezone.now() + datetime.timedelta(days=30),
        actor=b,
    )
    clients = _start(w, m)
    _post(clients[0], m, "take", item=secret.pk)
    _post(clients[0], m, "table")
    live_chair.end_and_review(m, actor=b)
    AgendaItem.objects.unscoped("t").filter(pk=secret.pk).update(private=False, private_topic="")
    titles = [t for _n, t in _labels(m, board=False)]
    assert "Payment plan" not in titles
    assert ("E1", "Payment plan") in _labels(m)


def test_the_published_minutes_use_the_agenda_numbers(w):
    # BUG-007: one numbering in the owners' publication too.
    b = w["board"][0]
    m = _meeting(b)
    _item(m, b, title="Snow contract")
    content = agenda.publication_content(m)
    assert [(r["position"], r["title"]) for r in content["items"]] == [
        ("1", "Call to order"),
        ("2", "Snow contract"),
    ]


def test_confirming_too_early_says_when_to_confirm_again(w):
    # BUG-008: never "covered" when it isn't.
    b = w["board"]
    m = governance.create_meeting(
        title="Board meeting",
        kind="board",
        location="Library room",
        starts_at=timezone.now() + datetime.timedelta(days=5),
        actor=b[0],
    )
    assert live_meeting.confirm_for_meeting(m, actor=b[1], request=_request(b[1])) == "early"


def _request(user):
    from django.test import RequestFactory

    request = RequestFactory().post("/")
    request.user = user
    request.session = {
        fresh_mfa.SESSION_KEY: [{"method": "mfa", "type": "totp", "at": time.time()}]
    }
    return request


def test_two_meetings_scheduled_after_unapproved_minutes_put_them_on_the_first_only(w):
    # Found by the live meeting walk scene: the second meeting must not try a
    # second open item for the same minutes (one open item per source, D124).
    b = w["board"][0]
    first, _ = _held_with_minutes(w)
    one = _meeting(b, title="December board meeting")
    two = _meeting(b, title="Special board meeting")
    on = [
        i
        for m in (one, two)
        for i in agenda.meeting_items(m)
        if i.kind == agenda.MINUTES_KIND and i.source_id == first.pk
    ]
    assert len(on) == 1


# --- Aikido, round 1 ------------------------------------------------------------------------------


def test_a_recused_member_never_reads_their_own_tabled_private_item_in_the_minutes(w):
    b = w["board"]
    m = _meeting(b[0])
    own = _item(m, b[0], title="Fence at a board member's home", private=True)
    AgendaItem.objects.unscoped("t").filter(pk=own.pk).update(subject_lot=w["lots"][1])
    governance.create_meeting(
        title="Next board meeting",
        kind="board",
        location="Library room",
        starts_at=timezone.now() + datetime.timedelta(days=30),
        actor=b[0],
    )
    clients = _start(w, m)
    _post(clients[0], m, "take", item=own.pk)
    live_chair.save_item(m, own.pk, notes="Fictional private note.", actor=b[0])
    _post(clients[0], m, "table")
    live_chair.end_and_review(m, actor=b[0])
    private = LiveMinutes.objects.get(meeting=m).private
    assert "Fictional private note." in private
    seen = live_minutes.text_for(m, b[1], private, private=True)
    assert "Fictional private note." not in seen
    assert live_minutes.RECUSED_LINE in seen or seen == live_minutes.WITHHELD_ALL
    # Not tabled, still private: the E label heading is found and redacted.
    m2 = _meeting(b[0], title="Another board meeting")
    own2 = _item(m2, b[0], title="Second fence", private=True)
    AgendaItem.objects.unscoped("t").filter(pk=own2.pk).update(subject_lot=w["lots"][1])
    text = "E1. Second fence\nNotes: Fictional second note."
    seen = live_minutes.text_for(m2, b[1], text, private=True)
    assert seen == "E1. Second fence\n" + live_minutes.RECUSED_LINE


def test_the_previous_minutes_cannot_be_voted_before_that_meeting_is_held(w):
    b = w["board"][0]
    earlier = _meeting(b, ago=60, title="November board meeting")
    later = _meeting(b, ago=5, title="December board meeting")
    item = next(i for i in agenda.meeting_items(later) if i.kind == agenda.MINUTES_KIND)
    assert item.source_id == earlier.pk
    clients = _start(w, later)
    _post(clients[0], later, "take", item=item.pk)
    _post(clients[0], later, "open_vote")
    assert live_meeting.open_decision(later) is None
    item.refresh_from_db()
    assert item.state == AgendaState.SENT


def test_standard_items_carry_the_web_requests_audit_trail(w):
    from django.test import RequestFactory

    request = RequestFactory().post("/")
    request.user = w["board"][0]
    governance.create_meeting(
        title="Web board meeting",
        kind="board",
        location="Library room",
        starts_at=timezone.now() + datetime.timedelta(days=3),
        actor=w["board"][0],
        request=request,
    )
    event = AuditEvent.objects.filter(action="agenda.item_added").latest("pk")
    assert event.channel == "web"


# --- 0.133 release review and Aikido (PR 223) -----------------------------------------------------


def _second_started(w):
    b = w["board"][0]
    first, _ = _held_with_minutes(w)
    second = _meeting(b, ago=5, title="December board meeting")
    item = next(i for i in agenda.meeting_items(second) if i.kind == agenda.MINUTES_KIND)
    return first, second, item


def test_recorded_votes_never_publish_minutes_written_at_a_live_meeting(w):
    # EXP-001: one member typing in everyone's votes is not the live vote.
    first, _second, item = _second_started(w)
    eligible, _excluded = agenda.voters(item)
    with pytest.raises(agenda.AgendaError, match="written at a live meeting"):
        agenda.record_meeting_votes(
            item, votes={p.pk: "approve" for p in eligible}, actor=w["board"][0]
        )
    assert not MinutesApproval.objects.filter(meeting=first).exists()
    assert LiveMinutes.objects.get(meeting=first).published_at is None


def test_a_tabled_private_item_made_public_before_assembly_stays_in_the_private_minutes(w):
    # EXP-002: the E label it ended with decides, not the flag now.
    b = w["board"][0]
    m = _meeting(b)
    secret = _item(m, b, title="Payment plan", private=True)
    governance.create_meeting(
        title="Next board meeting",
        kind="board",
        location="Library room",
        starts_at=timezone.now() + datetime.timedelta(days=30),
        actor=b,
    )
    clients = _start(w, m)
    _post(clients[0], m, "take", item=secret.pk)
    live_chair.save_item(m, secret.pk, notes="Fictional executive note.", actor=b)
    _post(clients[0], m, "table")
    live_chair.end_and_review(m, actor=b)
    AgendaItem.objects.unscoped("t").filter(pk=secret.pk).update(private=False, private_topic="")
    text, private = live_minutes.assemble_texts(m)
    assert "Payment plan" not in text and "Fictional executive note." not in text
    assert "E1. Payment plan" in private


def test_the_workspace_lists_no_agenda_rows_without_the_agenda_permission(w, monkeypatch):
    # EXP-003: meeting tools without agenda.view never list private items.
    from core import policy
    from governance import views

    b = w["board"][0]
    m = _meeting(b, agenda_text="1. Treasurer's report")
    _item(m, b, title="Payment plan", private=True)
    real = policy.can
    monkeypatch.setattr(
        views.policy,
        "can",
        lambda user, perm, *a, **k: False if perm == "agenda.view" else real(user, perm, *a, **k),
    )
    page = _client(b).get(reverse("meeting_detail", args=[m.pk]))
    assert page.status_code in (200, 404)
    assert "Payment plan" not in page.content.decode()


def test_a_typed_motion_cannot_pose_as_an_owner_vote(w):
    # Aikido: only "Put to an owner vote" opens a vote with its words.
    b = w["board"][0]
    m = _meeting(b)
    item = _item(m, b, title="Trash can storage rule")
    AgendaItem.objects.unscoped("t").filter(pk=item.pk).update(
        motion_text=live_chair.OWNER_VOTE_PREFIX + "Adopt the trash can rule."
    )
    clients = _start(w, m)
    _post(clients[0], m, "take", item=item.pk)
    with pytest.raises(live_meeting.LiveMeetingError, match="Put to an owner vote"):
        live_meeting.open_vote(m, actor=b)
    assert live_meeting.open_decision(m) is None


def test_only_standard_lines_are_left_out_of_the_typed_agenda(w):
    # Aikido: "Approve minutes retention policy" is business, not item 2.
    b = w["board"][0]
    _held_with_minutes(w)
    m = governance.create_meeting(
        title="December board meeting",
        kind="board",
        location="Library room",
        starts_at=timezone.now() + datetime.timedelta(days=5),
        agenda=(
            "1. Call to order\n2. Approval of the previous meeting's minutes\n"
            "3. Approve minutes retention policy\n4. Discuss call to order procedures"
        ),
        actor=b,
    )
    titles = [i.title for i in agenda.meeting_items(m)]
    assert titles[0] == "Call to order" and titles[1].startswith("Approve the minutes of the")
    assert titles[2:] == ["Approve minutes retention policy", "Discuss call to order procedures"]


def test_a_rebuilt_packet_keeps_a_tabled_private_item_sealed(w):
    # Aikido: privacy and recusal of an ended meeting come from its E labels.
    from governance import packet_sections

    b = w["board"]
    m = _meeting(b[0])
    own = _item(m, b[0], title="Fence at a board member's home", private=True)
    AgendaItem.objects.unscoped("t").filter(pk=own.pk).update(subject_lot=w["lots"][1])
    governance.create_meeting(
        title="Next board meeting",
        kind="board",
        location="Library room",
        starts_at=timezone.now() + datetime.timedelta(days=30),
        actor=b[0],
    )
    clients = _start(w, m)
    _post(clients[0], m, "take", item=own.pk)
    _post(clients[0], m, "table")
    live_chair.end_and_review(m, actor=b[0])
    AgendaItem.objects.unscoped("t").filter(pk=own.pk).update(private=False, private_topic="")
    ctx = packet_sections.Context(
        meeting=m, actor=b[0], audience=packet_sections.BOARD, as_of=timezone.localdate()
    )
    public, private = packet_sections.sections(m, ctx)
    assert [s.number for s in private] == ["E1"] and private[0].private
    assert own.pk not in [s.item.pk for s in public]
    recused = packet_sections.recused_members(m)
    assert own.pk in recused[b[1]]
    owners = packet_sections.Context(
        meeting=m, actor=b[0], audience=packet_sections.OWNER, as_of=timezone.localdate()
    )
    assert own.pk not in [s.item.pk for s in packet_sections.sections(m, owners)[0]]


def test_minutes_left_on_a_canceled_meeting_move_to_the_next_one(w):
    # BUG-001: a canceled meeting never keeps item 2 from later agendas.
    from governance.models import MeetingStatus

    b = w["board"][0]
    first, _ = _held_with_minutes(w)
    january = _meeting(b, ago=-60 * 24 * 10, title="January board meeting")
    item = next(i for i in agenda.meeting_items(january) if i.kind == agenda.MINUTES_KIND)
    governance.set_meeting_status(january, MeetingStatus.CANCELLED, actor=b)
    february = _meeting(b, ago=-60 * 24 * 40, title="February board meeting")
    rows = _labels(february)
    assert rows[1] == ("2", minutes_item.title(first))
    item.refresh_from_db()
    assert item.meeting_id == february.pk
    assert [i.pk for i in agenda.meeting_items(february)][1] == item.pk


def test_the_previous_minutes_are_never_sent_by_written_consent(w):
    # BUG-002: a consent would be adopted and never approve them.
    from governance.models import DecisionPath

    _first, _second, item = _second_started(w)
    AgendaItem.objects.unscoped("t").filter(pk=item.pk).update(
        state=AgendaState.PROPOSED, meeting=None
    )
    item.refresh_from_db()
    with pytest.raises(agenda.AgendaError, match="vote at a meeting"):
        agenda.send(item, path=DecisionPath.CONSENT, actor=w["board"][0])


def test_the_owner_packet_never_points_to_draft_minutes(w):
    # BUG-003: owner packets carry approved minutes only.
    from governance import packet_sections

    _first, second, item = _second_started(w)
    for audience, draft in ((packet_sections.OWNER, False), (packet_sections.BOARD, True)):
        ctx = packet_sections.Context(
            meeting=second, actor=w["board"][0], audience=audience, as_of=timezone.localdate()
        )
        section = packet_sections.build(item, "2", ctx)
        words = " ".join(str(p[1]) for p in section.paragraphs)
        assert ("The draft is in this packet" in words) is draft


def test_recorded_votes_and_sent_motions_cannot_pose_as_an_owner_vote(w):
    # Aikido round 2: the same words are refused wherever a motion is stored.
    from governance.models import DecisionPath

    b = w["board"][0]
    m = _meeting(b)
    item = _item(m, b, title="Trash can storage rule")
    words = live_chair.OWNER_VOTE_PREFIX + "Adopt the trash can rule."
    eligible, _excluded = agenda.voters(item)
    with pytest.raises(agenda.AgendaError, match="Put to an owner vote"):
        agenda.record_meeting_votes(
            item, votes={p.pk: "approve" for p in eligible}, motion_text=words, actor=b
        )
    other = agenda.add_item(title="Fence rule", kind="other", needs_decision=False, actor=b)
    with pytest.raises(agenda.AgendaError, match="Put to an owner vote"):
        agenda.send(other, path=DecisionPath.CONSENT, motion_text=words, actor=b)
    assert not item.decisions.exists()


def test_a_tabled_item_withdrawn_later_leaves_the_ended_meetings_agenda(w):
    # Aikido round 2: a rebuilt packet never brings back a withdrawn item.
    b = w["board"][0]
    m = _meeting(b)
    later = _item(m, b, title="Fence rule")
    governance.create_meeting(
        title="Next board meeting",
        kind="board",
        location="Library room",
        starts_at=timezone.now() + datetime.timedelta(days=30),
        actor=b,
    )
    clients = _start(w, m)
    _post(clients[0], m, "take", item=later.pk)
    _post(clients[0], m, "table")
    live_chair.end_and_review(m, actor=b)
    assert "Fence rule" in [t for _n, t in _labels(m)]
    AgendaItem.objects.unscoped("t").filter(pk=later.pk).update(state=AgendaState.WITHDRAWN)
    assert "Fence rule" not in [t for _n, t in _labels(m)]
    assert "Fence rule" not in [t for _n, t in _labels(m, board=False)]


def test_a_meeting_with_an_open_vote_cannot_be_canceled(w):
    # Aikido round 2: a meeting with an open vote can't be canceled, so item 2
    # is never left voting there.
    from governance.models import MeetingStatus

    _first, second, item = _second_started(w)
    clients = _start(w, second)
    _post(clients[0], second, "take", item=item.pk)
    _post(clients[0], second, "open_vote")
    assert live_meeting.open_decision(second) is not None
    with pytest.raises(governance.GovernanceError, match="close it first"):
        governance.set_meeting_status(second, MeetingStatus.CANCELLED, actor=w["board"][0])
    second.refresh_from_db()
    assert second.status == MeetingStatus.SCHEDULED
