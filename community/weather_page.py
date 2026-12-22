"""The weather page (D-WEATHER-PAGE; owner 2026-12-19: "Maybe build a weather page if it's
clicked on ... desktop only", "Include what you can from the dataset, forecast etc", "have a
link to set the units somewhere on the page").

Everything here comes from the worker's last read (``community.weather_now.refresh``): the same
single Pirate Weather call that feeds the dashboard card and the helper also carries the next
hour, 48 hours, 8 days and any National Weather Service alerts, so the page costs no extra
read and never waits on the weather service. Temperatures follow the person's °F/°C, wind their
mph/km/h, and lengths (rain, snow, visibility, distance) follow the wind unit (km/h reads
millimeters and kilometers). The board (anyone who may see inspections) also sees the rain
watch beside the forecast: today's rain against each plan's run-off amount and each plan's next
inspection round.
"""

from __future__ import annotations

import datetime as _dt

from community import weather_now

COMPASS = ("N", "NE", "E", "SE", "S", "SW", "W", "NW")
MM_PER_IN = 25.4
KM_PER_MI = 1.609344
CHART_W, CHART_H = 960, 150  # the 48-hour chart's drawing size (scaled evenly, never stretched)
LOW_F, HIGH_F = -10.0, 110.0  # the 8-day bars' fallback scale


def picture(icon: str, is_day: int | None = None) -> str:
    code = weather_now.ICON_CODES.get(icon or "")
    pic = weather_now.SKY.get(code, ("", "cloudy"))[1]
    if icon == "wind":
        pic = "wind"
    if pic in ("clear", "partly") and (icon.endswith("-night") or is_day == 0):
        pic = f"{pic}_night"
    return pic


def compass(bearing) -> str:
    if bearing is None:
        return ""
    return COMPASS[int((bearing % 360) / 45 + 0.5) % 8]


def length(inches, metric: bool, *, small: bool = True) -> str:
    """Rain or snow: "0.42 in" or "11 mm"; "a trace" for an amount that rounds to nothing
    in the unit shown (catch-up #337, SIR-514)."""
    if inches is None:
        return ""
    if metric:
        text = f"{round(inches * MM_PER_IN)} mm" if small else f"{inches * 2.54:.1f} cm"
    else:
        text = f"{inches:.2f} in" if inches < 1 else f"{inches:.1f} in"
    if inches > 0 and not any(c in "123456789" for c in text.split()[0]):
        return "a trace"
    return text


def distance(miles, metric: bool) -> str:
    if miles is None:
        return ""
    value = miles * KM_PER_MI if metric else miles
    unit = "km" if metric else "mi"
    return f"{value:.1f} {unit}" if value < 10 else f"{round(value)} {unit}"


def moon(phase) -> str:
    if phase is None:
        return ""
    names = (
        (0.03, "New moon"),
        (0.22, "Waxing crescent"),
        (0.28, "First quarter"),
        (0.47, "Waxing gibbous"),
        (0.53, "Full moon"),
        (0.72, "Waning gibbous"),
        (0.78, "Last quarter"),
        (0.97, "Waning crescent"),
        (1.01, "New moon"),
    )
    return next(name for top, name in names if phase < top)


def clock(when: _dt.datetime | None) -> str:
    from django.utils import timezone

    if when is None:
        return ""
    local = timezone.localtime(when)
    return local.strftime("%I:%M %p").lstrip("0")


def hour_label(when: _dt.datetime | None) -> str:
    from django.utils import timezone

    if when is None:
        return ""
    return timezone.localtime(when).strftime("%I %p").lstrip("0")


def chance(value) -> str:
    return f"{round(value * 100)}%" if value else ""


def smoke(value) -> str:
    """Near-surface smoke, named only once it is noticeable, by the EPA's fine-particle bands
    (µg/m³ over a day: above 9 moderate, 35.5 unhealthy for sensitive groups, 55.5 unhealthy,
    125.5 very unhealthy). An hour's reading is a guide, not the official air quality."""
    if value is None or value <= 9:
        return ""
    for top, words in ((35.5, "Some"), (55.5, "Heavy"), (125.5, "Very heavy")):
        if value < top:
            return words
    return "Extreme"


def percent(value) -> str:
    """A measured share: 0% is shown too (catch-up #338); only a missing value is left out."""
    return "" if value is None else f"{round(value * 100)}%"


def _kind_words(kind: str) -> str:
    return {"snow": "snow", "sleet": "sleet", "ice": "freezing rain"}.get(kind, "rain")


