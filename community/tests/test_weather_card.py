"""The weather card on the dashboard and each person's units (D-WEATHER-WIDGET, owner
2026-12-19: "Perhaps the desktop version shows the weather in the top right of the dashboard as
a little widget?", "Looks good, give options in my profile for units of measure", "Make them
independent, C shouldn't mean kph").

Read from the cache only, hidden without a recent reading, in the person's own units, credited
from Pirate Weather; its credit on About the weather, not on the card. All data is fictional."""

from __future__ import annotations

import datetime as _dt
import html
from unittest import mock

import pytest
from django.core.cache import cache
from django.urls import reverse
from django.utils import timezone

from community import rules, weather_now
from community.models import GoverningRule
from community.tests.factories import LotFactory, make_member
from core.scoping import system_access

pytestmark = pytest.mark.django_db

SNOWY = {"code": 73, "wind_mph": 12.0, "gust_mph": 24.0, "temp_f": 27.0, "is_day": 1}
CLOUDY = {"code": 2, "wind_mph": 9.0, "gust_mph": 11.0, "temp_f": 41.0, "is_day": 1}


PLACE = "40.70,-79.80"  # a made-up location


@pytest.fixture(autouse=True)
def at_a_place():
    """Readings are kept and shown only for the community's current location (#338)."""
    with mock.patch.object(weather_now, "_place", return_value=PLACE):
        yield


@pytest.fixture(autouse=True)
def clean_cache():
    cache.delete(weather_now.CACHE_KEY)
    yield
    cache.delete(weather_now.CACHE_KEY)


def _keep(reading, minutes_ago=6):
    when = timezone.now() - _dt.timedelta(minutes=minutes_ago)
    cache.set(weather_now.CACHE_KEY, {**reading, "place": PLACE, "read_at": when.isoformat()}, 3600)


def _set(key, value):
    with system_access("test"):
        GoverningRule.objects.update_or_create(
            key=key, defaults={"value": value, "citation": "Board resolution (test)"}
        )


def _owner(street="5 Hillcrest Lane"):
    return make_member(lots=[LotFactory(street_address=street)])


def _home(client, user) -> str:
    client.force_login(user)
    return html.unescape(client.get(reverse("home")).content.decode())


# --- Units -----------------------------------------------------------------------------------


def test_temperature_and_wind_units_are_independent():
    assert weather_now.temperature(41.0, "f") == "41°"
    assert weather_now.temperature(41.0, "c") == "5°"
    assert weather_now.temperature(-40.0, "c") == "-40°"
    assert weather_now.temperature(None, "c") == ""
    assert weather_now.speed(31.0, "mph") == "31 mph"
    assert weather_now.speed(31.0, "kmh") == "50 km/h"
    assert weather_now.speed(None, "kmh") == ""


def test_us_units_by_default():
    me = _owner()
    me.refresh_from_db()
    assert (me.temp_unit, me.wind_unit) == ("f", "mph")


def test_each_person_saves_their_own_units(client):
    me, other = _owner(), _owner("7 Hillcrest Lane")
    client.force_login(me)
    response = client.post(reverse("units_save"), {"temp_unit": "c", "wind_unit": "mph"})
    assert response.status_code == 302 and response.url.endswith("#units")
    me.refresh_from_db()
    other.refresh_from_db()
    assert (me.temp_unit, me.wind_unit) == ("c", "mph")  # Celsius doesn't mean km/h
    assert (other.temp_unit, other.wind_unit) == ("f", "mph")
    client.post(reverse("units_save"), {"temp_unit": "f", "wind_unit": "kmh"})
    me.refresh_from_db()
    assert (me.temp_unit, me.wind_unit) == ("f", "kmh")


@pytest.mark.parametrize(
    "form", [{"temp_unit": "k", "wind_unit": "mph"}, {"temp_unit": "c", "wind_unit": "knots"}, {}]
)
def test_unknown_units_are_refused(client, form):
    me = _owner()
    client.force_login(me)
    client.post(reverse("units_save"), form)
    me.refresh_from_db()
    assert (me.temp_unit, me.wind_unit) == ("f", "mph")


def test_saving_units_needs_a_sign_in_and_a_post(client):
    response = client.post(reverse("units_save"), {"temp_unit": "c", "wind_unit": "kmh"})
    assert response.status_code == 302 and "/login/" in response.url
    client.force_login(_owner())
    assert client.get(reverse("units_save")).status_code == 405


def test_my_profile_offers_the_units(client):
    me = _owner()
    client.force_login(me)
    page = html.unescape(client.get(reverse("my_profile")).content.decode())
    assert 'data-testid="units-card"' in page
    assert 'name="temp_unit" value="c"' in page and 'name="wind_unit" value="kmh"' in page
    _set(weather_now.DASHBOARD_SETTING, "false")
    page = client.get(reverse("my_profile")).content.decode()
    assert 'data-testid="units-card"' not in page


# --- The card --------------------------------------------------------------------------------


def test_the_card_shows_the_weather_in_my_units(client):
    _keep(SNOWY)
    me = _owner()
    page = _home(client, me)
    assert 'data-testid="weather-card"' in page
    assert 'data-testid="weather-temp">27°<' in page
    assert "Snowing" in page and "Wind 12 mph, gusts 24" in page
    assert "Pirate Weather" not in page and "Weather data by" not in page  # credit on help only
    assert "wx-snow" in page
    me.temp_unit, me.wind_unit = "c", "kmh"
    me.save(update_fields=["temp_unit", "wind_unit"])
    page = _home(client, me)
    assert 'data-testid="weather-temp">-3°<' in page
    assert "Wind 19 km/h, gusts 39" in page


