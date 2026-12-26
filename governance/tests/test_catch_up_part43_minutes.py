"""Catch-up part 43, minutes by the day held, and what they list (#680, #681)."""

import datetime
from zoneinfo import ZoneInfo

import pytest
import time_machine
from django.utils import timezone

from governance import (
    agenda,
    live_chair,
    live_meeting,
    live_minutes,
    minutes_item,
    statute_rules,
)
from governance import services as gov
from governance.models import BoardVote
from governance.tests.test_live_meeting_090 import (
    _item,
    _meeting,
    _post,
    _running,
    _vote_through,
    w,
)

pytestmark = pytest.mark.django_db
DAY = datetime.timedelta(days=1)
ET = ZoneInfo("America/New_York")
__all__ = ["w"]


def _annual(w, days=30, **kw):
    return gov.create_meeting(
        title="Annual meeting",
        kind=kw.pop("kind", "annual"),
        location="Clubhouse",
        starts_at=kw.pop("starts_at", timezone.now() + days * DAY),
        agenda=kw.pop("agenda", "1. Budget for next year\n2. Removal of a director"),
        actor=w["board"][0],
        **kw,
    )


# --- Quorum ----------------------------------------------------------------------------------


def _failed(w, *dates):
    rows = [_annual(w, starts_at=d) for d in dates]
    return rows


# --- Votes -----------------------------------------------------------------------------------


def _outcome(w, choices, present=3):
    m, c = _running(w, present=present)
    item = _item(m, w["board"][0])
    d = _vote_through(m, c, item, choices)
    d.refresh_from_db()
    return d.result


# --- Minutes --------------------------------------------------------------------------------


def _end(m, w, chair=0):
    return live_chair.end_and_review(m, actor=w["board"][chair])


def test_minutes_name_who_called_the_meeting_to_order(w):
    b = w["board"]
    m, _c = _running(w)
    live_meeting.take_chair(m, actor=b[1])
    text = _end(m, w, 1).text
    line = next(x for x in text.splitlines() if x.startswith("Called to order"))
    assert b[0].person.display_name in line, line


def test_own_device_vote_after_a_phone_vote_is_not_marked_by_phone(w):
    b = w["board"]
    m, c = _running(w, present=2)
    item = _item(m, b[0])
    _post(c[0], m, "phone_present", person=b[2].person.pk)
    _post(c[0], m, "item", item=item.pk)
    _post(c[0], m, "open_vote")
    d = live_meeting.open_decision(m)
    _post(c[0], m, "phone_vote", person=b[2].person.pk, choice="approve", decision=d.pk)
    _post(c[2], m, "cast", choice="object", decision=d.pk)  # joins and votes themselves
    _post(c[0], m, "close_vote")
    v = BoardVote.objects.unscoped("t").get(decision=d, person=b[2].person)
    assert (v.choice, v.how) == ("object", "own")
    text = _end(m, w).text
    assert f"{b[2].person.display_name} (by phone)" not in text


def test_minutes_are_dated_the_day_the_meeting_was_held(w):
    b = w["board"]
    m = _meeting(b[0], ago=60 * 24 * 3)  # planned three days ago, held today
    planned, held = m.starts_at, timezone.now()
    live_meeting.start(m, actor=b[0])
    title = _end(m, w).text.splitlines()[0]
    assert live_minutes._day(held) in title, (title, live_minutes._day(planned))
    # So do the item and the motion that approve them at the next meeting (SIR-507).
    m.refresh_from_db()
    for words in (minutes_item.title(m), minutes_item.motion(m)):
        assert minutes_item._day(held) in words and minutes_item._day(planned) not in words
    # And the owners' archive (0.196.0 review BUG-003).
    day = timezone.localdate(held).isoformat()
    assert agenda.publication_content(m)["meeting"]["date"] == day


def _adopted_consent(w, title, private=False):
    b = w["board"]
    item = agenda.add_item(
        title=title,
        kind="other",
        needs_decision=True,
        motion_text=f"Moved: {title}.",
        private=private,
        private_topic="collections" if private else "",
        actor=b[0],
    )
    d = agenda.send(item, path="consent", actor=b[0])
    for u in b:
        agenda.sign(d, approve=True, fresh=True, actor=u)
    item.refresh_from_db()
    assert item.state in ("adopted", "recorded")
    return item


def test_public_consent_is_in_the_next_board_minutes_once(w):
    _adopted_consent(w, "Buy a mower")
    m, _ = _running(w)
    assert "Buy a mower" in _end(m, w).text
    m2, _ = _running(w)
    assert "Buy a mower" not in _end(m2, w).text


def test_private_consent_is_in_the_board_only_part_of_live_minutes(w):
    _adopted_consent(w, "Quokka payment plan", private=True)
    m, _ = _running(w)
    minutes = _end(m, w)
    assert "Quokka" not in minutes.text
    assert "Quokka payment plan" in minutes.private


def test_private_consent_is_in_the_board_only_part_of_a_paper_meeting(w):
    _adopted_consent(w, "Quokka payment plan", private=True)
    m = _meeting(w["board"][0], ago=-1)
    draft = agenda.minutes_draft(m)
    assert [r["item"].title for r in draft["private"]] == ["Quokka payment plan"]


@pytest.mark.parametrize("kind", ["annual", "committee"])
def test_other_meetings_minutes_leave_out_the_boards_consents(w, kind):
    _adopted_consent(w, "Buy a mower")
    m = _meeting(w["board"][0], kind=kind, title="Other meeting")
    live_meeting.start(m, actor=w["board"][0])
    assert "Actions taken without a meeting" not in _end(m, w).text


def test_owners_meeting_minutes_are_not_sent_as_a_board_meetings(w):
    b = w["board"]
    m = _meeting(b[0], kind="annual", title="Annual meeting")
    live_meeting.start(m, actor=b[0])
    minutes = _end(m, w)
    assert "board meeting" not in live_minutes._paper_subject(minutes)


def test_recording_is_kept_six_months_from_the_day_held(w):
    b = w["board"]
    m = _meeting(b[0], kind="annual", title="Annual meeting", ago=60 * 24 * 10)
    live_meeting.start(m, actor=b[0])
    row = statute_rules.add_recording(m, url="https://video.example/x", announced=True, actor=b[0])
    assert row.available_until >= statute_rules.add_months(timezone.localdate(), 6)


# --- § 5308(d) session -----------------------------------------------------------------------


def test_a_consent_is_in_the_owners_minutes_after_an_executive_session_between(w):
    """Adopted, then an executive session (never published), then a board meeting."""
    b = w["board"]
    now = timezone.now()
    with time_machine.travel(now - 5 * DAY, tick=False):
        _adopted_consent(w, "Buy a mower")
    with time_machine.travel(now - 2 * DAY, tick=False):
        x = _meeting(b[0], kind="executive", title="Executive session")
        live_meeting.start(x, actor=b[0])
        _end(x, w)
    m = _meeting(b[0])
    live_meeting.start(m, actor=b[0])
    assert "Buy a mower" in _end(m, w).text


def test_the_same_consent_is_there_without_the_executive_session(w):
    b = w["board"]
    with time_machine.travel(timezone.now() - 5 * DAY, tick=False):
        _adopted_consent(w, "Buy a mower")
    m = _meeting(b[0])
    live_meeting.start(m, actor=b[0])
    assert "Buy a mower" in _end(m, w).text
