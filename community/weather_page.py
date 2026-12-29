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
MIN_LEFT, MIN_STEP, MIN_TOP, MIN_PLOT_H = 108, 13.5, 6, 72  # the next hour's chart, same width
TYPES = {
    "rain": "rain",
    "snow": "snow",
    "sleet": "sleet",
    "ice": "freezing rain",
    "mixed": "wintry mix",
}
LEVELS = ("light", "moderate", "heavy")
# Where light and moderate end, in inches an hour of water. Rain: the National Weather
# Service's bands. Snow is graded by how far one can see, not by water, so these are the
# de-icing industry's bands (1 and 2.5 mm an hour).
RAIN_BANDS = (0.10, 0.30)
SNOW_BANDS = (0.04, 0.10)
WET_IN_HR = 0.002  # less than this is too little to notice: a dry minute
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
    return TYPES.get(kind, "rain")


def _type(kind: str) -> str:
    """The chart's class for a type; "other" when the service doesn't name one."""
    return kind if kind in TYPES else "other"


def _key(kinds) -> list[dict]:
    """The chart's key: only the types it draws, always in the same order."""
    drawn = {_type(k) for k in kinds}
    names = {**TYPES, "other": "rain or snow, type not given"}
    return [{"kind": k, "name": n.capitalize()} for k, n in names.items() if k in drawn]


RAIN, SKY, AIR = "Rain and snow today", "Wind and sky", "Air"


def _facts(details: dict, today_in, wind_unit: str, wind: str, gusts: str, temp_unit: str):
    """The current details in three named groups (owner 2026-12-23, "This feels a bit
    janky"), one line each; a reading the service left out is left out."""
    metric = weather_now.metric(wind_unit)
    storm = details.get("storm_mi")
    nearest = ""
    if storm is not None:
        nearest = "Overhead" if storm < 1 else distance(storm, metric) + " away"
    snow = details.get("snow_today_in")
    pressure = details.get("pressure_mb")
    uv = details.get("uv")
    facts = [
        (RAIN, "Chance right now", chance(details.get("chance"))),
        (RAIN, "Rain or melted snow", length(today_in, metric)),
        (RAIN, "Snow", length(snow, metric, small=False) if snow else ""),
        (RAIN, "Nearest storm", nearest),
        (SKY, "Wind", f"{wind}, {gusts}" if wind and gusts else wind),
        (SKY, "Visibility", distance(details.get("visibility_mi"), metric)),
        (SKY, "Cloud cover", percent(details.get("cloud"))),
        (SKY, "UV index", "" if uv is None else str(round(uv))),
        (AIR, "Humidity", percent(details.get("humidity"))),
        (AIR, "Dew point", weather_now.temperature(details.get("dew_f"), temp_unit)),
        (AIR, "Pressure", f"{round(pressure):,} mb" if pressure else ""),
        (AIR, "Wildfire smoke", smoke(details.get("smoke"))),
    ]
    return [{"group": g, "label": k, "value": v} for g, k, v in facts if v]


def _level(in_hr: float, kind: str) -> int:
    """0 light, 1 moderate, 2 heavy (the bands above)."""
    light, moderate = SNOW_BANDS if kind == "snow" else RAIN_BANDS
    return 0 if in_hr <= light else 1 if in_hr <= moderate else 2


def _bar_height(in_hr: float, kind: str) -> float:
    """A fixed scale, a third of the chart for each band, so a drizzle never looks like a
    downpour; anything drawn is tall enough to see."""
    light, moderate = SNOW_BANDS if kind == "snow" else RAIN_BANDS
    edges = (0.0, light, moderate, moderate * 3)
    level = _level(in_hr, kind)
    share = min(1.0, (in_hr - edges[level]) / (edges[level + 1] - edges[level]))
    return round(max(1.5, (level + share) * MIN_PLOT_H / 3), 1)


LASTS = 5  # minutes a pause or a new type holds before the words say so


def _smooth(values: list) -> list:
    """Each minute reads as most of the five around it, so one odd minute is no change."""
    out = []
    for i, own in enumerate(values):
        near = values[max(0, i - 2) : i + 3]
        out.append(max(near, key=lambda v: (near.count(v), v == own)))
    return out


def _runs(values: list) -> list[tuple]:
    """(value, first, count) for each run of the same value."""
    out: list[list] = []
    for i, value in enumerate(values):
        if out and out[-1][0] == value:
            out[-1][2] += 1
        else:
            out.append([value, i, 1])
    return [tuple(r) for r in out]