def _facts(details: dict, today_in, temp_unit: str, wind_unit: str, wind: str) -> list[dict]:
    metric = weather_now.metric(wind_unit)
    facts = [
        ("Feels like", weather_now.temperature(details.get("feels_f"), temp_unit), ""),
        ("Wind", wind, ""),
        ("Humidity", percent(details.get("humidity")), ""),
        ("Dew point", weather_now.temperature(details.get("dew_f"), temp_unit), ""),
        (
            "Pressure",
            f"{round(details['pressure_mb']):,} mb" if details.get("pressure_mb") else "",
            "",
        ),
        ("Visibility", distance(details.get("visibility_mi"), metric), ""),
        ("Cloud cover", percent(details.get("cloud")), ""),
        ("UV index", "" if details.get("uv") is None else str(round(details["uv"])), ""),
        (
            "Snow so far today",
            length(details.get("snow_today_in"), metric, small=False)
            if details.get("snow_today_in")
            else "",
            "",
        ),
        ("Rain and melted snow today", length(today_in, metric), ""),
        ("Chance of rain or snow now", chance(details.get("chance")), ""),
        ("Wildfire smoke", smoke(details.get("smoke")), ""),
    ]
    storm = details.get("storm_mi")
    if storm is not None:
        facts.append(
            ("Nearest storm", "Overhead" if storm < 1 else distance(storm, metric) + " away", "")
        )
    return [{"label": k, "value": v, "sub": s} for k, v, s in facts if v]


