"""Bring forward an item from the floor (owner 2026-12-12, D-FORWARD).

The chair of a running board meeting brings forward an existing agenda item
that wasn't scheduled for it (waiting for a meeting, on a later meeting,
left over from an earlier one) or a suggested one (an owner's topic, an ARC
request near its deadline...). It leaves the later meeting, whose workspace
says where it went; it keeps its privacy; the screen and the minutes say it
was brought forward from the floor and wasn't in the posted notice, and the
board may vote on it (owner's choice). Only the chair, never their own
matter; the manager reads; owners get 404 and never see a private title.
"""

from __future__ import annotations

import datetime
import json

import pytest
from django.core import mail
from django.urls import reverse
from django.utils import timezone

from audit.models import AuditEvent
from community.models import Role
from community.tests.factories import LotFactory, make_member
from governance import agenda, agenda_suggest, live_chair, live_meeting, live_minutes
from governance import services as governance
from governance.models import AgendaItem, AgendaState, TopicRequest
from governance.tests.test_live_meeting_090 import _client, _post, _vote_through

pytestmark = pytest.mark.django_db

PRIVATE_TITLE = "Quokka collections referral"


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
        "owner_lot": owner_lot,
    }


def _meeting(by, *, days, kind="board", title="Board meeting"):
    return governance.create_meeting(
        title=title,
        kind=kind,
        location="Clubhouse",
        starts_at=timezone.now() + datetime.timedelta(days=days),
        actor=by,
    )


def _now_running(w, *, kind="board"):
    from governance.models import Meeting

    b = w["board"]
    m = _meeting(b[0], days=5, kind=kind)
    Meeting.objects.filter(pk=m.pk).update(starts_at=timezone.now() - datetime.timedelta(minutes=5))
    m.refresh_from_db()
    clients = [_client(u) for u in b]
    assert _post(clients[0], m, "start").status_code == 302
    for c in clients:
        _post(c, m, "check_in")
    return m, clients


def _waiting(by, *, title="Repave the pool deck", private=False, meeting=None, lot=None):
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
        item.refresh_from_db()
    return item


def _forward_page(c, m) -> str:
    r = c.get(reverse("meeting_live_forward", args=[m.pk]))
    assert r.status_code == 200
    return r.content.decode()


# --- The chair brings an item forward ------------------------------------------------------------


def test_an_item_from_a_later_meeting_is_brought_forward_voted_and_minuted(w):
    b = w["board"]
    later = _meeting(b[0], days=30, title="January meeting")
    item = _waiting(b[0], title="Replace the entrance sign", meeting=later)
    m, c = _now_running(w)
    live_page = c[0].get(reverse("meeting_live", args=[m.pk]) + "?part=1").content.decode()
    assert 'data-testid="live-forward"' in live_page
    page = _forward_page(c[0], m)
    assert "Replace the entrance sign" in page and "On the agenda for" in page
    assert "not in the posted notice" in page and "5308(a)" in page

    r = _post(c[0], m, "forward", choice=f"item:{item.pk}")
    assert r.status_code == 302
    item.refresh_from_db()
    assert item.meeting_id == m.pk and item.brought_forward and item.added_at_meeting
    assert item.brought_forward_from_id == later.pk
    assert item.state == AgendaState.SENT and "Brought forward" in item.outcome_note
    # It left the later meeting; that meeting's workspace says where it went.
    assert item not in agenda.meeting_items(later)
    ws = c[0].get(reverse("meeting_detail", args=[later.pk]) + "?step=agenda").content.decode()
    assert 'data-testid="forwarded-away"' in ws and "Replace the entrance sign" in ws
    # The live page marks it, and the chair sees why it may be voted on.
    _post(c[0], m, "item", item=item.pk)
    chair = c[0].get(reverse("meeting_live", args=[m.pk]) + "?part=1").content.decode()
    assert 'data-testid="live-forwarded"' in chair and 'data-testid="live-forward-note"' in chair
    member = c[1].get(reverse("meeting_live", args=[m.pk]) + "?part=1").content.decode()
    assert "not in the posted notice" in member
    # Owner's choice: the board may vote on it.
    _vote_through(m, c, item)
    item.refresh_from_db()
    assert item.state in (AgendaState.ADOPTED, AgendaState.RECORDED)
    # The minutes say it was brought forward and wasn't in the notice.
    _post(c[0], m, "end_review")
    text, _private = live_minutes.assemble_texts(m)
    assert (
        "Replace the entrance sign (brought forward from the floor; not in the posted notice)"
        in (text)
    )
    content = agenda.publication_content(m)
    assert [r["brought_forward"] for r in content["items"]] == [False, True]  # Call to order
    # Audit: ids only.
    for action in ("agenda.item_brought_forward", "meeting.item_brought_forward"):
        event = AuditEvent.objects.get(action=action)
        assert event.metadata["item_id"] == item.pk
        assert event.metadata["from_meeting_id"] == later.pk
        assert "entrance" not in json.dumps(event.metadata).lower()


