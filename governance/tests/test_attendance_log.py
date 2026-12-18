"""Meeting attendance by home and the attendance log (owner 2026-12-16: "The
meeting function should show and log all the people that signed in and their
property. That way we can measure homeowner attendance").

On screen: names, the first line of each address (small) and the homes
represented; never times or how someone came. The log (append-only) keeps
joined and left, how, where, the kind of device, role and homes as on the day;
the board and the manager read it as a PDF or spreadsheet. Fictional data
only."""

from __future__ import annotations

import datetime

import pytest
from django.urls import reverse
from django.utils import timezone

from audit.models import AuditEvent
from community.models import AccountContact, ContactKind, Ownership
from community.tests.factories import make_member
from core.append_only import AppendOnlyError
from governance import attendance_log, checkin, live_meeting
from governance.models import AttendanceEvent
from governance.tests.test_live_meeting_090 import _client, _meeting, _post, _running
from governance.tests.test_live_meeting_090 import w as w

pytestmark = pytest.mark.django_db

PHONE_UA = "Mozilla/5.0 (iPhone; CPU iPhone OS 17_0 like Mac OS X) Mobile/15E148"
DESKTOP_UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) Chrome/120.0"


def _here(client, m, where="room", ua=PHONE_UA):
    code = checkin.current_code(m)
    return client.post(
        reverse("meeting_here", args=[m.pk, code]),
        {"code": code, "where": where},
        HTTP_USER_AGENT=ua,
    )


def _checkin_page(client, m) -> str:
    return client.get(reverse("meeting_checkin", args=[m.pk])).content.decode()


def _events(m, person):
    return list(
        AttendanceEvent.objects.unscoped("test")
        .filter(meeting=m, person=person)
        .order_by("at", "pk")
    )


def test_a_qr_check_in_logs_how_where_device_role_and_home(w):
    m, _c = _running(w, present=1)
    owner = w["owner"]
    assert _here(_client(owner), m, "online").status_code == 302
    (e,) = _events(m, owner.person)
    assert (e.kind, e.how, e.where, e.device) == ("joined", "qr", "online", "phone")
    assert "owner" in e.role
    assert [h["label"] for h in e.homes] == ["7 Owner Lane"]
    assert e.homes[0]["tie"] == "owner"


def test_a_computer_is_logged_as_a_computer_and_nothing_else_of_the_browser(w):
    m, _c = _running(w, present=1)
    _here(_client(w["owner"]), m, "room", ua=DESKTOP_UA)
    (e,) = _events(m, w["owner"].person)
    assert e.device == "computer"
    fields = {f.name for f in AttendanceEvent._meta.get_fields()}
    assert not fields & {"ip", "ip_address", "user_agent", "location"}


def test_board_im_here_and_phone_and_walk_in_are_logged(w):
    b = w["board"]
    m, c = _running(w, present=1)
    assert _events(m, b[0].person)[0].how == "page"  # D-ONE-AGENDA: able to vote = on the live page
    _post(c[0], m, "phone_present", person=b[1].person.pk)
    e = _events(m, b[1].person)[0]
    assert (e.how, e.where, e.device) == ("phone", "phone", "")
    assert "board" in e.role
    checkin.add_walk_in(m, w["owner2"].person.pk, actor=b[0])
    e = _events(m, w["owner2"].person)[0]
    assert (e.how, e.where, e.device, e.recorded_by_id) == ("walk_in", "room", "", b[0].pk)


def test_leaving_and_coming_back_makes_two_visits(w):
    m, _c = _running(w, present=1)
    owner = _client(w["owner"])
    _here(owner, m)
    _here(owner, m)  # a second scan while in: no second line
    assert len(_events(m, w["owner"].person)) == 1
    r = owner.post(reverse("meeting_leave", args=[m.pk]))
    assert r.status_code == 302
    _here(owner, m)
    kinds = [(e.kind, e.how) for e in _events(m, w["owner"].person)]
    assert kinds == [("joined", "qr"), ("left", "self"), ("joined", "qr")]
    rows = [r for r in attendance_log.visits(m) if r["person_id"] == w["owner"].person.pk]
    assert len(rows) == 2 and rows[0]["how_left"] == "Tapped I'm leaving"
    assert rows[1]["how_left"] == "There at the end"


def test_leaving_never_changes_the_quorum(w):
    b = w["board"]
    m, c = _running(w, present=2)
    before = live_meeting.quorum(m)
    c[1].post(reverse("meeting_leave", args=[m.pk]))
    after = live_meeting.quorum(m)
    assert before == after
    assert _events(m, b[1].person)[-1].kind == "left"


def test_only_the_person_running_it_marks_someone_left(w):
    b = w["board"]
    m, c = _running(w, present=1)
    _here(_client(w["owner"]), m)
    url = reverse("meeting_checkin_action", args=[m.pk, "left"])
    _client(w["owner2"]).post(url, {"person": w["owner"].person.pk})
    c[1].post(url, {"person": w["owner"].person.pk})  # not the chair
    assert attendance_log.is_in(m, w["owner"].person.pk)
    c[0].post(url, {"person": w["owner"].person.pk})
    last = _events(m, w["owner"].person)[-1]
    assert (last.kind, last.how, last.recorded_by_id) == ("left", "chair", b[0].pk)