def _types(kinds: list[str]) -> list[tuple[str, int]]:
    """(type, first minute) for each type that holds for LASTS minutes or more. Types that
    take turns faster than that are a wintry mix; a shorter flicker belongs to what is
    before it (what falls first is always named)."""
    out: list[str] = []
    short: list[str] = []

    def settle():
        if len(set(short)) > 1 and len(short) >= LASTS:
            out.extend(["mixed"] * len(short))
        elif out:
            out.extend([out[-1]] * len(short))
        else:
            out.extend([max(short, key=short.count)] * len(short))
        short.clear()

    for kind, _, count in _runs(_smooth(kinds)):
        if count < LASTS:
            short.extend([kind] * count)
            continue
        if short:
            settle()
        out.extend([kind] * count)
    if short:
        settle()
    held = []
    for kind, first, count in _runs(out):
        # Mostly one type, but from some minute on another one keeps coming back: a mix
        # from there.
        mine = kinds[first : first + count]
        odd = _keep_coming([i for i, k in enumerate(mine) if k != kind])
        start = odd[0] if odd and odd[0] >= LASTS else 0
        mixed = len(odd) >= max(LASTS, (count - start) / 4)
        held.extend([kind] * start + ["mixed" if mixed else kind] * (count - start))
    return [(kind, first) for kind, first, _ in _runs(held)]


def _keep_coming(odd: list[int]) -> list[int]:
    """``odd`` from where another type starts to keep coming back: a stray minute or two
    before that is no start (#556)."""
    runs: list[list[int]] = []
    for i in odd:
        if runs and i - runs[-1][-1] <= LASTS:
            runs[-1].append(i)
        else:
            runs.append([i])
    first = next((r[0] for r in runs if len(r) >= LASTS), None)
    return odd if first is None else odd[odd.index(first) :]


def _strength(levels: list[int], goes_on: bool) -> tuple[str, str]:
    """How hard it falls, and how that changes: ("light", ", turning heavy"),
    ("heavy", ", easing to light"), or ("light to heavy", "") when it goes up and down.
    ``goes_on``: the forecast ends before the rain does, so its last minute or two is no
    change yet."""
    runs = _runs(_smooth(levels))
    if goes_on and len(runs) > 1 and runs[-1][2] < 3:
        runs.pop()
    held = [n for n, _, _ in runs]
    if held == sorted(held):
        return LEVELS[held[0]], f", turning {LEVELS[held[-1]]}" if len(held) > 1 else ""
    if held == sorted(held, reverse=True):
        return LEVELS[held[0]], f", easing to {LEVELS[held[-1]]}"
    return f"{LEVELS[min(held)]} to {LEVELS[max(held)]}", ""


def _spells(rows: list[dict]) -> list[tuple[int, int]]:
    """(first minute, the minute after the last) of each rain; a pause shorter than LASTS
    is still the same rain, unless the forecast ends in it."""
    out: list[list[int]] = []
    for i, r in enumerate(rows):
        if r["in_hr"] < WET_IN_HR:
            continue
        if out and i - out[-1][1] < LASTS:
            out[-1][1] = i + 1
        else:
            out.append([i, i + 1])
    return [(first, end) for first, end in out]


def _spell(rows: list[dict], first: int, end: int) -> list[tuple]:
    """(type, strength, how it changes, first minute) for each type of one rain, in order."""
    wet = [i for i in range(first, end) if rows[i]["in_hr"] >= WET_IN_HR]
    # A minute without a type says nothing when others do.
    typed = [i for i in wet if rows[i]["kind"] in TYPES] or wet
    types = _types([rows[i]["kind"] for i in typed])
    starts = [first] + [typed[at] for _, at in types[1:]] + [end]
    out = []
    for n, (kind, _) in enumerate(types):
        mine = [i for i in wet if starts[n] <= i < starts[n + 1]]
        # Each minute on the scale its bar is drawn on: its own type's, or this one's when it
        # names none (#618). A mix has no scale of its own.
        own = [rows[i]["kind"] for i in mine]
        scales = [k if k in TYPES or kind == "mixed" else kind for k in own]
        levels = [_level(rows[i]["in_hr"], own) for i, own in zip(mine, scales, strict=True)]
        out.append((kind, *_strength(levels, starts[n + 1] == len(rows)), starts[n]))
    return out


