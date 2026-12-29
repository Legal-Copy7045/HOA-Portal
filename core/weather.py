"""The community's weather from Pirate Weather (owner 2026-12-19: "an open
weather service rather than aviation weather"; then "Do pirate weather ... use
it for both purposes, put the credit on the help page").

One lookup for the whole portal: the rain watch (``operations.rain_watch``)
and the helper's current weather read it here. Pirate Weather serves
government weather data (NOAA's models and analyses) with a free key of
10,000 reads a month, entered on Keys and connections
(``PIRATE_WEATHER_API_KEY``). Only the worker can open that key (D-KEYS):
web shows what the worker last read and never asks the service itself.

The key travels in the ``apikey`` header, never in the address, so it is in
no log or error report; the address carries a placeholder and the
community's location, rounded to about a kilometer, which is all that leaves
the portal. The hosts are fixed, redirects are refused and an answer is
capped at 1 MB. Data credit: on the Help page (``CREDIT``), not on every page.

Two kinds of read:

* ``reading()``: the current conditions, today's rain so far and the
  forecast (next hour, 48 hours, 8 days, weather alerts) from one forecast
  read, kept 30 minutes in the shared cache (``weather:<place>``). The helper
  and the weather page don't read that entry: ``community.weather_now`` keeps
  its own copy of the worker's read (D-WEATHER-PAGE: the weather page costs no
  extra read; catch-up #332 SIR-508).
* ``past_hours(day)``: one day's hourly rain from the historic service (the
  rain watch, for yesterday).
"""

from __future__ import annotations

import datetime as _dt
import http.client
import json
import re
import time
import urllib.error
import urllib.parse

from django.utils import timezone

from core.outbound import http_request, read_within

FORECAST = "https://api.pirateweather.net/forecast"
HISTORIC = "https://timemachine.pirateweather.net/forecast"
HOSTS = ("api.pirateweather.net", "timemachine.pirateweather.net")
# The key goes in the header; the service wants something in its place.
PLACEHOLDER = "key-in-header"
KEY_NAME = "PIRATE_WEATHER_API_KEY"
SOURCE = "Pirate Weather"
CREDIT = "Weather data: Pirate Weather (pirateweather.net), from NOAA's public data"
CREDIT_URL = "https://pirateweather.net/"
RULE = "weather.location"
# "40.70, -79.80": latitude then longitude, in decimal degrees.
LOCATION_RE = re.compile(r"^\s*(-?\d{1,2}(?:\.\d+)?)\s*,\s*(-?\d{1,3}(?:\.\d+)?)\s*$")
ICON_RE = re.compile(r"^[a-z0-9-]{1,40}$")
# Icons that say nothing of a storm. The service documents its storm icons as part of a larger set
# that is asked for separately, so a storm it only puts in words still counts (catch-up #337).
_PLAIN = frozenset(
    {
        "", "clear-day", "clear-night", "partly-cloudy-day", "partly-cloudy-night",
        "cloudy", "fog", "rain", "sleet", "snow", "wind",
    }
)  # fmt: skip
_STORM_WORDS = re.compile(r"\b(thunderstorm|hail)s?\b", re.I)
_MAYBE_WORDS = re.compile(r"\b(possible|chance|risk|slight|no)\b", re.I)
# An alert's link: only a plain https page on a .gov host (the weather service's).
ALERT_URL_RE = re.compile(r"^https://[a-z0-9.-]+\.gov/[^\s<>\"']{0,300}$")
TIMEOUT = 20
ANSWER_SECONDS = 40  # the whole answer, however slowly it comes
MAX_BYTES = 1024 * 1024
KEEP_SECONDS = 30 * 60


class WeatherError(Exception):
    pass


class WeatherRefused(WeatherError):
    """The key is refused or its reads are used up: nothing comes until someone acts, so a
    scheduled read fails where System status shows it (#333 SIR-051)."""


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


def _key() -> str:
    """The saved key, or "" when none is saved or this process cannot open
    it (web: the key is the worker's only)."""
    from core import credentials

    return str(credentials.get(KEY_NAME) or "").strip()


