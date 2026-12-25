"""The rain watch (D-INSPECT, owner 2026-12-18: "Automatic rain watch + manual").

Twice a day the worker reads the rain at the community's location from Pirate
Weather through ``core.weather`` (owner 2026-12-19: an open weather service,
not an airport's station; then Pirate Weather for both the rain watch and the
helper): yesterday's hours from the historic service and today's rain so far
from the current reading, in the community's time zone and never a forecast.
That is four reads a day of the key's 10,000 a month. When a day's rain is
over a plan's amount (Declaration Exhibit C: "after every run-off event > 1
inch of rain"), or yesterday's and today's together are (one storm that ran
over midnight), an after-storm inspection is opened for that plan, due
``rain_days`` after the rain, and the plan's assignee (else the board) is told
by email with the due date; it waits in their My items until filed. Nothing is
sent about anyone; only the community's location, rounded to about a
kilometer, leaves the portal.
"""

from __future__ import annotations

import datetime as _dt
import logging

from django.db import transaction
from django.db.models import Q
from django.utils import timezone

from core import weather

log = logging.getLogger(__name__)

RainWatchError = weather.WeatherError
RainWatchRefused = weather.WeatherRefused
parse_location = weather.parse_location
location = weather.location
place_key = weather.place_key


def rain_by_day(
    loc: tuple[float, float], today: _dt.date, now: _dt.datetime | None = None
) -> dict[_dt.date, int]:
    """Yesterday's and today's rain in hundredths of an inch: yesterday from
    its hours, today so far from a fresh current reading (which also renews
    ``core.weather``'s own 30-minute ``weather:<place>`` entry; the helper and
    the weather page keep their own copy, ``community.weather_now``). A day left out
    was not read in full: its kept total stays and nothing opens for it
    (stand-in review SIR-001/501). One host failing still reads the other
    (SIR-502); both failing is an error."""
    yesterday = today - _dt.timedelta(days=1)
    out: dict[_dt.date, int] = {}
    failed = None
    try:
        hours = weather.past_hours(yesterday, loc, now)
    except weather.WeatherError as exc:
        failed, hours = exc, None
    if hours is not None and _whole_day(hours, yesterday):
        out[yesterday] = daily_hundredths(hours, now).get(yesterday, 0)
    elif hours is not None:
        log.warning("Rain watch: the historic read covered %s of yesterday's hours", len(hours))
    try:
        current = weather.reading(loc, fresh=True) or {}
    except weather.WeatherError:
        if failed is not None:
            raise
        log.warning("Rain watch: the current read failed; yesterday read alone")
        current = {}
    if failed is not None:
        log.warning("Rain watch: the historic read failed; today read alone")
    if current.get("today_in") is not None:
        out[today] = hundredths(current["today_in"])
    return out


def hundredths(inches: float) -> int:
    """Inches as the whole hundredths the rain watch keeps and compares: the weather page's
    "Passed today" uses the same number (catch-up #337/#338: 1.004 in is 1.00 in)."""
    return round(inches * 100)


def _whole_day(hours: list[tuple[_dt.datetime, float]], day: _dt.date) -> bool:
    """The historic read covers ``day``: its last hour (ending at the next midnight) is there,
    and as many hours as the day has, but at most 24: on the autumn clock change the service
    may answer 24 rows for the 25-hour day, and the hours that did end in the day count
    (catch-up #332, SIR-001/SIR-506)."""
    tz = timezone.get_current_timezone()
    day_end = _dt.datetime.combine(day + _dt.timedelta(days=1), _dt.time(0), tzinfo=tz)
    ends = {end.astimezone(_dt.UTC) for end, _inches in hours}
    if day_end.astimezone(_dt.UTC) not in ends:
        return False
    return len(ends) >= min(_hours_in(day), 24)


def _hours_in(day: _dt.date) -> int:
    """How many hours the community's ``day`` has (23 or 25 on clock changes)."""
    tz = timezone.get_current_timezone()
    start = _dt.datetime.combine(day, _dt.time(0), tzinfo=tz)
    end = _dt.datetime.combine(day + _dt.timedelta(days=1), _dt.time(0), tzinfo=tz)
    # Subtracting in UTC: two times in one zone subtract as wall clocks.
    return round((end.astimezone(_dt.UTC) - start.astimezone(_dt.UTC)).total_seconds() / 3600)


def daily_hundredths(
    hours: list[tuple[_dt.datetime, float]], now: _dt.datetime | None = None
) -> dict[_dt.date, int]:
    """Each local day's rain in hundredths of an inch, from the hours already
    over. An hour is labelled by its end, so the hour ending at midnight is
    the day before's."""
    now = now or timezone.now()
    days: dict[_dt.date, float] = {}
    for end, inches in hours:
        if end > now:
            continue  # a forecast, not rain that fell
        day = timezone.localtime(end - _dt.timedelta(minutes=1)).date()
        days[day] = days.get(day, 0.0) + inches
    return {day: hundredths(total) for day, total in days.items()}


