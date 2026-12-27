"""Shifts on a set date and help when needed (D-VOLUNTEER-KINDS, owner 2026-12-22):
signing up and leaving, requests and answers, the work record, who may do and see
what, reminders, heavy rain and the calendar event link."""

from __future__ import annotations

import datetime
import io
from datetime import time

import pytest
import time_machine
from django.core import mail
from django.core.exceptions import PermissionDenied
from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import IntegrityError, transaction
from django.http import Http404
from django.urls import reverse
from django.utils import timezone

from audit.models import AuditEvent
from comms.models import Announcement, Event
from community.models import Person
from community.tests.factories import LotFactory, make_member
from core.append_only import AppendOnlyError
from core.models import FeatureSetting
from core.scoping import system_access
from documents.models import Attachment
from governance import services as gov
from operations import volunteer_calls as calls
from operations import volunteer_shifts as shifts
from operations import volunteer_work as work
from operations import volunteering as vol
from operations.volunteering_models import (
    CallState,
    VolunteerActivity,
    VolunteerBackup,
    VolunteerCall,
    VolunteerShift,
    VolunteerWorkHelper,
    VolunteerWorkRecord,
)

pytestmark = [pytest.mark.django_db, pytest.mark.usefixtures("fixed_day")]
FIXED_DAY = datetime.date(2026, 6, 15)  # a Monday
DAY = datetime.date(2026, 6, 27)  # a Saturday


@pytest.fixture(autouse=True)
def _feature_on(db):
    FeatureSetting.objects.update_or_create(key="volunteering", defaults={"enabled": True})


@pytest.fixture
def board():
    return make_member(board=True)


@pytest.fixture
def grounds(board):
    return gov.create_committee(name="Grounds committee", actor=board)


@pytest.fixture
def chair(board, grounds):
    user = make_member(lots=[LotFactory()])
    gov.appoint_committee_member(grounds, person=_person(user), actor=board)
    return user


@pytest.fixture
def owner():
    return make_member(lots=[LotFactory()])


@pytest.fixture
def neighbor():
    return make_member(lots=[LotFactory()])


def _person(user):
    with system_access("test"):
        return Person.objects.get(user=user)


def _ready(*users):
    for u in users:
        vol.accept_terms(typed_name="Pat Example", adult=True, agree=True, actor=u)


def _photo():
    from PIL import Image

    buf = io.BytesIO()
    Image.new("RGB", (40, 30), (20, 120, 40)).save(buf, "JPEG")
    return SimpleUploadedFile("done.jpg", buf.getvalue(), content_type="image/jpeg")


def _at(day, hour=12):
    return datetime.datetime.combine(day, time(hour), tzinfo=timezone.get_current_timezone())


def _make(kind, committee, actor, **extra):
    values = {
        "kind": kind,
        "title": "Spring clean-up" if kind == "shifts" else "Storm drain helpers",
        "committee": committee,
        "back_out_hours": 48,
        "open_alert_days": 4,
        "late_days": 2,
        **extra,
    }
    return vol.create_activity(values=values, actor=actor)


def _shift(activity, actor, *, day=DAY, start=9, end=11, people=2, label=""):
    return shifts.add_shift(
        activity,
        values={
            "day": day,
            "start_time": time(start),
            "end_time": time(end),
            "people_needed": people,
            "label": label,
        },
        actor=actor,
    )


@pytest.fixture
def cleanup(chair, grounds):
    return _make("shifts", grounds, chair)


@pytest.fixture
def shift(cleanup, chair):
    s = _shift(cleanup, chair)
    vol.set_state(cleanup, state="open", actor=chair)
    s.refresh_from_db()
    return shifts.shift_for(chair, s.pk)


@pytest.fixture
def helpers_list(chair, grounds):
    a = _make("on_call", grounds, chair)
    return vol.set_state(a, state="open", actor=chair)


def _on_list(activity, *users):
    _ready(*users)
    for u in users:
        vol.join_backup(activity, actor=u)


def _ask(activity, actor, **extra):
    values = {
        "what": "Clear the drain at Lakeview",
        "needed_on": FIXED_DAY + datetime.timedelta(days=2),
        "helpers_needed": 1,
        **extra,
    }
    return calls.ask(activity, actor=actor, **values)


def _daily(day):
    """The daily job, with the emails it queues for after the commit."""
    from django.test import TestCase

    with TestCase.captureOnCommitCallbacks(execute=True):
        vol.send_reminders(day)


def _subjects_to(user):
    return [m.subject for m in mail.outbox if user.email in (m.to + m.bcc)]


# --- Setting up --------------------------------------------------------------------------------


def test_each_kind_keeps_only_the_settings_it_uses(grounds, chair):
    s = _make(
        "shifts", grounds, chair, season_start=DAY, season_end=DAY, rain_helpers=3, turn_days=3
    )
    assert (s.season_start, s.rain_helpers, s.turn_days) == (None, None, 7)
    c = _make("on_call", grounds, chair, fair_share_max=2, rain_helpers=3)
    assert (c.fair_share_max, c.rain_helpers) == (None, 3)
    with pytest.raises(vol.VolunteerError):
        _make("turns", grounds, chair)  # turns still need a season
    with pytest.raises(vol.VolunteerError):
        _make("parties", grounds, chair)


def test_the_kind_never_changes_and_the_database_wants_a_season_for_turns(cleanup, chair):
    vol.edit_activity(cleanup, values={"kind": "turns", "title": "Clean-up"}, actor=chair)
    cleanup.refresh_from_db()
    assert (cleanup.kind, cleanup.title) == ("shifts", "Clean-up")
    with pytest.raises(IntegrityError), transaction.atomic():
        VolunteerActivity.objects.filter(pk=cleanup.pk).update(kind="turns")


def test_a_shift_activity_opens_only_with_a_shift_ahead(cleanup, chair):
    with pytest.raises(vol.VolunteerError, match="Add a shift"):
        vol.set_state(cleanup, state="open", actor=chair)
    s = _shift(cleanup, chair)
    shifts.cancel_shift(s, actor=chair)
    with pytest.raises(vol.VolunteerError, match="Add a shift"):
        vol.set_state(cleanup, state="open", actor=chair)
    _shift(cleanup, chair)
    assert vol.set_state(cleanup, state="open", actor=chair).state == "open"


@pytest.mark.parametrize(
    "change",
    [
        {"end": 9},
        {"end": 8},
        {"day": FIXED_DAY - datetime.timedelta(days=1)},
        {"people": 0},
        {"people": 101},
        {"day": FIXED_DAY + datetime.timedelta(days=800)},
        {"label": "x" * 121},
    ],
)
def test_a_shift_with_wrong_details_is_refused(cleanup, chair, change):
    with pytest.raises(vol.VolunteerError):
        _shift(cleanup, chair, **change)


def test_only_the_runners_set_up_shifts_and_requests(cleanup, helpers_list, owner, chair, board):
    s = _shift(cleanup, chair)
    values = {"day": DAY, "start_time": time(1), "end_time": time(2), "people_needed": 1}
    for step in (
        lambda: shifts.add_shift(cleanup, values=values, actor=owner),
        lambda: shifts.edit_shift(s, values=values, actor=owner),
        lambda: shifts.cancel_shift(s, actor=owner),
        lambda: shifts.add_person(s, person=_person(owner), actor=owner),
        lambda: shifts.take_off(s, person_id=1, actor=owner),
        lambda: _ask(helpers_list, owner),
    ):
        with pytest.raises(PermissionDenied):
            step()
    call = _ask(helpers_list, board)  # the board runs any activity
    with pytest.raises(PermissionDenied):
        calls.cancel(call, actor=owner)


def test_another_committees_member_runs_nothing_here(cleanup, chair, board):
    other = gov.create_committee(name="Social committee", actor=board)
    member = make_member(lots=[LotFactory()])
    gov.appoint_committee_member(other, person=_person(member), actor=board)
    s = _shift(cleanup, chair)
    with pytest.raises(PermissionDenied):
        shifts.cancel_shift(s, actor=member)
    with pytest.raises(Http404):
        shifts.shift_for(member, s.pk)  # a draft of another committee


# --- Signing up for shifts ---------------------------------------------------------------------


