"""How people attend, meeting places, the portal's join page and presence
(owner 2026-12-16, D-JOIN).

"if it's a virtual meeting, the link is a proxy link through our portal that
has them log in, to then click on the teams or zoom meeting"; "presence is
enough for quorum and its counted even if they leave"; the QR code only on
the screen share, with no "I'm here" tap after scanning; "I'm in the room"
only for a meeting with a place; places are their own list (no clubhouse).
Fictional data only."""

from __future__ import annotations

import datetime

import pytest
from django.urls import reverse
from django.utils import timezone

from comms import calendar_links
from governance import attendance_log, checkin, live_meeting
from governance import services as governance
from governance.elections import quorum_status
from governance.models import AttendanceEvent, AttendancePing, Meeting, MeetingPlace
from governance.tests.test_live_meeting_090 import _client, _post
from governance.tests.test_live_meeting_090 import w as w
from governance.views import MeetingForm

pytestmark = pytest.mark.django_db

LINK = "https://video.example.com/j/000000000"


def _form(**data):
    base = {
        "title": "December board meeting",
        "kind": "board",
        "starts_at": (timezone.localtime() + datetime.timedelta(days=5)).strftime("%Y-%m-%dT%H:%M"),
    }
    base.update(data)
    return MeetingForm(base)


def _create(by, **data):
    form = _form(**data)
    assert form.is_valid(), form.errors
    return governance.create_meeting(actor=by, **form.cleaned_data)


def _started(m, minutes_ago=5):
    Meeting.objects.filter(pk=m.pk).update(
        starts_at=timezone.now() - datetime.timedelta(minutes=minutes_ago)
    )
    m.refresh_from_db()
    return m


def _events(m, person):
    return list(
        AttendanceEvent.objects.unscoped("test")
        .filter(meeting=m, person=person)
        .order_by("at", "pk")
    )


# --- Meeting setup -------------------------------------------------------------------------------


def test_a_new_place_is_saved_once_and_picked_next_time(w):
    b = w["board"][0]
    m = _create(
        b,
        attend_mode="in_person",
        place="new",
        place_name="Township building",
        street="12 Example Road",
        town="Exampletown",
        zip_code="19000",
    )
    place = MeetingPlace.objects.get()
    assert m.place == place and m.attend_mode == "in_person" and not m.join_url
    assert m.location == "Township building, 12 Example Road, Exampletown 19000"
    assert m.has_place and not m.is_online
    again = _create(b, attend_mode="both", place=str(place.pk), join_url=LINK)
    assert MeetingPlace.objects.count() == 1
    assert again.place == place and again.is_online and again.has_place


@pytest.mark.parametrize(
    "data, field",
    [
        ({"attend_mode": "in_person"}, "place"),
        ({"attend_mode": "online"}, "join_url"),
        ({"attend_mode": "both", "place": "new", "street": "1 Road", "town": "T"}, "street"),
        (
            {
                "attend_mode": "in_person",
                "place": "new",
                "street": "https://video.example.com/j/1",
                "town": "Online",
                "zip_code": "19000",
            },
            "street",
        ),
        (
            {
                "attend_mode": "in_person",
                "place": "new",
                "street": "1 Road",
                "town": "T",
                "zip_code": "abc",
            },
            "street",
        ),
    ],
)
def test_the_form_asks_for_what_the_chosen_way_needs(w, data, field):
    form = _form(**data)
    assert not form.is_valid()
    assert field in form.errors


def test_an_in_person_meeting_keeps_no_link_and_online_keeps_no_place(w):
    b = w["board"][0]
    m = _create(
        b,
        attend_mode="in_person",
        place="new",
        street="1 Road",
        town="Exampletown",
        zip_code="19000",
        join_url=LINK,
    )
    assert not m.join_url and not m.is_online
    m2 = _create(b, attend_mode="online", join_url=LINK, place="new", street="2 Road")
    assert not m2.location and not m2.has_place and m2.place is None


