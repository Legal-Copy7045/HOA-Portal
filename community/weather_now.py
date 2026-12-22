"""The weather right now, for the helper's remark and the dashboard (D-ACORN-WEATHER,
D-WEATHER-WIDGET; owner 2026-12-19: "Don't let the weather slow down the ai assistant", "If the
api allows more, then pull it more frequently to get more relevant weather", "Looks good, give
options in my profile for units of measure", "Make them independent, C shouldn't mean kph").

The worker task ``community.tasks.helper_weather`` wakes every 15 minutes and, once the
board's interval (``weather.read_minutes``, 15 by default, 15 to 360; Pirate Weather's free use
is 10,000 calls a month, every 15 minutes is about 2,900) has passed, reads the weather at the
community's location through the portal's one weather lookup
(``core.weather.reading(fresh=True)``; owner 2026-12-19 "Do pirate weather and drop the credit
on the main page, use it for both purposes, put the credit on the help page") and keeps a few
plain numbers in the cache. Pages only read the cache: nothing ever waits on the weather
service. A reading older than one and a half intervals (at least 25 minutes) is never shown or
mentioned, so only weather happening now is.
"""

from __future__ import annotations

import datetime as _dt

CACHE_KEY = "weather_now"
PAGE_KEY = "weather_page"  # the forecast and details for the weather page (D-WEATHER-PAGE)
MINUTES_SETTING = "weather.read_minutes"
DASHBOARD_SETTING = "weather.dashboard"
TICK_MINUTES = 15  # how often the worker task wakes up (the shortest interval)
MAX_MINUTES = 360
# Entries are kept for the longest staleness any setting allows; ``current()`` applies the
# board's setting, so raising the interval never drops a reading early (catch-up #338).
KEEP_SECONDS = (MAX_MINUTES * 3 // 2) * 60


def every_minutes() -> int:
    """How often the weather is read (the board's setting, kept within 15 to 360)."""
    from community.rules import rule

    try:
        value = int(rule(MINUTES_SETTING) or TICK_MINUTES)
    except (TypeError, ValueError):
        value = TICK_MINUTES
    return min(max(value, TICK_MINUTES), MAX_MINUTES)


def effective_minutes() -> int:
    """The interval the worker actually keeps: it wakes every TICK_MINUTES, so a board
    setting of 17 reads every 30 minutes."""
    return -(-every_minutes() // TICK_MINUTES) * TICK_MINUTES


def stale_minutes() -> int:
    """A reading older than this is not shown or mentioned: one and a half of the interval
    the worker actually keeps, at least 25 minutes."""
    return max(25, effective_minutes() * 3 // 2)


def dashboard_on() -> bool:
    from community.rules import rule

    return bool(rule(DASHBOARD_SETTING))


def wanted() -> bool:
    """Read the weather only while something shows it."""
    from community import acorn_weather
    from core import features

    helper = features.enabled("help_assistant") and acorn_weather.on()
    return bool(helper or dashboard_on())


def _read_at(reading) -> _dt.datetime | None:
    if not isinstance(reading, dict):
        return None
    try:
        when = _dt.datetime.fromisoformat(reading["read_at"])
    except (KeyError, TypeError, ValueError):
        return None
    return when if when.tzinfo is not None else None


def _place() -> str:
    """The community's location as the cache stores it ("" when none is set)."""
    from core import weather

    try:
        loc = weather.location()
    except Exception:  # an unreadable setting shows no weather, never an error
        return ""
    return weather.place_key(loc) if loc is not None else ""


def due() -> bool:
    """The worker's tick: read again once the interval the worker keeps has passed, with
    half a tick of slack, so a tick that ends late never makes the next one skip and the
    card disappear (catch-up #337, SIR-512)."""
    from django.core.cache import cache
    from django.utils import timezone

    kept = cache.get(CACHE_KEY)
    when = _read_at(kept)
    if when is None or kept.get("place") != _place():
        return True
    slack = _dt.timedelta(minutes=effective_minutes()) - _dt.timedelta(minutes=TICK_MINUTES / 2)
    return timezone.now() - when >= slack


def current() -> dict | None:
    """The last reading, or None when there's none or it is stale."""
    from django.core.cache import cache
    from django.utils import timezone

    reading = cache.get(CACHE_KEY)
    read_at = _read_at(reading)
    if read_at is None:
        return None
    if timezone.now() - read_at > _dt.timedelta(minutes=stale_minutes()):
        return None
    # A reading for another place (the board moved or cleared the location) is never shown
    # (catch-up #338).
    if reading.get("place") != _place() or not reading.get("place"):
        return None
    return reading


def refresh() -> dict | None:
    """Read the weather now and keep it (the worker). None when the community's location
    isn't set or the service doesn't answer: the last reading then goes stale on its own."""
    from django.core.cache import cache
    from django.utils import timezone

    from core import weather

    # The location is read once: the reading is labeled with the place it was read for, even
    # if the board changes the location during the call (stand-in SIR-537, SIR-539).
    try:
        loc = weather.location()
    except Exception:  # an unreadable setting reads nothing
        return None
    if loc is None:
        return None
    try:
        found = weather.reading(loc, fresh=True)
    except weather.WeatherError:
        return None
    if not found:
        return None
    now = found.get("current") or {}
    code = now.get("weather_code")
    if code is None:
        code = ICON_CODES.get(now.get("icon") or "")
    reading = {
        "code": int(code) if code is not None else None,
        "wind_mph": now.get("wind_mph"),
        "gust_mph": now.get("gusts_mph"),
        "temp_f": now.get("temp_f"),
        "is_day": int(now["is_day"])
        if now.get("is_day") in (0, 1)
        else (0 if str(now.get("icon") or "").endswith("-night") else None),
        "read_at": timezone.now().isoformat(),
        **_card_extras(found),
        "place": weather.place_key(loc),
    }
    cache.set(CACHE_KEY, reading, timeout=KEEP_SECONDS)
    # The weather page's part of the same read: no second call to the service.
    cache.set(
        PAGE_KEY,
        {
            "read_at": reading["read_at"],
            "summary": now.get("summary") or "",
            "today_in": found.get("today_in"),
            "details": found.get("details") or {},
            "forecast": found.get("forecast") or {},
            "place": reading["place"],
        },
        timeout=KEEP_SECONDS,
    )
    return reading


def _iso(when) -> str:
    return when.isoformat() if isinstance(when, _dt.datetime) else ""


def _card_extras(found: dict) -> dict:
    """The alerts the card's warning sign needs (D-WEATHER-RADAR, owner 2026-12-20: "a warning
    sign in the weather box that puts the alert on the weather page"), kept in the card's own
    cache entry so the dashboard reads the cache once, as before."""
    forecast = found.get("forecast") or {}
    alerts = [
        {"title": a.get("title") or "", "expires": _iso(a.get("expires"))}
        for a in (forecast.get("alerts") or [])
        if isinstance(a, dict) and a.get("title")
    ]
    return {"alerts": alerts}


def _when(text) -> _dt.datetime | None:
    try:
        when = _dt.datetime.fromisoformat(text)
    except (TypeError, ValueError):
        return None
    return when if when.tzinfo is not None else None


def today_row(rows: list[dict]) -> dict | None:
    """Today's daily row (the community's day), or None: after midnight a reading taken the
    evening before still starts with yesterday (issue 337, SIR-513)."""
    from django.utils import timezone

    today = timezone.localdate()
    for row in rows:
        at = row.get("at")
        at = at if isinstance(at, _dt.datetime) else _when(at)
        if at is not None and timezone.localtime(at).date() == today:
            return row
    return None


def active_alerts(rows: list[dict]) -> list[dict]:
    """The alerts not yet expired (an alert with no end time stays)."""
    from django.utils import timezone

    now = timezone.now()
    out = []
    for row in rows:
        raw = row.get("expires")
        if raw:
            ends = raw if isinstance(raw, _dt.datetime) else _when(raw)
            if ends is None or ends < now:
                continue  # over, or an end time that can't be read: left out, never guessed
        out.append(row)
    return out


def page_reading() -> dict | None:
    """The weather page's part of the last reading, when it is as recent as ``current()``."""
    from django.core.cache import cache

    reading = current()
    kept = cache.get(PAGE_KEY)
    if reading is None or not isinstance(kept, dict):
        return None
    if kept.get("read_at") != reading.get("read_at") or kept.get("place") != reading.get("place"):
        return None
    return kept


# Pirate Weather's icon names -> a WMO weather code, so the helper's remark and the card read one
# scale whichever way the shared lookup reports the sky.
ICON_CODES = {
    "clear-day": 0,
    "clear-night": 0,
    "partly-cloudy-day": 2,
    "partly-cloudy-night": 2,
    "cloudy": 3,
    "fog": 45,
    "rain": 63,
    "sleet": 66,
    "snow": 73,
    "hail": 96,
    "thunderstorm": 95,
    "wind": 3,  # the wind speed decides "very windy"
}


# --- The dashboard widget (desktop) ------------------------------------------------------------

# WMO weather codes -> (words, picture).
SKY = {
    0: ("Clear", "clear"),
    1: ("Mostly clear", "clear"),
    2: ("Partly cloudy", "partly"),
    3: ("Cloudy", "cloudy"),
    45: ("Fog", "fog"),
    48: ("Freezing fog", "fog"),
    51: ("Light drizzle", "rain"),
    53: ("Drizzle", "rain"),
    55: ("Heavy drizzle", "rain"),
    56: ("Freezing drizzle", "rain"),
    57: ("Freezing drizzle", "rain"),
    61: ("Light rain", "rain"),
    63: ("Rain", "rain"),
    65: ("Heavy rain", "rain"),
    66: ("Freezing rain", "rain"),
    67: ("Freezing rain", "rain"),
    71: ("Light snow", "snow"),
    73: ("Snowing", "snow"),
    75: ("Heavy snow", "snow"),
    77: ("Snow grains", "snow"),
    80: ("Showers", "rain"),
    81: ("Showers", "rain"),
    82: ("Heavy showers", "rain"),
    85: ("Snow showers", "snow"),
    86: ("Heavy snow showers", "snow"),
    95: ("Thunderstorm", "storm"),
    96: ("Thunderstorm with hail", "storm"),
    99: ("Thunderstorm with hail", "storm"),
}
TEMP_UNITS = (("f", "°F"), ("c", "°C"))
WIND_UNITS = (("mph", "mph"), ("kmh", "km/h"))
KMH_PER_MPH = 1.609344


def temperature(temp_f, unit: str) -> str:
    """ "41°" in the person's unit (the degree sign only, as a weather app shows it)."""
    if temp_f is None:
        return ""
    value = (temp_f - 32) * 5 / 9 if unit == "c" else temp_f
    return f"{round(value)}°"


def metric(unit: str) -> bool:
    """Lengths (rain, snow, visibility) follow the wind unit: km/h reads millimeters and
    kilometers, mph reads inches and miles."""
    return unit == "kmh"


def speed(mph, unit: str) -> str:
    if mph is None:
        return ""
    if unit == "kmh":
        return f"{round(mph * KMH_PER_MPH)} km/h"
    return f"{round(mph)} mph"


def widget(user) -> dict | None:
    """What the dashboard's weather card shows for ``user`` (their own units), or None: the
    board turned it off, no location, or no recent reading (the card is hidden, never a
    "not available" note; owner 2026-12-19 picked hiding)."""
    from django.utils import timezone

    from community import acorn_weather

    if not dashboard_on():
        return None
    reading = current()
    if reading is None:
        return None
    temp_unit = getattr(user, "temp_unit", "f") or "f"
    wind_unit = getattr(user, "wind_unit", "mph") or "mph"
    kind = acorn_weather.kind(reading)
    words, picture = SKY.get(reading.get("code"), ("", "cloudy"))
    if kind == "wind":
        words, picture = "Very windy", "wind"
    if picture in ("clear", "partly") and reading.get("is_day") == 0:
        picture = f"{picture}_night"
    wind = speed(reading.get("wind_mph"), wind_unit)
    gust = reading.get("gust_mph")
    if wind and gust is not None and gust >= (reading.get("wind_mph") or 0) + 5:
        wind = f"Wind {wind}, gusts {speed(gust, wind_unit).split(' ')[0]}"
    elif wind:
        wind = f"Wind {wind}"
    minutes = int((timezone.now() - _read_at(reading)).total_seconds() // 60)
    alerts = active_alerts(reading.get("alerts") or [])
    alert = ""
    if alerts:
        alert = alerts[0]["title"] + (f" (+{len(alerts) - 1} more)" if len(alerts) > 1 else "")
    return {
        "temp": temperature(reading.get("temp_f"), temp_unit),
        "alert": alert,
        "words": words,
        "picture": picture,
        "wind": wind,
        "tone": "storm"
        if alerts
        else {"snow": "snow", "storm": "storm", "wind": "storm"}.get(kind, ""),
        "updated": "Updated just now" if minutes < 1 else f"Updated {minutes} min ago",
    }