def test_signing_up_needs_the_terms_a_place_and_an_open_activity(shift, owner, neighbor, chair):
    with pytest.raises(vol.VolunteerError, match="terms"):
        shifts.join(shift, actor=owner)
    third = make_member(lots=[LotFactory()])
    _ready(owner, neighbor, third)
    shifts.join(shift, actor=owner)
    with pytest.raises(vol.VolunteerError, match="already"):
        shifts.join(shift, actor=owner)
    shifts.join(shift, actor=neighbor)
    with pytest.raises(vol.VolunteerError, match="last place"):
        shifts.join(shift, actor=third)
    vol.set_state(shift.activity, state="closed", actor=chair)
    with pytest.raises(vol.VolunteerError, match="closed"):
        shifts.join(shift, actor=third)
    events = AuditEvent.objects.filter(action="volunteer.shift_joined")
    assert events.count() == 2
    assert events.first().metadata == {"activity_id": shift.activity_id, "shift_id": shift.pk}


def test_nobody_is_on_two_shifts_at_once_or_over_their_fair_share(cleanup, chair, owner):
    vol.edit_activity(cleanup, values={"fair_share_max": 2}, actor=chair)
    first = _shift(cleanup, chair)
    clash = _shift(cleanup, chair, start=10, end=12)
    after = _shift(cleanup, chair, start=11, end=13)
    last = _shift(cleanup, chair, start=14, end=15)
    vol.set_state(cleanup, state="open", actor=chair)
    _ready(owner)
    shifts.join(first, actor=owner)
    with pytest.raises(vol.VolunteerError, match="at that time"):
        shifts.join(clash, actor=owner)
    shifts.join(after, actor=owner)  # starts as the first ends
    with pytest.raises(vol.VolunteerError, match="up to 2 shifts"):
        shifts.join(last, actor=owner)
    shifts.cancel_shift(after, actor=chair)  # a canceled shift gives the share back
    shifts.join(last, actor=owner)


def test_a_shift_that_started_or_was_canceled_takes_nobody(shift, owner, chair):
    _ready(owner)
    with time_machine.travel(_at(DAY, 9), tick=False), pytest.raises(vol.VolunteerError):
        shifts.join(shift, actor=owner)
    shifts.cancel_shift(shift, actor=chair)
    with pytest.raises(vol.VolunteerError, match="canceled"):
        shifts.join(shift, actor=owner)


def test_leaving_is_free_until_the_limit_then_the_runners_do_it(
    shift, owner, neighbor, chair, django_capture_on_commit_callbacks
):
    _ready(owner, neighbor)
    vol.join_backup(shift.activity, actor=neighbor)
    shifts.join(shift, actor=owner)
    with django_capture_on_commit_callbacks(execute=True):
        assert shifts.leave(shift, actor=owner) is True
    assert shifts.people_on(shift) == []
    assert any("needs people" in s for s in _subjects_to(neighbor))
    shifts.join(shift, actor=owner)
    mail.outbox.clear()
    limit = _at(DAY, 9) - datetime.timedelta(hours=48)
    with time_machine.travel(limit, tick=False):  # exactly at the limit: too late
        with django_capture_on_commit_callbacks(execute=True):
            assert shifts.leave(shift, actor=owner) is False
        assert len(shifts.people_on(shift)) == 1  # still on it until they act
        assert any("can't make a shift" in s for s in _subjects_to(chair))
        with pytest.raises(vol.VolunteerError, match="already told"):
            shifts.leave(shift, actor=owner)
        mail.outbox.clear()
        with django_capture_on_commit_callbacks(execute=True):
            shifts.take_off(shift, person_id=_person(owner).pk, actor=chair)
        assert any("off a shift" in s for s in _subjects_to(owner))
    assert shifts.people_on(shift) == []
    with pytest.raises(vol.VolunteerError, match="not on this shift"):
        shifts.leave(shift, actor=owner)  # taken off already
    with pytest.raises(Http404):
        shifts.leave(shift, actor=neighbor)  # never on it


def test_runners_add_people_who_accepted_the_terms(shift, owner, neighbor, chair):
    with pytest.raises(vol.VolunteerError, match="terms"):
        shifts.add_person(shift, person=_person(owner), actor=chair)
    _ready(owner, neighbor, chair)
    shifts.add_person(shift, person=_person(owner), actor=chair)
    with pytest.raises(vol.VolunteerError, match="already"):
        shifts.add_person(shift, person=_person(owner), actor=chair)
    shifts.add_person(shift, person=_person(neighbor), actor=chair)
    with pytest.raises(vol.VolunteerError, match="full"):
        shifts.add_person(shift, person=_person(chair), actor=chair)


def test_changing_a_shift_tells_the_people_on_it(
    shift, owner, neighbor, chair, django_capture_on_commit_callbacks
):
    _ready(owner, neighbor)
    shifts.join(shift, actor=owner)
    shifts.join(shift, actor=neighbor)
    values = {k: getattr(shift, k) for k in shifts.SHIFT_FIELDS}
    with pytest.raises(vol.VolunteerError, match="2 people are on"):
        shifts.edit_shift(shift, values={**values, "people_needed": 1}, actor=chair)
    mail.outbox.clear()
    with django_capture_on_commit_callbacks(execute=True):
        shifts.edit_shift(shift, values={**values, "people_needed": 5}, actor=chair)
    assert mail.outbox == []  # more places change nothing for them
    with django_capture_on_commit_callbacks(execute=True):
        shifts.edit_shift(shift, values={**values, "start_time": time(8)}, actor=chair)
    assert any("Your shift changed" in s for s in _subjects_to(owner))
    mail.outbox.clear()
    with django_capture_on_commit_callbacks(execute=True):
        shifts.cancel_shift(shift, note="Rain", actor=chair)
    assert any("Shift canceled" in s for s in _subjects_to(neighbor))
    assert "Rain" in mail.outbox[0].body
    with pytest.raises(PermissionError):
        VolunteerShift.objects.get(pk=shift.pk).delete()


# --- Help when needed --------------------------------------------------------------------------


def test_a_request_goes_to_the_people_on_the_list(
    helpers_list, owner, neighbor, chair, django_capture_on_commit_callbacks
):
    _on_list(helpers_list, owner)
    mail.outbox.clear()
    with django_capture_on_commit_callbacks(execute=True):
        call = _ask(helpers_list, chair, place="Hillcrest basin")
    assert any("Can you help?" in s for s in _subjects_to(owner))
    assert _subjects_to(neighbor) == []
    assert "Hillcrest basin" in mail.outbox[0].body
    event = AuditEvent.objects.get(action="volunteer.call_opened")
    assert event.metadata["asked"] == 1 and "Lakeview" not in str(event.metadata)
    assert calls.call_for(owner, call.pk).pk == call.pk


@pytest.mark.parametrize(
    "change",
    [
        {"what": " "},
        {"needed_on": FIXED_DAY - datetime.timedelta(days=1)},
        {"needed_on": None},
        {"helpers_needed": 0},
        {"helpers_needed": 51},
    ],
)
def test_a_request_with_wrong_details_is_refused(helpers_list, chair, change):
    with pytest.raises(vol.VolunteerError):
        _ask(helpers_list, chair, **change)


def test_requests_need_an_open_list_activity_and_have_a_limit(cleanup, grounds, chair):
    draft = _make("on_call", grounds, chair)
    with pytest.raises(vol.VolunteerError, match="Open the activity"):
        _ask(draft, chair)
    with pytest.raises(vol.VolunteerError, match="no list"):
        _ask(cleanup, chair)
    vol.set_state(draft, state="open", actor=chair)
    for _ in range(calls.MAX_OPEN):
        _ask(draft, chair)
    with pytest.raises(vol.VolunteerError, match="open already"):
        _ask(draft, chair)


def test_enough_helpers_closes_the_door_and_a_change_of_mind_opens_it(
    helpers_list, owner, neighbor, chair, django_capture_on_commit_callbacks
):
    _on_list(helpers_list, owner, neighbor)
    call = _ask(helpers_list, chair)
    mail.outbox.clear()
    with django_capture_on_commit_callbacks(execute=True):
        calls.answer(call, come=True, actor=owner)
        calls.answer(call, come=True, actor=owner)  # twice is once
    assert [s for s in _subjects_to(chair) if "Enough helpers" in s]
    with pytest.raises(vol.VolunteerError, match="Enough neighbors"):
        calls.answer(call, come=True, actor=neighbor)
    mail.outbox.clear()
    with django_capture_on_commit_callbacks(execute=True):
        calls.answer(call, come=False, actor=owner)
    assert any("can't come" in s for s in _subjects_to(chair))
    calls.answer(call, come=True, actor=neighbor)
    assert [a.person_id for a in calls.coming(call)] == [_person(neighbor).pk]