def test_the_service_refuses_a_place_that_is_a_web_link(w):
    with pytest.raises(governance.GovernanceError):
        governance.create_meeting(
            title="Board meeting",
            kind="board",
            starts_at=timezone.now() + datetime.timedelta(days=3),
            attend_mode="in_person",
            new_place={"street": "www.video.example.com", "town": "T", "zip_code": "19000"},
            actor=w["board"][0],
        )


def test_older_callers_get_a_mode_from_what_they_gave(w):
    m = governance.create_meeting(
        title="Board meeting",
        kind="board",
        location="Somewhere",
        join_url=LINK,
        starts_at=timezone.now() + datetime.timedelta(days=3),
        actor=w["board"][0],
    )
    assert m.attend_mode == "both"


# --- The video link never leaves the portal -----------------------------------------------------


def test_notices_and_calendar_files_carry_the_join_page_never_the_video_link(w):
    m = _create(w["board"][0], attend_mode="online", join_url=LINK)
    values = governance.meeting_notice_values(m)["values"]
    join = governance.portal_join_url(m)
    assert values["join_link"] == join and join in values["meeting_where"]
    assert LINK not in str(values)
    item = calendar_links.item_for_meeting(m)
    assert item.join_url == join and LINK not in item.description and LINK not in item.location
    assert m.calendar_event is not None and m.calendar_event.join_url == ""
    page = _client(w["owner"]).get(reverse("meeting_detail", args=[m.pk])).content.decode()
    assert LINK not in page and reverse("meeting_join", args=[m.pk]) in page
    event = _client(w["owner"]).get(reverse("event_detail", args=[m.calendar_event_id]))
    assert LINK not in event.content.decode()


def test_the_join_page_shows_only_the_ways_the_meeting_has(w):
    b = w["board"][0]
    owner = _client(w["owner"])
    online = _create(b, attend_mode="online", join_url=LINK)
    html = owner.get(reverse("meeting_join", args=[online.pk])).content.decode()
    assert "Join the online meeting" in html and 'data-testid="join-room"' not in html
    assert LINK not in html  # given only once the join is logged (owner 2026-12-20)
    both = _create(
        b,
        attend_mode="both",
        join_url=LINK,
        place="new",
        street="1 Road",
        town="Exampletown",
        zip_code="19000",
    )
    html = owner.get(reverse("meeting_join", args=[both.pk])).content.decode()
    assert "Join the online meeting" in html and "I'm in the room instead" in html
    room = _create(b, attend_mode="in_person", place=str(MeetingPlace.objects.get().pk))
    html = owner.get(reverse("meeting_join", args=[room.pk])).content.decode()
    assert "Join the online meeting" not in html and "I'm in the room" in html


def test_joining_online_logs_the_person_then_opens_the_video_link(w):
    m = _started(_create(w["board"][0], attend_mode="online", join_url=LINK))
    owner = _client(w["owner"])
    page = reverse("meeting_join", args=[m.pk])
    r = owner.post(page, {"where": "online"})
    # Owner 2026-12-20: never a redirect to the video link after a post (the site's
    # form-action policy blocks it: an untitled blank page). The join page comes back with
    # the link to open, now that the join is logged.
    assert r.status_code == 302 and r["Location"] == page
    html = owner.get(page).content.decode()
    assert 'data-testid="join-open-video"' in html and f'href="{LINK}"' in html
    assert 'target="_blank" rel="noopener noreferrer"' in html
    # The page's script posts in the background and gets the link to open.
    r = owner.post(page, {"where": "online"}, HTTP_X_REQUESTED_WITH="fetch")
    assert r.status_code == 200 and r.json() == {"ok": True, "url": LINK}
    e = _events(m, w["owner"].person)[0]
    assert (e.kind, e.how, e.where) == ("joined", "join", "online")
    # Asking for the room at an online-only meeting is refused.
    r = owner.post(reverse("meeting_join", args=[m.pk]), {"where": "room"})
    assert r["Location"] == reverse("meeting_join", args=[m.pk])
    assert len(_events(m, w["owner"].person)) == 1  # joining again while in logs nothing
    # After I'm leaving, the page no longer offers the link (review SIR-504).
    owner.post(reverse("meeting_leave", args=[m.pk]))
    assert 'data-testid="join-open-video"' not in owner.get(page).content.decode()