def _scales(rows: list[dict]) -> list[str]:
    """The type each minute is drawn by: its own, or that of the rain it is part of (#556)."""
    out = [r["kind"] for r in rows]
    for first, end in _spells(rows):
        told = _spell(rows, first, end)
        for n, (kind, _, _, start) in enumerate(told):
            for i in range(start, told[n + 1][3] if n + 1 < len(told) else end):
                out[i] = out[i] if out[i] in TYPES else kind
    return out


LIKELY = 0.5


def _chance_words(rows: list[dict]) -> str:
    """The amounts are the forecast's own, not "if it rains at all", and the chance is
    given apart from them (Pirate Weather's data blocks page, read 2026-12-23; #556): one
    that is more likely not to come says so. A chance the service left out reads as 0."""
    likeliest = max(r["chance"] for r in rows if r["in_hr"] >= WET_IN_HR)
    if not 0 < likeliest < LIKELY:
        return ""
    return f" The chance of it is {max(1, round(likeliest * 100))}%."


def _minutes_words(rows: list[dict]) -> str:
    """What the bars say, in the order it happens, counted from now: "Light rain in about
    27 minutes, turning heavy." Only called when some minute is wet."""

    def minutes(n: int) -> str:
        return f"{n} minute{'' if n == 1 else 's'}"

    def told(spell: list[tuple]) -> str:
        (kind, strength, change, at), *rest = spell
        when = f"in about {minutes(at)}" if at else "now"
        words = f"{strength} {TYPES.get(kind, 'rain or snow')} {when}{change}"
        for n, (kind, strong, change, at) in enumerate(rest):
            same = strong == strength and not spell[n][2]
            what = TYPES.get(kind, "rain or snow") if same else f"{strong} {TYPES.get(kind)}"
            words += f", then {what}" if n else f", changing to {what} in about {minutes(at)}"
            words += change
            strength = strong
        return words

    spells = _spells(rows)
    read = [_spell(rows, *s) for s in spells]
    words = told(read[0])
    if spells[0][1] < len(rows):
        words += f", stopping in about {minutes(spells[0][1])}"
        before = read[0]
        for spell in read[1:]:
            if [s[:3] for s in spell] != [s[:3] for s in before]:
                words += f", then {told(spell)}"
            elif not words.endswith("then more later"):
                words += ", then more later"
            before = spell
    elif spells[0][0] == 0:
        words += f", for at least the next {minutes(len(rows))}"
    return f"{words[0].upper()}{words[1:]}.{_chance_words(rows)}"


def _named_kind(kind, otherwise: str) -> str:
    """The minute's own type, or this hour's; "none" (no amount expected) names nothing."""
    return next((k for k in (kind, otherwise) if k in TYPES), "")


def _hour_kinds(hours: list[dict], read_at, count: int) -> list[str]:
    """For each minute from the read, the type of the hour that minute falls in."""
    out = []
    for i in range(count):
        at = read_at + _dt.timedelta(minutes=i)
        hour = _dt.timedelta(hours=1)  # an hour's type says nothing of a missing next one
        now = [h for h in hours if h.get("at") is not None and h["at"] <= at < h["at"] + hour]
        out.append((now[-1].get("kind") or "") if now else "")
    return out