def configured() -> bool:
    """Whether a key is saved (web may ask; it cannot read the key)."""
    from core import credentials

    return credentials.is_set(KEY_NAME)


def _get(base: str, loc: tuple[float, float], query: dict, *, at: int | None = None) -> dict:
    key = _key()
    if not key:
        raise WeatherError("No Pirate Weather key is saved.")
    where = place_key(loc) + (f",{int(at)}" if at is not None else "")
    url = f"{base}/{PLACEHOLDER}/{where}?{urllib.parse.urlencode(query)}"
    request = http_request(url, headers={"Accept": "application/json", "apikey": key})
    try:
        with _opener().open(request, timeout=TIMEOUT) as response:  # nosec B310 - fixed https hosts
            data = read_within(response, MAX_BYTES + 1, time.monotonic() + ANSWER_SECONDS)
    except urllib.error.HTTPError as exc:
        if exc.code in (401, 403):
            raise WeatherRefused("The weather service refused the key.") from None
        if exc.code == 429:
            raise WeatherRefused("The weather service's monthly reads are used up.") from None
        raise WeatherError("The weather service refused the request.") from None
    except (urllib.error.URLError, TimeoutError, OSError, http.client.HTTPException):
        # ``from None``: the request (and its header) stays out of tracebacks.
        raise WeatherError("The weather service did not answer.") from None
    if len(data) > MAX_BYTES:
        raise WeatherError("The weather service's answer was too large.")
    try:
        data = json.loads(data)
    except (ValueError, RecursionError):  # a deeply nested body too (catch-up #337, SIR-511)
        raise WeatherError("The weather service's answer could not be read.") from None
    if not isinstance(data, dict) or data.get("error") or data.get("message"):
        raise WeatherError("The weather service refused the request.")
    flags = data.get("flags") or {}
    if not isinstance(flags, dict):
        raise WeatherError("The weather service's answer could not be read.")
    units = flags.get("units", "us")
    if units != "us":
        raise WeatherError("The weather service answered in another unit.")
    return data


def _opener():
    """No redirects: only the two Pirate Weather hosts are ever read."""
    import urllib.request

    class _NoRedirect(urllib.request.HTTPRedirectHandler):
        def redirect_request(self, *args, **kwargs):
            return None

    return urllib.request.build_opener(_NoRedirect)


def _number(value, low, high):
    if isinstance(value, bool):
        return None
    try:
        n = float(value)
    except (TypeError, ValueError):
        return None
    return n if low <= n < high else None


def _current(raw: dict) -> dict:
    icon = _icon(raw)
    summary = raw.get("summary") if isinstance(raw.get("summary"), str) else ""
    summary = " ".join(summary.split())[:80]
    return {
        "temp_f": _number(raw.get("temperature"), -100, 150),
        "wind_mph": _number(raw.get("windSpeed"), 0, 300),
        "gusts_mph": _number(raw.get("windGust"), 0, 300),
        "rain_in": _number(raw.get("precipIntensity"), 0, 20),  # this hour's rate
        "icon": icon,
        "summary": summary,
        "is_day": _is_day(raw),
    }


def _text(value, limit: int) -> str:
    return " ".join(value.split())[:limit] if isinstance(value, str) else ""


def _sent_icon(raw: dict) -> str:
    value = raw.get("icon")
    return value if isinstance(value, str) and ICON_RE.match(value) else ""


def _icon(raw: dict) -> str:
    """The icon sent, or the storm the summary names when the icon doesn't."""
    icon = _sent_icon(raw)
    words = _text(raw.get("summary"), 160)
    storm = _STORM_WORDS.search(words)
    if storm and icon in _PLAIN and not _MAYBE_WORDS.search(words):
        return storm[1].lower()
    return icon


def _is_day(raw: dict) -> bool | None:
    icon = _sent_icon(raw)
    return (not icon.endswith("-night")) if icon else None


def _kind(value) -> str:
    """Pirate Weather's precipType; "ice" is freezing rain, "mixed" more than one at once."""
    return value if value in ("rain", "snow", "sleet", "ice", "mixed", "none") else ""


