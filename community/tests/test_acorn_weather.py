"""The helper notices the weather (D-ACORN-WEATHER, owner 2026-12-19: "you can make the AI
helper weather aware, not overly verbose about the weather, but if it's snowing, or stormy or
very windy, it can optionally comment on the first message").

One short remark in the helper's own voice, in the welcome only, from a cached reading; never
on a day of remembrance, for plain Help, with the setting off or with a stale reading. Pages
never call the weather service. All data is fictional."""

from __future__ import annotations

import datetime as _dt
import html
import re
from unittest import mock

import pytest
from django.core.cache import cache
from django.urls import reverse
from django.utils import timezone

from community import acorn_looks, acorn_weather, assistant, helpers, rules, weather_now
from community.models import GoverningRule
from community.tests.factories import LotFactory, make_member
from core import features
from core.policy import SYSTEM
from core.scoping import system_access

pytestmark = pytest.mark.django_db

SNOW = {"code": 73, "wind_mph": 8, "gust_mph": 15}
STORM = {"code": 95, "wind_mph": 12, "gust_mph": 30}
WIND = {"code": 3, "wind_mph": 22, "gust_mph": 44}
CALM = {"code": 2, "wind_mph": 6, "gust_mph": 12}


@pytest.fixture(autouse=True)
def clean_cache():
    cache.delete(weather_now.CACHE_KEY)
    yield
    cache.delete(weather_now.CACHE_KEY)


@pytest.fixture(autouse=True)
def everyday():
    with (
        mock.patch("community.acorn_looks._occasion_on", return_value=(acorn_looks.EVERYDAY, "")),
        mock.patch("community.acorn_looks.is_night", return_value=False),
    ):
        yield


@pytest.fixture
def on():
    with mock.patch("core.ai.api_key", return_value="TESTONLY-gemini"):
        features.set_feature(assistant.FEATURE, True, actor=SYSTEM)
        yield


def _keep(reading, minutes_ago=5):
    when = timezone.now() - _dt.timedelta(minutes=minutes_ago)
    cache.set(weather_now.CACHE_KEY, {**reading, "read_at": when.isoformat()}, 3600)


def _set(key, value):
    with system_access("test"):
        GoverningRule.objects.update_or_create(
            key=key, defaults={"value": value, "citation": "Board resolution (test)"}
        )


def _page(client, user) -> str:
    client.force_login(user)
    return html.unescape(client.get(reverse("home")).content.decode())


# --- What counts as snow, a storm or very windy ---------------------------------------------


@pytest.mark.parametrize(
    ("reading", "expected"),
    [
        (SNOW, "snow"),
        ({"code": 71, "wind_mph": 0, "gust_mph": 0}, "snow"),
        ({"code": 86, "wind_mph": 0, "gust_mph": 0}, "snow"),
        (STORM, "storm"),
        ({"code": 99, "wind_mph": 45, "gust_mph": 60}, "storm"),  # a storm beats the wind
        ({"code": 75, "wind_mph": 35, "gust_mph": 50}, "snow"),  # snow beats the wind
        (WIND, "wind"),
        ({"code": 1, "wind_mph": 30, "gust_mph": 0}, "wind"),
        ({"code": 1, "wind_mph": 29, "gust_mph": 39}, ""),
        (CALM, ""),
        ({"code": 61, "wind_mph": 10, "gust_mph": 20}, ""),  # plain rain is not remarked on
        ({"code": None, "wind_mph": None, "gust_mph": None}, ""),
        (None, ""),
        ({}, ""),
    ],
)
def test_kind(reading, expected):
    assert acorn_weather.kind(reading) == expected


# --- Every helper has their own short lines --------------------------------------------------


def test_every_helper_but_plain_help_has_a_line_for_each_kind():
    for key in helpers.HELPERS:
        if key == "plain":
            assert key not in acorn_weather.LINES
            continue
        for kind in acorn_weather.KINDS:
            assert acorn_weather.LINES[key][kind], (key, kind)


def test_lines_stay_short_and_never_warn_or_advise():
    for key, kinds in acorn_weather.LINES.items():
        for kind, lines in kinds.items():
            assert kind in acorn_weather.KINDS
            for text in lines:
                assert len(text) <= 90, text  # "not overly verbose"
                assert text.count(".") + text.count("!") <= 2, text
                low = text.lower()
                for word in ("warning", "advisory", "forecast", "stay safe", "should"):
                    assert word not in low, (key, text)


def test_the_bulldogs_speak_in_the_first_person_and_name_only_the_other():
    """Owner 2026-12-19: the dog answering never names itself; the other dog only by name."""
    for text in (t for lines in acorn_weather.LINES["duncan_lilly"].values() for t in lines):
        assert "Duncan" not in text and "Lilly" not in text, text
        if "{other}" in text:
            after = text.split("{other}", 1)[1]
            assert not re.search(r"\b(he|she|his|her|him)\b", after, re.I), text