def _minutes(rows: list[dict], read_at=None) -> dict | None:
    """The next hour as bars (an svg: inline styles are refused by the site's CSP), from
    now: the minutes already past since the read are dropped; a missing minute hides the
    chart rather than read as dry (catch-up #338)."""
    from django.utils import timezone

    gone = 0
    if read_at is not None:
        gone = max(0, int((timezone.now() - read_at).total_seconds() // 60))
        rows = rows[gone:]
    rows = rows[:60]
    if len(rows) < 30 or any(r.get("in_hr") is None for r in rows):
        return None
    # The chart draws only the minutes the read still knows (from now);
    # the unknown end of the hour is shaded, never drawn dry (stand-in SIR-538).
    left = len(rows)
    top = max((r["in_hr"] for r in rows), default=0)
    if top <= 0:
        return {
            "bars": [],
            "dry": True,
            "left": left,
            "w": left * 10,
            "unknown_w": 600 - left * 10,
            "gone": gone,
        }
    bars = []
    for i, r in enumerate(rows):
        h = round(r["in_hr"] / top * 56, 1)
        if h > 0:
            bars.append({"x": i * 10 + 1, "y": round(60 - h, 1), "h": h})
    return {
        "bars": bars,
        "dry": False,
        "left": left,
        "w": left * 10,
        "unknown_w": 600 - left * 10,
        "gone": gone,
    }


def _hours(rows: list[dict], temp_unit: str, days: list[dict] | None = None) -> dict | None:
    """The 48-hour chart: the temperature line, the chance of rain or snow as bars, night
    shaded from each day's own sunrise and sunset in the same read (catch-up #332; a day
    without them falls back to 7 AM to 5 PM), a label every three hours."""
    from django.utils import timezone

    sun = {}
    for d in days or []:
        if d.get("at") is not None and d.get("sunrise") and d.get("sunset"):
            sun[timezone.localtime(d["at"]).date()] = (d["sunrise"], d["sunset"])

    def is_dark(r) -> bool:
        icon = str(r.get("icon") or "")
        if icon.endswith("-night"):
            return True
        if icon.endswith("-day"):
            return False  # the service says day (catch-up #338)
        middle = r["at"] + _dt.timedelta(minutes=30)
        local = timezone.localtime(middle)
        if local.date() in sun:
            rise, set_ = sun[local.date()]
            return not rise <= middle < set_
        return not 7 <= local.hour < 17

    rows = [r for r in rows if r.get("at") is not None and r.get("temp_f") is not None]
    if len(rows) < 2:
        return None
    rows.sort(key=lambda r: r["at"])
    temps = [(r["temp_f"] - 32) * 5 / 9 if temp_unit == "c" else r["temp_f"] for r in rows]
    low, high = min(temps) - 2, max(temps) + 2
    # Place each hour by its time, not its position, so a missing hour leaves a gap instead
    # of squeezing the hours after it (catch-up #338).
    hours = (rows[-1]["at"] - rows[0]["at"]).total_seconds() / 3600 or 1
    step = (CHART_W - 40) / hours  # one hour's width

    def x(i):
        return round(20 + (rows[i]["at"] - rows[0]["at"]).total_seconds() / 3600 * step, 1)

    def y(t):
        return round(20 + (high - t) / (high - low) * 80, 1)

    points = " ".join(f"{x(i)},{y(t)}" for i, t in enumerate(temps))
    bars = [
        {
            "x": round(x(i) - 6, 1),
            "y": round(140 - r["chance"] * 30, 1),
            "h": round(r["chance"] * 30, 1),
        }
        for i, r in enumerate(rows)
        if r["chance"] >= 0.05
    ]
    labels, ticks, night = [], [], []
    start = None
    for i, r in enumerate(rows):
        local = timezone.localtime(r["at"])
        dark = is_dark(r)
        if dark and start is None:
            start = i
        if not dark and start is not None:
            night.append({"x": round(x(start) - step / 2, 1), "w": round(x(i) - x(start), 1)})
            start = None
        if local.hour % 3 == 0:
            labels.append({"x": x(i), "y": round(y(temps[i]) - 7, 1), "t": f"{round(temps[i])}°"})
            ticks.append({"x": x(i), "t": hour_label(r["at"])})
    if start is not None:
        night.append(
            {"x": round(x(start) - step / 2, 1), "w": round(x(len(rows) - 1) - x(start) + step, 1)}
        )
    return {
        "w": CHART_W,
        "h": CHART_H + 20,
        "points": points,
        "bars": bars,
        "labels": labels,
        "ticks": ticks,
        "night": night,
    }


def _days(rows: list[dict], temp_unit: str, wind_unit: str) -> list[dict]:
    from django.utils import timezone

    metric = weather_now.metric(wind_unit)
    lows = [r["low_f"] for r in rows if r.get("low_f") is not None]
    highs = [r["high_f"] for r in rows if r.get("high_f") is not None]
    lo = min(lows) - 2 if lows else LOW_F
    hi = max(highs) + 2 if highs else HIGH_F
    span = (hi - lo) or 1
    today = timezone.localdate()
    out = []
    for r in rows:
        if r.get("at") is None:
            continue
        day = timezone.localtime(r["at"]).date()
        name = "Today" if day == today else day.strftime("%a")
        amount = ""
        if r.get("snow_in"):
            amount = f"Snow {length(r['snow_in'], metric, small=False)}"
            if amount.endswith("a trace"):
                amount = "A trace of snow"  # stand-in SIR-540
        elif r.get("rain_in") and r["rain_in"] >= 0.01:
            words = _kind_words(r.get("kind", ""))
            amount = f"{words.capitalize()} {length(r['rain_in'], metric)}"
            if amount.endswith("a trace"):
                amount = f"A trace of {words}"
        wind = ""
        if r.get("wind_mph") is not None:
            wind = (
                f"{compass(r.get('bearing'))} {weather_now.speed(r['wind_mph'], wind_unit)}".strip()
            )
            gust = r.get("gusts_mph")
            if gust is not None and gust >= r["wind_mph"] + 5:
                wind += f", gusts {weather_now.speed(gust, wind_unit).split(' ')[0]}"
        bar = None
        if r.get("low_f") is not None and r.get("high_f") is not None:
            bar = {
                "x": round((r["low_f"] - lo) / span * 100, 1),
                "w": max(round((r["high_f"] - r["low_f"]) / span * 100, 1), 2),
            }
        out.append(
            {
                "name": name,
                "picture": picture(r.get("icon", "")),
                "summary": r.get("summary", ""),
                "chance": chance(r.get("chance")),
                "amount": amount,
                "wind": wind,
                "uv": "" if r.get("uv") is None else f"UV {round(r['uv'])}",
                "low": weather_now.temperature(r.get("low_f"), temp_unit),
                "high": weather_now.temperature(r.get("high_f"), temp_unit),
                "bar": bar,
            }
        )
    return out


def _sun(today: dict | None) -> list[dict]:
    if not today:
        return []
    facts = [
        ("Dawn", clock(today.get("dawn"))),
        ("Sunrise", clock(today.get("sunrise"))),
        ("Sunset", clock(today.get("sunset"))),
        ("Dusk", clock(today.get("dusk"))),
    ]
    if today.get("sunrise") and today.get("sunset"):
        minutes = int((today["sunset"] - today["sunrise"]).total_seconds() // 60)
        if minutes > 0:
            facts.append(("Daylight", f"{minutes // 60} h {minutes % 60} min"))
    facts.append(("Moon", moon(today.get("moon"))))
    return [{"label": k, "value": v} for k, v in facts if v]


def _alerts(rows: list[dict]) -> list[dict]:
    from django.utils import timezone

    out = []
    now = timezone.now()
    for a in rows:
        if a.get("expires") is not None and a["expires"] < now:
            continue
        until = ""
        if a.get("expires") is not None:
            local = timezone.localtime(a["expires"])
            same = local.date() == timezone.localdate()
            until = f"until {clock(a['expires'])}" + ("" if same else f" {local:%a}")
        out.append({**a, "until": until})
    return out


def rain_watch(user, today_in) -> dict | None:
    """The board's view of the rain watch beside the forecast, or None for anyone who may not
    see inspections (or when there's no plan with a rain amount)."""
    from django.utils import timezone

    from core import features, policy
    from operations import inspections
    from operations import rain_watch as rain_watch_numbers

    if not features.enabled("inspections") or not policy.can(user, "inspection.view"):
        return None
    plans = [
        p for p in inspections.plans_for(user).order_by("title") if p.active and p.rain_hundredths
    ]
    if not plans:
        return None
    today = timezone.localdate()
    rows = []
    for plan in plans:
        rows.append(
            {
                "title": plan.title,
                "amount": inspections.inches(plan.rain_hundredths),
                # The rain watch's own rounded comparison (catch-up #337, SIR-510).
                "over": today_in is not None
                and rain_watch_numbers.hundredths(today_in) > plan.rain_hundredths,
                "next": inspections.next_round(plan, today),
            }
        )
    return {"plans": rows}


def page(user) -> dict:
    """The page's context for ``user`` (their units). ``reading`` is None when there's no
    recent reading: the page then says so instead of showing old weather."""
    from django.utils import timezone

    from community import weather_radar

    temp_unit = getattr(user, "temp_unit", "f") or "f"
    wind_unit = getattr(user, "wind_unit", "mph") or "mph"
    card = weather_now.widget(user)
    kept = weather_now.page_reading()
    if card is None or kept is None:
        return {"reading": None}

    details = kept.get("details") or {}
    forecast = kept.get("forecast") or {}
    today_date = timezone.localdate()
    # After midnight a reading from before it is yesterday's: its past daily rows and its rain
    # "today" are left out (catch-up #337, SIR-513).
    days = [
        d
        for d in forecast.get("days") or []
        if d.get("at") is not None and timezone.localtime(d["at"]).date() >= today_date
    ]
    read_at = None
    try:
        read_at = _dt.datetime.fromisoformat(kept.get("read_at") or "")
    except ValueError:
        read_at = None
    read_today = read_at is not None and timezone.localtime(read_at).date() == today_date
    today_in = kept.get("today_in") if read_today else None
    if not read_today:
        details = {**details, "snow_today_in": None}  # yesterday's snow too
    wind = ""
    reading = weather_now.current() or {}
    if reading.get("wind_mph") is not None:
        mph = weather_now.speed(reading["wind_mph"], wind_unit)
        wind = f"{compass(details.get('bearing'))} {mph}".strip()
    gust = reading.get("gust_mph")
    gusts = ""
    if gust is not None and gust >= (reading.get("wind_mph") or 0) + 5:
        gusts = f"gusts {weather_now.speed(gust, wind_unit)}"
    facts = _facts(details, today_in, temp_unit, wind_unit, wind)
    for fact in facts:
        if fact["label"] == "Wind":
            fact["sub"] = gusts
    radar = weather_radar.current()
    minutes = _minutes(forecast.get("minutes") or [], read_at)
    today = days[0] if days and timezone.localtime(days[0]["at"]).date() == today_date else None
    return {
        "reading": True,
        "card": card,
        "summary": kept.get("summary") or card["words"],
        "high": weather_now.temperature(today.get("high_f"), temp_unit) if today else "",
        "low": weather_now.temperature(today.get("low_f"), temp_unit) if today else "",
        "facts": facts,
        "alerts": _alerts(forecast.get("alerts") or []),
        # The service's summary speaks from the read: shown only while the read is fresh.
        "next_hour": (forecast.get("next_hour") or "")
        if minutes and not minutes["gone"] >= 5
        else "",
        "minutes": minutes,
        "hours_summary": forecast.get("hours_summary") or "",
        "hours": _hours(forecast.get("hours") or [], temp_unit, days),
        "days": _days(days, temp_unit, wind_unit),
        "sun": _sun(today),
        "rain_watch": rain_watch(user, today_in),
        "metric": weather_now.metric(wind_unit),
        "radar": {
            "read_at": clock(radar["read_at"]),
            "version": int(radar["read_at"].timestamp()),
            "full": weather_radar.FULL_RADAR,
        }
        if radar
        else None,
    }