def test_only_the_list_answers_and_reads_a_request(helpers_list, owner, neighbor, chair):
    _on_list(helpers_list, owner)
    _ready(neighbor)
    call = _ask(helpers_list, chair)
    with pytest.raises(Http404):
        calls.call_for(neighbor, call.pk)
    with pytest.raises(PermissionDenied):
        calls.answer(call, come=True, actor=neighbor)
    calls.answer(call, come=True, actor=owner)
    vol.leave_backup(helpers_list, actor=owner)
    # Off the list, they still see and may call off what they promised.
    assert calls.call_for(owner, call.pk)
    calls.answer(call, come=False, actor=owner)
    with pytest.raises(PermissionDenied):
        calls.answer(call, come=True, actor=owner)


def test_a_closed_or_past_request_takes_no_answer(
    helpers_list, owner, chair, django_capture_on_commit_callbacks
):
    _on_list(helpers_list, owner)
    call = _ask(helpers_list, chair)
    calls.answer(call, come=True, actor=owner)
    after = _at(call.needed_on + datetime.timedelta(days=1))
    with (
        time_machine.travel(after, tick=False),
        pytest.raises(vol.VolunteerError, match="passed"),
    ):
        calls.answer(call, come=False, actor=owner)
    mail.outbox.clear()
    with django_capture_on_commit_callbacks(execute=True):
        calls.cancel(call, note="It drained", actor=chair)
    assert any("No longer needed" in s for s in _subjects_to(owner))
    with pytest.raises(vol.VolunteerError, match="closed"):
        calls.answer(call, come=False, actor=owner)
    with pytest.raises(vol.VolunteerError, match="closed"):
        calls.cancel(call, actor=chair)


def test_people_join_the_list_only_while_it_is_open(helpers_list, owner, chair):
    _ready(owner)
    vol.set_state(helpers_list, state="closed", actor=chair)
    helpers_list.refresh_from_db()
    with pytest.raises(vol.VolunteerError, match="closed"):
        vol.join_backup(helpers_list, actor=owner)


def test_someone_who_lost_their_login_is_not_asked(helpers_list, owner, neighbor):
    _on_list(helpers_list, owner, neighbor)
    owner.is_active = False
    owner.save()
    assert [p.pk for p in calls.helpers(helpers_list)] == [_person(neighbor).pk]


# --- The work record ---------------------------------------------------------------------------


def test_a_shift_is_recorded_once_by_the_runners_after_it_starts(shift, owner, neighbor, chair):
    _ready(owner, neighbor)
    shifts.join(shift, actor=owner)
    shifts.join(shift, actor=neighbor)
    came = [_person(owner).pk]
    with pytest.raises(vol.VolunteerError, match="started"):
        work.file_record(shift=shift, helper_ids=came, actor=chair)
    with time_machine.travel(_at(DAY, 11), tick=False):
        with pytest.raises(PermissionDenied):
            work.file_record(shift=shift, helper_ids=came, actor=owner)
        with pytest.raises(vol.VolunteerError, match="who helped"):
            work.file_record(shift=shift, helper_ids=[999999], actor=chair)
        record = work.file_record(
            shift=shift, helper_ids=came, include_me=True, minutes=120, actor=chair
        )
        with pytest.raises(vol.VolunteerError, match="recorded"):
            work.file_record(shift=shift, helper_ids=came, actor=chair)
        for step in (
            lambda: shifts.take_off(shift, person_id=came[0], actor=chair),
            lambda: shifts.cancel_shift(shift, actor=chair),
            lambda: shifts.leave(shift, actor=owner),
        ):
            with pytest.raises(vol.VolunteerError):
                step()
    with system_access("test"):
        helped = set(
            VolunteerWorkHelper.objects.filter(record=record).values_list("person_id", flat=True)
        )
        assert helped == {came[0], _person(chair).pk}
        with pytest.raises(AppendOnlyError):
            VolunteerWorkHelper.objects.filter(record=record).delete()
    with pytest.raises(AppendOnlyError):
        VolunteerWorkRecord.objects.filter(pk=record.pk).update(note="changed")


def test_a_helper_records_a_request_with_photos_only_helpers_see(
    helpers_list, owner, neighbor, chair, board, client, django_capture_on_commit_callbacks
):
    vol.edit_activity(helpers_list, values={"photo_required": True}, actor=chair)
    _on_list(helpers_list, owner, neighbor)
    call = _ask(helpers_list, chair, helpers_needed=2)
    me = [_person(owner).pk]
    VolunteerCall.objects.filter(pk=call.pk).update(needed_on=FIXED_DAY)
    call.refresh_from_db()
    with pytest.raises(PermissionDenied):
        work.file_record(call=call, helper_ids=me, done_on=FIXED_DAY, actor=owner)
    calls.answer(call, come=True, actor=owner)
    with pytest.raises(vol.VolunteerError, match="photo"):
        work.file_record(call=call, helper_ids=me, done_on=FIXED_DAY, actor=owner)
    tomorrow = FIXED_DAY + datetime.timedelta(days=1)
    with pytest.raises(vol.VolunteerError, match="future"):
        work.file_record(call=call, helper_ids=me, done_on=tomorrow, photos=[_photo()], actor=owner)
    mail.outbox.clear()
    with django_capture_on_commit_callbacks(execute=True):
        record = work.file_record(
            call=call,
            helper_ids=me,
            done_on=FIXED_DAY,
            note="Grate is cracked",
            photos=[_photo()],
            actor=owner,
        )
    assert _subjects_to(chair) and "cracked" not in mail.outbox[0].body
    call.refresh_from_db()
    assert call.state == CallState.DONE
    photo = work.of_call(call)["photos"][0]["full"]
    url = reverse("volunteer_work_photo", args=[record.pk, photo])
    for user, status in ((owner, 200), (chair, 200), (board, 200), (neighbor, 404)):
        client.force_login(user)
        assert client.get(url).status_code == status
        page = client.get(reverse("volunteer_call", args=[call.pk]))
        assert page.status_code == 200  # the whole list sees that it's done
        assert ("Grate is cracked" in page.content.decode()) == (status == 200)


def test_with_names_hidden_only_the_runners_record_who_else_came(
    helpers_list, owner, neighbor, chair
):
    vol.edit_activity(helpers_list, values={"show_names": False}, actor=chair)
    _on_list(helpers_list, owner, neighbor)
    call = _ask(helpers_list, chair, helpers_needed=2, needed_on=FIXED_DAY)
    calls.answer(call, come=True, actor=owner)
    assert calls.call_view(call, owner)["can_record"]  # they came alone
    calls.answer(call, come=True, actor=neighbor)
    view = calls.call_view(call, owner)
    assert not view["can_record"] and view["names"] == [] and view["coming"] == 2
    with pytest.raises(PermissionDenied):
        work.file_record(call=call, helper_ids=[_person(owner).pk], done_on=FIXED_DAY, actor=owner)
    assert calls.call_view(call, chair)["can_record"]


def test_a_failed_record_leaves_no_photo_and_no_record(helpers_list, owner, chair, monkeypatch):
    _on_list(helpers_list, owner)
    call = _ask(helpers_list, chair, needed_on=FIXED_DAY)
    calls.answer(call, come=True, actor=owner)
    from documents import attachments

    real, stored = attachments.attach, []

    def second_fails(*args, **kwargs):
        if stored:
            raise attachments.DocumentError("The file store is not answering.")
        stored.append(real(*args, **kwargs))
        return stored[-1]

    monkeypatch.setattr(attachments, "attach", second_fails)
    with pytest.raises(vol.VolunteerError, match="file store"):
        work.file_record(
            call=call,
            helper_ids=[_person(owner).pk],
            done_on=FIXED_DAY,
            photos=[_photo()],
            actor=owner,
        )
    assert not stored[0].file.storage.exists(stored[0].file.name)
    assert not VolunteerWorkRecord.objects.exists()
    with system_access("test"):
        assert not Attachment.objects.exists()
    call.refresh_from_db()
    assert call.state == CallState.OPEN


# --- Reminders and rain ------------------------------------------------------------------------


