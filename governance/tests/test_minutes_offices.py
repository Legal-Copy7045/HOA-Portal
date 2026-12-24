"""Each board member's office in the minutes (D-MINUTES-OFFICES, owner
2026-12-23: "We'll need that for the bank"): the office held on the day of the
meeting, for those present and absent; "Director" without one, both for two."""

from __future__ import annotations

import datetime

import pytest
import time_machine
from django.urls import reverse
from django.utils import timezone

from community.models import BoardSeat, Office, OfficeHolding, Ownership
from community.tests.factories import LotFactory, make_member
from core import capacity
from core.scoping import system_access
from core.tests.pdftext import pdf_text
from governance import agenda, attendance_log, checkin, live_meeting, live_minutes
from governance.models import AgendaItem, BoardDecision, LiveMeeting, LiveMinutes, Meeting
from governance.tests.test_board_agenda import _item_for, _started, _votes, board  # noqa: F401
from governance.tests.test_board_agenda import _meeting as _agenda_meeting
from governance.tests.test_live_meeting_090 import _client, _post, _running, w  # noqa: F401

pytestmark = pytest.mark.django_db


def _hold(user, office, *, since=30, until=None):
    today = timezone.localdate()
    with system_access("t"):
        return OfficeHolding.objects.create(
            person=user.person,
            office=office,
            start_date=today - datetime.timedelta(days=since),
            end_date=None if until is None else today + datetime.timedelta(days=until),
        )


def _line(text, start):
    return next(line for line in text.splitlines() if line.startswith(start))


def test_live_minutes_give_the_office_of_those_present_and_absent(w):  # noqa: F811
    b = w["board"]
    _hold(b[0], Office.TREASURER)
    _hold(b[0], Office.SECRETARY)  # two offices: both
    _hold(b[2], Office.PRESIDENT)
    m, c = _running(w, present=2)
    _post(c[0], m, "end_review")
    text = LiveMinutes.objects.get(meeting=m).text
    present, absent = _line(text, "Present (board): "), _line(text, "Absent (board): ")
    names = [u.person.display_name for u in b]
    assert f"{names[0]}, Secretary and Treasurer (own device, " in present
    assert f"{names[1]}, Director (own device, " in present
    assert absent == f"Absent (board): {names[2]}, President."
    # The on-screen draft says the same.
    html = c[1].get(reverse("meeting_detail", args=[m.pk]) + "?step=minutes").content.decode()
    draft = html.split('data-testid="draft-attendance"')[1].split("</div>")[0]
    for i, office in enumerate(("Secretary and Treasurer", "Director", "President")):
        assert f"{names[i]}, {office}" in draft


def test_the_office_is_the_one_held_on_the_day_of_the_meeting(w):  # noqa: F811
    b = w["board"]
    _hold(b[0], Office.TREASURER, until=2)
    m, c = _running(w, present=1)
    _post(c[0], m, "end_review")
    kept = LiveMinutes.objects.get(meeting=m).text
    name, other = b[0].person.display_name, b[1].person.display_name
    with time_machine.travel(timezone.now() + datetime.timedelta(days=5), tick=False):
        _hold(b[1], Office.TREASURER, since=1)
        again, _private = live_minutes.assemble_texts(Meeting.objects.get(pk=m.pk))
        rows = {a["name"]: a["office"] for a in agenda.minutes_draft(m)["attendance"]}
    assert f"{name}, Treasurer (" in again
    assert f"{other}, Director" in _line(again, "Absent (board): ")
    assert rows[name] == "Treasurer" and rows[other] == "Director"
    # Minutes already assembled keep their own text.
    assert LiveMinutes.objects.get(meeting=m).text == kept


def test_a_meeting_held_later_than_planned_has_the_board_of_that_day(w):  # noqa: F811
    """Planned for one day and started live three days later, after an office
    changed hands: attendance, offices and quorum are of the day it was held."""
    b = w["board"]
    m, _c = _running(w, present=2)
    held = LiveMeeting.objects.get(meeting=m).started_at
    planned = held - datetime.timedelta(days=3)
    Meeting.objects.filter(pk=m.pk).update(starts_at=planned)
    _hold(b[0], Office.TREASURER, since=1)
    with system_access("t"):
        BoardSeat.objects.filter(person=b[2].person).update(
            ended_on=timezone.localdate() - datetime.timedelta(days=1), end_reason="resigned"
        )
    m.refresh_from_db()
    assert live_meeting.board_day(m) == timezone.localdate(held)
    assert live_meeting.held_at(m) == held
    assert attendance_log._roles(b[2].person.pk, [], m) == "guest"  # no longer on the board
    text, _private = live_minutes.assemble_texts(m)
    assert f"{b[0].person.display_name}, Treasurer (" in text
    assert b[2].person.display_name not in text
    assert "2 of 2" in text
    rows = {a["name"]: a["office"] for a in agenda.minutes_draft(m)["attendance"]}
    assert rows == {b[0].person.display_name: "Treasurer", b[1].person.display_name: "Director"}


