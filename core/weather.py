"""The community's weather from Open-Meteo (owner 2026-12-19: "an open weather
service rather than aviation weather"; "use that same weather service").

One lookup for the whole portal: the rain watch (``operations.rain_watch``)
and anything that mentions today's weather read it here. Open-Meteo is free
for non-profit use, needs no key or account, and its data is CC BY 4.0, so
wherever it is shown it carries ``CREDIT``. Only the community's location,
rounded to about a kilometre, leaves the portal; the host is fixed, redirects
are refused and an answer is capped at 1 MB. One read carries the hourly rain
for yesterday and today and the current conditions, and is kept for 30
minutes (the free service is limited per address; the rain watch asks for a
fresh read and leaves it for everyone else).
"""

from __future__ import annotations

import datetime as _dt
import json
import re
import urllib.error
import urllib.parse

from django.utils import timezone

from core.outbound import http_request

BASE = "https://api.open-meteo.com/v1/forecast"
CREDIT = "Weather data: Open-Meteo.com (CC BY 4.0)"
CREDIT_URL = "https://open-meteo.com/"
RULE = "weather.location"
# "40.70, -79.80": latitude then longitude, in decimal degrees.
LOCATION_RE = re.compile(r"^\s*(-?\d{1,2}(?:\.\d+)?)\s*,\s*(-?\d{1,3}(?:\.\d+)?)\s*$")
TIMEOUT = 20
MAX_BYTES = 1024 * 1024
KEEP_SECONDS = 30 * 60
CURRENT = ("weather_code", "wind_speed_10m", "wind_gusts_10m", "precipitation", "snowfall")


class WeatherError(Exception):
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
    """The community's location from Settings (blank: no weather)."""
    from community.rules import rule

    return parse_location(rule(RULE) or "")


def place_key(loc: tuple[float, float]) -> str:
    """How a location is named in stored readings: "40.70,-79.80"."""
    return f"{loc[0]:.2f},{loc[1]:.2f}"


def _get(url: str) -> dict:
    request = http_request(url, headers={"Accept": "application/json"})
    try:
        with _opener().open(request, timeout=TIMEOUT) as response:  # nosec B310 - fixed https host
            data = response.read(MAX_BYTES + 1)
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        raise WeatherError("The weather service did not answer.") from exc
    if len(data) > MAX_BYTES:
        raise WeatherError("The weather service's answer was too large.")
    try:
        data = json.loads(data)
    except ValueError as exc:
        raise WeatherError("The weather service's answer could not be read.") from exc
    if not isinstance(data, dict) or data.get("error"):
        raise WeatherError("The weather service refused the request.")
    return data


def _opener():
    """No redirects: only api.open-meteo.com is ever read."""
    import urllib.request

    class _NoRedirect(urllib.request.HTTPRedirectHandler):
        def redirect_request(self, *args, **kwargs):
            return None

    return urllib.request.build_opener(_NoRedirect)


def _number(value, low, high):
    try:
        n = float(value)
    except (TypeError, ValueError):
        return None
    return n if low <= n < high else None


def _parse(data: dict) -> dict:
    tz = timezone.get_current_timezone()
    hourly = data.get("hourly") or {}
    units = data.get("hourly_units") or {}
    if (units.get("precipitation") or "inch").lower() not in ("inch", "in"):
        raise WeatherError("The weather service answered in another unit.")
    hours = []
    times, values = hourly.get("time") or [], hourly.get("precipitation") or []
    for stamp, value in zip(times, values, strict=False):
        inches = _number(value, 0, 20)
        if inches is None or not isinstance(stamp, str):
            continue
        try:
            when = _dt.datetime.fromisoformat(stamp)
        except ValueError:
            continue
        hours.append((when if when.tzinfo else when.replace(tzinfo=tz), inches))
    raw = data.get("current") or {}
    current = {
        "weather_code": _number(raw.get("weather_code"), 0, 100),
        "wind_mph": _number(raw.get("wind_speed_10m"), 0, 300),
        "gusts_mph": _number(raw.get("wind_gusts_10m"), 0, 300),
        "rain_in": _number(raw.get("precipitation"), 0, 20),
        "snow_in": _number(raw.get("snowfall"), 0, 100),
    }
    return {"hourly": hours, "current": current, "read_at": timezone.now()}


def reading(loc: tuple[float, float] | None = None, *, fresh: bool = False) -> dict | None:
    """One read for ``loc`` (default: the community's): ``hourly`` = [(end of
    the hour, inches)] for yesterday and today (today's later hours are a
    forecast), ``current`` = weather code (WMO), wind and gusts (mph), rain and
    snow in the last hour (inches), ``read_at``. None when no location is set.
    Raises WeatherError when the service fails."""
    from django.core.cache import cache

    loc = loc or location()
    if loc is None:
        return None
    key = f"weather:{place_key(loc)}"
    if not fresh:
        kept = cache.get(key)
        if kept is not None:
            return kept
    query = urllib.parse.urlencode(
        {
            "latitude": f"{loc[0]:.2f}",
            "longitude": f"{loc[1]:.2f}",
            "hourly": "precipitation",
            "current": ",".join(CURRENT),
            "precipitation_unit": "inch",
            "wind_speed_unit": "mph",
            "timezone": str(timezone.get_current_timezone()),
            "past_days": 1,
            "forecast_days": 1,
        }
    )
    result = _parse(_get(f"{BASE}?{query}"))
    cache.set(key, result, timeout=KEEP_SECONDS)
    return result
