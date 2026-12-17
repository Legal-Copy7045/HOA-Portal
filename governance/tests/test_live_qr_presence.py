"""A board member who checks in with the meeting's QR code, or whom the chair
adds by hand, is present at a live board meeting: in Who's here, the quorum,
the vote's "present, did not vote", and the minutes (owner 2026-12-12: "If I
checked in my QR code, I should be marked as present"). Voting on their own
device still needs "I'm here" (D-LIVE). Fictional data only."""

from __future__ import annotations

import re
from pathlib import Path

import pytest
from django.conf import settings
from django.urls import reverse

from governance import checkin, live_meeting
from governance.models import BoardVote, LiveMinutes, VoteChoice
from governance.tests.test_live_meeting_090 import _client, _item, _post, _running
from governance.tests.test_live_meeting_090 import w as w

pytestmark = pytest.mark.django_db


def _page(client, m) -> str:
    return client.get(reverse("meeting_live", args=[m.pk])).content.decode()


def _row(html: str, name: str) -> str:
    """The Who's here list item for ``name``."""
    found = re.search(r'data-testid="live-attendance-list">(.*?)</ul>', html, re.S)
    assert found, "Who's here list missing"
    for li in re.findall(r"<li[^>]*>.*?</li>", found.group(1), re.S):
        if name in li:
            return li
    raise AssertionError(f"{name} not in Who's here")


def test_a_qr_check_in_counts_as_present_and_toward_quorum(w):
    b = w["board"]
    m, c = _running(w, present=1)
    assert live_meeting.quorum(m)["present"] == 1
    checkin.arrive(m, checkin.current_code(m), actor=b[1])
    q = live_meeting.quorum(m)
    assert (q["present"], q["needed"], q["met"]) == (2, 2, True)
    assert b[1].person.pk in live_meeting.present_ids(m)
    row = next(a for a in live_meeting.attendance(m) if a["person_id"] == b[1].person.pk)
    assert row["present"] and row["how"] == "Checked in by QR code" and row["mode"] == "qr"
    html = _page(c[0], m)
    li = _row(html, b[1].person.display_name)
    assert 'data-present="yes"' in li and "Not here" not in li
    assert ">Here<" in li  # how they came is in the log, not on screen (owner 2026-12-16)
    # Board members are in the list itself, never again in the line below.
    assert 'data-testid="live-arrivals"' not in html


def test_a_member_added_by_the_chair_is_present(w):
    b = w["board"]
    m, c = _running(w, present=1)
    _post(c[0], m, "walk_in", person=b[2].person.pk)
    row = next(a for a in live_meeting.attendance(m) if a["person_id"] == b[2].person.pk)
    assert row["present"] and row["how"] == "Added by the chair"
    assert live_meeting.quorum(m)["met"]


def test_owners_who_arrive_are_listed_below_and_not_counted_for_the_board(w):
    m, c = _running(w, present=1)
    checkin.arrive(m, checkin.current_code(m), actor=w["owner"])
    assert live_meeting.quorum(m)["present"] == 1
    html = _page(c[0], m)
    assert 'data-testid="live-arrivals"' in html
    assert "Everyone else here (1)" in html
    assert w["owner"].person.display_name in html


def test_not_present_takes_a_qr_member_back_out_of_the_quorum(w):
    b = w["board"]
    m, _c = _running(w, present=1)
    arrival, _new = checkin.arrive(m, checkin.current_code(m), actor=b[1])
    assert live_meeting.quorum(m)["met"]
    checkin.not_present(m, arrival.pk, reason="Checked in from the car park", actor=b[0])
    assert not live_meeting.quorum(m)["met"]
    assert b[1].person.pk not in live_meeting.present_ids(m)


def test_a_qr_member_who_does_not_vote_is_present_not_voting(w):
    b = w["board"]
    m, c = _running(w, present=2)
    checkin.arrive(m, checkin.current_code(m), actor=b[2])
    item = _item(m, b[0])
    _post(c[0], m, "item", item=item.pk)
    _post(c[0], m, "open_vote")
    decision = live_meeting.open_decision(m)
    tally = {r.name: r.choice for r in live_meeting.live_tally(decision).rows}
    assert tally[b[2].person.display_name] == "Not voted yet"
    # The QR check-in alone never casts a vote (D-LIVE: "I'm here" first).
    page = _page(c[2], m)
    assert 'data-testid="live-qr-vote-hint"' in page
    assert 'data-testid="live-checkin"' in page
    r = _post(c[2], m, "cast", choice="approve", decision=decision.pk)
    assert not live_meeting.latest_ballots(decision).get(b[2].person.pk)
    assert r.status_code in (200, 302, 400, 403)
    for client in c[:2]:
        _post(client, m, "cast", choice="approve", decision=decision.pk)
    _post(c[0], m, "close_vote")
    vote = BoardVote.objects.get(decision=decision, person=b[2].person)
    assert vote.choice == VoteChoice.NOT_VOTING