def test_a_consent_before_the_day_it_was_held_is_in_the_minutes(board):  # noqa: F811
    """Adopted between the planned day and the day the meeting was really held."""
    from governance.models_agenda import BoardDecision, BoardDecisionResult

    meeting = _started(_agenda_meeting(board[0]))
    item = agenda.add_item(
        title="Paint the pavilion", meeting=meeting, needs_decision=True, actor=board[0]
    )
    held = timezone.now()
    decision = BoardDecision.objects.create(
        item=item, path="consent", text="Paint it.", rule="majority", sent_by=board[0]
    )
    BoardDecisionResult.objects.create(
        decision=decision, outcome="adopted", decided_at=held - datetime.timedelta(days=3)
    )
    Meeting.objects.filter(pk=meeting.pk).update(starts_at=held - datetime.timedelta(days=7))
    meeting.refresh_from_db()
    assert agenda._decision_summary(item, with_names=False, meeting=meeting) is None
    LiveMeeting.objects.create(
        meeting=meeting, started_at=held, started_by=board[0], chair=board[0]
    )
    meeting = Meeting.objects.get(pk=meeting.pk)
    summary = agenda._decision_summary(item, with_names=False, meeting=meeting)
    assert summary["motion"] == "Paint it."


def test_minutes_from_the_agenda_name_each_voter_with_their_office(board):  # noqa: F811
    """A meeting not run live has no attendance record: one line gives the
    offices, and the vote lists stay names only."""
    _hold(board[0], Office.PRESIDENT)
    meeting = _started(_agenda_meeting(board[0]))
    item = agenda.add_item(
        title="Paint the pavilion", meeting=meeting, needs_decision=True, actor=board[0]
    )
    absent = {agenda._person(board[2]).pk: "absent"}
    agenda.record_meeting_votes(item, votes=_votes(item, overrides=absent), actor=board[1])
    Meeting.objects.filter(pk=meeting.pk).update(status="held")
    meeting.refresh_from_db()
    names = [u.person.display_name for u in board]
    pub = agenda.publish(meeting, actor=board[0])
    rows = {r["name"]: (r["office"], r["absent"]) for r in pub.content["board"]}
    assert rows == {
        names[0]: ("President", False),
        names[1]: ("Director", False),
        names[2]: ("Director", True),
    }
    with pub.document.current_version.file.open("rb") as fh:
        text = " ".join(pdf_text(fh.read()).split())
    assert f"{names[0]}, President" in text and f"{names[2]}, Director (absent)" in text
    page = _client(board[1]).get(reverse("meetings_archive_meeting", args=[meeting.pk]))
    assert f"{names[0]}, President" in page.content.decode()


def test_published_page_of_a_live_meeting_uses_its_attendance(w):  # noqa: F811
    b = w["board"]
    _hold(b[2], Office.PRESIDENT)
    m, c = _running(w, present=2)
    _post(c[0], m, "end_review")
    m.refresh_from_db()
    rows = {r["name"]: (r["office"], r["absent"]) for r in agenda.publication_content(m)["board"]}
    assert rows == {
        b[0].person.display_name: ("Director", False),
        b[1].person.display_name: ("Director", False),
        b[2].person.display_name: ("President", True),
    }
    # A committee's meeting is not the board's.
    m.kind = "committee"
    assert agenda.publication_content(m)["board"] == []


def test_publishing_the_agenda_again_never_adds_a_second_list(w):  # noqa: F811
    """The approved live minutes say who was there: the page made from the
    agenda afterwards doesn't list the uncorrected attendance."""
    b = w["board"]
    m, c = _running(w, present=2)
    _post(c[0], m, "end_review")
    m.refresh_from_db()
    with system_access("t"):
        LiveMinutes.objects.filter(meeting=m).delete()
        LiveMinutes.objects.create(meeting=m, published_at=timezone.now(), edited_by=b[0])
        type(m).objects.filter(pk=m.pk).update(status="held")
    m.refresh_from_db()
    assert agenda.publication_content(m)["board"] == []  # the preview says the same
    pub = agenda.publish(m, actor=b[0])
    assert pub.content["board"] == []


