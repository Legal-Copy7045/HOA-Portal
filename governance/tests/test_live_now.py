"""Live meetings, owner 2026-12-13.

1. Dashboard: while a meeting is live, "Join live meeting" is the first
   thing on the Dashboard for everyone who may join it (the board and the
   manager to the live screen, owners to the meeting's page where they
   watch); an executive session only for the board; gone when it ends.
2. No re-check during a live meeting (D-LIVE-SESSION): "I'm here" and the
   live screen's steps whose approval rule asks for a fresh check take the
   session's own passkey or app sign-in (at most 12 hours old) while the
   meeting is live (at most 6 hours from its start); outside that window,
   with no strong factor in the session, or for any other sensitive step,
   the fresh check asks as before.
3. "Make this a motion" for a discussion-only item (one brought forward or
   added from the floor without a motion): the chair only, never their own
   matter; audited by ids; the minutes keep "brought forward from the
   floor; not in the posted notice".
"""

from __future__ import annotations

import datetime
import time
from types import SimpleNamespace

import pytest
from django.test import Client
from django.urls import reverse
from django.utils import timezone

from audit.models import AuditEvent
from community.models import Role
from community.tests.factories import LotFactory, make_member
from core import approval_rules, fresh_mfa
from governance import agenda, live_meeting, live_minutes
from governance.models import AgendaItem, AgendaState, LiveMeeting, Meeting, MeetingCheckIn
from governance.tests.test_live_meeting_090 import _meeting, _owner_rules, _post

pytestmark = pytest.mark.django_db

MOTION = "Moved: the board replaces the entrance sign this spring."


@pytest.fixture
def w():
    lots = [LotFactory(street_address=f"{n} Alpha Way") for n in (1, 2, 3)]
    board = [make_member(board=True, lots=[lot]) for lot in lots]
    owner_lot = LotFactory(street_address="7 Owner Lane")
    return {
        "board": board,
        "lots": lots,
        "manager": make_member(roles=[Role.MANAGER]),
        "owner": make_member(lots=[owner_lot]),
    }


def _client(user, *, age: float | None = 0, kind: str = "totp") -> Client:
    """A signed-in browser; ``age``: seconds since the session's second
    factor (None: none at all, a password-only session)."""
    c = Client()
    c.force_login(user)
    if age is not None:
        session = c.session
        session[fresh_mfa.SESSION_KEY] = [{"method": "mfa", "type": kind, "at": time.time() - age}]
        session.save()
    return c


def _running(w, *, chair_age: float = 0, kind: str = "board"):
    b = w["board"]
    m = _meeting(b[0], kind=kind)
    clients = [_client(b[0], age=chair_age), _client(b[1]), _client(b[2])]
    assert _post(clients[0], m, "start").status_code == 302
    for c in clients:
        _post(c, m, "check_in")
    return m, clients


def _request(c: Client, user):
    """A request-like object carrying ``c``'s session (for the service)."""
    return SimpleNamespace(user=user, session=c.session, method="POST", META={})


def _live_page(c, m) -> str:
    return c.get(reverse("meeting_live", args=[m.pk]) + "?part=1").content.decode()


# --- 1. The Dashboard ---------------------------------------------------------------------------


def _home(c) -> str:
    r = c.get(reverse("home"))
    assert r.status_code == 200
    return r.content.decode()


def test_join_live_meeting_is_first_on_the_dashboard_for_board_and_owners(w):
    b = w["board"]
    owner, manager = _client(w["owner"]), _client(w["manager"])
    m = _meeting(b[0], title="December board meeting")
    # Not started yet: nothing.
    assert 'data-testid="dash-live-meeting"' not in _home(owner)
    m_clients = _client(b[0])
    _post(m_clients, m, "start")

    page = _home(owner)
    assert 'data-testid="dash-live-join"' in page and "Join live meeting" in page
    assert reverse("meeting_detail", args=[m.pk]) in page
    assert reverse("meeting_live", args=[m.pk]) not in page
    # The very first thing: above the greeting and everything after it.
    assert page.index('data-testid="dash-live-meeting"') < page.index('data-testid="hub-head"')

    board_page = _home(_client(b[1]))
    assert reverse("meeting_live", args=[m.pk]) in board_page
    assert board_page.index('data-testid="dash-live-meeting"') < board_page.index(
        'data-testid="hub-head"'
    )
    assert "as soon as they open it" in board_page  # D-ONE-AGENDA: no I'm here
    assert reverse("meeting_live", args=[m.pk]) in _home(manager)

    # Owners land on a page they may open.
    assert owner.get(reverse("meeting_detail", args=[m.pk])).status_code == 200

    # Gone when the meeting ends.
    _post(m_clients, m, "end_review")
    assert 'data-testid="dash-live-meeting"' not in _home(owner)
    assert 'data-testid="dash-live-meeting"' not in _home(_client(b[1]))