def _details(raw: dict) -> dict:
    """The rest of the current conditions (the weather page)."""
    return {
        "feels_f": _number(raw.get("apparentTemperature"), -150, 200),
        "humidity": _number(raw.get("humidity"), 0, 1.01),
        "dew_f": _number(raw.get("dewPoint"), -150, 150),
        "pressure_mb": _number(raw.get("pressure"), 800, 1200),
        "visibility_mi": _number(raw.get("visibility"), 0, 100),
        "cloud": _number(raw.get("cloudCover"), 0, 1.01),
        "uv": _number(raw.get("uvIndex"), 0, 30),
        "bearing": _number(raw.get("windBearing"), 0, 360.01),
        "storm_mi": _number(raw.get("nearestStormDistance"), 0, 10000),
        "snow_today_in": _number(raw.get("currentDaySnow"), 0, 200),
        "precip_kind": _kind(raw.get("precipType")),
        "chance": _number(raw.get("precipProbability"), 0, 1.01),
        # Near-surface smoke in µg/m³ (version 2; -999 when the model has none: dropped).
        "smoke": _number(raw.get("smoke"), 0, 5000),
    }


def _rows(block, limit: int) -> list[dict]:
    rows = (block or {}).get("data") if isinstance(block, dict) else None
    if not isinstance(rows, list):
        return []
    return [r for r in rows[:limit] if isinstance(r, dict)]


def _at(value) -> _dt.datetime | None:
    stamp = _number(value, 0, 10**11)
    return _dt.datetime.fromtimestamp(stamp, tz=_dt.UTC) if stamp is not None else None


def _forecast(data: dict) -> dict:
    """The forecast blocks, checked and cut to what the weather page shows:
    the next hour by minute, 48 hours, 8 days and any weather alerts (the
    National Weather Service's, as Pirate Weather passes them on)."""
    minutely = data.get("minutely") if isinstance(data.get("minutely"), dict) else {}
    hourly = data.get("hourly") if isinstance(data.get("hourly"), dict) else {}
    out = {
        "minutes": [
            {
                # Missing stays None: never read as a dry minute (catch-up #338).
                "in_hr": _number(m.get("precipIntensity"), 0, 20),
                "chance": _number(m.get("precipProbability"), 0, 1.01) or 0.0,
                "kind": _kind(m.get("precipType")),
            }
            for m in _rows(minutely, 61)
        ],
        "hours_summary": _text(hourly.get("summary"), 160),
        "hours": [
            {
                "at": _at(h.get("time")),
                "icon": _icon(h),
                # A storm named only in words replaces the icon that said night (#574).
                "night": _sent_icon(h).endswith("-night"),
                "temp_f": _number(h.get("temperature"), -100, 150),
                "chance": _number(h.get("precipProbability"), 0, 1.01) or 0.0,
                "kind": _kind(h.get("precipType")),
            }
            for h in _rows(hourly, 48)
        ],
        "days": [
            {
                "at": _at(d.get("time")),
                "icon": _icon(d),
                "summary": _text(d.get("summary"), 80),
                "high_f": _number(d.get("temperatureHigh"), -100, 150),
                "low_f": _number(d.get("temperatureLow"), -100, 150),
                "chance": _number(d.get("precipProbability"), 0, 1.01) or 0.0,
                "kind": _kind(d.get("precipType")),
                "rain_in": _number(d.get("liquidAccumulation"), 0, 100),
                "snow_in": _number(d.get("snowAccumulation"), 0, 200),
                "wind_mph": _number(d.get("windSpeed"), 0, 300),
                "gusts_mph": _number(d.get("windGust"), 0, 300),
                "bearing": _number(d.get("windBearing"), 0, 360.01),
                "uv": _number(d.get("uvIndex"), 0, 30),
                "dawn": _at(d.get("dawnTime")),
                "sunrise": _at(d.get("sunriseTime")),
                "sunset": _at(d.get("sunsetTime")),
                "dusk": _at(d.get("duskTime")),
                "moon": _number(d.get("moonPhase"), 0, 1.01),
            }
            for d in _rows(data.get("daily"), 8)
        ],
        "alerts": [],
    }
    alerts = data.get("alerts") if isinstance(data.get("alerts"), list) else []
    for a in alerts[:5]:
        if not isinstance(a, dict) or not _text(a.get("title"), 120):
            continue
        uri = a.get("uri") if isinstance(a.get("uri"), str) else ""
        out["alerts"].append(
            {
                "title": _text(a.get("title"), 120),
                "severity": _text(a.get("severity"), 20),
                "expires": _at(a.get("expires")),
                "description": _text(a.get("description"), 600),
                # Only a plain https link to the weather service's own page.
                "url": uri if ALERT_URL_RE.match(uri) else "",
            }
        )
    return out