def test_not_present_closes_the_visit_in_the_log(w):
    b = w["board"]
    m, _c = _running(w, present=1)
    arrival, _ = checkin.arrive(m, checkin.current_code(m), actor=w["owner"])
    checkin.not_present(m, arrival.pk, reason="Not in the room", actor=b[0])
    last = _events(m, w["owner"].person)[-1]
    assert (last.kind, last.how) == ("left", "absent")


def test_log_lines_are_append_only(w):
    m, _c = _running(w, present=1)
    e = AttendanceEvent.objects.unscoped("test").filter(meeting=m).first()
    with pytest.raises(AppendOnlyError):
        e.save()
    with pytest.raises(AppendOnlyError):
        AttendanceEvent.objects.unscoped("test").filter(pk=e.pk).delete()


def test_homes_count_once_and_household_members_are_apart(w):
    m, _c = _running(w, present=1)
    lot = w["owner_lot"]
    # A second owner of the same home and a household member of another.
    co = make_member(lots=[lot])
    partner = make_member()
    account = Ownership.objects.unscoped("t").filter(person=w["owner2"].person).first().account
    AccountContact.objects.unscoped("t").create(
        account=account,
        person=partner.person,
        kind=ContactKind.AUTHORIZED,
        start_date=timezone.localdate() - datetime.timedelta(days=30),
    )
    for u in (w["owner"], co, partner):
        checkin.arrive(m, checkin.current_code(m), actor=u)
    s = checkin.homes_summary(m)
    # The chair's own home (board member 0) and 7 Owner Lane once; 8 Owner Lane
    # is there only through a household member.
    assert s["represented"] == 2
    assert s["other_homes"] == 1
    assert s["of"] >= 5


def test_the_screens_show_names_homes_and_counts_but_never_times_or_how(w):
    b = w["board"]
    m, c = _running(w, present=1)
    _here(_client(w["owner"]), m)
    html = _checkin_page(c[0], m)
    name = w["owner"].person.display_name
    assert name in html and "7 Owner Lane" in html
    assert 'data-testid="checkin-homes"' in html
    assert "QR code</span>" not in html and "added by the chair" not in html
    assert (
        timezone.localtime(_events(m, w["owner"].person)[0].at).strftime("%-I:%M")
        not in (html.split('data-testid="checkin-list"')[1])
    )
    live = c[0].get(reverse("meeting_live", args=[m.pk])).content.decode()
    assert 'data-testid="live-homes"' in live and "Everyone else here (1)" in live
    present = c[0].get(reverse("meeting_present", args=[m.pk])).content.decode()
    assert 'data-testid="present-homes"' in present
    assert name not in present  # the screen share shows counts only
    assert b[1].person.display_name not in present


def test_an_owner_sees_only_their_own_status_and_the_count(w):
    m = _meeting(w["board"][0], kind="annual", title="Annual meeting")
    owner = _client(w["owner"])
    _here(owner, m)
    checkin.arrive(m, checkin.current_code(m), actor=w["owner2"])
    html = owner.get(reverse("meeting_detail", args=[m.pk])).content.decode()
    assert 'data-testid="my-attendance"' in html and 'data-testid="my-attendance-leave"' in html
    assert 'data-testid="my-attendance-homes"' in html
    assert w["owner2"].person.display_name not in html
    # Nor the check-in list or the log.
    assert owner.get(reverse("meeting_checkin", args=[m.pk])).status_code == 404
    for fmt in ("pdf", "csv"):
        assert owner.get(reverse("meeting_attendance_log", args=[m.pk, fmt])).status_code == 404


def test_the_board_and_manager_read_the_log_as_pdf_and_spreadsheet(w):
    m, _c = _running(w, present=1)
    _here(_client(w["owner"]), m, "online")
    for user in (w["board"][0], w["manager"]):
        client = _client(user)
        pdf = client.get(reverse("meeting_attendance_log", args=[m.pk, "pdf"]))
        assert pdf.status_code == 200 and pdf["Content-Type"] == "application/pdf"
        assert pdf.content.startswith(b"%PDF")
        sheet = client.get(reverse("meeting_attendance_log", args=[m.pk, "csv"]))
        text = sheet.content.decode()
        assert "Homes represented by an owner" in text
        assert "7 Owner Lane" in text and "Online" in text and "QR code" in text
        assert "Phone or tablet" in text
    assert AuditEvent.objects.filter(action="meeting.attendance_log_read").count() == 4
    meta = AuditEvent.objects.filter(action="meeting.attendance_joined").first().metadata
    assert set(meta) == {"meeting_id", "event_id", "how"}  # ids only


def test_a_spreadsheet_cell_never_runs_as_a_formula(w):
    from community.models import Person

    m, _c = _running(w, present=1)
    Person.objects.unscoped("t").filter(pk=w["owner"].person.pk).update(
        display_name="=HYPERLINK(1)"
    )
    checkin.arrive(m, checkin.current_code(m), actor=w["owner"])
    text = attendance_log.as_csv(m)
    assert "'=HYPERLINK(1)" in text
    assert "\n=HYPERLINK" not in text and ",=HYPERLINK" not in text