def test_the_minutes_list_a_qr_member_as_present(w):
    b = w["board"]
    m, c = _running(w, present=1)
    checkin.arrive(m, checkin.current_code(m), actor=b[1])
    _post(c[0], m, "end_review")
    text = LiveMinutes.objects.get(meeting=m).text
    name = b[1].person.display_name
    present = next(line for line in text.splitlines() if line.startswith("Present (board)"))
    assert f"{name} (QR code," in present
    absent = [line for line in text.splitlines() if line.startswith("Absent (board)")]
    assert not absent or name not in absent[0]
    assert "Quorum: 2 of 3" in text


def test_an_arrival_before_the_chair_starts_still_counts(w):
    """The code opens 30 minutes early: arriving before the live start is
    arriving for this meeting."""
    from governance.tests.test_live_meeting_090 import _meeting

    b = w["board"]
    m = _meeting(b[0])
    checkin.arrive(m, checkin.current_code(m), actor=b[1])
    c0 = _client(b[0])
    _post(c0, m, "start")
    _post(c0, m, "check_in")
    assert live_meeting.quorum(m)["present"] == 2


def test_the_name_never_wraps_letter_by_letter():
    css = (Path(settings.BASE_DIR) / "static/css/site.css").read_text()
    assert ".list.attendance > li { flex-wrap: wrap;" in css
    assert re.search(r"\.list\.attendance > li > \.grow \{ flex: 1 1 8rem;", css)


# --- Checked in themselves: never "by phone", the chair never records their vote ---------------


def test_the_chair_cannot_mark_a_qr_member_present_by_phone(w):
    b = w["board"]
    m, c = _running(w, present=1)
    checkin.arrive(m, checkin.current_code(m), actor=b[1])
    html = _page(c[0], m)
    phone_select = re.search(r'id="live-phone".*?</select>', html, re.S)
    assert phone_select is None or b[1].person.display_name not in phone_select.group(0)
    with pytest.raises(live_meeting.LiveMeetingError):
        live_meeting.mark_present_by_phone(m, b[1].person, actor=b[0])


def test_the_chair_cannot_record_or_change_the_vote_of_a_self_checked_in_member(w):
    """Steve's case: marked present by phone (while QR check-ins did not
    count), then checked in on his own phone. He votes there; the chair's
    phone buttons are gone and the server refuses them."""
    from governance.models import CheckInHow, MeetingCheckIn

    b = w["board"]
    m, c = _running(w, present=1)
    _post(c[0], m, "phone_present", person=b[1].person.pk)
    assert b[1].person.pk in live_meeting.phone_ids(m)
    # Then checks in with the QR code, and with "I'm here" on the device.
    checkin.arrive(m, checkin.current_code(m), actor=b[1])
    assert b[1].person.pk not in live_meeting.phone_ids(m)
    _post(c[1], m, "check_in")
    assert MeetingCheckIn.objects.filter(
        meeting=m, person=b[1].person, how=CheckInHow.DEVICE
    ).exists()
    row = next(a for a in live_meeting.attendance(m) if a["person_id"] == b[1].person.pk)
    assert row["mode"] == "device" and not row["by_phone"]
    item = _item(m, b[0])
    _post(c[0], m, "item", item=item.pk)
    _post(c[0], m, "open_vote")
    decision = live_meeting.open_decision(m)
    html = _page(c[0], m)
    assert 'data-testid="live-phone-votes"' not in html
    assert "(by phone)" not in html
    _post(c[1], m, "cast", choice="approve", decision=decision.pk)
    with pytest.raises(live_meeting.LiveMeetingError):
        live_meeting.record_phone_vote(
            m, b[1].person, "object", decision_id=decision.pk, actor=b[0]
        )
    _post(c[0], m, "phone_vote", person=b[1].person.pk, choice="object", decision=decision.pk)
    mine = live_meeting.latest_ballots(decision)[b[1].person.pk]
    assert mine.choice == "approve" and mine.how == "own"
    tally = {r.name: r for r in live_meeting.live_tally(decision).rows}
    assert not tally[b[1].person.display_name].by_phone