def test_minutes_published_after_an_election_list_the_board_of_the_day(w):  # noqa: F811
    b = w["board"]
    _hold(b[1], Office.TREASURER)
    m, _c = _running(w, present=1)
    checkin.arrive(m, checkin.current_code(m), actor=b[1])  # by QR code only
    old, name = b[1].person, b[1].person.display_name
    with time_machine.travel(timezone.now() + datetime.timedelta(days=20), tick=False):
        today = timezone.localdate()
        with system_access("t"):
            BoardSeat.objects.filter(person=old).update(ended_on=today, end_reason="resigned")
            OfficeHolding.objects.filter(person=old).update(end_date=today)
        new = make_member(board=True, lots=[LotFactory(street_address="4 Alpha Way")])
        later = timezone.localdate() - datetime.timedelta(days=1)
        with system_access("t"):
            BoardSeat.objects.filter(person=new.person).update(term_start=later)
        rows = {r["name"]: r for r in agenda.publication_content(m)["board"]}
        text, _private = live_minutes.assemble_texts(m)
        draft = {a["name"] for a in agenda.minutes_draft(m)["attendance"]}
    assert rows[name] == {"name": name, "office": "Treasurer", "absent": False}
    assert f"{name}, Treasurer (QR code, " in text
    assert "Quorum: 2 of 3 serving board members present" in text
    newcomer = new.person.display_name
    assert newcomer not in rows and newcomer not in text and newcomer not in draft


def test_a_recused_member_marked_absent_is_absent(board):  # noqa: F811
    """Recusal says nothing about presence: the votes do."""
    meeting = _started(_agenda_meeting(board[0]))
    away = agenda._person(board[2])
    for title, own in (("Paint the pavilion", False), ("Plant a tree", True)):
        item = agenda.add_item(title=title, meeting=meeting, needs_decision=True, actor=board[0])
        if own:
            lot = Ownership.objects.unscoped("t").filter(person=away).first().lot
            AgendaItem.objects.unscoped("t").filter(pk=item.pk).update(subject_lot=lot)
            item.refresh_from_db()
        votes = _votes(item, overrides=None if own else {away.pk: "absent"})
        agenda.record_meeting_votes(item, votes=votes, actor=board[1])
    assert BoardDecision.objects.filter(meeting=meeting).latest("pk").excluded == [away.pk]
    rows = {r["name"]: r["absent"] for r in agenda.publication_content(meeting)["board"]}
    assert rows[away.display_name] is True and list(rows.values()).count(True) == 1


def test_a_meeting_started_live_but_run_on_paper_uses_the_votes(board):  # noqa: F811
    meeting = _started(_agenda_meeting(board[0]))
    c = _client(board[0])
    _post(c, meeting, "start")
    c.get(reverse("meeting_live", args=[meeting.pk]))  # logs the chair as there
    item = agenda.add_item(
        title="Paint the pavilion", meeting=meeting, needs_decision=True, actor=board[0]
    )
    only = [r["name"] for r in agenda.publication_content(meeting)["board"]]
    assert only == [agenda._person(board[0]).display_name]  # nobody else known yet
    agenda.record_meeting_votes(item, votes=_votes(item), actor=board[1])
    rows = agenda.publication_content(meeting)["board"]
    assert len(rows) == 3 and not any(r["absent"] for r in rows)


def test_a_member_who_only_joined_in_the_portal_has_a_time(w):  # noqa: F811
    b = w["board"]
    m, _c = _running(w, present=1)
    attendance_log.log_join(m, b[1].person.pk, "join", where="online", actor=b[1])
    text, _private = live_minutes.assemble_texts(m)
    line = _line(text, "Present (board): ")
    assert f"{b[1].person.display_name}, Director (joined in the portal, " in line
    assert ", )" not in line


def test_a_private_vote_names_nobody_in_the_published_minutes(board):  # noqa: F811
    meeting = _started(_agenda_meeting(board[0]))
    item = agenda.add_item(
        title="A collections matter",
        meeting=meeting,
        needs_decision=True,
        private=True,
        private_topic="collections",
        actor=board[0],
    )
    agenda.record_meeting_votes(item, votes=_votes(item), actor=board[1])
    assert agenda.publication_content(meeting)["board"] == []


def test_someone_with_neither_seat_nor_office_that_day_is_a_board_member(board):  # noqa: F811
    person = board[0].person
    today = timezone.localdate()
    with system_access("t"):
        first = BoardSeat.objects.filter(person=person).earliest("term_start").term_start
    assert capacity.board_offices([person.pk], today) == {person.pk: "Director"}
    before = first - datetime.timedelta(days=1)
    assert capacity.board_offices([person.pk], before) == {person.pk: "Board member"}
    assert capacity.board_offices([], today) == {}
