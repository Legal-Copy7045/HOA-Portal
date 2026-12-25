"""A morning's run that was missed is made up on the next.

The scheduler only makes up a daily run missed by a few minutes, so a server
that was off or restarting at that minute lost that day's work. Volunteer
reminders (turns, shifts, help calls) now go on the next run while they are
still of use, once, worded by the real distance; the rain watch counts one
storm that ran over midnight and reads the days it missed."""

from __future__ import annotations

import datetime

import pytest
import time_machine
from django.core import mail
from django.utils import timezone

from community.models import CommonArea, Person
from community.tests.factories import LotFactory, make_member
from core.models import FeatureSetting
from core.scoping import system_access
from governance import services as gov
from operations import inspections as svc
from operations import rain_watch
from operations import volunteering as vol
from operations.inspection_models import Inspection, RainReading, Reason

pytestmark = [pytest.mark.django_db, pytest.mark.usefixtures("fixed_day")]
FIXED_DAY = datetime.date(2027, 6, 14)  # a Monday
START = datetime.date(2027, 6, 21)


@pytest.fixture
def activity():
    FeatureSetting.objects.update_or_create(key="volunteering", defaults={"enabled": True})
    board = make_member(board=True)
    grounds = gov.create_committee(name="Grounds committee", actor=board)
    chair = make_member(lots=[LotFactory()])
    with system_access("test"):
        person = Person.objects.get(user=chair)
    gov.appoint_committee_member(grounds, person=person, actor=board)
    a = vol.create_activity(
        values={
            "title": "Lawn care 2027",
            "subtitle": "One week each",
            "job_text": "Mow the common lawn",
            "places": "Common lawn",
            "committee": grounds,
            "season_start": START,
            "season_end": START + datetime.timedelta(days=69),
            "turn_days": 7,
            "back_out_hours": 48,
            "swap_hours": 24,
            "open_alert_days": 4,
            "late_days": 2,
            "photo_required": False,
        },
        actor=chair,
    )
    return vol.set_state(a, state="open", actor=chair)


@pytest.fixture
def holder(activity):
    owner = make_member(lots=[LotFactory()])
    vol.accept_terms(typed_name="Pat Example", adult=True, agree=True, actor=owner)
    owner.turn = vol.turns(activity)[0]  # starts June 21
    vol.take(owner.turn, actor=owner)
    mail.outbox.clear()
    return owner


def _run(day, callbacks):
    noon = datetime.datetime.combine(day, datetime.time(12), tzinfo=timezone.get_current_timezone())
    with time_machine.travel(noon, tick=False), callbacks(execute=True):
        vol.send_reminders(day)


def _to(user):
    return [m for m in mail.outbox if user.email in m.to + m.bcc]


@pytest.mark.parametrize(
    "days_before, words",
    [(7, "in a week"), (6, "in 6 days"), (5, "in 5 days"), (1, "tomorrow"), (0, "today")],
)
def test_a_reminder_goes_on_the_first_run_in_its_window(
    holder, django_capture_on_commit_callbacks, days_before, words
):
    day = holder.turn.starts_on - datetime.timedelta(days=days_before)
    _run(day, django_capture_on_commit_callbacks)
    (email,) = _to(holder)
    assert f"Your turn starts {words}." in email.body


def test_each_reminder_goes_once_and_none_between_the_windows(
    holder, django_capture_on_commit_callbacks
):
    """Every morning from a week before to the first day: the week-ahead email
    once, the day-ahead email once, nothing on the days between."""
    sent = {}
    for days_before in range(7, -1, -1):
        mail.outbox.clear()
        _run(
            holder.turn.starts_on - datetime.timedelta(days=days_before),
            django_capture_on_commit_callbacks,
        )
        sent[days_before] = len(_to(holder))
    assert sent == {7: 1, 6: 0, 5: 0, 4: 0, 3: 0, 2: 0, 1: 1, 0: 0}


def test_reminder_windows():
    assert [vol.reminder_due(n) for n in (8, 7, 5, 4, 2, 1, 0, -1)] == [
        None,
        7,
        7,
        None,
        None,
        1,
        1,
        None,
    ]


# --- The rain watch ------------------------------------------------------------------------


@pytest.fixture
def plan():
    board = make_member(board=True)
    basin = CommonArea.objects.create(name="Stormwater basin (demo)", kind="stormwater")
    template = dict(svc.TEMPLATES["stormwater"])
    template.pop("rain_hundredths")
    return svc.save_plan(actor=board, rain_hundredths=100, places=[basin], **template)


def _stub(monkeypatch, totals, past=None):
    monkeypatch.setattr(rain_watch, "location", lambda: (40.0, -75.0))
    monkeypatch.setattr(rain_watch.weather, "configured", lambda: True)
    monkeypatch.setattr(rain_watch, "rain_by_day", lambda loc, today, now=None: totals)
    asked = []

    def past_hours(day, loc, now=None):
        asked.append(day)
        return (past or {}).get(day, [])

    monkeypatch.setattr(rain_watch.weather, "past_hours", past_hours)
    return asked


def _storms(plan):
    return list(
        Inspection.objects.filter(plan=plan, reason=Reason.STORM).values_list(
            "storm_on", "rain_hundredths"
        )
    )