def test_joining_early_logs_nothing_and_an_ended_meeting_is_refused(w):
    m = _create(w["board"][0], attend_mode="online", join_url=LINK)  # five days ahead
    owner = _client(w["owner"])
    page = reverse("meeting_join", args=[m.pk])
    r = owner.post(page, {"where": "online"}, HTTP_X_REQUESTED_WITH="fetch")
    # Too early: nothing logged, so no link yet (review SIR-504, 2026-12-21).
    assert r.status_code == 409 and r.json() == {"ok": False}
    assert not _events(m, w["owner"].person)
    r = owner.post(page, {"where": "online"})
    assert r["Location"] == page
    assert 'data-testid="join-open-video"' not in owner.get(page).content.decode()
    Meeting.objects.filter(pk=m.pk).update(status="cancelled")
    r = owner.post(page, {"where": "online"})
    assert r["Location"] == page
    r = owner.post(page, {"where": "online"}, HTTP_X_REQUESTED_WITH="fetch")
    assert r.status_code == 400 and r.json() == {"ok": False}
    assert LINK not in owner.get(page).content.decode()  # a canceled meeting offers no link


def test_an_executive_sessions_join_page_is_the_boards_only(w):
    m = _create(w["board"][0], attend_mode="online", join_url=LINK, kind="executive")
    assert _client(w["owner"]).get(reverse("meeting_join", args=[m.pk])).status_code == 404
    assert _client(w["board"][1]).get(reverse("meeting_join", args=[m.pk])).status_code == 200


# --- Presence --------------------------------------------------------------------------------


def _live(w):
    b = w["board"]
    m = _started(_create(b[0], attend_mode="online", join_url=LINK))
    chair = _client(b[0])
    assert _post(chair, m, "start").status_code == 302
    return m, chair


def test_the_live_page_open_counts_as_present_and_for_the_quorum(w):
    b = w["board"]
    m, _chair = _live(w)
    member = _client(b[1])
    assert b[1].person.pk not in live_meeting.present_ids(m)
    member.get(reverse("meeting_live", args=[m.pk]) + "?part=1")
    e = _events(m, b[1].person)[0]
    assert (e.kind, e.how) == ("joined", "page")
    assert b[1].person.pk in live_meeting.present_ids(m)
    # An owner watching the meeting page is logged too.
    _client(w["owner"]).get(reverse("meeting_live_status", args=[m.pk]))
    assert _events(m, w["owner"].person)[0].how == "page"
    # The page refreshing does not add lines.
    member.get(reverse("meeting_live", args=[m.pk]) + "?part=1")
    assert len(_events(m, b[1].person)) == 1


def test_a_quiet_page_is_logged_as_left_but_still_counts(w):
    b = w["board"]
    m, _chair = _live(w)
    member = _client(b[1])
    member.get(reverse("meeting_live", args=[m.pk]) + "?part=1")
    quiet = timezone.now() - datetime.timedelta(minutes=attendance_log.QUIET_MINUTES + 2)
    AttendancePing.objects.unscoped("test").filter(meeting=m, person=b[1].person).update(
        last_seen=quiet
    )
    assert attendance_log.close_quiet(m) == 1
    last = _events(m, b[1].person)[-1]
    assert (last.kind, last.how) == ("left", "timeout")
    # At the page's last sign (never before the visit began), not now.
    assert last.at == _events(m, b[1].person)[0].at
    # Presence still counts after leaving (owner 2026-12-16).
    assert b[1].person.pk in live_meeting.present_ids(m)
    # Opening the page again starts a second visit.
    member.get(reverse("meeting_live", args=[m.pk]) + "?part=1")
    assert [e.kind for e in _events(m, b[1].person)] == ["joined", "left", "joined"]


def test_an_open_page_never_counts_someone_back_in_after_im_leaving(w):
    b = w["board"]
    m, _chair = _live(w)
    member = _client(b[1])
    member.get(reverse("meeting_live", args=[m.pk]) + "?part=1")
    member.post(reverse("meeting_leave", args=[m.pk]))
    AttendancePing.objects.unscoped("test").filter(meeting=m).update(
        last_seen=timezone.now() - datetime.timedelta(minutes=1)
    )
    member.get(reverse("meeting_live", args=[m.pk]) + "?part=1")
    assert [e.how for e in _events(m, b[1].person)] == ["page", "self"]


