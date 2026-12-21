"""Weather radar, alerts on the card and the extra weather details (D-WEATHER-RADAR, owner
2026-12-20: "is there a map or radar that can also be shown on the actual weather page? If it
can pull alerts, it would be good to put them on the dashboard, or a warning sign in the weather
box that puts the alert on the weather page. Review what other datapoints that might be
available to include - sunrise, sunset, feels like, change of precip").

The radar loop is the National Weather Service's local RIDGE GIF, read by the worker beside the
weather and served from the portal. The weather service's answers are made up here; the GIFs
are drawn by Pillow. Fictional data only."""

from __future__ import annotations

import datetime as _dt
import html
import http.client
import io
import json
from unittest import mock

import pytest
from django.core.cache import cache
from django.urls import reverse
from django.utils import timezone
from PIL import Image

from community import tasks, weather_now, weather_radar
from community import weather_page as wp
from community.models import GoverningRule
from community.tests.factories import LotFactory, make_member
from community.tests.test_weather_page import _payload
from core import weather
from core.scoping import system_access

pytestmark = [pytest.mark.django_db, pytest.mark.usefixtures("fixed_day")]

LOC = "40.70, -79.80"  # near Pittsburgh: the KPBZ radar


def _gif(size=(60, 55)) -> bytes:
    out = io.BytesIO()
    frames = [Image.new("P", size, i) for i in (1, 2)]
    frames[0].save(out, format="GIF", save_all=True, append_images=frames[1:], loop=0)
    return out.getvalue()


class _Answer(io.BytesIO):
    def __init__(self, data: bytes, kind: str):
        super().__init__(data)
        self.headers = {"Content-Type": kind}

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def _radar(data: bytes | None = None, kind: str = "image/gif"):
    asked = []
    data = _gif() if data is None else data

    class Opener:
        def open(self, request, timeout):
            asked.append(request.full_url)
            return _Answer(data, kind)

    return mock.patch.object(weather_radar, "_opener", return_value=Opener()), asked


def _service(payload):
    class Opener:
        def open(self, request, timeout):
            return _Answer(json.dumps(payload).encode(), "application/json")

    return mock.patch.object(weather, "_opener", return_value=Opener())


def _set(key, value):
    with system_access("test"):
        GoverningRule.objects.update_or_create(
            key=key, defaults={"value": value, "citation": "Board resolution (test)"}
        )


@pytest.fixture(autouse=True)
def _clean(settings):
    settings.PIRATE_WEATHER_API_KEY = "demo0weather0key0fictional"
    keys = (weather_now.CACHE_KEY, weather_now.PAGE_KEY, weather_radar.CACHE_KEY)
    for key in (*keys, "weather:40.70,-79.80"):
        cache.delete(key)
    yield
    for key in (*keys, "weather:40.70,-79.80"):
        cache.delete(key)


def _read(payload=None, *, radar=True):
    _set("weather.location", LOC)
    with _service(payload or _payload()):
        assert weather_now.refresh() is not None
    if radar:
        patch, _ = _radar()
        with patch:
            assert weather_radar.refresh() is True


def _owner():
    return make_member(lots=[LotFactory(street_address="5 Hillcrest Lane")])


def _get(client, user, name) -> str:
    client.force_login(user)
    response = client.get(reverse(name))
    assert response.status_code == 200
    return html.unescape(response.content.decode())


# --- Which radar ------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("loc", "site"),
    [
        ((40.70, -79.80), "KPBZ"),
        ((39.95, -75.17), "KDIX"),
        ((51.50, -0.12), ""),  # outside the US: no radar
        (None, ""),
    ],
)
def test_the_nearest_radar_site(loc, site):
    assert weather_radar.nearest(loc) == site


def test_every_site_has_a_plain_four_letter_id_and_a_place():
    assert len(weather_radar.STATIONS) > 150
    for site, lat, lon in weather_radar.STATIONS:
        assert weather_radar.STATION_RE.match(site)
        assert -90 <= lat <= 90 and -180 <= lon <= 180