def test_one_storm_over_midnight_opens_one_after_storm_inspection(plan, monkeypatch):
    """Exhibit C: "after every run-off event > 1 inch of rain". 0.70 in late
    on one day and 0.70 in early on the next is one 1.40 in storm."""
    today, yesterday = FIXED_DAY, FIXED_DAY - datetime.timedelta(days=1)
    _stub(monkeypatch, {yesterday: 70, today: 70})
    assert rain_watch.check(today) == 1
    assert _storms(plan) == [(today, 140)]
    assert rain_watch.check(today) == 0  # the day's second run opens nothing more
    # The next day's light rain is not a second storm with the same hours.
    tomorrow = today + datetime.timedelta(days=1)
    _stub(monkeypatch, {today: 70, tomorrow: 40})
    assert rain_watch.check(tomorrow) == 0
    assert _storms(plan) == [(today, 140)]


def test_two_light_days_open_nothing(plan, monkeypatch):
    today = FIXED_DAY
    _stub(monkeypatch, {today - datetime.timedelta(days=1): 50, today: 50})
    assert rain_watch.check(today) == 0 and _storms(plan) == []


def test_a_day_over_the_amount_still_opens_for_that_day(plan, monkeypatch):
    today = FIXED_DAY
    _stub(monkeypatch, {today - datetime.timedelta(days=1): 20, today: 120})
    assert rain_watch.check(today) == 1 and _storms(plan) == [(today, 120)]


def _whole_day_of_rain(day, inches):
    tz = timezone.get_current_timezone()
    start = datetime.datetime.combine(day, datetime.time(0), tzinfo=tz)
    hours = [(start + datetime.timedelta(hours=n), 0.0) for n in range(1, 25)]
    hours[12] = (hours[12][0], inches)
    return hours


def test_days_the_watch_missed_are_read_on_the_next_run(plan, monkeypatch):
    """The watch last ran four days ago; it rained 1.50 in two days ago."""
    today = FIXED_DAY
    yesterday = today - datetime.timedelta(days=1)
    storm_day = today - datetime.timedelta(days=2)
    code = rain_watch.place_key((40.0, -75.0))
    RainReading.objects.create(
        station=code, day=today - datetime.timedelta(days=4), hundredths=0, read_at=timezone.now()
    )
    asked = _stub(
        monkeypatch,
        {yesterday: 0, today: 0},
        past={
            storm_day: _whole_day_of_rain(storm_day, 1.5),
            today - datetime.timedelta(days=3): _whole_day_of_rain(storm_day, 0.0)[:5],
        },
    )
    assert rain_watch.check(today) == 1
    assert _storms(plan) == [(storm_day, 150)]
    assert asked == [today - datetime.timedelta(days=3), storm_day]
    # The day read in full is kept; the one read in part is asked for again.
    assert RainReading.objects.filter(station=code, day=storm_day, hundredths=150).exists()
    asked.clear()
    assert rain_watch.check(today) == 0
    assert asked == [today - datetime.timedelta(days=3)]


def test_no_gap_means_no_extra_reads(plan, monkeypatch):
    today = FIXED_DAY
    yesterday = today - datetime.timedelta(days=1)
    asked = _stub(monkeypatch, {yesterday: 0, today: 0})
    assert rain_watch.check(today) == 0 and asked == []  # the first run ever
    assert rain_watch.check(today + datetime.timedelta(days=1)) == 0 and asked == []


def _kept(day, hundredths, read_on):
    noon = datetime.datetime.combine(
        read_on, datetime.time(12), tzinfo=timezone.get_current_timezone()
    )
    RainReading.objects.create(
        station=rain_watch.place_key((40.0, -75.0)), day=day, hundredths=hundredths, read_at=noon
    )


def test_a_day_read_only_in_the_morning_is_read_again_after_an_outage(plan, monkeypatch):
    """The watch read 0.00 in on the morning, then the server was off for two
    days: that afternoon's 1.50 in still counts, and the inspection isn't
    overdue from its first minute."""
    today = FIXED_DAY
    storm_day = today - datetime.timedelta(days=2)
    _kept(storm_day, 0, read_on=storm_day)
    asked = _stub(
        monkeypatch,
        {today - datetime.timedelta(days=1): 0, today: 0},
        past={storm_day: _whole_day_of_rain(storm_day, 1.5)},
    )
    assert rain_watch.check(today) == 1
    assert asked == [storm_day] and _storms(plan) == [(storm_day, 150)]
    row = Inspection.objects.get(plan=plan, reason=Reason.STORM)
    assert row.round_due == today + datetime.timedelta(days=plan.rain_days)


def test_a_second_day_whose_rain_fell_in_the_evening_counts_with_the_first(plan, monkeypatch):
    """The day before yesterday is no longer read, but its total is kept."""
    today = FIXED_DAY
    yesterday = today - datetime.timedelta(days=1)
    _kept(yesterday - datetime.timedelta(days=1), 60, read_on=yesterday)
    _stub(monkeypatch, {yesterday: 60, today: 0})
    assert rain_watch.check(today) == 1
    assert _storms(plan) == [(yesterday, 120)]


def test_a_first_day_read_late_counts_with_the_second_day_already_kept(plan, monkeypatch):
    today = FIXED_DAY
    first, second = (today - datetime.timedelta(days=n) for n in (3, 2))
    _kept(first - datetime.timedelta(days=1), 0, read_on=first)
    _kept(second, 60, read_on=today)
    _stub(
        monkeypatch,
        {today - datetime.timedelta(days=1): 0, today: 0},
        past={first: _whole_day_of_rain(first, 0.6)},
    )
    assert rain_watch.check(today) == 1
    assert _storms(plan) == [(second, 120)]