def test_an_executive_session_is_shown_to_the_board_only(w):
    b = w["board"]
    m = _meeting(b[0], kind="executive", title="Executive session")
    _post(_client(b[0]), m, "start")
    assert 'data-testid="dash-live-meeting"' not in _home(_client(w["owner"]))
    assert reverse("meeting_live", args=[m.pk]) in _home(_client(b[1]))


def test_a_meeting_left_running_stops_showing_after_twelve_hours(w):
    b = w["board"]
    m = _meeting(b[0])
    _post(_client(b[0]), m, "start")
    LiveMeeting.objects.filter(meeting=m).update(
        started_at=timezone.now() - datetime.timedelta(hours=13)
    )
    assert live_meeting.joinable_now(w["owner"]) == []


def test_the_join_link_only_offers_an_https_address(w):
    b = w["board"]
    m = _meeting(b[0])
    Meeting.objects.filter(pk=m.pk).update(join_url="https://meet.example.org/oak-creek")
    _post(_client(b[0]), m, "start")
    page = _home(_client(w["owner"]))
    assert 'data-testid="dash-live-online"' in page
    Meeting.objects.filter(pk=m.pk).update(join_url="http://meet.example.org/plain")
    assert live_meeting.joinable_now(w["owner"])[0]["join_url"] == ""


# --- 2. No re-check during a live meeting -------------------------------------------------------


def test_i_m_here_takes_the_session_sign_in_while_the_meeting_is_live(w):
    b = w["board"]
    m = _meeting(b[0])
    _post(_client(b[0]), m, "start")
    signed_in_earlier = _client(b[1], age=2 * 3600)  # well past the 5-15 minute window
    r = _post(signed_in_earlier, m, "check_in")
    assert r.status_code == 302 and "reauthenticate" not in r["Location"]
    checkin = MeetingCheckIn.objects.unscoped("test").get(meeting=m, person=b[1].person)
    assert checkin.fresh_method == "totp"
    assert checkin.basis == live_meeting.LIVE_SESSION  # 0.106.0 review EXP-006
    event = AuditEvent.objects.filter(action="meeting.checked_in").latest("pk")
    assert event.metadata["basis"] == live_meeting.LIVE_SESSION


def test_a_password_only_session_is_still_asked(w):
    b = w["board"]
    m = _meeting(b[0])
    _post(_client(b[0]), m, "start")
    r = _post(_client(b[1], age=None), m, "check_in")
    assert r.status_code == 302 and "reauthenticate" in r["Location"]
    assert not MeetingCheckIn.objects.unscoped("test").filter(person=b[1].person).exists()


def test_a_sign_in_older_than_twelve_hours_is_asked_again(w):
    b = w["board"]
    m = _meeting(b[0])
    _post(_client(b[0]), m, "start")
    r = _post(_client(b[1], age=13 * 3600), m, "check_in")
    assert r.status_code == 302 and "reauthenticate" in r["Location"]
    assert not MeetingCheckIn.objects.unscoped("test").filter(person=b[1].person).exists()


def test_past_the_live_window_the_fresh_check_applies_again(w):
    b = w["board"]
    m = _meeting(b[0])
    _post(_client(b[0]), m, "start")
    LiveMeeting.objects.filter(meeting=m).update(
        started_at=timezone.now()
        - datetime.timedelta(hours=live_meeting.LIVE_WINDOW_HOURS, minutes=1)
    )
    stale = _client(b[1], age=3600)
    assert not live_meeting.live_session_covers(m, _request(stale, b[1]))
    r = _post(stale, m, "check_in")
    assert r.status_code == 302 and "reauthenticate" in r["Location"]
    # A fresh check still works as before.
    r = _post(_client(b[1]), m, "check_in")
    assert MeetingCheckIn.objects.unscoped("test").filter(person=b[1].person).exists()


def test_only_that_meeting_while_it_runs(w):
    b = w["board"]
    m = _meeting(b[0])
    other = _meeting(b[0], title="Another meeting")
    _post(_client(b[0]), m, "start")
    stale = _client(b[1], age=3600)
    req = _request(stale, b[1])
    assert live_meeting.live_session_covers(m, req)
    assert not live_meeting.live_session_covers(other, req)  # not started
    _post(_client(b[0]), m, "end_review")
    assert not live_meeting.live_session_covers(m, req)  # ended


