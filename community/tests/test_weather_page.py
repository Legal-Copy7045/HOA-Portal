"""The weather page (D-WEATHER-PAGE, owner 2026-12-19: "Maybe build a weather page if it's
clicked on ... desktop only", "Include what you can from the dataset, forecast etc", "have a
link to set the units somewhere on the page").

One read carries the page: the worker's 15-minute read (``weather_now.refresh``) keeps the
forecast beside the card's numbers, so the page itself never calls the weather service. The
service's answers are made up here. Fictional data only."""

from __future__ import annotations

import datetime as _dt
import html
import io
import json
from unittest import mock

import pytest
from django.core.cache import cache
from django.urls import reverse
from django.utils import timezone

from community import weather_now
from community import weather_page as wp
from community.models import CommonArea, GoverningRule
from community.tests.factories import LotFactory, make_member
from core import weather
from core.scoping import system_access

pytestmark = [pytest.mark.django_db, pytest.mark.usefixtures("fixed_day")]

LOC = "40.70, -79.80"


class _Answer(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def _payload(now=None, *, alerts=None, minutes_rain=0.04, snow=True):
    now = now or timezone.now()
    start = int(now.replace(minute=0, second=0, microsecond=0).timestamp())
    day0 = int(
        timezone.localtime(now).replace(hour=0, minute=0, second=0, microsecond=0).timestamp()
    )
    return {
        "flags": {"units": "us"},
        "currently": {
            "icon": "snow" if snow else "partly-cloudy-day",
            "summary": "Snow" if snow else "Partly Cloudy",
            "temperature": 27.0,
            "apparentTemperature": 18.2,
            "windSpeed": 12.0,
            "windGust": 24.0,
            "windBearing": 315,
            "humidity": 0.88,
            "dewPoint": 24.1,
            "pressure": 1012.4,
            "visibility": 1.5,
            "cloudCover": 1.0,
            "uvIndex": 1,
            "nearestStormDistance": 60,
            "precipIntensity": 0.04,
            "precipType": "snow",
            "currentDayLiquid": 0.42,
            "currentDaySnow": 1.5,
        },
        "minutely": {
            "summary": "Light snow stopping in 40 min.",
            "data": [
                {"time": start + 60 * i, "precipIntensity": minutes_rain if i < 40 else 0}
                for i in range(61)
            ],
        },
        "hourly": {
            "summary": "Snow until this evening.",
            "data": [
                {
                    "time": start + 3600 * h,
                    "icon": "snow" if h < 4 else "cloudy",
                    "temperature": 27 + (h % 12) / 2,
                    "precipProbability": 0.85 if h < 4 else 0.0,
                    "precipType": "snow",
                }
                for h in range(48)
            ],
        },
        "daily": {
            "data": [
                {
                    "time": day0 + 86400 * d,
                    "icon": "snow" if d == 0 else "partly-cloudy-day",
                    "summary": "Snow until early evening." if d == 0 else "Partly cloudy.",
                    "temperatureHigh": 30 + d,
                    "temperatureLow": 19 + d,
                    "precipProbability": 0.85 if d == 0 else 0,
                    "precipType": "snow",
                    "snowAccumulation": 2.5 if d == 0 else 0,
                    "liquidAccumulation": 0.3 if d == 0 else 0,
                    "windSpeed": 12,
                    "windGust": 24,
                    "windBearing": 315,
                    "uvIndex": 1,
                    "dawnTime": day0 + 7 * 3600 + 8 * 60,
                    "sunriseTime": day0 + 7 * 3600 + 39 * 60,
                    "sunsetTime": day0 + 16 * 3600 + 57 * 60,
                    "duskTime": day0 + 17 * 3600 + 28 * 60,
                    "moonPhase": 0.25,
                }
                for d in range(8)
            ]
        },
        "alerts": alerts
        if alerts is not None
        else [
            {
                "title": "Winter Weather Advisory",
                "severity": "Moderate",
                "expires": int((now + _dt.timedelta(hours=5)).timestamp()),
                "description": "Snow 2 to 3 inches. Slippery roads.",
                "uri": "https://alerts.weather.gov/search?id=demo-advisory",
            }
        ],
    }


def _service(payload):
    asked = []

    class Opener:
        def open(self, request, timeout):
            asked.append(request.full_url)
            return _Answer(json.dumps(payload).encode())

    return mock.patch.object(weather, "_opener", return_value=Opener()), asked


def _set(key, value):
    with system_access("test"):
        GoverningRule.objects.update_or_create(
            key=key, defaults={"value": value, "citation": "Board resolution (test)"}
        )


@pytest.fixture(autouse=True)
def _clean(settings):
    settings.PIRATE_WEATHER_API_KEY = "demo0weather0key0fictional"
    for key in (weather_now.CACHE_KEY, weather_now.PAGE_KEY, "weather:40.70,-79.80"):
        cache.delete(key)
    yield
    for key in (weather_now.CACHE_KEY, weather_now.PAGE_KEY, "weather:40.70,-79.80"):
        cache.delete(key)


def _read(payload=None):
    _set("weather.location", LOC)
    patch, asked = _service(payload or _payload())
    with patch:
        assert weather_now.refresh() is not None
    return asked


def _owner():
    return make_member(lots=[LotFactory(street_address="5 Hillcrest Lane")])


def _page(client, user) -> str:
    client.force_login(user)
    response = client.get(reverse("weather_page"))
    assert response.status_code == 200
    return html.unescape(response.content.decode())


def test_one_read_carries_the_forecast_and_the_page_never_calls_the_service(client):
    asked = _read()
    assert len(asked) == 1  # the card, the helper and the page share it
    assert "exclude" not in asked[0]
    with mock.patch.object(weather, "_opener", side_effect=AssertionError("no call from a page")):
        page = _page(client, _owner())
    assert 'data-testid="weather-now"' in page


def test_the_page_shows_what_the_dataset_has(client):
    _read()
    page = _page(client, _owner())
    for testid in (
        "weather-alert",
        "weather-facts",
        "weather-next-hour",
        "weather-48",
        "weather-days",
        "weather-sun",
    ):
        assert f'data-testid="{testid}"' in page, testid
    for words in (
        "Winter Weather Advisory",
        "Feels like",
        "NW 12 mph",
        "gusts 24",
        "88%",
        "1,012 mb",
        "1.5 mi",
        ">Snow<",
        "0.42 in",
        "Light snow now, stopping in about 40 minutes.",
        "Snow until this evening.",
        "Next 8 days",
        "Snow 2.5 in",
        "First quarter",
        "Sunrise",
        "Daylight",
    ):
        assert words in page, words
    assert 'href="https://alerts.weather.gov/search?id=demo-advisory"' in page


def test_the_page_has_a_units_link_and_follows_the_persons_units(client):
    _read()
    owner = _owner()
    owner.temp_unit, owner.wind_unit = "c", "kmh"
    owner.save(update_fields=["temp_unit", "wind_unit"])
    page = _page(client, owner)
    assert 'data-testid="weather-units-link"' in page
    assert reverse("my_profile") + "#units" in page
    assert "-3°" in page  # 27°F
    assert "NW 19 km/h" in page and "gusts 39" in page
    assert "11 mm" in page  # 0.42 in of rain and melt
    assert "2.4 km" in page  # 1.5 mi visibility
    assert " mph" not in page


def test_old_weather_is_never_shown(client):
    _read()
    stale = timezone.now() - _dt.timedelta(minutes=weather_now.stale_minutes() + 1)
    reading = cache.get(weather_now.CACHE_KEY)
    cache.set(weather_now.CACHE_KEY, {**reading, "read_at": stale.isoformat()}, 3600)
    page = _page(client, _owner())
    assert 'data-testid="weather-none"' in page
    assert "Winter Weather Advisory" not in page


def test_no_reading_yet_says_so(client):
    page = _page(client, _owner())
    assert 'data-testid="weather-none"' in page


def test_off_with_the_card(client):
    _set("weather.dashboard", "false")
    client.force_login(_owner())
    assert client.get(reverse("weather_page")).status_code == 404


def test_needs_a_sign_in(client):
    response = client.get(reverse("weather_page"))
    assert response.status_code == 302 and "/login/" in response.url


def test_the_card_opens_the_page(client):
    _read()
    client.force_login(_owner())
    home = client.get(reverse("home")).content.decode()
    assert 'data-testid="weather-page-link"' in home and reverse("weather_page") in home


def test_an_expired_alert_or_a_strange_link_is_left_out(client):
    now = timezone.now()
    _read(
        _payload(
            alerts=[
                {
                    "title": "Wind Advisory",
                    "expires": int((now - _dt.timedelta(hours=1)).timestamp()),
                },
                {
                    "title": "Flood Watch",
                    "expires": int((now + _dt.timedelta(hours=3)).timestamp()),
                    "uri": "javascript:alert(1)",
                },
                {
                    "title": "Dense Fog Advisory",
                    "uri": "https://example.com/not-the-weather-service",
                },
            ]
        )
    )
    page = _page(client, _owner())
    assert "Wind Advisory" not in page
    assert "Flood Watch" in page and "javascript:" not in page
    assert "Dense Fog Advisory" in page and "example.com" not in page


def test_a_dry_hour_says_so(client):
    _read(_payload(minutes_rain=0, snow=False, alerts=[]))
    page = _page(client, _owner())
    assert "No rain or snow expected in the next hour." in page
    assert 'data-testid="weather-alert"' not in page


def test_rain_only_after_the_hour_is_a_dry_hour():
    """Release review SIR-509: the chart draws 60 minutes, so rain in the 61st alone is dry."""
    rows = [{"in_hr": 0.0} for _ in range(60)] + [{"in_hr": 0.3}]
    assert wp._minutes(rows)["dry"] is True


@pytest.mark.parametrize("field", ["flags", "hourly"])
def test_a_wrongly_shaped_block_is_a_weather_error(field):
    """Release review SIR-507: a list where a block belongs is refused as a WeatherError,
    never an AttributeError the rain watch and the key tester don't catch."""
    _set("weather.location", LOC)
    data = _payload()
    data[field] = ["not a block"]
    patch, _asked = _service(data)
    with patch, pytest.raises(weather.WeatherError):
        if field == "flags":
            weather.reading(fresh=True)
        else:
            weather.past_hours(timezone.localdate() - _dt.timedelta(days=1))


def test_odd_values_from_the_service_are_dropped():
    data = _payload()
    data["currently"]["humidity"] = "lots"
    data["daily"]["data"][0]["temperatureHigh"] = 9999
    data["hourly"]["data"][0]["icon"] = "<script>"
    data["alerts"] = [{"title": 5}, "not an alert"]
    out = weather._forecast(data)
    assert weather._details(data["currently"])["humidity"] is None
    assert out["days"][0]["high_f"] is None
    assert out["hours"][0]["icon"] == ""
    assert out["alerts"] == []


def test_the_board_sees_the_rain_watch_owners_do_not(client):
    from operations import inspections as svc

    board = make_member(board=True, lots=[LotFactory(street_address="9 Hillcrest Lane")])
    basin = CommonArea.objects.create(name="Stormwater basin (demo)", kind="stormwater")
    svc.save_plan(
        actor=board, places=[basin], **{**svc.TEMPLATES["stormwater"], "rain_hundredths": 40}
    )
    _read()
    board_page = _page(client, board)
    assert 'data-testid="weather-rain-watch"' in board_page
    assert 'data-testid="weather-rain-over"' in board_page  # 0.42 in passed 0.4 in today
    assert reverse("inspections") in board_page
    client.logout()
    assert 'data-testid="weather-rain-watch"' not in _page(client, _owner())
    # Release review SIR-502: nothing about inspections while the board has them off.
    from core import features
    from core.policy import SYSTEM

    features.set_feature("inspections", False, actor=SYSTEM)
    client.logout()
    assert 'data-testid="weather-rain-watch"' not in _page(client, board)


@pytest.mark.parametrize(
    ("bearing", "words"),
    [(0, "N"), (44, "NE"), (180, "S"), (315, "NW"), (359, "N"), (None, "")],
    ids=["north", "northeast", "south", "northwest", "almost-north", "none"],
)
def test_compass(bearing, words):
    assert wp.compass(bearing) == words


@pytest.mark.parametrize(
    ("phase", "words"),
    [
        (0.0, "New moon"),
        (0.1, "Waxing crescent"),
        (0.25, "First quarter"),
        (0.5, "Full moon"),
        (0.75, "Last quarter"),
        (0.99, "New moon"),
    ],
    ids=["new", "waxing-crescent", "first-quarter", "full", "last-quarter", "new-again"],
)
def test_moon(phase, words):
    assert wp.moon(phase) == words


def test_the_charts_use_no_inline_styles(client):
    """The site's CSP refuses inline styles: the bars are svg attributes."""
    _read()
    page = _page(client, _owner())
    main = page[page.index('data-testid="weather-now"') :]
    assert 'style="' not in main


def test_the_chart_shades_night_from_each_days_sunrise_and_sunset():
    """Catch-up #332 (SIR-504): not a fixed 5 PM to 7 AM window."""
    tz = timezone.get_current_timezone()
    day = timezone.localdate()
    start = _dt.datetime.combine(day, _dt.time(0), tzinfo=tz)
    rows = [
        {"at": start + _dt.timedelta(hours=h), "temp_f": 40.0, "chance": 0.0, "icon": "cloudy"}
        for h in range(24)
    ]
    sunrise = _dt.datetime.combine(day, _dt.time(5, 0), tzinfo=tz)
    sunset = _dt.datetime.combine(day, _dt.time(20, 0), tzinfo=tz)
    days = [{"at": start, "sunrise": sunrise, "sunset": sunset}]
    chart = wp._hours(rows, "f", days)
    step = (wp.CHART_W - 40) / 23
    # Dark midnight to 5 AM and from 8 PM: two stretches, five and four hours long.
    assert [round(n["w"] / step) for n in chart["night"]] == [5, 4]
    # Without the day's sun times, the old 7 AM to 5 PM day.
    assert [round(n["w"] / step) for n in wp._hours(rows, "f")["night"]] == [7, 7]


# --- Catch-up #337 and #338 -------------------------------------------------------------------


def test_a_tiny_amount_is_a_trace_never_zero():
    """#337 SIR-514: never "0 mm", "0.0 cm" or "0.00 in" for rain or snow that fell."""
    assert wp.length(0.001, False) == "a trace"
    assert wp.length(0.01, True) == "a trace"  # 0.25 mm
    assert wp.length(0.01, True, small=False) == "a trace"  # 0.03 cm
    assert wp.length(0.42, False) == "0.42 in"
    assert wp.length(0.42, True) == "11 mm"
    assert wp.length(0.0, False) == "0.00 in"  # measured dry stays a number


def test_a_measured_zero_percent_is_shown():
    """#338: 0% humidity or cloud cover is a measurement, not a gap."""
    assert wp.percent(0.0) == "0%"
    assert wp.percent(None) == ""
    facts = wp._facts({"humidity": 0.0, "cloud": 0.0}, None, "mph", "", "", "f")
    shown = {f["label"]: f["value"] for f in facts}
    assert shown["Humidity"] == "0%" and shown["Cloud cover"] == "0%"


def test_the_next_hour_starts_now_and_a_missing_minute_hides_it():
    """#338: the minutes past since the read are dropped; a gap is never read as dry."""
    read_at = timezone.now() - _dt.timedelta(minutes=20)
    rows = [{"in_hr": 0.2 if i < 20 else 0.0} for i in range(61)]
    assert wp._minutes(rows, read_at)["dry"] is True  # the rain is over
    assert wp._minutes(rows)["dry"] is False  # from the read, it was raining
    stale = timezone.now() - _dt.timedelta(minutes=40)
    assert wp._minutes(rows, stale) is None  # too little of the hour is left
    gap = [{"in_hr": 0.0} for _ in range(61)]
    gap[10] = {"in_hr": None}
    assert wp._minutes(gap) is None


def test_the_service_leaves_a_missing_minute_missing():
    data = _payload()
    del data["minutely"]["data"][3]["precipIntensity"]
    data["minutely"]["data"][4]["precipType"] = "snow"
    data["minutely"]["data"][5]["precipType"] = "none"
    out = weather._forecast(data)
    assert out["minutes"][3]["in_hr"] is None
    assert [m["kind"] for m in out["minutes"][3:6]] == ["", "snow", "none"]


def test_the_48_hour_chart_places_hours_by_their_time():
    """#338: a missing hour leaves a gap instead of squeezing the hours after it."""
    tz = timezone.get_current_timezone()
    start = _dt.datetime.combine(timezone.localdate(), _dt.time(1), tzinfo=tz)
    rows = [
        {"at": start + _dt.timedelta(hours=h), "temp_f": 40.0, "chance": 0.0, "icon": "cloudy"}
        for h in (0, 1, 2, 6)
    ]
    chart = wp._hours(rows, "f")
    xs = [float(p.split(",")[0]) for p in chart["points"].split()]
    hour = (wp.CHART_W - 40) / 6
    assert xs == [20.0, round(20 + hour, 1), round(20 + 2 * hour, 1), wp.CHART_W - 20]


def test_an_hour_the_service_calls_day_is_never_shaded():
    """#338: an explicit "-day" icon wins over the 7 AM to 5 PM fallback."""
    tz = timezone.get_current_timezone()
    start = _dt.datetime.combine(timezone.localdate(), _dt.time(18), tzinfo=tz)
    rows = [
        {"at": start + _dt.timedelta(hours=h), "temp_f": 40.0, "chance": 0.0, "icon": icon}
        for h, icon in enumerate(["partly-cloudy-day", "clear-day", "cloudy"])
    ]
    night = wp._hours(rows, "f")["night"]
    assert len(night) == 1 and night[0]["x"] > 20 + (wp.CHART_W - 40) / 2  # only the last


def test_passed_today_uses_the_rain_watchs_rounding():
    """#337 SIR-510: 1.004 in on a 1.00 in plan has not passed, as the rain watch counts it."""
    from operations import rain_watch

    assert rain_watch.hundredths(1.004) == 100
    assert rain_watch.hundredths(1.1) == 110  # 1.1 * 100 is 110.00000000000001


def test_after_midnight_yesterdays_day_and_rain_are_left_out():
    """#337 SIR-513: a read at 11:55 PM still shows at 12:05 AM, but not as today."""
    import time_machine

    tz = timezone.get_current_timezone()
    today = timezone.localdate()
    before = _dt.datetime.combine(today, _dt.time(23, 55), tzinfo=tz)
    with time_machine.travel(before, tick=False):
        _read(_payload(alerts=[]))
    with time_machine.travel(before + _dt.timedelta(minutes=10), tick=False):
        got = wp.page(_owner())
    assert got["reading"] is True
    labels = [f["label"] for f in got["facts"]]
    assert not {"Rain or melted snow", "Snow"} & set(labels)
    assert len(got["days"]) == 7  # yesterday's row is gone
    with time_machine.travel(before + _dt.timedelta(minutes=1), tick=False):
        same_day = wp.page(_owner())
    assert "Rain or melted snow" in [f["label"] for f in same_day["facts"]]
    assert len(same_day["days"]) == 8


def test_without_a_location_the_page_says_it_isnt_set_up(client, settings):
    """#337 SIR-515: no promise to try again when nothing is set up."""
    page = _page(client, _owner())
    assert "isn't set up yet" in page and "tries again" not in page


def test_with_a_location_and_a_key_the_page_says_it_tries_again(client):
    _set("weather.location", LOC)
    with mock.patch.object(weather, "configured", return_value=True):
        page = _page(client, _owner())
    assert "tries again every" in page


def test_a_dropped_connection_or_a_deep_body_is_a_weather_error():
    """#337 SIR-511 and #338: never an exception the callers don't catch."""
    import http.client

    _set("weather.location", LOC)

    class Dropped:
        def open(self, request, timeout):
            raise http.client.RemoteDisconnected("gone")

    with (
        mock.patch.object(weather, "_opener", return_value=Dropped()),
        pytest.raises(weather.WeatherError),
    ):
        weather.reading(fresh=True)

    class Deep:
        def open(self, request, timeout):
            return _Answer(b"[" * 200_000 + b"]" * 200_000)  # too deep for every Python

    with (
        mock.patch.object(weather, "_opener", return_value=Deep()),
        pytest.raises(weather.WeatherError, match="could not be read"),
    ):
        weather.reading(fresh=True)


@pytest.mark.parametrize(
    "currently", [None, {}, ["not a block"], "snow"], ids=["missing", "empty", "a_list", "a_word"]
)
def test_a_missing_or_wrongly_shaped_now_is_no_reading(currently):
    """#338: never an empty reading that looks like calm weather."""
    _set("weather.location", LOC)
    data = _payload()
    if currently is None:
        del data["currently"]
    else:
        data["currently"] = currently
    patch, _asked = _service(data)
    with patch, pytest.raises(weather.WeatherError):
        weather.reading(fresh=True)


def test_a_reading_read_in_the_same_place_it_is_kept_for():
    """Stand-in SIR-537, SIR-539: the reading is labeled with the place it was read for, even if the
    board moves the location while the service answers."""
    _set("weather.location", LOC)
    patch, _asked = _service(_payload())

    def moved(*args, **kwargs):
        _set("weather.location", "41.00, -80.00")
        return real(*args, **kwargs)

    real = weather.reading
    with patch, mock.patch.object(weather, "reading", side_effect=moved):
        got = weather_now.refresh()
    assert got["place"] == "40.70,-79.80"
    assert weather_now.current() is None  # not shown at the new place


def test_the_next_hour_says_how_much_of_it_is_known():
    """Stand-in SIR-538: once minutes have passed, the unknown end is shaded, never dry."""
    read_at = timezone.now() - _dt.timedelta(minutes=20)
    dry = wp._minutes([{"in_hr": 0.0} for _ in range(61)], read_at)
    assert dry["left"] == 41 and dry["dry"]
    wet = wp._minutes([{"in_hr": 0.2} for _ in range(61)], read_at)
    assert len(wet["bars"]) == 41 and wet["unknown_w"] == 19 * wp.MIN_STEP
    assert wet["unknown_x"] + wet["unknown_w"] == wet["right"]


def test_a_trace_in_the_days_reads_as_words():
    """Stand-in SIR-540: "A trace of snow", not "Snow a trace"."""
    rows = [{"at": timezone.now(), "snow_in": 0.001}, {"at": timezone.now(), "rain_in": 0.01}]
    amounts = [d["amount"] for d in wp._days(rows, "f", "mph")]
    assert amounts == ["A trace of snow", "Rain 0.01 in"]
    metric = [d["amount"] for d in wp._days(rows, "c", "kmh")]
    assert metric == ["A trace of snow", "A trace of rain"]  # 0.25 mm


def test_a_later_look_shades_the_unknown_minutes_and_drops_the_old_summary(client):
    import time_machine

    _read()  # snow for the first 40 minutes
    with time_machine.travel(timezone.now() + _dt.timedelta(minutes=10), tick=False):
        page = _page(client, _owner())
    assert 'class="wp-min-unknown"' in page
    assert "Light snow stopping in 40 min." not in page


def _hour(*spells, kind="rain"):
    return [{"in_hr": amount, "kind": kind} for count, amount in spells for _ in range(count)]


@pytest.mark.parametrize(
    ("rows", "words"),
    [
        (_hour((27, 0.0), (34, 0.05)), "Light rain in about 27 minutes."),
        (_hour((27, 0.0), (10, 0.05), (24, 0.5)), "Light rain in about 27 minutes, turning heavy."),
        (_hour((60, 0.2)), "Moderate rain now, for at least the next 60 minutes."),
        (_hour((1, 0.0), (60, 0.2)), "Moderate rain in about 1 minute."),
        (
            _hour((20, 0.05), (10, 0.0), (31, 0.05)),
            "Light rain now, stopping in about 20 minutes, then more later.",
        ),
        # A pause of a couple of minutes is still the same rain.
        (
            _hour((20, 0.05), (2, 0.0), (39, 0.05)),
            "Light rain now, for at least the next 60 minutes.",
        ),
        # The same water is light as rain and heavy as snow.
        (_hour((60, 0.2), kind="snow"), "Heavy snow now, for at least the next 60 minutes."),
        (
            _hour((10, 0.5), (50, 0.05)),
            "Heavy rain now, easing to light, for at least the next 60 minutes.",
        ),
        # One wet minute more or less is no change of strength.
        (
            _hour((30, 0.05), (1, 0.2), (29, 0.05)),
            "Light rain now, for at least the next 60 minutes.",
        ),
        # What comes after a pause is named when it is of another kind or heavier.
        (
            _hour((2, 0.05), (8, 0.0)) + _hour((50, 0.6), kind="ice"),
            "Light rain now, stopping in about 2 minutes, "
            "then heavy freezing rain in about 10 minutes.",
        ),
        # Ice with a minute of rain in every five is ice, from where it starts.
        (
            _hour((5, 0.05)) + (_hour((4, 0.05), kind="ice") + _hour((1, 0.05))) * 11,
            "Light rain now, changing to freezing rain in about 5 minutes, "
            "for at least the next 60 minutes.",
        ),
        (
            _hour((59, 0.05)) + _hour((1, 0.05), kind="snow"),
            "Light rain now, for at least the next 60 minutes.",
        ),
        (
            (_hour((1, 0.05)) + _hour((1, 0.05), kind="sleet")) * 30,
            "Light wintry mix now, for at least the next 60 minutes.",
        ),
        # Up and down again is a range, said of the type it belongs to.
        (
            _hour((20, 0.5), (20, 0.05), (20, 0.5)),
            "Light to heavy rain now, for at least the next 60 minutes.",
        ),
        (
            _hour((20, 0.5)) + _hour((40, 0.02), kind="snow"),
            "Heavy rain now, changing to light snow in about 20 minutes, "
            "for at least the next 60 minutes.",
        ),
        # What follows a pause is told in its own order.
        (
            _hour((5, 0.05), (10, 0.0), (10, 0.05)) + _hour((35, 0.2), kind="snow"),
            "Light rain now, stopping in about 5 minutes, then light rain in about 15 minutes, "
            "changing to heavy snow in about 25 minutes.",
        ),
        # A short heavy start is said: it is what falls now.
        (
            _hour((4, 0.5), (56, 0.05)),
            "Heavy rain now, easing to light, for at least the next 60 minutes.",
        ),
        # Types that take turns later are named where they start.
        (
            _hour((40, 0.05))
            + (_hour((2, 0.03), kind="snow") + _hour((2, 0.05), kind="sleet")) * 5,
            "Light rain now, changing to wintry mix in about 40 minutes, "
            "for at least the next 60 minutes.",
        ),
        (
            (_hour((1, 0.05)) + _hour((2, 0.05), kind="sleet")) * 20,
            "Light wintry mix now, for at least the next 60 minutes.",
        ),
        (
            _hour((20, 0.05)) + (_hour((1, 0.05), kind="sleet") + _hour((2, 0.05))) * 14,
            "Light rain now, changing to wintry mix in about 20 minutes, "
            "for at least the next 60 minutes.",
        ),
        # A short shower that turns heavy before it stops.
        (
            _hour((3, 0.05), (2, 0.5), (55, 0.0)),
            "Light rain now, turning heavy, stopping in about 5 minutes.",
        ),
        # A minute without a type says nothing while others do.
        (
            _hour((20, 0.05)) + _hour((40, 0.05), kind=""),
            "Light rain now, for at least the next 60 minutes.",
        ),
        # One stray minute long before it is no start of the mix (#556).
        (
            _hour((10, 0.05))
            + _hour((1, 0.05), kind="sleet")
            + _hour((12, 0.05))
            + (_hour((1, 0.05), kind="sleet") + _hour((1, 0.05))) * 19,
            "Light rain now, changing to wintry mix in about 25 minutes, "
            "for at least the next 60 minutes.",
        ),
        # Snow stays on snow's own scale where some minutes name no type (#556).
        (
            _hour((20, 0.08), kind="snow") + _hour((40, 0.08), kind=""),
            "Moderate snow now, for at least the next 60 minutes.",
        ),
        # A mix is as heavy as its bars, each on its own scale (#556).
        (
            (_hour((1, 0.11)) + _hour((1, 0.11), kind="snow")) * 30,
            "Moderate to heavy wintry mix now, for at least the next 60 minutes.",
        ),
        # The service's chance is apart from its amount: an unlikely rain says so (#556).
        (
            [r | {"chance": 0.3 if n > 40 else 0.1} for n, r in enumerate(_hour((60, 0.05)))],
            "Light rain now, for at least the next 60 minutes. The chance of it is 30%.",
        ),
        (
            [r | {"chance": 0.5} for r in _hour((60, 0.05))],
            "Light rain now, for at least the next 60 minutes.",
        ),
    ],
    ids=[
        "later",
        "turning",
        "now",
        "one",
        "again",
        "pause",
        "snow",
        "easing",
        "blip",
        "next",
        "mostly",
        "end",
        "turns",
        "range",
        "own",
        "after",
        "start",
        "mix",
        "uneven",
        "later-mix",
        "shower",
        "untyped",
        "stray",
        "snow-untyped",
        "mix-scale",
        "unlikely",
        "likely",
    ],
)
def test_the_next_hour_says_in_words_what_the_bars_show(rows, words):
    assert wp._minutes(rows)["words"] == words


def test_a_drizzle_is_never_drawn_like_a_downpour():
    """The bars use a fixed scale: a third of the chart each for light, moderate and heavy."""
    third = wp.MIN_PLOT_H / 3

    def tallest(amount):
        return max(b["h"] for b in wp._minutes(_hour((60, amount)))["bars"])

    assert tallest(0.01) < third / 2
    assert tallest(0.10) == third
    assert tallest(0.30) == 2 * third
    assert tallest(5.0) == wp.MIN_PLOT_H  # never past the top


def test_too_little_to_notice_is_a_dry_hour():
    assert wp._minutes(_hour((60, 0.001)))["dry"] is True


def test_a_minute_that_does_not_say_takes_the_hours_kind():
    rows = [{"in_hr": 0.2} for _ in range(60)]
    assert wp._minutes(rows, kinds=["snow"] * 60)["words"].startswith("Heavy snow now")
    assert wp._minutes(rows)["words"].startswith("Moderate rain or snow now")


def test_a_minute_takes_the_type_of_the_hour_it_falls_in():
    read = _dt.datetime(2026, 12, 21, 10, 50, tzinfo=timezone.get_current_timezone())
    hours = [
        {"at": read.replace(minute=0) + _dt.timedelta(hours=h), "kind": kind}
        for h, kind in enumerate(("rain", "snow"))
    ]
    kinds = wp._hour_kinds(hours, read, 20)
    assert kinds == ["rain"] * 10 + ["snow"] * 10
    # An hour the service left out has no type of its own (#556).
    assert wp._hour_kinds(hours[:1], read, 20) == ["rain"] * 10 + [""] * 10


def test_a_minute_without_a_type_is_drawn_as_the_rest_of_its_rain():
    """#556: the bars keep to the words' scale."""
    bars = wp._minutes(_hour((20, 0.08), kind="snow") + _hour((40, 0.08), kind=""))["bars"]
    assert {(b["h"], b["kind"]) for b in bars} == {(bars[0]["h"], "snow")}


def test_the_gray_end_is_named_only_when_there_is_one(client):
    import time_machine

    label = "Not known yet (the forecast is read every 15 minutes)"
    _read()
    with time_machine.travel(timezone.now() + _dt.timedelta(minutes=7), tick=False):
        page = _page(client, _owner())
    assert label in page and 'class="wp-min-unknown"' in page
    for level in ("Light", "Moderate", "Heavy"):
        assert f">{level}</text>" in page
    _read()
    assert label not in _page(client, _owner())


def test_the_details_come_in_three_groups_and_every_reading_is_kept(client):
    """Owner 2026-12-23: tidy the card, all the readings stay, the gusts beside the wind."""
    _read()
    page = _page(client, _owner())
    card = page.split('data-testid="weather-now"')[1].split("</section>")[0]
    places = [card.index(f">{g}</h2>") for g in ("Rain and snow today", "Wind and sky", "Air")]
    assert places == sorted(places)
    assert "Feels like 18°" in card and "NW 12 mph, gusts 24" in card
    for label in (
        "Rain or melted snow",
        "Snow",
        "Nearest storm",
        "Visibility",
        "Cloud cover",
        "UV index",
        "Humidity",
        "Dew point",
        "Pressure",
    ):
        assert card.count(f">{label}</span>") == 1


def test_the_48_hours_name_each_new_day_and_the_chances():
    tz = timezone.get_current_timezone()
    start = _dt.datetime(2026, 12, 21, 21, tzinfo=tz)  # a Monday
    rows = [
        {
            "at": start + _dt.timedelta(hours=h),
            "temp_f": 40.0,
            "chance": 0.42 if h == 0 else 0.0,
            "icon": "cloudy",
        }
        for h in range(7)
    ]
    chart = wp._hours(rows, "f")
    assert [t["t"] for t in chart["ticks"]] == ["9 PM", "Tue 12 AM", "3 AM"]
    assert [t["at"] for t in chart["ticks"]] == ["start", "middle", "end"]  # none cut off
    assert [c["t"] for c in chart["chances"]] == ["42%"]


def test_each_type_has_its_own_pattern_and_the_key_names_only_those_drawn(client):
    """Owner 2026-12-23: "Is it possible to show the different types of precipitation"."""
    payload = _payload(snow=False)
    kinds = ["rain"] * 10 + ["ice"] * 10 + ["sleet"] * 10 + ["snow"] * 10 + ["none"] * 21
    for row, kind in zip(payload["minutely"]["data"], kinds, strict=True):
        row["precipType"] = kind
    for h, row in enumerate(payload["hourly"]["data"]):
        row.update(precipType="mixed" if h < 4 else "none", precipProbability=0.5 if h < 8 else 0)
    _read(payload)
    page = _page(client, _owner())
    hour = page.split('data-testid="weather-next-hour"')[1].split("</section>")[0]
    for kind, name in (
        ("rain", "Rain"),
        ("ice", "Freezing rain"),
        ("sleet", "Sleet"),
        ("snow", "Snow"),
    ):
        assert hour.count(f'class="wp-k-{kind}"') == 11  # ten bars and the key
        assert f"</svg> {name} " in hour
    assert "Wintry mix" not in hour and "type not given" not in hour
    changes = "changing to freezing rain in about 10 minutes, then sleet, then snow, stopping"
    assert f"Light rain now, {changes} in about 40 minutes." in hour
    days = page.split('data-testid="weather-48"')[1].split("</section>")[0]
    assert days.count('class="wp-k-mixed"') == 5 and "</svg> Wintry mix " in days
    # A chance with no amount has no type: drawn hollow and said so, never guessed.
    assert days.count('class="wp-k-other"') == 5
    assert "Rain or snow, type not given" in days
    for kind in ("snow", "sleet", "ice", "mixed"):
        assert page.count(f'id="wp-p-{kind}"') == 1


def test_a_type_that_flickers_for_a_minute_is_not_a_change():
    rows = _hour((20, 0.05), (2, 0.05), (39, 0.05))
    rows[20]["kind"] = rows[21]["kind"] = "snow"
    assert "changing" not in wp._minutes(rows)["words"]


@pytest.mark.parametrize(
    ("sent", "summary", "read"),
    [
        ("rain", "Thunderstorms", "thunderstorm"),
        ("cloudy", "Hail", "hail"),
        ("thunderstorm", "Rain", "thunderstorm"),
        ("rain", "Possible thunderstorms", "rain"),
        ("partly-cloudy-night", "Partly cloudy", "partly-cloudy-night"),
    ],
)
def test_a_storm_named_only_in_words_still_counts(sent, summary, read):
    """Catch-up #337: the service may keep its storm icons to those who ask for its larger set."""
    now = weather._current({"icon": sent, "summary": summary})
    assert now["icon"] == read
    rows = {"data": [{"time": 1797940800, "icon": sent, "summary": summary}]}
    ahead = weather._forecast({"hourly": rows, "daily": rows})
    assert [ahead["hours"][0]["icon"], ahead["days"][0]["icon"]] == [read, read]


def test_a_storm_in_words_at_night_is_still_night():
    assert weather._current({"icon": "clear-night", "summary": "Thunderstorm"})["is_day"] is False


def test_an_evening_storm_named_only_in_words_keeps_its_night():
    """#574: without sun times, an hour is dark when the service said night."""
    from core import weather

    tz = timezone.get_current_timezone()
    start = _dt.datetime.combine(timezone.localdate(), _dt.time(8), tzinfo=tz)
    hours = [
        {
            "time": (start + _dt.timedelta(hours=h)).timestamp(),
            "temperature": 50,
            "icon": "clear-night" if h >= 7 else "clear-day",
            "summary": "Thunderstorms" if h == 7 else "Clear",
        }
        for h in range(9)
    ]
    rows = weather._forecast({"hourly": {"data": hours}})["hours"]
    assert rows[7]["icon"] == "thunderstorm" and rows[7]["night"]
    (night,) = wp._hours(rows, "f")["night"]
    step = (wp.CHART_W - 40) / 8
    assert round(night["w"] / step) == 2  # 3 PM and 4 PM