def test_other_helpers_lines_fit_them_not_acorn():
    for key, kinds in acorn_weather.LINES.items():
        if key == "acorn":
            continue
        for lines in kinds.values():
            for text in lines:
                assert "cap" not in text.lower() and "glasses" not in text.lower(), (key, text)


# --- When the line shows ---------------------------------------------------------------------


def test_a_snowy_reading_gives_each_helper_their_own_line():
    _keep(SNOW)
    for key, helper in helpers.HELPERS.items():
        got = acorn_weather.line(helper, other="Lilly")
        if key == "plain":
            assert got == ""
        else:
            options = [t.format(other="Lilly") for t in acorn_weather.LINES[key]["snow"]]
            assert got in options, key


def test_acorn_is_the_default():
    _keep(STORM)
    assert acorn_weather.line(None) in acorn_weather.LINES["acorn"]["storm"]


def test_no_line_on_a_calm_day_without_a_reading_or_with_a_stale_one():
    assert acorn_weather.line(None) == ""
    _keep(CALM)
    assert acorn_weather.line(None) == ""
    _keep(SNOW, minutes_ago=weather_now.stale_minutes() + 1)
    assert acorn_weather.line(None) == ""
    cache.set(weather_now.CACHE_KEY, {"code": 73, "read_at": "not a time"}, 60)
    assert acorn_weather.line(None) == ""
    cache.set(weather_now.CACHE_KEY, "snow", 60)
    assert acorn_weather.line(None) == ""


def test_no_line_on_a_day_of_remembrance():
    _keep(SNOW)
    assert acorn_weather.line(None, quiet=True) == ""


def test_the_board_can_turn_it_off():
    assert rules.REGISTRY[acorn_weather.SETTING].group == "Help assistant"
    assert rules.rule(acorn_weather.SETTING) is True
    _keep(SNOW)
    _set(acorn_weather.SETTING, "false")
    assert acorn_weather.on() is False
    assert acorn_weather.line(None) == ""


def test_how_often_the_weather_is_read_is_a_board_setting():
    """Owner 2026-12-19: "If the api allows more, then pull it more frequently to get more
    relevant weather": every 15 minutes by default (96 of Open-Meteo's free 10,000 a day)."""
    spec = rules.REGISTRY[weather_now.MINUTES_SETTING]
    assert (spec.minimum, spec.maximum) == (15, 360)
    assert weather_now.every_minutes() == 15
    assert weather_now.stale_minutes() == 25
    _set(weather_now.MINUTES_SETTING, "120")
    assert weather_now.every_minutes() == 120
    assert weather_now.stale_minutes() == 180


def test_only_weather_happening_now_is_mentioned():
    _keep(SNOW, minutes_ago=24)
    assert acorn_weather.line(None)
    _keep(SNOW, minutes_ago=26)
    assert acorn_weather.line(None) == ""
    _set(weather_now.MINUTES_SETTING, "60")
    assert acorn_weather.line(None)  # an hour's interval: 90 minutes still counts


def test_due_follows_the_interval():
    assert weather_now.due()  # nothing kept yet
    _keep(CALM, minutes_ago=5)
    assert not weather_now.due()
    _keep(CALM, minutes_ago=14)
    assert weather_now.due()  # a minute early is allowed
    _set(weather_now.MINUTES_SETTING, "60")
    assert not weather_now.due()
    _keep(CALM, minutes_ago=60)
    assert weather_now.due()


def test_a_line_naming_the_other_dog_needs_a_name():
    _keep(SNOW)
    pair = helpers.HELPERS[helpers.PAIR]
    for _ in range(20):
        assert "{other}" not in acorn_weather.line(pair, other="")


# --- In the welcome --------------------------------------------------------------------------


def test_the_welcome_carries_the_line(client, on):
    _keep(SNOW)
    me = make_member(lots=[LotFactory(street_address="5 Hillcrest Lane")])
    page = _page(client, me)
    found = re.search(r'data-testid="helper-weather">([^<]*)<', page)
    assert found and found.group(1) in acorn_weather.LINES["acorn"]["snow"]
    # Once: the first message only, never in an answer or elsewhere on the page.
    assert page.count('data-testid="helper-weather"') == 1


def test_no_line_in_the_welcome_on_a_calm_day(client, on):
    _keep(CALM)
    me = make_member(lots=[LotFactory(street_address="5 Hillcrest Lane")])
    assert 'data-testid="helper-weather"' not in _page(client, me)


def test_for_the_bulldogs_the_weather_takes_the_place_of_the_away_line(client, on):
    _keep(WIND)
    me = make_member(lots=[LotFactory(street_address="5 Hillcrest Lane")])
    helpers.set_personal(me, helpers.PAIR)
    page = _page(client, me)
    assert 'data-testid="helper-weather"' in page
    assert 'data-testid="helper-away"' not in page
    cache.delete(weather_now.CACHE_KEY)
    page = _page(client, me)
    assert 'data-testid="helper-away"' in page
    assert 'data-testid="helper-weather"' not in page


