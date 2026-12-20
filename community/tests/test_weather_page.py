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
        "gusts 24 mph",
        "88%",
        "1,012 mb",
        "1.5 mi",
        "Snow so far today",
        "0.42 in",
        "Light snow stopping in 40 min.",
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
    assert "NW 19 km/h" in page and "gusts 39 km/h" in page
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
    assert wp._minutes(rows) == {"bars": [], "dry": True}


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
