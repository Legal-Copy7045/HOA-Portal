"""The rain watch (D-INSPECT, owner 2026-12-18: "Automatic rain watch + manual").

Twice a day the portal reads the hourly rain at the community's location from
Open-Meteo (owner 2026-12-19: an open weather service, not an airport's
station): free for a non-profit, no key, no account, data under CC BY 4.0
(credited where it is shown). Each day's rain in the community's time zone is
added up from the hours already past (never the forecast). When a day's rain
is over a plan's amount (Declaration Exhibit C: "after every run-off event > 1
inch of rain"), an after-storm inspection is opened for that plan, due
``rain_days`` after the rain, and the plan's assignee (else the board) is told.
Nothing is sent about anyone; only the community's location, rounded to about
a kilometre, leaves the portal.
"""

from __future__ import annotations

import datetime as _dt
import json
import logging
import re
import urllib.error
import urllib.parse

from django.db import transaction
from django.db.models import Q
from django.utils import timezone

from core.outbound import http_request

log = logging.getLogger(__name__)

BASE = "https://api.open-meteo.com/v1/forecast"
CREDIT = "Rain data: Open-Meteo.com (CC BY 4.0)"
CREDIT_URL = "https://open-meteo.com/"
# "40.70, -79.80": latitude then longitude, in decimal degrees.
LOCATION_RE = re.compile(r"^\s*(-?\d{1,2}(?:\.\d+)?)\s*,\s*(-?\d{1,3}(?:\.\d+)?)\s*$")
TIMEOUT = 20
MAX_BYTES = 1024 * 1024


class RainWatchError(Exception):
    pass


def parse_location(text: str) -> tuple[float, float] | None:
    """(latitude, longitude) rounded to 2 places (about 1 km), or None."""
    m = LOCATION_RE.match(text or "")
    if not m:
        return None
    lat, lon = round(float(m.group(1)), 2), round(float(m.group(2)), 2)
    if not (-90 <= lat <= 90 and -180 <= lon <= 180):
        return None
    return lat, lon


def location() -> tuple[float, float] | None:
    """The location set in Settings (blank: no rain watch)."""
    from community.rules import rule

    return parse_location(rule("inspection.rain_location") or "")


def place_key(loc: tuple[float, float]) -> str:
    """How a location's readings are kept: "40.70,-79.80"."""
    return f"{loc[0]:.2f},{loc[1]:.2f}"


def _get(url: str) -> dict:
    request = http_request(url, headers={"Accept": "application/json"})
    opener = _opener()
    try:
        with opener.open(request, timeout=TIMEOUT) as response:  # nosec B310 - fixed https host
            data = response.read(MAX_BYTES + 1)
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        raise RainWatchError("The weather service did not answer.") from exc
    if len(data) > MAX_BYTES:
        raise RainWatchError("The weather service's answer was too large.")
    try:
        return json.loads(data)
    except ValueError as exc:
        raise RainWatchError("The weather service's answer could not be read.") from exc


def _opener():
    """No redirects: only api.open-meteo.com is ever read."""
    import urllib.request

    class _NoRedirect(urllib.request.HTTPRedirectHandler):
        def redirect_request(self, *args, **kwargs):
            return None

    return urllib.request.build_opener(_NoRedirect)


def hourly(loc: tuple[float, float]) -> list[tuple[_dt.datetime, float]]:
    """(end of the hour, inches of rain in it) for yesterday and today, in the
    community's time zone, as the service gives them (today's later hours are
    a forecast; ``daily_hundredths`` leaves them out)."""
    tz = timezone.get_current_timezone()
    query = urllib.parse.urlencode(
        {
            "latitude": f"{loc[0]:.2f}",
            "longitude": f"{loc[1]:.2f}",
            "hourly": "precipitation",
            "precipitation_unit": "inch",
            "timezone": str(tz),
            "past_days": 1,
            "forecast_days": 1,
        }
    )
    data = _get(f"{BASE}?{query}")
    if data.get("error"):
        raise RainWatchError("The weather service refused the request.")
    hours = (data.get("hourly") or {}).get("time") or []
    rain = (data.get("hourly") or {}).get("precipitation") or []
    unit = ((data.get("hourly_units") or {}).get("precipitation") or "inch").lower()
    if unit not in ("inch", "in"):
        raise RainWatchError("The weather service answered in another unit.")
    out = []
    for stamp, value in zip(hours, rain, strict=False):
        if value is None:
            continue
        try:
            when = _dt.datetime.fromisoformat(stamp)
            inches = float(value)
        except (TypeError, ValueError):
            continue
        if when.tzinfo is None:
            when = when.replace(tzinfo=tz)
        if not 0 <= inches < 20:
            continue
        out.append((when, inches))
    return out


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
    return {day: round(total * 100) for day, total in days.items()}


def check(today: _dt.date | None = None) -> int:
    """Read yesterday and today, keep the totals, open after-storm
    inspections where a plan's amount was passed. Returns how many opened."""
    from operations.inspection_models import InspectionPlan, RainReading

    loc = location()
    if loc is None:
        return 0
    plans = list(InspectionPlan.objects.filter(active=True, rain_hundredths__isnull=False))
    today = today or timezone.localdate()
    totals = daily_hundredths(hourly(loc))
    code = place_key(loc)
    opened = 0
    for day in (today - _dt.timedelta(days=1), today):
        amount = totals.get(day, 0)
        RainReading.objects.update_or_create(
            station=code, day=day, defaults={"hundredths": amount, "read_at": timezone.now()}
        )
        for plan in plans:
            if amount > plan.rain_hundredths and _open_storm(plan, day, amount, code):
                opened += 1
    return opened


def _open_storm(plan, day: _dt.date, amount: int, code: str) -> bool:
    """One after-storm inspection per plan and rainy day; the watch opens it
    (started by nobody) and the plan's assignee or the board is told."""
    from audit.services import record_event
    from operations.inspection_models import Inspection, InspectionState, Reason
    from operations.inspections import lock_plan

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
            round_due=day + _dt.timedelta(days=plan.rain_days),
            started_by=None,
            weather=f"Rain watch: Open-Meteo at {code}",
        )
        record_event(
            "inspection.started",
            target=inspection,
            metadata={"plan_id": plan.pk, "inspection_id": inspection.pk, "reason": Reason.STORM},
        )
        transaction.on_commit(lambda: _tell(inspection.pk))
    return True


def _tell(inspection_id: int) -> None:
    from django.conf import settings
    from django.urls import reverse

    from comms.notify import mail_board
    from community.services import board_emails
    from operations.inspection_models import Inspection
    from operations.inspections import inches, reminder_email

    inspection = Inspection.objects.select_related("plan__assignee__user", "plan__committee").get(
        pk=inspection_id
    )
    plan = inspection.plan
    to = set(board_emails())
    if reminder_email(plan):  # only someone who may record it (Aikido PR 236)
        to.add(reminder_email(plan))
    due = inspection.round_due
    url = settings.PORTAL_BASE_URL + reverse("inspection_detail", args=[inspection.pk])
    mail_board(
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
            f"{CREDIT}\n\n"
            f"-- \n{settings.SITE_NAME}"
        ),
        area="Inspections",
        due=due,
    )