def test_shift_reminders_go_once(shift, owner, neighbor, chair):
    _ready(owner, neighbor)
    vol.join_backup(shift.activity, actor=neighbor)
    shifts.join(shift, actor=owner)
    seen = {}
    for days in (7, 4, 1, -2):
        day = DAY - datetime.timedelta(days=days)
        with time_machine.travel(_at(day, 7), tick=False):
            mail.outbox.clear()
            _daily(day)
            seen[days] = {
                name: _subjects_to(u)
                for name, u in (("owner", owner), ("backup", neighbor), ("chair", chair))
            }
            mail.outbox.clear()
            _daily(day)
            assert mail.outbox == []
    assert "in a week" in seen[7]["owner"][0] and not seen[7]["chair"]
    assert "needs people" in seen[4]["backup"][0] and "short" in seen[4]["chair"][0]
    assert "tomorrow" in seen[1]["owner"][0] and not seen[1]["chair"]
    assert "Record what was done" in seen[-2]["chair"][0] and not seen[-2]["owner"]


def test_a_moved_shift_reminds_for_its_new_day(shift, owner, chair):
    _ready(owner)
    shifts.join(shift, actor=owner)
    day = DAY - datetime.timedelta(days=7)
    with time_machine.travel(_at(day, 7), tick=False):
        _daily(day)
        values = {k: getattr(shift, k) for k in shifts.SHIFT_FIELDS}
        later = DAY + datetime.timedelta(days=7)
        shifts.edit_shift(shift, values={**values, "day": later}, actor=chair)
    mail.outbox.clear()
    with time_machine.travel(_at(DAY, 7), tick=False):
        _daily(DAY)
    assert any("in a week" in s for s in _subjects_to(owner))


def test_a_short_request_asks_the_ones_who_have_not_answered(helpers_list, owner, neighbor, chair):
    third = make_member(lots=[LotFactory()])
    _on_list(helpers_list, owner, neighbor, third)
    call = _ask(helpers_list, chair, helpers_needed=2)
    calls.answer(call, come=True, actor=owner)
    calls.answer(call, come=False, actor=neighbor)
    mail.outbox.clear()
    _daily(FIXED_DAY)
    assert mail.outbox == []  # two days ahead
    day = call.needed_on - datetime.timedelta(days=1)
    with time_machine.travel(_at(day, 7), tick=False):
        _daily(day)
        assert "Tomorrow" in _subjects_to(owner)[0]
        assert _subjects_to(neighbor) == []
        assert "Still needed" in _subjects_to(third)[0]
        assert "short of helpers" in _subjects_to(chair)[0]
        mail.outbox.clear()
        _daily(day)
        assert mail.outbox == []
    late = call.needed_on + datetime.timedelta(days=2)
    with time_machine.travel(_at(late, 7), tick=False):
        _daily(late)
    assert "Record what was done" in _subjects_to(chair)[0]


def test_heavy_rain_asks_once_per_rainy_day_and_not_while_one_waits(
    helpers_list, owner, chair, grounds, django_capture_on_commit_callbacks
):
    never = vol.set_state(_make("on_call", grounds, chair), state="open", actor=chair)
    vol.edit_activity(helpers_list, values={"rain_helpers": 3}, actor=chair)
    _on_list(helpers_list, owner)
    mail.outbox.clear()
    with django_capture_on_commit_callbacks(execute=True):
        assert calls.after_rain(FIXED_DAY) == 1
    assert calls.after_rain(FIXED_DAY) == 0
    call = VolunteerCall.objects.get()
    assert call.helpers_needed == 3 and call.created_by is None
    assert call.needed_on == FIXED_DAY + datetime.timedelta(days=1)
    assert any("Can you help?" in s for s in _subjects_to(owner))
    tomorrow = FIXED_DAY + datetime.timedelta(days=1)
    assert calls.after_rain(tomorrow) == 0  # the first is still open
    calls.cancel(call, actor=chair)
    assert calls.after_rain(FIXED_DAY) == 0  # canceled is not asked again
    assert calls.after_rain(tomorrow) == 1
    assert not VolunteerCall.objects.filter(activity=never).exists()


@pytest.fixture
def _rain(monkeypatch, board):
    from community.models import CommonArea
    from core import weather
    from operations import inspections, rain_watch

    basin = CommonArea.objects.create(name="Stormwater basin (demo)", kind="stormwater")
    template = {**inspections.TEMPLATES["stormwater"], "rain_hundredths": 100}
    plan = inspections.save_plan(actor=board, places=[basin], **template)
    monkeypatch.setattr(rain_watch, "location", lambda: (40.0, -75.0))
    monkeypatch.setattr(weather, "configured", lambda: True)
    return plan


@pytest.mark.parametrize(("over", "on", "asked"), [(1, True, 1), (0, True, 0), (1, False, 0)])
def test_the_rain_watch_asks_when_a_plans_amount_is_passed(
    helpers_list, chair, monkeypatch, _rain, over, on, asked
):
    from operations import rain_watch

    vol.edit_activity(helpers_list, values={"rain_helpers": 2}, actor=chair)
    FeatureSetting.objects.filter(key="volunteering").update(enabled=on)
    amount = _rain.rain_hundredths + over
    monkeypatch.setattr(rain_watch, "rain_by_day", lambda *a, **k: {FIXED_DAY: amount})
    rain_watch.check(FIXED_DAY)
    assert VolunteerCall.objects.count() == asked


def test_a_failed_request_never_stops_the_inspections(helpers_list, monkeypatch, _rain):
    from operations import rain_watch

    def broken(day):
        raise RuntimeError("no")

    monkeypatch.setattr(calls, "after_rain", broken)
    amount = _rain.rain_hundredths + 1
    monkeypatch.setattr(rain_watch, "rain_by_day", lambda *a, **k: {FIXED_DAY: amount})
    assert rain_watch.check(FIXED_DAY) == 1


# --- Pages -------------------------------------------------------------------------------------


def test_the_shift_page_signs_up_leaves_and_shows_names_by_the_rule(
    client, shift, owner, neighbor, chair
):
    url = reverse("volunteer_activity", args=[shift.activity_id])
    client.force_login(owner)
    answer = client.post(reverse("volunteer_shift_join", args=[shift.pk]))
    assert answer.url.startswith("/volunteer/terms/")  # the terms come first
    _ready(owner, neighbor)
    client.post(reverse("volunteer_shift_join", args=[shift.pk]))
    assert "You&#x27;re in" in client.get(url).content.decode() or "You're in" in (
        client.get(url).content.decode()
    )
    ics = client.get(reverse("volunteer_shift_ics", args=[shift.pk]))
    assert ics.status_code == 200 and b"BEGIN:VEVENT" in ics.content
    assert (
        str(_person(owner).display_name)
        not in client.get(url).content.decode().split('id="shifts"')[1]
    )
    client.force_login(neighbor)
    page = client.get(url).content.decode()
    assert vol.short_name(_person(owner)) in page
    assert client.get(reverse("volunteer_shift_ics", args=[shift.pk])).status_code == 404
    vol.edit_activity(shift.activity, values={"show_names": False}, actor=chair)
    page = client.get(url).content.decode()
    assert vol.short_name(_person(owner)) not in page and "1 of 2 signed up" in page
    client.force_login(owner)
    client.post(reverse("volunteer_shift_leave", args=[shift.pk]))
    assert shifts.people_on(shift) == []


def test_the_committee_runs_shifts_from_its_page(client, cleanup, chair, owner):
    client.force_login(chair)
    form = {"day": "2026-06-27", "start_time": "09:00", "end_time": "11:00", "people_needed": "2"}
    new = reverse("volunteer_shift_new", args=[cleanup.pk])
    bad = client.post(new, {**form, "end_time": "08:00"})
    assert bad.status_code == 400 and "ends after it starts" in bad.content.decode()
    assert client.post(new, form).status_code == 302
    shift = VolunteerShift.objects.get()
    client.post(reverse("volunteer_state", args=[cleanup.pk]), {"state": "open"})
    _ready(owner)
    person = reverse("volunteer_shift_person", args=[shift.pk])
    client.post(person, {"person": _person(owner).pk})
    edit = reverse("volunteer_shift_edit", args=[shift.pk])
    assert _person(owner).display_name in client.get(edit).content.decode()
    client.post(person, {"off": _person(owner).pk})
    assert shifts.people_on(shift) == []
    client.post(person, {"person": _person(owner).pk})
    assert client.post(edit, {**form, "label": "Entrance beds"}).status_code == 302
    with time_machine.travel(_at(DAY, 12), tick=False):
        client.force_login(chair)
        assert "Record what was done" in client.get(edit).content.decode()
        client.post(
            reverse("volunteer_shift_record", args=[shift.pk]),
            {"helpers": [_person(owner).pk], "hours": "2", "minutes": "5", "note": "All clear"},
        )
        page = client.get(reverse("volunteer_manage", args=[cleanup.pk])).content.decode()
    record = VolunteerWorkRecord.objects.get()
    assert (record.minutes, record.done_on) == (125, DAY)
    assert "All clear" in page and "Entrance beds" in page


