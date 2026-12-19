"""The helper notices the weather (D-ACORN-WEATHER, owner 2026-12-19: "you can make the AI
helper weather aware, not overly verbose about the weather, but if it's snowing, or stormy or
very windy, it can optionally comment on the first message").

The weather comes from ``community.weather_now``: read in the background (every 15 minutes
by default) through the portal's one weather lookup (``core.weather``) and kept in the cache.
Pages never wait on the weather service: the welcome only reads the cache.

When it is snowing, a thunderstorm is about, or the wind is very strong, the helper's first
message (the welcome) may carry one short line in the helper's own voice. Nothing else ever
mentions the weather, nothing about the weather goes to the AI, and nothing about any person
goes to the weather service (only the community's location, which the rain watch sends anyway).
No line on a day of remembrance, for the plain Help helper, when the board turns it off
(``assistant.weather``), or when there's no recent reading (``weather_now.current``), so only
weather happening now is mentioned. The remark never names a number, so the person's units
don't come into it.
"""

from __future__ import annotations

import secrets

SETTING = "assistant.weather"

# WMO weather codes as the service reports them.
SNOW_CODES = frozenset({71, 73, 75, 77, 85, 86})
STORM_CODES = frozenset({95, 96, 99})
# "Very windy": about the National Weather Service's wind advisory (sustained 31 mph or more,
# or gusts of 46 mph or more), a little lower so a blustery day still counts.
WIND_MPH = 30
GUST_MPH = 40

KINDS = ("storm", "snow", "wind")

# One short line per welcome, in each helper's own voice. Duncan and Lilly speak about
# themselves in the first person and name only the other dog (owner 2026-12-19); the other dog
# is never given a pronoun. No advice, no forecast, nothing that sounds like an official
# warning: just a friendly remark.
LINES: dict[str, dict[str, tuple[str, ...]]] = {
    "acorn": {
        "snow": (
            "It's snowing out there! I'm staying snug under my cap.",
            "Snow's falling on the old oak. Perfect weather for reading.",
        ),
        "storm": (
            "That's quite a storm. I'm keeping my book well away from the windows.",
            "Thunder! I nearly dropped my glasses.",
        ),
        "wind": (
            "It's blowing a gale out there. I'm holding on to my leaf!",
            "Windy enough to shake the acorns loose today. Hold on to your hat!",
        ),
    },
    "marina": {
        "snow": ("Snow on the creek today! I'll keep my paws warm in here.",),
        "storm": ("Stormy out there. Even the creek's too choppy for me.",),
        "wind": ("The wind's whipping up waves on the creek. I'm staying in!",),
    },
    "oakley": {
        "snow": ("Snow's falling. I've fluffed up all my feathers.",),
        "storm": ("Quite a storm tonight. Good thing I'm a night owl with a book.",),
        "wind": ("Too windy to fly today. I'll stay on my perch and read.",),
    },
    "benny": {
        "snow": ("Snow on the job site! Good day for planning indoors.",),
        "storm": ("Storm's rolling through. Tools down until it passes!",),
        "wind": ("Windy out there! I'm holding on to my hard hat.",),
    },
    "rusty": {
        "snow": ("Snow's covering every trail. I'm curled up in my den.",),
        "storm": ("That's some storm. I'm tucked in my den until it blows over.",),
        "wind": ("The wind's sending leaves everywhere. Even I can't keep up!",),
    },
    "hazel": {
        "snow": ("Snow! Glad I filed my acorns away last fall.",),
        "storm": ("Stormy out there. I'm staying in my tree with my notes.",),
        "wind": ("My tree's swaying in this wind. Hold on to your papers!",),
    },
    "duncan_lilly": {
        "snow": (
            "It's snowing! I've been out once and that was plenty.",
            "{other} wants to play in the snow. I'm staying by the heater.",
        ),
        "storm": (
            "Thunder! I'm under the blanket, but I'll still help.",
            "That storm is loud. {other} is hiding under the bed, so it's me today.",
        ),
        "wind": (
            "It's so windy my ears keep flapping. I'm staying in.",
            "The wind keeps rattling the door. {other} thinks it's a visitor.",
        ),
    },
    "mittens": {
        "snow": ("Snow outside. I'm watching it from the warmest windowsill.",),
        "storm": ("Thunder! My fur's standing on end, but I'm here.",),
        "wind": ("The wind's making the curtains dance. I'm keeping my paws on the ground.",),
    },
    "porch": {
        "snow": ("Snow on my roof today! The porch light's on and it's warm inside.",),
        "storm": ("Quite a storm. My windows are rattling, but it's cozy in here.",),
        "wind": ("It's blowing hard out there. My shutters are holding on!",),
    },
}


def kind(reading: dict | None) -> str:
    """ "storm", "snow", "wind" or "" for a reading (code, wind_mph, gust_mph): storm first,
    then snow, then wind, so one line says the thing that matters most."""
    if not reading:
        return ""
    code = reading.get("code")
    wind = reading.get("wind_mph") or 0
    gust = reading.get("gust_mph") or 0
    if code in STORM_CODES:
        return "storm"
    if code in SNOW_CODES:
        return "snow"
    if wind >= WIND_MPH or gust >= GUST_MPH:
        return "wind"
    return ""


def on() -> bool:
    from community.rules import rule

    return bool(rule(SETTING))


def line(helper=None, other: str = "", quiet: bool = False) -> str:
    """The helper's weather line for the welcome, or "" (no remark today)."""
    if quiet or not on():
        return ""
    key = "acorn" if helper is None else helper.key
    from community.weather_now import current

    found = kind(current())
    choices = LINES.get(key, {}).get(found, ())
    if not choices:
        return ""
    usable = [c for c in choices if "{other}" not in c or other]
    return secrets.choice(usable).format(other=other) if usable else ""