def test_a_waiting_item_comes_forward_and_a_discussion_item_stays_a_discussion(w):
    b = w["board"]
    item = agenda.add_item(
        title="Speed bumps on Alpha Way", kind="other", needs_decision=False, actor=b[0]
    )
    m, c = _now_running(w)
    assert "Waiting for a meeting" in _forward_page(c[0], m)
    _post(c[0], m, "forward", choice=f"item:{item.pk}")
    item.refresh_from_db()
    assert item.meeting_id == m.pk and item.brought_forward and item.brought_forward_from is None
    assert item.state == AgendaState.PROPOSED and item.motion_text == ""
    # The owners' agenda for the meeting marks it too.
    owner_page = _client(w["owner"]).get(reverse("meeting_detail", args=[m.pk])).content.decode()
    assert "Speed bumps on Alpha Way" in owner_page
    assert "brought forward from the floor; not in the posted notice" in owner_page


def test_a_private_item_stays_private_when_brought_forward_in_the_open_session(w):
    b = w["board"]
    item = _waiting(b[0], title=PRIVATE_TITLE, private=True)
    m, c = _now_running(w)
    assert "Private: executive session" in _forward_page(c[0], m)
    _post(c[0], m, "forward", choice=f"item:{item.pk}")
    item.refresh_from_db()
    assert item.meeting_id == m.pk and item.private
    # Not taken in the open session; owners never see it.
    _post(c[0], m, "item", item=item.pk)
    assert live_meeting.live_of(m).current_item_id is None
    owner = _client(w["owner"])
    for url in (
        reverse("meeting_detail", args=[m.pk]),
        reverse("meeting_live_status", args=[m.pk]) + "?part=1",
    ):
        r = owner.get(url)
        assert PRIVATE_TITLE not in r.content.decode(), url
    assert PRIVATE_TITLE not in json.dumps(agenda.publication_content(m), default=str)
    # In the executive session the chair takes it up.
    _post(c[0], m, "phase", executive="1")
    _post(c[0], m, "item", item=item.pk)
    assert live_meeting.live_of(m).current_item_id == item.pk


def test_an_executive_session_takes_only_private_items(w):
    b = w["board"]
    public = _waiting(b[0], title="Public pool hours")
    private = _waiting(b[0], title=PRIVATE_TITLE, private=True)
    m, c = _now_running(w, kind="executive")
    page = _forward_page(c[0], m)
    assert PRIVATE_TITLE in page and "Public pool hours" not in page
    _post(c[0], m, "forward", choice=f"item:{public.pk}")
    public.refresh_from_db()
    assert public.meeting_id is None and not public.brought_forward
    _post(c[0], m, "forward", choice=f"item:{private.pk}")
    private.refresh_from_db()
    assert private.meeting_id == m.pk


# --- Who may do it --------------------------------------------------------------------------------


def test_only_the_chair_brings_items_forward_and_owners_get_404(w):
    b = w["board"]
    item = _waiting(b[0], title="Mailbox replacement")
    m, c = _now_running(w)
    # Another board member: the page has no choices and the action is refused.
    assert 'data-testid="forward-unavailable"' in _forward_page(c[1], m)
    _post(c[1], m, "forward", choice=f"item:{item.pk}")
    item.refresh_from_db()
    assert item.meeting_id is None
    # The manager reads only; owners never reach it.
    manager = _client(w["manager"])
    assert 'data-testid="forward-unavailable"' in _forward_page(manager, m)
    assert _post(manager, m, "forward", choice=f"item:{item.pk}").status_code == 403
    owner = _client(w["owner"])
    assert owner.get(reverse("meeting_live_forward", args=[m.pk])).status_code == 404
    assert _post(owner, m, "forward", choice=f"item:{item.pk}").status_code == 404
    item.refresh_from_db()
    assert item.meeting_id is None and not item.brought_forward


def test_the_chair_never_brings_forward_their_own_matter(w):
    b = w["board"]
    own = _waiting(b[1], title=PRIVATE_TITLE, private=True, lot=w["lots"][0])
    m, c = _now_running(w)
    assert PRIVATE_TITLE not in _forward_page(c[0], m)
    _post(c[0], m, "forward", choice=f"item:{own.pk}")
    own.refresh_from_db()
    assert own.meeting_id is None and not own.brought_forward
    with pytest.raises(agenda.AgendaError):
        agenda.bring_forward(own, m, actor=b[0])


def test_items_out_for_consent_decided_or_already_here_are_not_offered(w):
    b = w["board"]
    m, c = _now_running(w)
    consent = _waiting(b[0], title="Consent item")
    agenda.send(consent, path="consent", actor=b[0])
    consent.refresh_from_db()
    here = _waiting(b[0], title="Already here", meeting=m)
    page = _forward_page(c[0], m)
    assert "Consent item" not in page and "Already here" not in page
    for item in (consent, here):
        with pytest.raises(agenda.AgendaError):
            agenda.bring_forward(item, m, actor=b[0])
    # A tampered choice is refused with a message, nothing changes.
    r = _post(c[0], m, "forward", choice="item:999999")
    assert r.status_code == 302
    r = _post(c[0], m, "forward", choice="src:../../x:1")
    assert r.status_code == 302