def test_a_request_runs_from_ask_to_done_on_the_pages(client, helpers_list, chair, owner):
    client.force_login(owner)
    backup = reverse("volunteer_backup", args=[helpers_list.pk])
    assert client.post(backup).url.startswith("/volunteer/terms/")
    _ready(owner)
    client.post(backup)
    assert vol.on_backup_list(owner, helpers_list)
    client.force_login(chair)
    ask = reverse("volunteer_ask", args=[helpers_list.pk])
    bad = client.post(ask, {"what": "", "needed_on": "2026-06-17", "helpers_needed": "1"})
    assert bad.status_code == 400
    sent = {"what": "Clear the drain", "needed_on": "2026-06-17", "helpers_needed": "1"}
    client.post(ask, {**sent, "needed_on": "2026-06-15"})
    call = VolunteerCall.objects.get()
    page_url = reverse("volunteer_call", args=[call.pk])
    client.force_login(owner)
    assert "Clear the drain" in client.get(reverse("volunteer")).content.decode()
    assert "I can help" in client.get(page_url).content.decode()
    client.post(reverse("volunteer_call_answer", args=[call.pk]), {"answer": "yes"})
    assert "You're down to help" in client.get(page_url).content.decode()
    client.post(
        reverse("volunteer_call_done", args=[call.pk]),
        {"helpers": [_person(owner).pk], "done_on": "2026-06-15"},
    )
    call.refresh_from_db()
    assert call.state == CallState.DONE
    client.force_login(chair)
    manage = reverse("volunteer_manage", args=[helpers_list.pk])
    assert "Earlier requests" in client.get(manage).content.decode()


def test_a_request_is_hidden_from_neighbors_not_on_the_list(
    client, helpers_list, owner, neighbor, chair, board
):
    _on_list(helpers_list, owner)
    call = _ask(helpers_list, chair, what="Flooding behind 12 Hillcrest")
    client.force_login(neighbor)
    for url in (reverse("volunteer"), reverse("volunteer_activity", args=[helpers_list.pk])):
        page = client.get(url)
        assert page.status_code == 200 and "Hillcrest" not in page.content.decode()
    for name in ("volunteer_call", "volunteer_call_answer", "volunteer_call_done"):
        url = reverse(name, args=[call.pk])
        answer = client.get(url) if name == "volunteer_call" else client.post(url)
        assert answer.status_code == 404
    for user in (owner, chair, board):
        client.force_login(user)
        page = client.get(reverse("volunteer_activity", args=[helpers_list.pk]))
        assert "Hillcrest" in page.content.decode()


def test_the_new_activity_page_asks_for_the_kind_first(client, chair, grounds):
    client.force_login(chair)
    url = reverse("volunteer_new")
    page = client.get(url).content.decode()
    assert "Shifts on a set date" in page and "Help when needed" in page
    page = client.get(url + "?kind=on_call").content.decode()
    assert "after heavy rain" in page and "First day" not in page
    client.post(
        url,
        {"kind": "shifts", "title": "Clean-up", "committee": grounds.pk}
        | {"back_out_hours": 48, "open_alert_days": 4, "late_days": 2},
    )
    activity = VolunteerActivity.objects.get()
    assert activity.kind == "shifts"
    page = client.get(reverse("volunteer_edit", args=[activity.pk]))
    assert page.status_code == 200 and "Part of a calendar event" in page.content.decode()


def test_the_event_page_links_to_its_shifts(client, cleanup, chair, board, owner):
    event = Event.objects.create(
        title="Community day",
        starts_at=_at(DAY, 9),
        ends_at=_at(DAY, 15),
        audience="members",
        created_by=board,
    )
    hidden = Event.objects.create(
        title="Board only", starts_at=_at(DAY, 9), audience="board", created_by=board
    )
    with pytest.raises(vol.VolunteerError, match="coming event"):
        vol.edit_activity(cleanup, values={"event": hidden}, actor=board)
    vol.edit_activity(cleanup, values={"event": event}, actor=chair)
    client.force_login(owner)
    url = reverse("event_detail", args=[event.pk])
    assert "event-shifts" not in client.get(url).content.decode()  # still a draft
    _shift(cleanup, chair)
    vol.set_state(cleanup, state="open", actor=chair)
    assert "Pick a shift" in client.get(url).content.decode()
    page = client.get(reverse("volunteer_activity", args=[cleanup.pk])).content.decode()
    assert "Community day" in page
    FeatureSetting.objects.filter(key="volunteering").update(enabled=False)
    assert "event-shifts" not in client.get(url).content.decode()


def test_announcements_name_the_way_to_sign_up(client, helpers_list, board, owner):
    client.force_login(board)
    page = client.get(reverse("announcements") + f"?volunteer={helpers_list.pk}")
    assert "Join the list on the Volunteer page" in page.content.decode()
    a = Announcement.objects.create(
        title="Helpers wanted",
        body="Join",
        audience="members",
        published_by=board,
        volunteer_activity=helpers_list,
    )
    client.force_login(owner)
    page = client.get(reverse("announcement_detail", args=[a.pk])).content.decode()
    assert "Join the list" in page


def test_switched_off_every_new_page_is_gone(client, shift, helpers_list, chair):
    call = _ask(helpers_list, chair)
    FeatureSetting.objects.filter(key="volunteering").update(enabled=False)
    client.force_login(chair)
    assert client.get(reverse("volunteer_call", args=[call.pk])).status_code == 404
    assert client.get(reverse("volunteer_shift_edit", args=[shift.pk])).status_code == 404


# --- From the independent review ---------------------------------------------------------------


def test_a_closed_activity_gets_a_new_shift_and_reopens(shift, chair):
    vol.set_state(shift.activity, state="closed", actor=chair)
    with time_machine.travel(_at(DAY, 12), tick=False):
        with pytest.raises(vol.VolunteerError, match="still ahead"):
            vol.set_state(shift.activity, state="open", actor=chair)
        _shift(shift.activity, chair, day=DAY + datetime.timedelta(days=30))
        assert vol.set_state(shift.activity, state="open", actor=chair).state == "open"


def test_a_moved_shift_asks_again_and_never_doubles_someone_up(cleanup, chair, owner):
    first = _shift(cleanup, chair)
    second = _shift(cleanup, chair, start=13, end=15)
    vol.set_state(cleanup, state="open", actor=chair)
    _ready(owner)
    shifts.join(first, actor=owner)
    shifts.join(second, actor=owner)
    values = {k: getattr(second, k) for k in shifts.SHIFT_FIELDS}
    with pytest.raises(vol.VolunteerError, match="another shift at that time"):
        shifts.edit_shift(second, values={**values, "start_time": time(10)}, actor=chair)
    with time_machine.travel(_at(DAY - datetime.timedelta(days=1)), tick=False):
        assert shifts.leave(second, actor=owner) is False
        shifts.edit_shift(second, values={**values, "start_time": time(12)}, actor=chair)
    assert shifts.people_on(second)[0].asked_off_at is None


def test_leaving_again_and_again_emails_the_backup_list_once_a_day(
    shift, owner, neighbor, django_capture_on_commit_callbacks
):
    _ready(owner, neighbor)
    vol.join_backup(shift.activity, actor=owner)
    vol.join_backup(shift.activity, actor=neighbor)
    mail.outbox.clear()
    for _ in range(3):
        with django_capture_on_commit_callbacks(execute=True):
            shifts.join(shift, actor=owner)
            shifts.leave(shift, actor=owner)
    assert len(_subjects_to(neighbor)) == 1
    assert _subjects_to(owner) == []  # they just left it