def test_the_full_radar_link_is_the_weather_services_own_page():
    assert weather_radar.page_url("KPBZ") == "https://radar.weather.gov/station/kpbz/standard"
    assert weather_radar.page_url("../x") == ""


# --- Reading the loop -------------------------------------------------------------------------


def test_the_worker_reads_one_fixed_address_and_keeps_the_gif():
    _set("weather.location", LOC)
    patch, asked = _radar()
    with patch:
        assert weather_radar.refresh() is True
    assert asked == ["https://radar.weather.gov/ridge/standard/KPBZ_loop.gif"]
    assert weather_radar.current()["station"] == "KPBZ"
    assert weather_radar.picture().startswith(b"GIF89a")


@pytest.mark.parametrize(
    ("data", "kind"),
    [
        (b"<html>not a picture</html>", "image/gif"),
        (b"GIF89a" + b"\x00" * 40, "image/gif"),  # a broken GIF
        (None, "text/html"),  # a GIF sent as something else
        (b"\x89PNG\r\n\x1a\n" + b"\x00" * 40, "image/gif"),
        (_gif()[:-30], "image/gif"),  # cut short: verify() alone passes it (SIR-001)
    ],
    ids=["html", "broken-gif", "sent-as-html", "png", "cut-short"],
)
def test_anything_but_a_good_gif_is_dropped(data, kind):
    _set("weather.location", LOC)
    patch, _ = _radar(data, kind)
    with patch:
        assert weather_radar.refresh() is False
    assert weather_radar.current() is None


def test_a_too_large_answer_is_dropped():
    big = b"GIF89a" + b"\x00" * (weather_radar.MAX_BYTES + 10)
    with pytest.raises(weather_radar.RadarError):
        weather_radar._checked(big)
    with pytest.raises(weather_radar.RadarError):
        weather_radar._checked(_gif((weather_radar.MAX_SIDE + 1, 10)))


@pytest.mark.parametrize(
    "error",
    [OSError("no answer"), http.client.IncompleteRead(b"GIF89a", 300)],
    ids=["no-answer", "cut-off-download"],
)
def test_a_failed_read_keeps_nothing_new(error):
    _set("weather.location", LOC)

    class Down:
        def open(self, request, timeout):
            raise error

    with mock.patch.object(weather_radar, "_opener", return_value=Down()):
        assert weather_radar.refresh() is False
    assert weather_radar.current() is None


def test_a_shorter_answer_than_announced_is_dropped():
    data = _gif()
    with pytest.raises(weather_radar.RadarError):
        weather_radar._checked(data, len(data) + 10)
    assert weather_radar._checked(data, len(data)) == data


def test_no_radar_outside_the_us_or_without_a_location():
    _set("weather.location", "51.50, -0.12")
    patch, asked = _radar()
    with patch:
        assert weather_radar.refresh() is False
    assert asked == []
    _set("weather.location", "")
    with patch:
        assert weather_radar.refresh() is False
    assert asked == []


def test_an_old_loop_or_another_site_is_never_shown():
    _read()
    kept = cache.get(weather_radar.CACHE_KEY)
    old = timezone.now() - _dt.timedelta(minutes=weather_radar.STALE_MINUTES + 1)
    cache.set(weather_radar.CACHE_KEY, {**kept, "read_at": old.isoformat()}, 3600)
    assert weather_radar.current() is None
    assert weather_radar.picture() is None
    cache.set(weather_radar.CACHE_KEY, kept, 3600)
    assert weather_radar.current() is not None
    assert weather_radar.picture() is not None
    _set("weather.location", "39.95, -75.17")  # the board moved the location
    assert weather_radar.current() is None


def test_the_worker_task_reads_the_radar_only_while_the_page_can_show_it():
    _set("weather.location", LOC)
    with (
        mock.patch.object(weather_now, "wanted", return_value=True),
        mock.patch.object(weather_now, "due", return_value=False),
        mock.patch.object(weather_now, "refresh") as read,
        mock.patch.object(weather_radar, "refresh") as radar,
    ):
        # The radar is read on every tick, even when the weather itself is not due (SIR-503).
        assert tasks.helper_weather(0) is False
        assert radar.call_count == 1 and read.call_count == 0
        _set("weather.dashboard", "false")
        tasks.helper_weather(0)
        assert radar.call_count == 1