def test_a_calm_day_has_no_highlight_and_no_gusts_line():
    _keep(CLOUDY)
    card = weather_now.widget(_owner())
    assert card["tone"] == "" and card["words"] == "Partly cloudy" and card["wind"] == "Wind 9 mph"


@pytest.mark.parametrize(
    ("reading", "words", "picture", "tone"),
    [
        (
            {"code": 95, "wind_mph": 18, "gust_mph": 41, "temp_f": 63, "is_day": 1},
            "Thunderstorm",
            "storm",
            "storm",
        ),
        (
            {"code": 3, "wind_mph": 31, "gust_mph": 48, "temp_f": 38, "is_day": 1},
            "Very windy",
            "wind",
            "storm",
        ),
        (
            {"code": 0, "wind_mph": 3, "gust_mph": 5, "temp_f": 30, "is_day": 0},
            "Clear",
            "clear_night",
            "",
        ),
        (
            {"code": 61, "wind_mph": 5, "gust_mph": 8, "temp_f": 50, "is_day": 1},
            "Light rain",
            "rain",
            "",
        ),
        (
            {"code": None, "wind_mph": None, "gust_mph": None, "temp_f": None, "is_day": None},
            "",
            "cloudy",
            "",
        ),
    ],
)
def test_words_pictures_and_highlights(reading, words, picture, tone):
    _keep(reading)
    card = weather_now.widget(_owner())
    assert (card["words"], card["picture"], card["tone"]) == (words, picture, tone)


def test_the_card_is_hidden_without_a_recent_reading_or_when_turned_off(client):
    me = _owner()
    assert 'data-testid="weather-card"' not in _home(client, me)
    _keep(SNOWY, minutes_ago=weather_now.stale_minutes() + 1)
    assert 'data-testid="weather-card"' not in _home(client, me)
    _keep(SNOWY)
    assert rules.rule(weather_now.DASHBOARD_SETTING) is True
    _set(weather_now.DASHBOARD_SETTING, "false")
    assert 'data-testid="weather-card"' not in _home(client, me)


def test_the_card_is_for_a_computer_only():
    from pathlib import Path

    from django.conf import settings

    css = Path(settings.BASE_DIR, "static/css/site.css").read_text()
    assert "@media (max-width: 960px) { .wx { display: none; } }" in css


def test_the_board_sees_it_too(client):
    _keep(CLOUDY)
    board = make_member(board=True, lots=[LotFactory(street_address="9 Hillcrest Lane")])
    assert 'data-testid="weather-card"' in _home(client, board)


def test_the_dashboard_never_calls_the_weather_service(client):
    _keep(SNOWY)
    with (
        mock.patch("core.weather.reading", side_effect=AssertionError("network")),
        mock.patch.object(weather_now, "refresh", side_effect=AssertionError("network")),
    ):
        assert 'data-testid="weather-card"' in _home(client, _owner())


# --- The "?" and About the weather -----------------------------------------------------------


def test_the_card_says_it_opens_and_carries_no_branding(client):
    """Owner: "Do pirate weather and drop the credit on the main page ... put the credit on the
    help page"; 2026-12-21: "move the ? to the main weather page, and maybe show something that
    indicates you can open it" (D-WEATHER-RADAR)."""
    _keep(CLOUDY)
    page = _home(client, _owner())
    assert 'data-testid="weather-card-more"' in page and "Open the forecast and radar" in page
    assert 'data-testid="weather-help-link"' not in page
    assert "Weather data by" not in page


def test_about_the_weather_explains_source_refresh_units_and_credit(client):
    me = _owner()
    me.temp_unit, me.wind_unit = "c", "mph"
    me.save(update_fields=["temp_unit", "wind_unit"])
    client.force_login(me)
    page = html.unescape(client.get(reverse("weather_help")).content.decode())
    assert "every 15 minutes" in page
    assert "temperatures in °C and wind in mph" in page
    assert f"{reverse('my_profile')}#units" in page
    assert "Pirate Weather" in page and "https://pirateweather.net/" in page
    assert 'data-testid="weather-help-no-location"' in page  # no location set in the test
    _set(weather_now.MINUTES_SETTING, "60")
    page = html.unescape(client.get(reverse("weather_help")).content.decode())
    assert "every 60 minutes" in page


def test_about_the_weather_needs_a_sign_in(client):
    response = client.get(reverse("weather_help"))
    assert response.status_code == 302


def test_about_the_weather_offers_units_only_while_the_card_shows(client):
    """Release review SIR-503: My profile draws the Units card only while the dashboard card
    is on, so About the weather doesn't send people looking for it otherwise."""
    client.force_login(_owner())
    _set(weather_now.DASHBOARD_SETTING, "false")
    page = html.unescape(client.get(reverse("weather_help")).content.decode())
    assert 'data-testid="weather-help-units"' not in page
    assert f"{reverse('my_profile')}#units" not in page
    _set(weather_now.DASHBOARD_SETTING, "true")
    page = html.unescape(client.get(reverse("weather_help")).content.decode())
    assert 'data-testid="weather-help-units"' in page


def test_about_the_weather_names_the_interval_the_worker_keeps(client):
    """Release review SIR-501: the worker wakes every 15 minutes, so 17 reads every 30."""
    client.force_login(_owner())
    _set(weather_now.MINUTES_SETTING, "17")
    page = html.unescape(client.get(reverse("weather_help")).content.decode())
    assert "every 30 minutes" in page