def test_a_qr_member_alone_cannot_have_a_vote_recorded_by_the_chair(w):
    b = w["board"]
    m, c = _running(w, present=2)
    checkin.arrive(m, checkin.current_code(m), actor=b[2])
    item = _item(m, b[0])
    _post(c[0], m, "item", item=item.pk)
    _post(c[0], m, "open_vote")
    decision = live_meeting.open_decision(m)
    with pytest.raises(live_meeting.LiveMeetingError):
        live_meeting.record_phone_vote(
            m, b[2].person, "approve", decision_id=decision.pk, actor=b[0]
        )


def test_a_member_on_the_phone_still_gets_chair_recorded_votes(w):
    b = w["board"]
    m, c = _running(w, present=1)
    _post(c[0], m, "phone_present", person=b[1].person.pk)
    item = _item(m, b[0])
    _post(c[0], m, "item", item=item.pk)
    _post(c[0], m, "open_vote")
    decision = live_meeting.open_decision(m)
    assert 'data-testid="live-phone-votes"' in _page(c[0], m)
    live_meeting.record_phone_vote(m, b[1].person, "approve", decision_id=decision.pk, actor=b[0])
    assert live_meeting.latest_ballots(decision)[b[1].person.pk].how == "recorded"


# --- A closed item: its result, not its buttons --------------------------------------------------


def test_a_closed_item_shows_its_result_and_hides_the_motion_box_and_buttons(w):
    b = w["board"]
    m, c = _running(w)
    item = _item(m, b[0])
    _post(c[0], m, "item", item=item.pk)
    html = _page(c[0], m)
    assert 'data-testid="live-open"' in html and 'data-testid="live-motion"' in html
    _post(c[0], m, "open_vote")
    decision = live_meeting.open_decision(m)
    for client in c:
        _post(client, m, "cast", choice="approve", decision=decision.pk)
    _post(c[0], m, "close_vote")
    html = _page(c[0], m)
    current = re.search(r'data-testid="live-current">(.*?)</section>', html, re.S).group(1)
    assert 'data-testid="live-item-result"' in current
    assert "Vote closed: Adopted" in current and "For 3, against 0" in current
    assert 'data-testid="live-choose-next"' in current
    for testid in ("live-open", "live-owner-vote", "live-table", "live-no-action", "live-motion"):
        assert f'data-testid="{testid}"' not in current, testid
    # The agenda and Progress say Approved, not Now.
    agenda_html = re.search(r'data-testid="live-agenda">(.*?)</ol>', html, re.S).group(1)
    assert "Approved" in agenda_html and ">Now<" not in agenda_html
    assert "1 approved" in html
    # The notes stay open for the minutes.
    assert 'data-testid="live-notes"' in current
    # The server refuses them too.
    _post(c[0], m, "no_action")
    _post(c[0], m, "open_vote")
    assert live_meeting.open_decision(m) is None


# --- After "I'm here" by QR code: on to the meeting -------------------------------------------


def test_a_qr_check_in_lands_on_the_live_page_or_the_meeting(w):
    m, c = _running(w, present=1)
    code = checkin.current_code(m)
    url = reverse("meeting_here", args=[m.pk, code])
    r = c[1].post(url, {"code": code})
    assert r.status_code == 302 and r.url == reverse("meeting_live", args=[m.pk])
    manager = _client(w["manager"])
    r = manager.post(url, {"code": code})
    assert r.url == reverse("meeting_live", args=[m.pk])
    owner = _client(w["owner"])
    r = owner.post(url, {"code": code})
    assert r.url == reverse("meeting_detail", args=[m.pk])
    assert owner.get(r.url).status_code == 200
    # Already checked in: the same.
    r = owner.post(url, {"code": code})
    assert r.url == reverse("meeting_detail", args=[m.pk])
    # A refused code stays on the check-in page with the reason.
    r = _client(w["owner2"]).post(url, {"code": "1.ab"})
    assert r.url.startswith(reverse("meeting_here", args=[m.pk, "1.ab"]))
    page = owner.get(url).content.decode()
    assert f'href="{reverse("meeting_detail", args=[m.pk])}"' in page