def test_someone_who_joined_by_link_is_not_timed_out(w):
    m, _chair = _live(w)
    owner = _client(w["owner"])
    owner.post(reverse("meeting_join", args=[m.pk]), {"where": "online"})
    owner.get(reverse("meeting_live_status", args=[m.pk]))
    AttendancePing.objects.unscoped("test").filter(meeting=m).update(
        last_seen=timezone.now() - datetime.timedelta(hours=1)
    )
    attendance_log.close_quiet(m)
    assert attendance_log.is_in(m, w["owner"].person.pk)


def test_the_chairs_not_present_takes_someone_out_of_the_count(w):
    b = w["board"]
    m = _started(_create(b[0], attend_mode="online", join_url=LINK, kind="annual"))
    _client(w["owner"]).post(reverse("meeting_join", args=[m.pk]), {"where": "online"})
    assert w["owner"].person.pk in attendance_log.present_ids(m)
    assert quorum_status(m)["in_person"] == 1
    attendance_log.log_leave(m, w["owner"].person.pk, "absent", actor=b[0])
    assert w["owner"].person.pk not in attendance_log.present_ids(m)
    assert quorum_status(m)["in_person"] == 0


def test_an_owners_meeting_quorum_counts_who_joined_online_even_after_leaving(w):
    m = _started(_create(w["board"][0], attend_mode="online", join_url=LINK, kind="annual"))
    owner = _client(w["owner"])
    owner.post(reverse("meeting_join", args=[m.pk]), {"where": "online"})
    owner.post(reverse("meeting_leave", args=[m.pk]))
    assert quorum_status(m)["in_person"] == 1
    # The attendance list shows them (names and homes only).
    rows = checkin.attendance(m)
    assert [r["person_id"] for r in rows] == [w["owner"].person.pk]


# --- The QR code -------------------------------------------------------------------------------


def test_scanning_the_code_checks_in_without_a_tap(w):
    b = w["board"]
    m = _started(_create(b[0], attend_mode="online", join_url=LINK))
    code = checkin.current_code(m)
    html = _client(w["owner"]).get(reverse("meeting_here", args=[m.pk, code])).content.decode()
    assert "data-submit-on-load" in html and "js/submit-on-load.js" in html
    assert 'name="where" value="online"' in html and "Where are you?" not in html


def test_the_code_is_on_the_screen_share_not_the_chairs_page(w):
    m, chair = _live(w)
    page = chair.get(reverse("meeting_checkin", args=[m.pk])).content.decode()
    assert 'aria-label="Check-in QR code"' not in page
    assert 'data-testid="checkin-code-note"' in page
    present = chair.get(reverse("meeting_present", args=[m.pk])).content.decode()
    assert 'aria-label="Check-in QR code"' in present and ">Check in<" in present
    assert "I'm here" not in present


def test_the_board_live_page_has_no_im_here_tap(w):
    # D-ONE-AGENDA (owner 2026-12-17): the open page is enough to vote; the
    # join page still asks where (owners and anyone joining by the link).
    b = w["board"]
    m, _chair = _live(w)
    page = _client(b[1]).get(reverse("meeting_live", args=[m.pk])).content.decode()
    assert 'name="where"' not in page and 'data-testid="live-checkin"' not in page
    assert "You can vote here" in page


# --- Aikido review (0.123.0) -------------------------------------------------------------------


def test_not_present_takes_out_someone_who_already_left(w):
    b = w["board"]
    m = _started(_create(b[0], attend_mode="online", join_url=LINK, kind="annual"))
    arrival, _ = checkin.arrive(m, checkin.current_code(m), actor=w["owner"])
    attendance_log.leave(m, actor=w["owner"])
    assert quorum_status(m)["in_person"] == 1
    checkin.not_present(m, arrival.pk, reason="Not at the meeting", actor=b[0])
    assert w["owner"].person.pk not in attendance_log.present_ids(m)
    assert quorum_status(m)["in_person"] == 0
    assert _events(m, w["owner"].person)[-1].how == "absent"