# Days the watch did not run (the server or the weather service was down) are
# read from the historic service on the next run, this many days back at most.
CATCH_UP_DAYS = 5


def _missed_days(code: str, today: _dt.date) -> list[_dt.date]:
    """The days before yesterday with no whole total kept for this place, once the
    watch has run here at all (a new place has no past to make up)."""
    from operations.inspection_models import RainReading

    yesterday = today - _dt.timedelta(days=1)
    start = yesterday - _dt.timedelta(days=CATCH_UP_DAYS)
    kept = dict(
        RainReading.objects.filter(station=code, day__lt=yesterday).values_list("day", "read_at")
    )
    if not kept:
        return []
    start = max(start, min(kept))
    days = [start + _dt.timedelta(days=n) for n in range((yesterday - start).days)]
    # A day last read before it was over holds only its first hours.
    return [day for day in days if day not in kept or timezone.localdate(kept[day]) <= day]


def _catch_up(loc, code: str, today: _dt.date) -> dict[_dt.date, int]:
    """Rain on the days missed since the last run, each read in full or left
    for the next run."""
    out: dict[_dt.date, int] = {}
    for day in _missed_days(code, today):
        try:
            hours = weather.past_hours(day, loc)
        except weather.WeatherError:
            log.warning("Rain watch: a missed day could not be read; the next run tries again")
            break
        if _whole_day(hours, day):
            out[day] = daily_hundredths(hours).get(day, 0)
    return out


def _two_days(plan, day: _dt.date, totals: dict, code: str) -> bool:
    """One storm over midnight: neither day passes the plan's amount alone,
    the two together do. Opened for ``day`` (the second), once: not when the
    day before already has its own after-storm inspection."""
    from operations.inspection_models import Inspection, RainReading, Reason

    before = day - _dt.timedelta(days=1)
    first = totals.get(before)
    if first is None:  # read on an earlier run: the second day's rain can come that evening
        first = (
            RainReading.objects.filter(station=code, day=before)
            .values_list("hundredths", flat=True)
            .first()
        )
    if not totals.get(day) or not first:
        return False
    if max(totals[day], first) > plan.rain_hundredths:
        return False
    both = totals[day] + first
    if both <= plan.rain_hundredths:
        return False
    if Inspection.objects.filter(
        plan=plan, reason=Reason.STORM, storm_on=before, started_by__isnull=True
    ).exists():
        return False
    return _open_storm(plan, day, both, code)


def _day_after(plan, day: _dt.date, totals: dict, code: str) -> bool:
    """A day read late can be the first half of a storm whose second day was
    read on an earlier run."""
    from operations.inspection_models import RainReading

    after = day + _dt.timedelta(days=1)
    if after in totals:
        return False  # comes next in this run
    kept = RainReading.objects.filter(station=code, day=after).values_list("hundredths", flat=True)
    return any(_two_days(plan, after, {**totals, after: rain}, code) for rain in kept)


def check(today: _dt.date | None = None) -> int:
    """Read yesterday and today (and the days missed since the last run), keep
    the totals, open after-storm inspections where a plan's amount was passed.
    Returns how many opened."""
    from operations.inspection_models import InspectionPlan, RainReading

    loc = location()
    if loc is None or not weather.configured():
        return 0
    plans = list(InspectionPlan.objects.filter(active=True, rain_hundredths__isnull=False))
    today = today or timezone.localdate()
    totals = rain_by_day(loc, today)
    code = place_key(loc)
    totals = {**_catch_up(loc, code, today), **totals}
    opened = 0
    for day in sorted(totals):
        if day not in totals:
            continue  # not read: keep what was there, open nothing
        amount = totals[day]
        RainReading.objects.update_or_create(
            station=code, day=day, defaults={"hundredths": amount, "read_at": timezone.now()}
        )
        _refresh_drafts(day, amount, code)
        storm = False
        for plan in plans:
            if amount > plan.rain_hundredths:
                storm = True
                opened += _open_storm(plan, day, amount, code)
            elif _two_days(plan, day, totals, code):
                storm = True
                opened += 1
            elif _day_after(plan, day, totals, code):
                opened += 1
                _ask_helpers(day + _dt.timedelta(days=1))
        if storm:
            _ask_helpers(day)
    return opened