def test_about_names_the_remark_and_credits_the_weather_data(client, on):
    from core import weather

    me = make_member(lots=[LotFactory(street_address="5 Hillcrest Lane")])
    client.force_login(me)
    page = html.unescape(client.get(reverse("about_acorn")).content.decode())
    assert 'data-testid="about-acorn-weather"' in page
    assert weather.CREDIT_URL in page and "CC BY 4.0" in page
    _set(acorn_weather.SETTING, "false")
    page = client.get(reverse("about_acorn")).content.decode()
    assert 'data-testid="about-acorn-weather"' not in page


def test_pages_never_call_the_weather_service(client, on):
    me = make_member(lots=[LotFactory(street_address="5 Hillcrest Lane")])
    with mock.patch.object(weather_now, "refresh", side_effect=AssertionError("network")):
        _page(client, me)


def test_nothing_about_the_weather_goes_to_the_ai():
    """The remark is a fixed line chosen by the portal; the AI's prompt never names it."""
    from pathlib import Path

    from django.conf import settings

    for name in ("core/ai.py", "community/assistant.py"):
        text = Path(settings.BASE_DIR, name).read_text()
        assert "acorn_weather" not in text and "weather_now" not in text, name


# --- Reading the weather (the worker) --------------------------------------------------------


def _now(**current):
    return {"hourly": [], "current": current, "read_at": timezone.now()}


def test_refresh_keeps_the_reading():
    found = _now(weather_code=73.0, wind_mph=8.0, gusts_mph=15.0)
    with mock.patch("core.weather.reading", return_value=found) as read:
        got = weather_now.refresh()
    read.assert_called_once_with(fresh=True)  # the board's interval, not the shared 30 minutes
    assert got["code"] == 73 and got["gust_mph"] == 15.0
    assert acorn_weather.kind(weather_now.current()) == "snow"


def test_refresh_keeps_nothing_without_a_location_or_an_answer():
    from core import weather

    with mock.patch("core.weather.reading", return_value=None):
        assert weather_now.refresh() is None
    with mock.patch("core.weather.reading", side_effect=weather.WeatherError("down")):
        assert weather_now.refresh() is None
    assert weather_now.current() is None


def test_the_task_reads_only_while_something_shows_the_weather(on):
    from community.tasks import helper_weather

    with mock.patch.object(weather_now, "refresh", return_value=dict(SNOW)) as read:
        assert helper_weather(0) is True
        assert read.call_count == 1
        _keep(CALM, minutes_ago=3)  # read a moment ago: not due
        assert helper_weather(0) is False
        assert read.call_count == 1
        cache.delete(weather_now.CACHE_KEY)
        _set(acorn_weather.SETTING, "false")
        _set(weather_now.DASHBOARD_SETTING, "false")
        assert helper_weather(0) is False
        assert read.call_count == 1


def test_the_task_reads_nothing_while_nothing_shows_the_weather():
    from community.tasks import helper_weather

    features.set_feature(assistant.FEATURE, False, actor=SYSTEM)
    _set(weather_now.DASHBOARD_SETTING, "false")
    with mock.patch.object(weather_now, "refresh") as read:
        assert helper_weather(0) is False
        read.assert_not_called()


# --- The shared Open-Meteo lookup (core.weather), never the real service ------------------


class _Answer:
    def __init__(self, body: bytes):
        self.body = body

    def read(self, n=-1):
        return self.body

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def _service(answer):
    """A stand-in for api.open-meteo.com (its free use is limited per address)."""
    import json

    from core import weather

    asked = []

    class Opener:
        def open(self, request, timeout):
            asked.append(request)
            return _Answer(json.dumps(answer).encode())

    return mock.patch.object(weather, "_opener", return_value=Opener()), asked


def test_refresh_end_to_end_with_the_service_stand_in():
    from core import weather

    patch, asked = _service(
        {
            "hourly_units": {"precipitation": "inch"},
            "hourly": {"time": [], "precipitation": []},
            "current": {"weather_code": 95, "wind_speed_10m": 9, "wind_gusts_10m": 20},
        }
    )
    with patch, mock.patch.object(weather, "location", return_value=(40.7049, -79.8012)):
        weather_now.refresh()
    assert acorn_weather.kind(weather_now.current()) == "storm"
    url = asked[0].full_url
    assert "latitude=40.70" in url and "longitude=-79.80" in url  # only the rounded location
    assert "wind_speed_unit=mph" in url


def test_odd_values_from_the_service_mention_nothing():
    from core import weather

    patch, _ = _service(
        {"current": {"weather_code": "snow", "wind_speed_10m": -3, "wind_gusts_10m": "x"}}
    )
    with patch, mock.patch.object(weather, "location", return_value=(40.70, -79.80)):
        got = weather_now.refresh()
    assert got["code"] is None and got["wind_mph"] is None and got["gust_mph"] is None
    assert acorn_weather.kind(weather_now.current()) == ""