def test_someone_who_cant_make_it_is_not_counted_or_reminded(shift, owner, neighbor, chair):
    _ready(owner, neighbor)
    shifts.join(shift, actor=owner)
    shifts.join(shift, actor=neighbor)
    day = DAY - datetime.timedelta(days=1)
    with time_machine.travel(_at(day, 7), tick=False):
        shifts.leave(shift, actor=owner)
        mail.outbox.clear()
        _daily(day)
    assert _subjects_to(owner) == []
    assert any("tomorrow" in s for s in _subjects_to(neighbor))
    assert any("short" in s for s in _subjects_to(chair))


def test_newer_terms_still_ask_the_list_and_come_before_a_yes(
    helpers_list, owner, board, chair, client, django_capture_on_commit_callbacks
):
    _on_list(helpers_list, owner)
    vol.adopt_terms(title="Terms", summary="Short", body="New words", actor=board)
    mail.outbox.clear()
    with django_capture_on_commit_callbacks(execute=True):
        call = _ask(helpers_list, chair)
    assert any("Can you help?" in s for s in _subjects_to(owner))
    client.force_login(owner)
    answer = client.post(reverse("volunteer_call_answer", args=[call.pk]), {"answer": "yes"})
    assert answer.url.startswith("/volunteer/terms/")
    assert calls.coming(call) == []


def test_a_request_is_not_held_for_the_weekly_summary(
    helpers_list, owner, chair, django_capture_on_commit_callbacks
):
    from community.models import ContactProfile

    _on_list(helpers_list, owner)
    with system_access("test"):
        ContactProfile.objects.update_or_create(
            person=_person(owner), defaults={"weekly_digest": True}
        )
    mail.outbox.clear()
    with django_capture_on_commit_callbacks(execute=True):
        _ask(helpers_list, chair)
    assert any("Can you help?" in s for s in _subjects_to(owner))


def test_a_helper_records_from_the_day_itself_and_the_others_are_told(
    helpers_list, owner, neighbor, chair, django_capture_on_commit_callbacks
):
    _on_list(helpers_list, owner, neighbor)
    call = _ask(helpers_list, chair, helpers_needed=2)
    calls.answer(call, come=True, actor=owner)
    calls.answer(call, come=True, actor=neighbor)
    me = [_person(owner).pk]
    with pytest.raises(PermissionDenied):  # the day is ahead
        work.file_record(call=call, helper_ids=me, done_on=FIXED_DAY, actor=owner)
    mail.outbox.clear()
    with (
        time_machine.travel(_at(call.needed_on), tick=False),
        django_capture_on_commit_callbacks(execute=True),
    ):
        work.file_record(call=call, helper_ids=me, done_on=call.needed_on, actor=owner)
    assert any("Already done" in s for s in _subjects_to(neighbor))
    assert any(s.endswith("Done: Storm drain helpers") for s in _subjects_to(chair))


def test_someone_who_moved_away_is_not_counted_as_coming(helpers_list, owner, neighbor, chair):
    _on_list(helpers_list, owner, neighbor)
    call = _ask(helpers_list, chair)
    calls.answer(call, come=True, actor=owner)
    owner.is_active = False
    owner.save()
    assert calls.coming(call) == []
    calls.answer(call, come=True, actor=neighbor)


def test_a_closed_activity_keeps_what_people_promised(helpers_list, owner, neighbor, chair):
    _on_list(helpers_list, owner, neighbor)
    call = _ask(helpers_list, chair, helpers_needed=2)
    calls.answer(call, come=True, actor=owner)
    vol.set_state(helpers_list, state="closed", actor=chair)
    call.activity.refresh_from_db()
    assert [v["call"].pk for v in calls.waiting_for(owner)] == [call.pk]
    assert calls.waiting_for(neighbor) == []
    assert not calls.call_view(call, neighbor)["can_say_yes"]


def test_the_runners_hear_again_when_a_request_fills_again(
    helpers_list, owner, neighbor, chair, django_capture_on_commit_callbacks
):
    _on_list(helpers_list, owner, neighbor)
    call = _ask(helpers_list, chair)
    mail.outbox.clear()
    for user, come in ((owner, True), (owner, False), (neighbor, True)):
        with django_capture_on_commit_callbacks(execute=True):
            calls.answer(call, come=come, actor=user)
    told = _subjects_to(chair)
    assert ["Enough" in s for s in told] == [True, False, True]


def test_an_old_unrecorded_rain_request_does_not_stop_the_next(helpers_list, chair):
    vol.edit_activity(helpers_list, values={"rain_helpers": 1}, actor=chair)
    assert calls.after_rain(FIXED_DAY) == 1
    later = FIXED_DAY + datetime.timedelta(days=20)
    with time_machine.travel(_at(later), tick=False):
        assert calls.after_rain(later) == 1


def test_a_time_already_past_today_is_refused(helpers_list, chair):
    with pytest.raises(vol.VolunteerError, match="still ahead"):
        _ask(helpers_list, chair, needed_on=FIXED_DAY, needed_time=time(0, 1))


def test_canceling_the_event_tells_the_runners_of_its_shifts(
    cleanup, chair, board, client, django_capture_on_commit_callbacks
):
    from comms.services import cancel_event

    event = Event.objects.create(
        title="Community day", starts_at=_at(DAY, 9), audience="members", created_by=board
    )
    vol.edit_activity(cleanup, values={"event": event}, actor=chair)
    _shift(cleanup, chair)
    vol.set_state(cleanup, state="open", actor=chair)
    mail.outbox.clear()
    with django_capture_on_commit_callbacks(execute=True):
        cancel_event(event, actor=board)
    assert any("Event canceled" in s for s in _subjects_to(chair))
    client.force_login(chair)
    page = client.get(reverse("volunteer_manage", args=[cleanup.pk])).content.decode()
    assert "Community day was canceled" in page


def test_the_event_page_is_quiet_when_every_shift_is_full(cleanup, chair, board, owner):
    event = Event.objects.create(
        title="Community day", starts_at=_at(DAY, 9), audience="members", created_by=board
    )
    vol.edit_activity(cleanup, values={"event": event}, actor=chair)
    s = _shift(cleanup, chair, people=1)
    vol.set_state(cleanup, state="open", actor=chair)
    assert vol.activities_of_event(event) == [cleanup]
    _ready(owner)
    shifts.join(s, actor=owner)
    assert vol.activities_of_event(event) == []


def test_a_change_sent_too_late_says_why(client, shift, helpers_list, chair):
    client.force_login(chair)
    form = {"day": "2026-06-28", "start_time": "09:00", "end_time": "11:00", "people_needed": 2}
    shifts.cancel_shift(shift, actor=chair)
    page = client.post(reverse("volunteer_shift_edit", args=[shift.pk]), form, follow=True)
    assert "This shift was canceled" in page.content.decode()
    vol.set_state(helpers_list, state="closed", actor=chair)
    sent = {"what": "Drain", "needed_on": "2026-06-17", "helpers_needed": "1"}
    page = client.post(reverse("volunteer_ask", args=[helpers_list.pk]), sent, follow=True)
    assert "Open the activity first" in page.content.decode()


def test_the_volunteer_page_says_when_one_is_already_on_the_list(helpers_list, owner, client):
    client.force_login(owner)
    page = client.get(reverse("volunteer")).content.decode()
    assert "Join the list</a>" in page and f'href="{reverse("volunteer")}"' in page
    _on_list(helpers_list, owner)
    page = client.get(reverse("volunteer")).content.decode()
    assert "Join the list</a>" not in page and "You're on the list" in page


def test_leaving_a_shift_one_was_never_on_is_not_found(shift, owner, neighbor, client):
    _ready(owner, neighbor)
    shifts.join(shift, actor=neighbor)
    client.force_login(owner)
    assert client.post(reverse("volunteer_shift_leave", args=[shift.pk])).status_code == 404
    assert len(shifts.people_on(shift)) == 1


# --- 0.172.1 release review ------------------------------------------------------------------


def _loses_login(user):
    user.is_active = False
    user.save(update_fields=["is_active"])