def test_only_while_the_meeting_is_under_way(w):
    b = w["board"]
    ahead = _meeting(b[0], days=3)
    item = _waiting(b[0])
    with pytest.raises(agenda.AgendaError, match="under way"):
        agenda.bring_forward(item, ahead, actor=b[0])
    assert live_chair.forward_options(ahead, b[0])["available"] is False


# --- Suggested items ----------------------------------------------------------------------------


def test_an_owners_topic_suggestion_is_brought_forward_and_the_owner_is_told(
    w, django_capture_on_commit_callbacks
):
    b = w["board"]
    req = agenda.request_topic(
        lot=w["owner_lot"], title="Streetlight out on Owner Lane", actor=w["owner"]
    )
    m, c = _now_running(w)
    keys = {s.key for s in agenda_suggest.suggestions(m, b[0], live=True)}
    assert f"topic:{req.pk}" in keys
    assert not any(k.startswith(("item:", "tabled:")) for k in keys)
    assert "Streetlight out on Owner Lane" in _forward_page(c[0], m)
    mail.outbox.clear()
    with django_capture_on_commit_callbacks(execute=True):
        _post(c[0], m, "forward", choice=f"topic:{req.pk}")
    req = TopicRequest.objects.unscoped("t").get(pk=req.pk)
    item = req.agenda_item
    assert item.meeting_id == m.pk and item.brought_forward
    assert req.state == "accepted"
    assert any(w["owner"].email in msg.to for msg in mail.outbox)
    # A suggestion key no longer offered is refused.
    with pytest.raises(agenda.AgendaError):
        agenda_suggest.bring_forward(m, f"topic:{req.pk}", actor=b[0])
    # Before the meeting starts, live suggestions are not offered.
    assert agenda_suggest.suggestions(_meeting(b[0], days=2), b[0], live=True) == []


# --- The branded band on the live page and the screen-share window (owner 2026-12-12) -----------


def test_the_live_page_and_screen_share_window_carry_the_community_band(w, settings):

    m, c = _now_running(w)
    for name in ("meeting_live", "meeting_present"):
        page = c[0].get(reverse(name, args=[m.pk])).content.decode()
        assert 'data-testid="meeting-band"' in page, name
        assert 'data-band-scheme="' in page and settings.SITE_NAME in page, name
        assert "site-logo-img" in page, name
    present = c[0].get(reverse("meeting_present", args=[m.pk])).content.decode()
    # The screen share loads the band colors; its content keeps present.css's own.
    assert present.index("schemes.css") < present.index("present.css")
    # The refreshed region never repeats the band.
    part = c[0].get(reverse("meeting_present", args=[m.pk]) + "?part=1").content.decode()
    assert "meeting-band" not in part


def test_the_band_is_readable_on_a_projector_in_every_scheme():
    from core import palettes

    css = palettes.SCHEMES_CSS.read_text()
    for p in palettes.PALETTES:
        assert f'.meeting-band[data-band-scheme="{p.key}"]' in css
        for mode in ("light", "dark"):
            band = palettes.band_tokens(p, mode)["--band-bg"]
            assert palettes.contrast("#ffffff", band) >= 7, (p.key, mode)


# --- Several at once (owner 2026-12-20) -----------------------------------------------------------


def test_the_chair_brings_several_items_forward_at_once(w):
    b = w["board"]
    first = _waiting(b[0], title="Mailbox replacement")
    second = _waiting(b[0], title="Snow removal contract")
    m, c = _now_running(w)
    page = _forward_page(c[0], m)
    assert 'type="checkbox" name="choice"' in page and 'type="radio"' not in page
    r = c[0].post(
        reverse("meeting_live_action", args=[m.pk, "forward"]),
        {"choice": [f"item:{first.pk}", f"item:{second.pk}", f"item:{first.pk}"]},
    )
    assert r.status_code == 302
    for item in (first, second):
        item.refresh_from_db()
        assert item.meeting_id == m.pk and item.brought_forward
    events = AuditEvent.objects.filter(action="meeting.item_brought_forward")
    assert events.count() == 2  # one per item, the repeated choice once


def test_one_refused_choice_brings_none_forward(w):
    b = w["board"]
    good = _waiting(b[0], title="Mailbox replacement")
    m, c = _now_running(w)
    c[0].post(
        reverse("meeting_live_action", args=[m.pk, "forward"]),
        {"choice": [f"item:{good.pk}", "item:999999"]},
    )
    good.refresh_from_db()
    assert good.meeting_id is None and not good.brought_forward
    with pytest.raises(live_chair.LiveMeetingError):
        live_chair.bring_forward_many(m, [], actor=b[0])
    with pytest.raises(live_chair.LiveMeetingError):
        live_chair.bring_forward_many(
            m, [f"item:{n}" for n in range(live_chair.FORWARD_MAX + 1)], actor=b[0]
        )
