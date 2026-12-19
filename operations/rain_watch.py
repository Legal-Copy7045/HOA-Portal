"""The rain watch (D-INSPECT, owner 2026-12-18: "Automatic rain watch + manual").

Twice a day the portal reads the hourly observations of one National Weather
Service station (api.weather.gov: free, no key, no account) and adds up each
day's rain in the community's time zone. When a day's rain is over a plan's
amount (Declaration Exhibit C: "after every run-off event > 1 inch of rain"),
an after-storm inspection is opened for that plan, due ``rain_days`` after the
rain, and the plan's assignee (else the board) is told. Nothing is sent about
anyone; only the station's id leaves the portal.

How a day is added up: a station's routine report (once an hour, at the same
minute) gives the rain of the hour before it; special reports between two
routine ones repeat part of that hour. So the reports are grouped by the
routine report that closes their hour and the largest value of each group is
taken, which never counts the same rain twice.
"""

from __future__ import annotations

import datetime as _dt
import json
import logging
import re
import urllib.error
import urllib.parse
from collections import Counter

from django.db import transaction
from django.db.models import Q
from django.utils import timezone

from core.outbound import http_request

log = logging.getLogger(__name__)

BASE = "https://api.weather.gov"
STATION_RE = re.compile(r"^[A-Z0-9]{3,5}$")
TIMEOUT = 20
MAX_BYTES = 4 * 1024 * 1024
MM_PER_HUNDREDTH = 0.254


class RainWatchError(Exception):
    pass


def station() -> str:
    """The station set in Settings (blank: no rain watch)."""
    from community.rules import rule

    value = (rule("inspection.rain_station") or "").strip().upper()
    return value if STATION_RE.match(value) else ""


def _get(url: str) -> dict:
    request = http_request(url, headers={"Accept": "application/geo+json"})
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
    """No redirects: only api.weather.gov is ever read."""
    import urllib.request

    class _NoRedirect(urllib.request.HTTPRedirectHandler):
        def redirect_request(self, *args, **kwargs):
            return None

    return urllib.request.build_opener(_NoRedirect)


_UNITS = {"wmoUnit:mm": 1.0, "wmoUnit:m": 1000.0}


def observations(
    code: str, start: _dt.datetime, end: _dt.datetime
) -> list[tuple[_dt.datetime, float]]:
    """(time, rain in the hour before, in mm) for each report with a value."""
    if not STATION_RE.match(code):
        raise RainWatchError("A station id is 3 to 5 letters or digits, like KPIT.")
    query = urllib.parse.urlencode(
        {"start": start.isoformat(timespec="seconds"), "end": end.isoformat(timespec="seconds")}
    )
    data = _get(f"{BASE}/stations/{code}/observations?{query}")
    out = []
    for feature in data.get("features") or []:
        props = (feature or {}).get("properties") or {}
        rain = props.get("precipitationLastHour") or {}
        value = rain.get("value")
        stamp = props.get("timestamp")
        # The unit the service names (release 0.144 review SIR-005): millimetres
        # today; metres would be scaled; anything else is skipped, never guessed.
        scale = _UNITS.get(rain.get("unitCode") or "wmoUnit:mm")
        if value is None or not stamp or scale is None:
            continue
        try:
            when = _dt.datetime.fromisoformat(stamp)
            mm = float(value) * scale
        except (TypeError, ValueError):
            continue
        if when.tzinfo is None or not 0 <= mm < 500:
            continue
        out.append((when, mm))
    return out


def daily_hundredths(obs: list[tuple[_dt.datetime, float]]) -> dict[_dt.date, int]:
    """Each local day's rain in hundredths of an inch (see the module's note)."""
    if not obs:
        return {}
    minute = Counter(t.minute for t, _ in obs).most_common(1)[0][0]
    hours: dict[_dt.datetime, float] = {}
    for when, mm in obs:
        utc = when.astimezone(_dt.UTC).replace(second=0, microsecond=0)
        close = utc.replace(minute=minute)
        if close < utc:
            close += _dt.timedelta(hours=1)
        hours[close] = max(hours.get(close, 0.0), mm)
    days: dict[_dt.date, float] = {}
    for close, mm in hours.items():
        day = timezone.localtime(close).date()
        days[day] = days.get(day, 0.0) + mm
    return {day: round(mm / MM_PER_HUNDREDTH) for day, mm in days.items()}


def check(today: _dt.date | None = None) -> int:
    """Read yesterday and today, keep the totals, open after-storm
    inspections where a plan's amount was passed. Returns how many opened."""
    from operations.inspection_models import InspectionPlan, RainReading

    code = station()
    if not code:
        return 0
    plans = list(InspectionPlan.objects.filter(active=True, rain_hundredths__isnull=False))
    today = today or timezone.localdate()
    tz = timezone.get_current_timezone()
    start = _dt.datetime.combine(today - _dt.timedelta(days=1), _dt.time.min, tzinfo=tz)
    end = min(timezone.now(), _dt.datetime.combine(today, _dt.time.max, tzinfo=tz))
    totals = daily_hundredths(observations(code, start, end))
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
            weather=f"Rain watch: station {code}",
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
            f"-- \n{settings.SITE_NAME}"
        ),
        area="Inspections",
        due=due,
    )