def test_a_place_of_someone_who_can_no_longer_volunteer_is_open(
    cleanup, chair, owner, neighbor, client
):
    s = _shift(cleanup, chair, people=1)
    vol.set_state(cleanup, state="open", actor=chair)
    _ready(owner, neighbor)
    shifts.join(s, actor=owner)
    assert shifts.shift_rows(cleanup, chair)[0]["state"] == "full"
    _loses_login(owner)
    row = shifts.shift_rows(cleanup, chair)[0]
    assert (row["state"], row["left"], row["taken"]) == ("open", 1, 0)
    assert row["gone"] == {_person(owner).pk}
    assert shifts.summary([cleanup])[cleanup.pk]["left"] == 1
    client.force_login(chair)
    for name, pk in (("volunteer_manage", cleanup.pk), ("volunteer_shift_edit", s.pk)):
        page = client.get(reverse(name, args=[pk])).content.decode()
        assert "no longer volunteers" in page.lower()
    shifts.join(s, actor=neighbor)
    assert shifts.shift_rows(cleanup, chair)[0]["state"] == "full"


def test_whoever_came_to_a_full_shift_is_added_and_recorded(
    cleanup, chair, owner, neighbor, client
):
    s = _shift(cleanup, chair, people=1)
    vol.set_state(cleanup, state="open", actor=chair)
    _ready(owner, neighbor)
    shifts.join(s, actor=owner)
    with pytest.raises(vol.VolunteerError, match="full"):
        shifts.add_person(s, person=_person(neighbor), actor=chair)
    client.force_login(chair)
    url = reverse("volunteer_shift_edit", args=[s.pk])
    assert "Add someone" not in client.get(url).content.decode()
    with time_machine.travel(_at(DAY, 10), tick=False):
        client.force_login(chair)
        assert "Add someone" in client.get(url).content.decode()
        shifts.add_person(s, person=_person(neighbor), actor=chair)
        both = {_person(owner).pk, _person(neighbor).pk}
        record = work.file_record(shift=s, helper_ids=both, actor=chair)
    with system_access("test"):
        rows = VolunteerWorkHelper.objects.filter(record=record)
        assert set(rows.values_list("person_id", flat=True)) == both


def test_the_backup_list_is_asked_only_for_a_shift_one_can_take(
    cleanup, chair, owner, neighbor, django_capture_on_commit_callbacks
):
    first = _shift(cleanup, chair)
    second = _shift(cleanup, chair, start=10, end=12)
    vol.set_state(cleanup, state="open", actor=chair)
    cleanup.refresh_from_db()
    _on_list(cleanup, owner, neighbor)
    shifts.join(first, actor=owner)
    mail.outbox.clear()
    second.refresh_from_db()
    with django_capture_on_commit_callbacks(execute=True):
        assert shifts._tell_backups(second)
    assert _subjects_to(owner) == []  # on the other shift at that time
    assert any("needs people" in s for s in _subjects_to(neighbor))


def test_the_runners_read_that_a_place_is_still_held(shift, owner, chair):
    _ready(owner)
    shifts.join(shift, actor=owner)
    day = DAY - datetime.timedelta(days=1)
    with time_machine.travel(_at(day, 7), tick=False):
        shifts.leave(shift, actor=owner)
        mail.outbox.clear()
        _daily(day)
    short = [m for m in mail.outbox if "Still short" in m.subject]
    assert short and "still holds a place" in short[0].body


def test_the_runners_record_someone_on_the_list_who_never_answered(
    helpers_list, owner, neighbor, chair, client
):
    _on_list(helpers_list, owner, neighbor)
    call = _ask(helpers_list, chair)
    calls.answer(call, come=True, actor=owner)
    came = _person(neighbor)
    with time_machine.travel(_at(call.needed_on, 18), tick=False):
        client.force_login(chair)
        page = client.get(reverse("volunteer_call", args=[call.pk])).content.decode()
        assert f'value="{came.pk}">' in page  # listed, not checked
        client.force_login(owner)
        page = client.get(reverse("volunteer_call", args=[call.pk])).content.decode()
        assert f'value="{came.pk}"' not in page
        with pytest.raises(vol.VolunteerError, match="who helped"):
            work.file_record(call=call, helper_ids=[came.pk], done_on=call.needed_on, actor=owner)
        record = work.file_record(
            call=call, helper_ids=[came.pk], done_on=call.needed_on, actor=chair
        )
    with system_access("test"):
        assert VolunteerWorkHelper.objects.get(record=record).person_id == came.pk
        VolunteerBackup.objects.filter(activity=helpers_list, person=came).update(
            left_at=timezone.now()
        )
    # Off the list, never answered: the record of their help is still theirs to read.
    assert calls.call_for(neighbor, call.pk)


def test_joining_the_list_does_not_open_the_closed_requests_from_before(
    helpers_list, owner, neighbor, chair
):
    _on_list(helpers_list, owner)
    with time_machine.travel(timezone.now() - datetime.timedelta(minutes=5), tick=False):
        old, waiting = _ask(helpers_list, chair), _ask(helpers_list, chair)
    calls.cancel(old, actor=chair)
    _on_list(helpers_list, neighbor)
    assert calls.call_for(neighbor, waiting.pk)
    with pytest.raises(Http404):
        calls.call_for(neighbor, old.pk)
    calls.cancel(waiting, actor=chair)
    newer = _ask(helpers_list, chair)
    calls.cancel(newer, actor=chair)
    assert calls.call_for(neighbor, newer.pk)


def test_a_helper_who_may_not_see_names_does_not_record_for_others(
    helpers_list, owner, neighbor, chair, monkeypatch
):
    _on_list(helpers_list, owner, neighbor)
    call = _ask(helpers_list, chair, helpers_needed=2)
    calls.answer(call, come=True, actor=owner)
    calls.answer(call, come=True, actor=neighbor)
    with time_machine.travel(_at(call.needed_on, 18), tick=False):
        assert calls.may_record(owner, call, calls.coming(call))
        monkeypatch.setattr(vol, "accepted", lambda user: None)  # newer terms adopted
        assert not calls.may_record(owner, call, calls.coming(call))


def test_canceling_a_committees_event_tells_the_runners_too(
    cleanup, chair, grounds, board, django_capture_on_commit_callbacks
):
    from comms import social

    event = Event.objects.create(
        title="Community day",
        starts_at=_at(DAY, 9),
        audience="members",
        created_by=board,
        hosted_by=grounds,
    )
    vol.edit_activity(cleanup, values={"event": event}, actor=chair)
    _shift(cleanup, chair)
    vol.set_state(cleanup, state="open", actor=chair)
    mail.outbox.clear()
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(social, "can_manage_event", lambda *a: True)
        with django_capture_on_commit_callbacks(execute=True):
            social.cancel_event(event, actor=board)
    told = [m for m in mail.outbox if "Event canceled" in m.subject]
    assert told and all("Community day" not in m.body for m in told)


def test_a_canceled_event_says_nothing_with_volunteering_off(
    cleanup, chair, board, django_capture_on_commit_callbacks
):
    event = Event.objects.create(
        title="Community day", starts_at=_at(DAY, 9), audience="members", created_by=board
    )
    vol.edit_activity(cleanup, values={"event": event}, actor=chair)
    _shift(cleanup, chair)
    vol.set_state(cleanup, state="open", actor=chair)
    FeatureSetting.objects.filter(key="volunteering").update(enabled=False)
    mail.outbox.clear()
    with django_capture_on_commit_callbacks(execute=True):
        shifts.event_canceled(event)
    assert mail.outbox == []


def test_an_event_made_private_since_is_not_named_to_the_runners(cleanup, chair, board, client):
    event = Event.objects.create(
        title="Community day", starts_at=_at(DAY, 9), audience="members", created_by=board
    )
    vol.edit_activity(cleanup, values={"event": event}, actor=chair)
    _shift(cleanup, chair)
    Event.objects.filter(pk=event.pk).update(audience="board", cancelled=True)
    client.force_login(chair)
    edit = client.get(reverse("volunteer_edit", args=[cleanup.pk])).content.decode()
    assert "An event you can&#x27;t open" in edit and "Community day" not in edit
    page = client.get(reverse("volunteer_manage", args=[cleanup.pk])).content.decode()
    assert "The calendar event was canceled" in page and "Community day" not in page


# --- Leftovers of the 0.172.1 review (#548) --------------------------------------------------


def _gets_login_back(user):
    user.is_active = True
    user.save(update_fields=["is_active"])