def test_other_sensitive_steps_keep_their_fresh_check_during_the_meeting(w):
    b = w["board"]
    m = _meeting(b[0])
    _post(_client(b[0]), m, "start")
    req = _request(_client(b[1], age=3600), b[1])
    assert live_meeting.live_session_covers(m, req)
    # The plain check (keys, payments, settings...) is unchanged.
    with pytest.raises(PermissionError):
        fresh_mfa.require(req, error=PermissionError)
    # A settled phone-vote dispute (from My items, not the live screen) keeps its rule's check.
    original = approval_rules.fresh_on
    try:
        approval_rules.fresh_on = lambda key: True
        with pytest.raises(PermissionError):
            approval_rules.require_fresh("live.dispute", req, error=PermissionError)
    finally:
        approval_rules.fresh_on = original


def test_put_to_an_owner_vote_with_its_fresh_rule_on(w, monkeypatch):
    original = approval_rules.fresh_on
    monkeypatch.setattr(
        approval_rules, "fresh_on", lambda key: key == "live.owner_vote" or original(key)
    )
    _owner_rules()
    b = w["board"]
    m, c = _running(w, chair_age=2 * 3600)
    item = agenda.add_item(
        title="Allow sheds",
        kind="other",
        meeting=m,
        needs_decision=True,
        motion_text="Moved: allow sheds.",
        actor=b[0],
    )
    _post(c[0], m, "item", item=item.pk)
    r = _post(c[0], m, "owner_vote")
    assert "reauthenticate" not in r["Location"]
    assert live_meeting.open_decision(m) is not None
    event = AuditEvent.objects.filter(action="meeting.owner_vote_asked").latest("pk")
    assert event.metadata["basis"] == live_meeting.LIVE_SESSION
    _post(c[0], m, "withdraw_vote")
    # Past the live window the rule's fresh check asks again.
    LiveMeeting.objects.filter(meeting=m).update(
        started_at=timezone.now() - datetime.timedelta(hours=7)
    )
    r = _post(c[0], m, "owner_vote")
    assert "reauthenticate" in r["Location"]
    assert live_meeting.open_decision(m) is None


def test_the_approval_rule_says_so():
    assert "stands in for the fresh check" in approval_rules.REGISTRY["live.owner_vote"].note
    assert "governance.live_meeting:require_fresh_unless_live" in fresh_mfa.REGISTRY
    assert "governance.live_meeting:check_in" not in fresh_mfa.REGISTRY


# --- 3. Make this a motion ----------------------------------------------------------------------


def _discussion_item(by, *, meeting=None, title="Replace the entrance sign", lot=None):
    item = agenda.add_item(
        title=title, kind="other", meeting=meeting, needs_decision=False, actor=by
    )
    if lot is not None:
        AgendaItem.objects.unscoped("t").filter(pk=item.pk).update(subject_lot=lot)
        item.refresh_from_db()
    return item


def test_a_discussion_item_brought_forward_becomes_a_motion_and_is_voted(w):
    b = w["board"]
    item = _discussion_item(b[0])
    m, c = _running(w)
    assert _post(c[0], m, "forward", choice=f"item:{item.pk}").status_code == 302
    _post(c[0], m, "item", item=item.pk)
    page = _live_page(c[0], m)
    assert 'data-testid="live-make-motion"' in page and 'data-testid="live-open"' not in page
    # Only the chair sees it.
    assert 'data-testid="live-make-motion"' not in _live_page(c[1], m)

    r = _post(c[0], m, "make_motion", motion=MOTION)
    assert r.status_code == 302
    item.refresh_from_db()
    assert item.needs_decision and item.motion_text == MOTION
    assert item.brought_forward  # the flag stays
    page = _live_page(c[0], m)
    assert 'data-testid="live-open"' in page and 'data-testid="live-make-motion"' not in page

    _post(c[0], m, "open_vote")
    decision = live_meeting.open_decision(m)
    assert decision is not None and decision.text == MOTION
    for client in c:
        _post(client, m, "cast", choice="approve", decision=decision.pk)
    _post(c[0], m, "close_vote")
    item.refresh_from_db()
    assert item.state in (AgendaState.ADOPTED, AgendaState.RECORDED)

    _post(c[0], m, "end_review")
    text, _private = live_minutes.assemble_texts(m)
    assert f"Replace the entrance sign ({agenda.FORWARD_MARK})" in text

    event = AuditEvent.objects.get(action="meeting.item_made_motion")
    assert event.metadata["item_id"] == item.pk and event.metadata["brought_forward"] is True
    assert "entrance" not in str(event.metadata).lower()