def test_leaving_early_counts_even_after_coming_back(w):
    m, _chair = _live(w)
    owner = _client(w["owner"])
    owner.post(reverse("meeting_join", args=[m.pk]), {"where": "online"})
    owner.post(reverse("meeting_leave", args=[m.pk]))
    owner.post(reverse("meeting_join", args=[m.pk]), {"where": "online"})
    assert attendance_log.summary(m)["left_early"] == 1


def test_a_member_present_through_the_page_is_here_and_never_by_phone(w):
    b = w["board"]
    m, chair = _live(w)
    _client(b[1]).get(reverse("meeting_live", args=[m.pk]) + "?part=1")
    _client(w["owner"]).post(reverse("meeting_join", args=[m.pk]), {"where": "online"})
    rows = {r["person_id"]: r for r in live_meeting.attendance(m)}
    # D-ONE-AGENDA: the open page makes them able to vote on this device.
    assert rows[b[1].person.pk]["present"] and rows[b[1].person.pk]["mode"] == "device"
    with pytest.raises(live_meeting.LiveMeetingError):
        live_meeting.mark_present_by_phone(m, b[1].person, actor=b[0])
    # The owner who joined by the link is in "Everyone else here".
    html = chair.get(reverse("meeting_live", args=[m.pk])).content.decode()
    assert "Everyone else here (1)" in html


def test_every_meeting_form_field_and_refusal_shows_on_the_board_agenda(client, w):
    """0.123 CI: the shared meeting fields render every field of the form they
    are given (the Board agenda's "draft the owners' notice" tick too) and a
    refusal from the service, never a silent 400."""
    from governance.agenda_views import _schedule_form_class

    client.force_login(w["board"][0])
    page = client.get(reverse("board_agenda")).content.decode()
    for name in _schedule_form_class()().fields:
        assert f'name="{name}"' in page, name
    past = (timezone.localtime() - datetime.timedelta(days=1)).strftime("%Y-%m-%dT19:00")
    response = client.post(
        reverse("board_agenda"),
        {"action": "schedule", "title": "Board meeting", "kind": "board", "starts_at": past,
         "attend_mode": "online", "join_url": LINK},
    )  # fmt: skip
    assert response.status_code == 400
    assert 'data-testid="meeting-form-errors"' in response.content.decode()
    assert "still ahead" in response.content.decode()


def test_someone_in_the_room_who_opens_the_link_stays_in_the_room(w):
    # Review SIR-515 (2026-12-21): the page never says "joining online" for a room check-in.
    m = _started(
        _create(
            w["board"][0],
            attend_mode="both",
            join_url=LINK,
            place="new",
            street="1 Road",
            town="Exampletown",
            zip_code="19000",
        )
    )
    owner = _client(w["owner"])
    page = reverse("meeting_join", args=[m.pk])
    owner.post(page, {"where": "room"})
    r = owner.post(page, {"where": "online"}, HTTP_X_REQUESTED_WITH="fetch")
    assert r.json() == {"ok": True, "url": LINK}
    owner.post(page, {"where": "online"})
    html = owner.get(page).content.decode()
    assert "checked in in the room" in html and "counted as joining online" not in html
    (e,) = _events(m, w["owner"].person)
    assert e.where == "room"


def test_someone_logged_by_phone_who_opens_the_link_is_told_phone(w):
    # Review SIR-517 (2026-12-21): a phone attendance is never called joining online.
    from governance import attendance_log
    from governance.models_live import AttendanceHow, AttendanceWhere

    m = _started(_create(w["board"][0], attend_mode="online", join_url=LINK))
    attendance_log.log_join(
        m,
        w["owner"].person.pk,
        AttendanceHow.PHONE,
        where=AttendanceWhere.PHONE,
        actor=w["board"][0],
        own=False,
    )
    owner = _client(w["owner"])
    page = reverse("meeting_join", args=[m.pk])
    owner.post(page, {"where": "online"})
    html = owner.get(page).content.decode()
    assert "attending by phone" in html and "counted as joining online" not in html
    (e,) = _events(m, w["owner"].person)
    assert e.where == "phone"