def test_the_runners_take_someone_off_the_list(
    helpers_list, chair, owner, neighbor, client, django_capture_on_commit_callbacks
):
    _on_list(helpers_list, owner, neighbor)
    call = _ask(helpers_list, chair, helpers_needed=2)
    done = _ask(helpers_list, chair, what="Done already")
    calls.answer(call, come=True, actor=owner)
    calls.answer(done, come=True, actor=owner)
    calls.cancel(done, actor=chair)
    url = reverse("volunteer_backup", args=[helpers_list.pk])
    manage = reverse("volunteer_manage", args=[helpers_list.pk])
    pid = _person(owner).pk

    client.force_login(neighbor)  # a helper runs nothing
    assert client.post(url, {"off": pid}).status_code == 403
    assert len(vol.backups(helpers_list)) == 2

    client.force_login(chair)
    assert f'value="{pid}"' in client.get(manage).content.decode()
    mail.outbox.clear()
    with django_capture_on_commit_callbacks(execute=True):
        page = client.post(url, {"off": pid}, follow=True).content.decode()
    assert "Taken off the list." in page and f'value="{pid}"' not in page
    assert any("off the list" in s for s in _subjects_to(owner))
    assert [b.person_id for b in vol.backups(helpers_list)] == [_person(neighbor).pk]
    assert calls.coming(call) == [] and len(calls.coming(done)) == 1  # history stays
    event = AuditEvent.objects.get(action="volunteer.backup_removed")
    assert event.metadata == {"activity_id": helpers_list.pk} and event.actor == chair

    assert (
        "not on the list any more" in client.post(url, {"off": pid}, follow=True).content.decode()
    )
    for bad in ("", "x", "9" * 12):
        page = client.post(url, {"off": bad}, follow=True).content.decode()
        assert "Choose who to take off" in page
    vol.join_backup(helpers_list, actor=owner)  # welcome back
    assert len(vol.backups(helpers_list)) == 2


def test_someone_taken_off_the_list_still_counts_for_a_day_that_is_over(helpers_list, chair, owner):
    _on_list(helpers_list, owner)
    call = _ask(helpers_list, chair)
    calls.answer(call, come=True, actor=owner)
    with time_machine.travel(_at(call.needed_on + datetime.timedelta(days=1)), tick=False):
        calls.remove_helper(helpers_list, person_id=_person(owner).pk, actor=chair)
        assert vol.backups(helpers_list) == [] and len(calls.coming(call)) == 1

    # Later on the day itself too: they came, and the work is still to be recorded.
    vol.join_backup(helpers_list, actor=owner)
    with time_machine.travel(_at(FIXED_DAY, 8), tick=False):
        early = _ask(helpers_list, chair, needed_on=FIXED_DAY, needed_time=datetime.time(9, 0))
        late = _ask(helpers_list, chair, needed_on=FIXED_DAY, needed_time=datetime.time(18, 0))
        for asked in (early, late):
            calls.answer(asked, come=True, actor=owner)
    with time_machine.travel(_at(FIXED_DAY, 12), tick=False):
        calls.remove_helper(helpers_list, person_id=_person(owner).pk, actor=chair)
        assert len(calls.coming(early)) == 1 and calls.coming(late) == []


def test_taking_someone_off_a_list_is_the_runners_alone(helpers_list, cleanup, owner, board, chair):
    _on_list(helpers_list, owner)
    pid = _person(owner).pk
    stranger = make_member(lots=[LotFactory()])
    for who in (owner, stranger):
        with pytest.raises(PermissionDenied):
            calls.remove_helper(helpers_list, person_id=pid, actor=who)
    with pytest.raises(vol.VolunteerError, match="no list"):
        calls.remove_helper(cleanup, person_id=pid, actor=chair)
    calls.remove_helper(helpers_list, person_id=pid, actor=board)
    assert vol.backups(helpers_list) == []


def test_a_taken_place_is_not_filled_twice_when_a_hold_is_lifted(cleanup, chair, owner, neighbor):
    s = _shift(cleanup, chair, people=1)
    vol.set_state(cleanup, state="open", actor=chair)
    _ready(owner, neighbor)
    shifts.join(s, actor=owner)
    _loses_login(owner)
    assert len(shifts.people_on(s)) == 1  # a hold alone ends nothing
    shifts.join(s, actor=neighbor)
    _gets_login_back(owner)
    assert [p.person_id for p in shifts.people_on(s)] == [_person(neighbor).pk]


def test_a_place_on_hold_stays_while_there_is_room(cleanup, chair, owner, neighbor):
    s = _shift(cleanup, chair, people=2)
    vol.set_state(cleanup, state="open", actor=chair)
    _ready(owner, neighbor)
    shifts.join(s, actor=owner)
    _loses_login(owner)
    shifts.add_person(s, person=_person(neighbor), actor=chair)
    _gets_login_back(owner)
    assert len(shifts.people_on(s)) == 2


def test_a_request_is_not_filled_twice_when_a_hold_is_lifted(helpers_list, chair, owner, neighbor):
    _on_list(helpers_list, owner, neighbor)
    call = _ask(helpers_list, chair)
    calls.answer(call, come=True, actor=owner)
    _loses_login(owner)
    calls.answer(call, come=True, actor=neighbor)
    _gets_login_back(owner)
    assert [a.person_id for a in calls.coming(call)] == [_person(neighbor).pk]


def test_the_list_is_closed_the_moment_the_activity_is(helpers_list, owner, chair):
    _ready(owner)
    page_opened_before = vol.activity_for(owner, helpers_list.pk)
    vol.set_state(helpers_list, state="closed", actor=chair)
    assert page_opened_before.state == "open"
    with pytest.raises(vol.VolunteerError, match="closed"):
        vol.join_backup(page_opened_before, actor=owner)
    assert vol.backups(helpers_list) == []


def test_volunteers_read_that_the_event_was_canceled(cleanup, chair, board, owner, client):
    event = Event.objects.create(
        title="Community day", starts_at=_at(DAY, 9), audience="members", created_by=board
    )
    vol.edit_activity(cleanup, values={"event": event}, actor=chair)
    s = _shift(cleanup, chair)
    vol.set_state(cleanup, state="open", actor=chair)
    client.force_login(owner)
    url = reverse("volunteer_activity", args=[cleanup.pk])
    words = "event these shifts belong to was canceled"
    assert words not in client.get(url).content.decode()
    Event.objects.filter(pk=event.pk).update(cancelled=True)
    assert words in client.get(url).content.decode()
    shifts.cancel_shift(s, actor=chair)  # nothing left that is still on
    assert words not in client.get(url).content.decode()


@pytest.mark.parametrize(("hour", "told"), [(7, True), (18, False)])
def test_nobody_reads_still_short_once_the_time_has_come(helpers_list, owner, chair, hour, told):
    """#751: a daily run that comes late asked helpers for something already over."""
    _on_list(helpers_list, owner)
    call = _ask(helpers_list, chair)
    call.needed_time = datetime.time(9)
    call.save(update_fields=["needed_time"])
    mail.outbox.clear()
    with time_machine.travel(_at(call.needed_on, hour), tick=False):
        _daily(call.needed_on)
    assert any("Still short" in m.subject for m in mail.outbox) is told


# --- Only while still needed (D-STILL-NEEDED) ---------------------------------------------------


def test_reminders_of_a_shift_ask_what_is_true_now(cleanup, shift, chair, owner):
    from core import reminders

    def needed(what, day=DAY):
        return reminders.needed(reminders.ref("volunteer_shift", shift.pk, day.isoformat(), what))

    assert needed("on") and needed("short") and needed("late")
    assert not needed("on", DAY + datetime.timedelta(days=1))  # moved to another day
    VolunteerShift.objects.filter(pk=shift.pk).update(people_needed=1)
    _ready(owner)
    shifts.add_person(shift, person=_person(owner), actor=chair)
    assert not needed("short") and needed("on")
    with time_machine.travel(_at(DAY, 20), tick=False):
        assert not needed("on") and needed("late")
    VolunteerShift.objects.filter(pk=shift.pk).update(canceled_at=timezone.now())
    assert not needed("on") and not needed("late")


def test_reminders_of_a_request_for_help_ask_what_is_true_now(helpers_list, chair, owner):
    from core import reminders

    _on_list(helpers_list, owner)
    call = _ask(helpers_list, chair)
    still_open, short = (
        reminders.ref("volunteer_call", call.pk, what) for what in ("open", "short")
    )
    assert reminders.needed(still_open) and reminders.needed(short)
    calls.answer(call, come=True, actor=owner)
    assert reminders.needed(still_open) and not reminders.needed(short)
    VolunteerCall.objects.filter(pk=call.pk).update(state=CallState.CANCELED)
    assert not reminders.needed(still_open)