def test_the_radar_is_read_again_only_after_its_interval():
    _read()
    assert weather_radar.due() is False
    kept = cache.get(weather_radar.CACHE_KEY)
    old = timezone.now() - _dt.timedelta(minutes=weather_radar.EVERY_MINUTES)
    cache.set(weather_radar.CACHE_KEY, {**kept, "read_at": old.isoformat()}, 3600)
    assert weather_radar.due() is True


def test_a_radar_failure_never_fails_the_weather_read():
    _set("weather.location", LOC)
    with (
        mock.patch.object(weather_now, "wanted", return_value=True),
        mock.patch.object(weather_now, "due", return_value=True),
        mock.patch.object(weather_now, "refresh", return_value={"code": 0}),
        mock.patch.object(weather_radar, "refresh", side_effect=RuntimeError("boom")),
    ):
        assert tasks.helper_weather(0) is True


# --- The radar on the weather page ------------------------------------------------------------


def test_the_page_shows_the_radar_from_the_portal(client):
    _read()
    with mock.patch.object(weather_radar, "_opener", side_effect=AssertionError("no call")):
        page = _get(client, _owner(), "weather_page")
    assert 'data-testid="weather-radar"' in page
    assert f'src="{reverse("weather_radar")}"' in page
    assert "radar.weather.gov/ridge" not in page  # the browser never asks the service
    assert "https://radar.weather.gov/station/kpbz/standard" in page
    assert 'alt="Weather radar loop' in page
    assert 'data-testid="weather-radar-when"' in page


def test_no_radar_section_without_a_loop(client):
    _read(radar=False)
    page = _get(client, _owner(), "weather_page")
    assert 'data-testid="weather-radar"' not in page


def test_the_radar_picture_is_served_to_anyone_signed_in(client):
    _read()
    client.force_login(_owner())
    response = client.get(reverse("weather_radar"))
    assert response.status_code == 200
    assert response["Content-Type"] == "image/gif"
    assert response["X-Content-Type-Options"] == "nosniff"
    assert "private" in response["Cache-Control"]
    assert response.content.startswith(b"GIF89a")


def test_the_radar_picture_needs_a_sign_in(client):
    _read()
    response = client.get(reverse("weather_radar"))
    assert response.status_code == 302 and "/login/" in response.url


def test_the_radar_picture_is_gone_without_a_loop_or_with_the_page_off(client):
    _read(radar=False)
    client.force_login(_owner())
    assert client.get(reverse("weather_radar")).status_code == 404
    _read()
    _set("weather.dashboard", "false")
    assert client.get(reverse("weather_radar")).status_code == 404


# --- Alerts on the dashboard card -------------------------------------------------------------


def test_an_alert_puts_a_warning_on_the_card_that_opens_it_on_the_page(client):
    _read()
    page = _get(client, _owner(), "home")
    assert 'data-testid="weather-card-alert"' in page
    assert "Winter Weather Advisory" in page
    assert "wx-storm" in page  # amber
    assert reverse("weather_page") + "#weather-alerts" in page
    weather_page = _get(client, _owner(), "weather_page")
    assert 'id="weather-alerts"' in weather_page


def test_more_than_one_alert_says_how_many_more(client):
    now = timezone.now()
    alerts = [
        {"title": t, "expires": int((now + _dt.timedelta(hours=3)).timestamp())}
        for t in ("Wind Advisory", "Flood Watch")
    ]
    _read(_payload(alerts=alerts))
    page = _get(client, _owner(), "home")
    assert "Wind Advisory (+1 more)" in page


def test_an_expired_alert_leaves_the_card_plain(client):
    now = timezone.now()
    alerts = [
        {"title": "Wind Advisory", "expires": int((now - _dt.timedelta(hours=1)).timestamp())}
    ]
    _read(_payload(alerts=alerts, snow=False))
    page = _get(client, _owner(), "home")
    assert 'data-testid="weather-card-alert"' not in page
    assert "wx-storm" not in page
    assert "#weather-alerts" not in page