def test_an_item_added_from_the_floor_without_a_motion_becomes_one(w):
    m, c = _running(w)
    _post(c[0], m, "floor", title="Speed bumps on Alpha Way", motion="")
    item = AgendaItem.objects.unscoped("t").get(meeting=m, title="Speed bumps on Alpha Way")
    assert not item.needs_decision
    _post(c[0], m, "item", item=item.pk)
    _post(c[0], m, "make_motion", motion="Moved: get two quotes for speed bumps.")
    item.refresh_from_db()
    assert item.needs_decision and item.added_at_meeting


def test_only_the_chair_makes_a_motion(w):
    b = w["board"]
    m, c = _running(w)
    item = _discussion_item(b[0], meeting=m)
    _post(c[0], m, "item", item=item.pk)
    # Another board member (checked in, not the chair), the manager, an owner.
    _post(c[1], m, "make_motion", motion=MOTION)
    assert _post(_client(w["manager"]), m, "make_motion", motion=MOTION).status_code in (302, 403)
    assert _post(_client(w["owner"]), m, "make_motion", motion=MOTION).status_code == 404
    # A board member who never checked in and isn't the chair.
    late = _client(b[2])
    LiveMeeting.objects.filter(meeting=m).update(chair=b[0])
    _post(late, m, "make_motion", motion=MOTION)
    item.refresh_from_db()
    assert not item.needs_decision
    assert not AuditEvent.objects.filter(action="meeting.item_made_motion").exists()


def test_an_empty_motion_or_an_item_with_one_is_refused(w):
    b = w["board"]
    m, c = _running(w)
    item = _discussion_item(b[0], meeting=m)
    _post(c[0], m, "item", item=item.pk)
    _post(c[0], m, "make_motion", motion="   ")
    item.refresh_from_db()
    assert not item.needs_decision
    _post(c[0], m, "make_motion", motion=MOTION)
    _post(c[0], m, "make_motion", motion="Moved: something else.")
    item.refresh_from_db()
    assert item.motion_text == MOTION
    assert AuditEvent.objects.filter(action="meeting.item_made_motion").count() == 1


def test_never_on_the_chair_s_own_matter(w):
    b = w["board"]
    m, _c = _running(w)
    item = _discussion_item(b[0], meeting=m, title="Fence at 1 Alpha Way", lot=w["lots"][0])
    # The chair moves to their own matter only to hand over; the service refuses.
    LiveMeeting.objects.filter(meeting=m).update(current_item=item)
    from governance import live_chair

    with pytest.raises(agenda.AgendaError):
        live_chair.make_motion(m, MOTION, actor=b[0], request=None)
    item.refresh_from_db()
    assert not item.needs_decision
    # The refusal is audited (outside the step's transaction), never the motion.
    assert AuditEvent.objects.filter(outcome="denied", metadata__action="live_make_motion").exists()
    assert not AuditEvent.objects.filter(action="meeting.item_made_motion").exists()


def test_a_meeting_marked_held_or_canceled_is_not_live_for_the_exemption(w):
    """0.106.0 review EXP-004: the status counts, as on the Dashboard."""
    from governance.models import Meeting, MeetingStatus

    b = w["board"]
    m = _meeting(b[0])
    _post(_client(b[0]), m, "start")
    req = _request(_client(b[1], age=3600), b[1])
    assert live_meeting.live_session_covers(m, req)
    Meeting.objects.filter(pk=m.pk).update(status=MeetingStatus.CANCELLED)
    m.refresh_from_db()
    assert not live_meeting.live_session_covers(m, req)


def test_a_check_in_on_the_session_sign_in_ends_with_the_live_window(w):
    """0.106.0 review EXP-002: never hours past the meeting's live window."""
    import datetime

    from governance.models_live import LiveMeeting

    b = w["board"]
    m = _meeting(b[0])
    _post(_client(b[0]), m, "start")
    LiveMeeting.objects.filter(meeting=m).update(
        started_at=timezone.now() - datetime.timedelta(hours=5)
    )
    _post(_client(b[1], age=3600), m, "check_in")
    row = MeetingCheckIn.objects.unscoped("test").get(person=b[1].person)
    live = LiveMeeting.objects.get(meeting=m)
    assert row.expires_at <= live.started_at + datetime.timedelta(
        hours=live_meeting.LIVE_WINDOW_HOURS
    )