def _minutes(rows: list[dict], read_at=None, kinds: list[str] | None = None) -> dict | None:
    """The next hour as bars (an svg: inline styles are refused by the site's CSP), from
    now: the minutes already past since the read are dropped; a missing minute hides the
    chart rather than read as dry (catch-up #338). ``kinds`` is each minute's hour's rain or
    snow (``_hour_kinds``), for a minute that doesn't say."""
    from django.utils import timezone

    kinds = kinds or [""] * len(rows)
    if read_at is not None:
        gone = max(0, int((timezone.now() - read_at).total_seconds() // 60))
        rows, kinds = rows[gone:], kinds[gone:]
    rows = rows[:60]
    if len(rows) < 30 or any(r.get("in_hr") is None for r in rows):
        return None
    rows = [
        {
            "in_hr": r["in_hr"],
            "kind": _named_kind(r.get("kind"), kind),
            "chance": r.get("chance") or 0.0,
        }
        for r, kind in zip(rows, kinds, strict=False)
    ]
    # The chart draws only the minutes the read still knows (from now);
    # the unknown end of the hour is shaded, never drawn dry (stand-in SIR-538).
    left = len(rows)
    if all(r["in_hr"] < WET_IN_HR for r in rows):
        return {"dry": True, "left": left}
    bottom = MIN_TOP + MIN_PLOT_H
    bars = []
    for i, (r, scale) in enumerate(zip(rows, _scales(rows), strict=True)):
        if r["in_hr"] >= WET_IN_HR:
            h = _bar_height(r["in_hr"], scale)
            bars.append(
                {
                    "x": MIN_LEFT + i * MIN_STEP + 1,
                    "y": round(bottom - h, 1),
                    "h": h,
                    "kind": _type(scale),
                }
            )
    band = MIN_PLOT_H // 3
    return {
        "dry": False,
        "left": left,
        "words": _minutes_words(rows),
        "bars": bars,
        "types": _key(b["kind"] for b in bars),
        "bar_w": MIN_STEP - 3,
        "unknown_x": MIN_LEFT + left * MIN_STEP,
        "unknown_w": (60 - left) * MIN_STEP,
        "x": MIN_LEFT,
        "label_x": MIN_LEFT - 12,
        "right": MIN_LEFT + 60 * MIN_STEP,
        "top": MIN_TOP,
        "plot_h": MIN_PLOT_H,
        "levels": [
            {"t": name.capitalize(), "y": bottom - n * band, "text_y": bottom - n * band - 8}
            for n, name in enumerate(LEVELS)
        ],
        "ticks": [
            {"t": f"{m} min" if m else "Now", "x": MIN_LEFT + m * MIN_STEP}
            for m in (0, 15, 30, 45, 60)
        ],
        "tick_y": bottom + 16,
        "w": CHART_W,
        "h": bottom + 24,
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
        if icon.endswith("-night") or r.get("night"):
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
            "kind": _type(r.get("kind") or ""),
        }
        for i, r in enumerate(rows)
        if r["chance"] >= 0.05
    ]
    labels, ticks, chances, night = [], [], [], []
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
            day = f"{local:%a} " if local.hour == 0 else ""  # which day it now is
            # The first and last labels stay inside the drawing.
            at = "start" if i == 0 else "end" if i == len(rows) - 1 else "middle"
            ticks.append({"x": x(i), "t": day + hour_label(r["at"]), "at": at})
            if r["chance"] >= 0.05:
                top = round(140 - r["chance"] * 30 - 4, 1)
                chances.append({"x": x(i), "y": top, "t": chance(r["chance"])})
    if start is not None:
        night.append(
            {"x": round(x(start) - step / 2, 1), "w": round(x(len(rows) - 1) - x(start) + step, 1)}
        )
    return {
        "w": CHART_W,
        "h": CHART_H + 20,
        "points": points,
        "bars": bars,
        "types": _key(b["kind"] for b in bars),
        "labels": labels,
        "ticks": ticks,
        "chances": chances,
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
        ("Sunrise", clock(today.get("sunrise"))),
        ("Sunset", clock(today.get("sunset"))),
    ]
    if today.get("sunrise") and today.get("sunset"):
        minutes = int((today["sunset"] - today["sunrise"]).total_seconds() // 60)
        if minutes > 0:
            facts.append(("Daylight", f"{minutes // 60} h {minutes % 60} min"))
    facts.append(("Dawn", clock(today.get("dawn"))))
    facts.append(("Dusk", clock(today.get("dusk"))))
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
        gusts = f"gusts {weather_now.speed(gust, wind_unit).split(' ')[0]}"
    facts = _facts(details, today_in, wind_unit, wind, gusts, temp_unit)
    radar = weather_radar.current()
    minute_rows = forecast.get("minutes") or []
    kinds = _hour_kinds(forecast.get("hours") or [], read_at, len(minute_rows)) if read_at else None
    minutes = _minutes(minute_rows, read_at, kinds)
    today = days[0] if days and timezone.localtime(days[0]["at"]).date() == today_date else None
    return {
        "reading": True,
        "card": card,
        "summary": kept.get("summary") or card["words"],
        "high": weather_now.temperature(today.get("high_f"), temp_unit) if today else "",
        "low": weather_now.temperature(today.get("low_f"), temp_unit) if today else "",
        "feels": weather_now.temperature(details.get("feels_f"), temp_unit),
        "facts": facts,
        "alerts": _alerts(forecast.get("alerts") or []),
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