def _ask_helpers(day: _dt.date) -> None:
    """Volunteer activities that ask after heavy rain (D-VOLUNTEER-KINDS). The
    inspections come first: a failure here is logged and never undoes them."""
    from core import features
    from operations import volunteer_calls

    if not features.enabled("volunteering"):
        return
    try:
        volunteer_calls.after_rain(day)
    except Exception:
        log.exception("Rain watch: asking the volunteer helpers failed")


def _read_at(code: str) -> str:
    return f"Rain watch: {weather.SOURCE} at {code}"


def _refresh_drafts(day: _dt.date, amount: int, code: str) -> None:
    """An inspection opened part-way through a rainy day gets the day's later,
    larger total (catch-up #315). Only one the watch opened, while a draft, and
    not one opened from another place's rain (the location was changed that day; #574)."""
    from operations.inspection_models import Inspection, InspectionState, Reason

    amount = min(amount, 2000)
    with transaction.atomic():
        for row in Inspection.objects.select_for_update().filter(
            reason=Reason.STORM,
            state=InspectionState.DRAFT,
            storm_on=day,
            started_by__isnull=True,
            rain_hundredths__lt=amount,
        ):
            if row.weather.startswith(_read_at("")) and row.weather != _read_at(code):
                continue
            row.rain_hundredths = amount
            row.save()


def _due(day: _dt.date, plan) -> _dt.date:
    """The inspection's last day: counted from the storm, or from today when the
    rain was read late, so it never opens already overdue."""
    today = timezone.localdate()
    late = (today - day).days > 1
    return (today if late else day) + _dt.timedelta(days=plan.rain_days)


def _open_storm(plan, day: _dt.date, amount: int, code: str) -> bool:
    """One after-storm inspection per plan and rainy day; the watch opens it
    (started by nobody) and the plan's assignee or the board is told."""
    from audit.services import record_event
    from operations.inspection_models import Inspection, InspectionState, Reason
    from operations.inspections import RAIN, alert_due, lock_plan

    with transaction.atomic():
        # One storm inspection per plan and day, decided on the plan as it is
        # once locked: retired or its threshold raised meanwhile opens nothing
        # (Aikido PR 236).
        plan = lock_plan(plan)
        if not plan.active or not plan.rain_hundredths or amount <= plan.rain_hundredths:
            return False
        # A draft the watch itself opened and someone discarded counts too: it never
        # opens that day again (release 0.144 review SIR-502). A hand-logged draft
        # that was discarded does not stop the watch (SIR-601).
        exists = (
            Inspection.objects.filter(plan=plan, reason=Reason.STORM, storm_on=day)
            .filter(~Q(state=InspectionState.DISCARDED) | Q(started_by__isnull=True))
            .exists()
        )
        if exists:
            return False
        inspection = Inspection.objects.create(
            plan=plan,
            reason=Reason.STORM,
            storm_on=day,
            rain_hundredths=min(amount, 2000),
            round_due=_due(day, plan),
            started_by=None,
            weather=_read_at(code),
        )
        record_event(
            "inspection.started",
            target=inspection,
            metadata={"plan_id": plan.pk, "inspection_id": inspection.pk, "reason": Reason.STORM},
        )
        alert_due(inspection, RAIN)
        transaction.on_commit(lambda: _tell(inspection.pk))
    return True


def _tell(inspection_id: int) -> int:
    from django.conf import settings
    from django.urls import reverse

    from community.services import board_emails
    from operations.inspection_models import Inspection
    from operations.inspections import RAIN, _alert_mark, _mail_each, inches, reminder_email

    inspection = Inspection.objects.select_related("plan__assignee__user", "plan__committee").get(
        pk=inspection_id
    )
    plan = inspection.plan
    to = set(board_emails())
    if reminder_email(plan):  # only someone who may record it (Aikido PR 236)
        to.add(reminder_email(plan))
    due = inspection.round_due
    url = settings.PORTAL_BASE_URL + reverse("inspection_detail", args=[inspection.pk])
    return _mail_each(
        _alert_mark(inspection, RAIN),
        to,
        subject=f"Heavy rain: after-storm inspection due {due:%B} {due.day} ({plan.title})"[:200],
        body=(
            f"The rain watch measured {inches(inspection.rain_hundredths)} inches of rain on "
            f"{inspection.storm_on:%B} {inspection.storm_on.day}, over the plan's "
            f"{inches(plan.rain_hundredths)} inches"
            + (f" ({plan.citation})" if plan.citation else "")
            + f". An after-storm inspection is due by {due:%B} {due.day}.\n\n"
            f"What to do: open it and record what you find:\n{url}\n\n"
            "If the basin did not run off, record that and file it.\n\n"
            f"-- \n{settings.SITE_NAME}"
        ),
        due=due,
    )