def test_an_owner_vote_rule_with_no_fresh_check_is_recorded_as_none(w):
    """0.106.0 review EXP-005: "live_session" only when a check was waived."""
    b = w["board"]
    m = _meeting(b[0])
    _post(_client(b[0]), m, "start")
    req = _request(_client(b[1], age=3600), b[1])
    original = approval_rules.fresh_on
    try:
        approval_rules.fresh_on = lambda key: False
        assert live_meeting.require_fresh_unless_live(m, req, rule="live.owner_vote") == ""
    finally:
        approval_rules.fresh_on = original


# --- 0.108.0: a removed passkey or app ends its sign-in (0.106.0 review EXP-003) ----------------


def _client_with(user, authenticator, *, age: float = 0) -> Client:
    """A browser whose session's second factor was ``authenticator`` (allauth
    records its id with every use)."""
    c = Client()
    c.force_login(user)
    session = c.session
    session[fresh_mfa.SESSION_KEY] = [
        {
            "method": "mfa",
            "type": authenticator.type,
            "id": authenticator.pk,
            "at": time.time() - age,
        }
    ]
    session.save()
    return c


def test_removing_the_passkey_ends_its_live_meeting_sign_in(w):
    from allauth.mfa.models import Authenticator

    b = w["board"]
    m = _meeting(b[0])
    _post(_client(b[0]), m, "start")
    key = Authenticator.objects.create(user=b[1], type=Authenticator.Type.WEBAUTHN, data={})
    Authenticator.objects.create(user=b[1], type=Authenticator.Type.WEBAUTHN, data={})  # remains
    c = _client_with(b[1], key, age=3600)
    assert live_meeting.live_session_covers(m, _request(c, b[1]))
    key.delete()
    assert not live_meeting.live_session_covers(m, _request(c, b[1]))
    r = _post(c, m, "check_in")
    assert r.status_code == 302 and "reauthenticate" in r["Location"]
    assert not MeetingCheckIn.objects.unscoped("test").filter(person=b[1].person).exists()


def test_removing_the_passkey_ends_its_fresh_check_and_a_remaining_one_still_counts(w):
    from allauth.mfa.models import Authenticator

    user = w["board"][1]
    removed = Authenticator.objects.create(user=user, type=Authenticator.Type.WEBAUTHN, data={})
    kept = Authenticator.objects.create(user=user, type=Authenticator.Type.WEBAUTHN, data={})
    c = _client_with(user, removed)
    assert fresh_mfa.is_fresh(_request(c, user))
    removed.delete()
    req = _request(c, user)
    assert fresh_mfa.last_factor(req) is None
    assert not fresh_mfa.is_fresh(req)
    assert fresh_mfa.fresh_type(req) is None
    # Confirming with the passkey that remains is fresh again.
    assert fresh_mfa.is_fresh(_request(_client_with(user, kept), user))


def test_a_check_in_past_the_live_window_records_a_fresh_basis(w):
    """0.106.0 review EXP-006/EXP-009: the row says what let it through."""
    b = w["board"]
    m = _meeting(b[0])
    _post(_client(b[0]), m, "start")
    LiveMeeting.objects.filter(meeting=m).update(
        started_at=timezone.now()
        - datetime.timedelta(hours=live_meeting.LIVE_WINDOW_HOURS, minutes=1)
    )
    _post(_client(b[1]), m, "check_in")  # a check just now
    checkin = MeetingCheckIn.objects.unscoped("test").get(meeting=m, person=b[1].person)
    assert checkin.basis == live_meeting.FRESH


def test_a_demo_switched_session_is_never_covered(w, monkeypatch):
    """EXP-009: a board member viewing as a persona gets no exemption."""
    from core import demo_mode

    b = w["board"]
    m = _meeting(b[0])
    _post(_client(b[0]), m, "start")
    req = _request(_client(b[1], age=60), b[1])
    assert live_meeting.live_session_covers(m, req)
    monkeypatch.setattr(demo_mode, "switched", lambda request: True)
    assert not live_meeting.live_session_covers(m, req)


def test_a_recovery_code_or_emailed_code_never_counts(w):
    """EXP-009: only a passkey or app use counts toward the 12 hours."""
    b = w["board"]
    m = _meeting(b[0])
    _post(_client(b[0]), m, "start")
    for kind in ("recovery_codes", "code"):
        req = _request(_client(b[1], age=60, kind=kind), b[1])
        assert not live_meeting.live_session_covers(m, req), kind