def reading(loc: tuple[float, float] | None = None, *, fresh: bool = False) -> dict | None:
    """The current weather at ``loc`` (default: the community's):
    ``current`` = temp_f, wind_mph, gusts_mph, rain_in (this hour's rate),
    icon and summary (Pirate Weather's, plain text), is_day; ``details`` =
    the rest of the current conditions; ``forecast`` = next hour, 48 hours,
    8 days and alerts (``_forecast``); ``today_in`` =
    rain so far today (inches, the community's day); ``read_at``.

    Kept 30 minutes in the shared cache. None when no location is set, or
    when nothing is kept and this process cannot read the key (web).
    ``fresh`` reads now (the worker). Raises WeatherError when the service
    fails."""
    from django.core.cache import cache

    loc = loc or location()
    if loc is None:
        return None
    cache_key = f"weather:{place_key(loc)}"
    if not fresh:
        kept = cache.get(cache_key)
        if kept is not None:
            return kept
        if not _key():
            return None
    data = _get(
        FORECAST,
        loc,
        {"units": "us", "version": 2},
    )
    raw = data.get("currently")
    # Missing or the wrong shape is no reading at all, never an empty one (catch-up #338).
    if not isinstance(raw, dict) or not raw:
        raise WeatherError("The weather service's answer could not be read.")
    result = {
        "current": _current(raw),
        "details": _details(raw),
        "forecast": _forecast(data),
        "today_in": _number(raw.get("currentDayLiquid"), 0, 50),
        "read_at": timezone.now(),
    }
    cache.set(cache_key, result, timeout=KEEP_SECONDS)
    return result


def past_hours(
    day: _dt.date, loc: tuple[float, float] | None = None, now: _dt.datetime | None = None
) -> list[tuple[_dt.datetime, float]]:
    """(end of the hour, inches) for the hours of ``day`` (the community's
    day) already over, from the historic service: liquid precipitation
    (rain, and melted snow and ice), never a forecast hour."""
    loc = loc or location()
    if loc is None:
        return []
    now = now or timezone.now()
    tz = timezone.get_current_timezone()
    noon = _dt.datetime.combine(day, _dt.time(12), tzinfo=tz)
    data = _get(
        HISTORIC,
        loc,
        {"units": "us", "version": 2, "exclude": "currently,minutely,daily,alerts"},
        at=int(noon.timestamp()),
    )
    hourly = data.get("hourly") or {}
    if not isinstance(hourly, dict):
        raise WeatherError("The weather service's answer could not be read.")
    block = hourly.get("data") or []
    if not isinstance(block, list):
        raise WeatherError("The weather service's answer could not be read.")
    hours = []
    for hour in block:
        if not isinstance(hour, dict):
            continue
        stamp = _number(hour.get("time"), 0, 10**11)
        inches = _number(hour.get("liquidAccumulation"), 0, 20)
        if inches is None:
            inches = _number(hour.get("precipIntensity"), 0, 20)  # inches in that hour
        if stamp is None or inches is None:
            continue
        end = _dt.datetime.fromtimestamp(stamp, tz=_dt.UTC) + _dt.timedelta(hours=1)
        if end > now or timezone.localtime(end - _dt.timedelta(minutes=1), tz).date() != day:
            continue
        hours.append((end, inches))
    return hours