def test_no_alert_no_warning(client):
    _read(_payload(alerts=[], snow=False))
    page = _get(client, _owner(), "home")
    assert 'data-testid="weather-card-alert"' not in page


def test_active_alerts_drop_unreadable_end_times():
    future = (timezone.now() + _dt.timedelta(hours=1)).isoformat()
    rows = [
        {"title": "A", "expires": future},
        {"title": "B", "expires": "not a time"},
        {"title": "C", "expires": ""},  # no end time given: stays
    ]
    assert [r["title"] for r in weather_now.active_alerts(rows)] == ["A", "C"]


# --- The extra details ------------------------------------------------------------------------


def test_the_card_shows_feels_like_and_todays_outlook(client):
    _read()
    page = _get(client, _owner(), "home")
    assert "Feels like 18°" in page  # 27° with wind: 18.2°
    assert "High 30°, low 19°" in page
    assert "85% chance of snow" in page


def test_feels_like_only_when_it_differs(client):
    payload = _payload(snow=False)
    payload["currently"]["apparentTemperature"] = 26.0
    _read(payload)
    page = _get(client, _owner(), "home")
    assert 'data-testid="weather-feels"' not in page


def test_the_card_outlook_follows_the_persons_units(client):
    _read()
    me = _owner()
    me.temp_unit = "c"
    me.save(update_fields=["temp_unit"])
    page = _get(client, me, "home")
    assert "High -1°, low -7°" in page


def test_after_midnight_the_page_and_card_skip_yesterday(client):
    """A reading taken before midnight starts with yesterday's row (SIR-513)."""
    yesterday = timezone.now() - _dt.timedelta(days=1)
    _read(_payload(yesterday))
    me = _owner()
    card = weather_now.widget(me)
    # Yesterday's row (30/19) is skipped; the next (31/20) is today's.
    assert card["outlook"].startswith("High 31°, low 20°")
    context = wp.page(me)
    assert context["high"] == "31°" and context["days"][0]["name"] == "Today"


def test_the_page_adds_the_chance_now_and_noticeable_smoke(client):
    payload = _payload()
    payload["currently"]["precipProbability"] = 0.6
    payload["currently"]["smoke"] = 40.0
    _read(payload)
    page = _get(client, _owner(), "weather_page")
    assert "Chance of rain or snow now" in page and "60%" in page
    assert "Wildfire smoke" in page and "Heavy" in page


@pytest.mark.parametrize(
    ("value", "words"),
    [(None, ""), (-999, ""), (3, ""), (9, ""), (12, "Some"), (40, "Heavy"), (80, "Very heavy")],
    ids=["none", "missing", "clean", "edge", "some", "heavy", "very-heavy"],
)
def test_smoke_words(value, words):
    assert wp.smoke(weather._number(value, 0, 5000)) == words


def test_sunrise_and_sunset_are_on_the_page(client):
    _read()
    page = _get(client, _owner(), "weather_page")
    assert "Sunrise" in page and "Sunset" in page


def test_the_help_page_credits_the_weather_service_for_radar_and_alerts(client):
    page = _get(client, _owner(), "weather_help")
    assert 'data-testid="weather-help-alerts"' in page
    assert "National Weather Service" in page
    _set("weather.dashboard", "false")
    page = _get(client, _owner(), "weather_help")
    assert 'data-testid="weather-help-alerts"' not in page


# --- Storm icons (issue 337, SIR-516) ---------------------------------------------------------


def test_the_default_icon_set_carries_thunderstorm(client):
    """Pirate Weather's default icons include ``thunderstorm`` (docs, Data Blocks -> icon:
    "clear-day, clear-night, thunderstorm, rain, ..."); ``icon=pirate`` only adds the extended
    set. So the amber storm card fires without it."""
    payload = _payload(alerts=[], snow=False)
    payload["currently"]["icon"] = "thunderstorm"
    _read(payload)
    card = weather_now.widget(_owner())
    assert card["words"] == "Thunderstorm" and card["tone"] == "storm"
