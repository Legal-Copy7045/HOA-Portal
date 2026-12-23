"""Weather radar, alerts on the card and the extra weather details (D-WEATHER-RADAR, owner
2026-12-20: "is there a map or radar that can also be shown on the actual weather page? If it
can pull alerts, it would be good to put them on the dashboard, or a warning sign in the weather
box that puts the alert on the weather page. Review what other datapoints that might be
available to include - sunrise, sunset, feels like, change of precip").

The radar is the portal's own drawing: a Census base map under NOAA's radar mosaic, drawn by
the worker and served from the portal (owner 2026-12-21 "can we make the radar nicer?"). The
services' answers are made up here; the pictures are drawn by Pillow. Fictional data only."""

from __future__ import annotations

import datetime as _dt
import html
import http.client
import io
import json
import math
from unittest import mock
from urllib.parse import urlsplit

import pytest
from django.core.cache import cache, caches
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


def _png(size=(weather_radar.W // 2, weather_radar.H // 2), rain=True) -> bytes:
    img = Image.new("RGBA", size, (0, 0, 0, 0))
    if rain:
        for x in range(size[0] // 4, size[0] // 2):
            for y in range(size[1] // 4, size[1] // 2):
                img.putpixel((x, y), (60, 190, 140, 255))
    out = io.BytesIO()
    img.save(out, format="PNG")
    return out.getvalue()


FEATURES = {
    "states": {"features": [{"geometry": {"paths": [[[-8.95e6, 4.9e6], [-8.85e6, 5.0e6]]]}}]},
    "counties": {
        "features": [
            {"geometry": {"rings": [[[-8.9e6, 4.93e6], [-8.86e6, 4.93e6], [-8.86e6, 4.98e6]]]}}
        ]
    },
    "urban": {"features": []},
    "roads": {"features": [{"geometry": {"paths": [[[-9.0e6, 4.96e6], [-8.8e6, 4.97e6]]]}}]},
    "places": {
        "features": [
            {
                "attributes": {
                    "BASENAME": "Lakeview",
                    "CENTLAT": "40.62",
                    "CENTLON": "-79.95",
                    "AREALAND": 9000000,
                    "CBSAPCI": "Y",
                }
            },
            {"attributes": {"BASENAME": "Hillcrest", "CENTLAT": "40.80", "CENTLON": "-79.60"}},
        ]
    },
}


class _Answer(io.BytesIO):
    def __init__(self, data: bytes, kind: str):
        super().__init__(data)
        self.headers = {"Content-Type": kind}

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def _radar(frame: bytes | None = None, kind: str = "image/png", features=None, fail=None):
    """The two services, made up: TIGERweb's layers and NOAA's radar frames."""
    asked = []
    frame = _png() if frame is None else frame
    by_layer = {
        f"{svc}/MapServer/{layer}/": name
        for name, (svc, layer, _f, _o) in weather_radar.LAYERS.items()
    }

    class Opener:
        def open(self, request, timeout):
            url = request.full_url
            asked.append(url)
            if fail is not None:
                raise fail
            if "tigerweb" in url:
                name = next(v for k, v in by_layer.items() if k in url)
                body = json.dumps((features or FEATURES)[name]).encode()
                return _Answer(body, "application/json; charset=utf-8")
            return _Answer(frame, kind)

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
    keys = (
        weather_now.CACHE_KEY,
        weather_now.PAGE_KEY,
        weather_radar.CACHE_KEY,
        *map(weather_radar.picture_key, weather_radar.THEMES),
        weather_radar.MAP_KEY,
        weather_radar.MAP_RETRY_KEY,
    )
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


# --- Where -----------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("loc", "inside"),
    [((40.70, -79.80), True), ((25.8, -80.2), True), ((51.50, -0.12), False), (None, False)],
    ids=["oak-creek", "florida", "london", "none"],
)
def test_the_radar_covers_the_lower_48_only(loc, inside):
    assert weather_radar.covered(loc) is inside


def test_the_map_area_is_about_300_km_around_the_community():
    x0, y0, x1, y1 = weather_radar.bbox((40.70, -79.80))
    width_km = (x1 - x0) / 1000 * math.cos(math.radians(40.70))
    assert 290 < width_km < 310
    assert (y1 - y0) / (x1 - x0) == pytest.approx(weather_radar.H / weather_radar.W, rel=0.01)


def test_the_loop_is_an_hour_ten_minutes_apart():
    now = timezone.now()
    times = weather_radar.frame_times(now)
    assert len(times) == weather_radar.FRAMES
    assert times[-1] <= now - _dt.timedelta(minutes=2)
    assert times[-1] - times[0] == _dt.timedelta(minutes=60)


# --- Drawing the loop -------------------------------------------------------------------------


def test_the_worker_draws_both_themes_from_the_two_fixed_hosts():
    _set("weather.location", LOC)
    patch, asked = _radar()
    with patch:
        assert weather_radar.refresh() is True
    hosts = {urlsplit(u).hostname for u in asked}
    assert hosts == set(weather_radar.HOSTS)
    assert sum("opengeo" in u for u in asked) == weather_radar.FRAMES
    for theme in ("light", "dark"):
        pic = weather_radar.picture(theme)
        assert pic[:4] == b"RIFF" and pic[8:12] == b"WEBP"
        with Image.open(io.BytesIO(pic)) as img:
            assert img.size == (weather_radar.W, weather_radar.H)
            assert img.n_frames == weather_radar.FRAMES
    assert weather_radar.picture("sepia") is None


def test_the_base_map_is_drawn_once_per_place():
    _set("weather.location", LOC)
    patch, asked = _radar()
    with patch:
        assert weather_radar.refresh() is True
        first = sum("tigerweb" in u for u in asked)
        assert weather_radar.refresh() is True
    assert first == len(weather_radar.LAYERS)
    assert sum("tigerweb" in u for u in asked) == first  # the second draw reused the map


def test_only_the_area_leaves_the_portal():
    _set("weather.location", LOC)
    patch, asked = _radar()
    with patch:
        weather_radar.refresh()
    for url in asked:
        assert "Hillcrest" not in url and "Oak" not in url
        assert "40.7" not in url  # the area in map meters, never the location itself
    # Two places in the same quarter-degree square ask for the same area.
    assert weather_radar.bbox((40.70, -79.80)) == weather_radar.bbox((40.66, -79.84))
    assert weather_radar.center((40.70, -79.80)) == (40.75, -79.75)


def test_a_draw_stops_at_its_time_limit():
    import time

    with pytest.raises(weather_radar.RadarError):
        weather_radar._get(weather_radar.RADAR_URL, "image/png", 100, time.monotonic())


def test_a_failed_base_map_waits_before_trying_again():
    _set("weather.location", LOC)
    patch, asked = _radar(fail=OSError("down"))
    with patch:
        assert weather_radar.refresh() is False
        n = len(asked)
        assert weather_radar.refresh() is False
    assert len(asked) == n  # the second tick did not ask the map service again


@pytest.mark.parametrize(
    ("frame", "kind"),
    [
        (b"<html>not a picture</html>", "image/png"),
        (b"\x89PNG\r\n\x1a\n" + b"\x00" * 40, "image/png"),  # a broken PNG
        (None, "text/html"),  # a PNG sent as something else
        (b"GIF89a" + b"\x00" * 40, "image/png"),
        (_png((50, 50)), "image/png"),  # not the size asked for
    ],
    ids=["html", "broken-png", "sent-as-html", "gif", "wrong-size"],
)
def test_anything_but_a_good_frame_is_dropped(frame, kind):
    _set("weather.location", LOC)
    patch, _ = _radar(frame, kind)
    with patch:
        assert weather_radar.refresh() is False
    assert weather_radar.current() is None


def test_a_cut_off_frame_is_dropped():
    with pytest.raises(weather_radar.RadarError):
        weather_radar._png(_png()[:-30])


def test_a_too_large_answer_is_dropped():
    big = b"\x89PNG" + b"\x00" * (weather_radar.MAX_PNG + 10)

    class Big:
        def open(self, request, timeout):
            return _Answer(big, "image/png")

    with (
        mock.patch.object(weather_radar, "_opener", return_value=Big()),
        pytest.raises(weather_radar.RadarError),
    ):
        weather_radar._get(weather_radar.RADAR_URL, "image/png", weather_radar.MAX_PNG)


def test_only_the_two_hosts_are_ever_asked():
    with pytest.raises(weather_radar.RadarError):
        weather_radar._get("https://example.com/x.png", "image/png", 100)


@pytest.mark.parametrize(
    "error",
    [OSError("no answer"), http.client.IncompleteRead(b"{", 300)],
    ids=["no-answer", "cut-off-download"],
)
def test_a_failed_read_keeps_nothing_new(error):
    _set("weather.location", LOC)
    patch, _ = _radar(fail=error)
    with patch:
        assert weather_radar.refresh() is False
    assert weather_radar.current() is None


def test_a_strange_map_answer_is_dropped():
    _set("weather.location", LOC)
    odd = {**FEATURES, "roads": {"features": "not a list"}}
    patch, _ = _radar(features=odd)
    with patch:
        assert weather_radar.refresh() is False


def test_odd_map_values_are_skipped_not_drawn():
    lines = weather_radar._lines(
        {"paths": [[[1, 2], ["x", 3], [True, 4], [5, 6]], "bad", [[1e99, 1]]]}
    )
    assert lines == [[(1.0, 2.0), (5.0, 6.0)]]
    for odd in ("abc", 5, {"a": 1}, None):
        assert weather_radar._lines({"rings": odd, "paths": odd}) == []


def test_a_missing_older_frame_is_skipped_but_the_newest_must_be_there():
    _set("weather.location", LOC)
    patch, _ = _radar()
    real = weather_radar._frame
    times = weather_radar.frame_times(timezone.now())

    def some_missing(box, when, deadline=None):
        if when == times[0]:
            raise weather_radar.RadarError("gone")
        return real(box, when, deadline)

    with (
        patch,
        mock.patch.object(weather_radar, "frame_times", return_value=times),
        mock.patch.object(weather_radar, "_frame", side_effect=some_missing),
    ):
        assert weather_radar.refresh() is True
    with Image.open(io.BytesIO(weather_radar.picture("light"))) as img:
        assert img.n_frames == weather_radar.FRAMES - 1

    def newest_missing(box, when, deadline=None):
        if when == times[-1]:
            raise weather_radar.RadarError("gone")
        return real(box, when, deadline)

    cache.delete(weather_radar.CACHE_KEY)
    with (
        patch,
        mock.patch.object(weather_radar, "frame_times", return_value=times),
        mock.patch.object(weather_radar, "_frame", side_effect=newest_missing),
    ):
        assert weather_radar.refresh() is False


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


def test_an_old_loop_or_another_place_is_never_shown():
    _read()
    kept = cache.get(weather_radar.CACHE_KEY)
    pics = cache.get(weather_radar.picture_key("light"))
    old = timezone.now() - _dt.timedelta(minutes=weather_radar.STALE_MINUTES + 1)
    cache.set(weather_radar.CACHE_KEY, {**kept, "read_at": old.isoformat()}, 3600)
    cache.set(weather_radar.picture_key("light"), {**pics, "read_at": old.isoformat()}, 3600)
    assert weather_radar.current() is None
    assert weather_radar.picture("light") is None
    cache.set(weather_radar.CACHE_KEY, kept, 3600)
    cache.set(weather_radar.picture_key("light"), pics, 3600)
    assert weather_radar.current() is not None
    assert weather_radar.picture("light") is not None
    _set("weather.location", "39.95, -75.17")  # the board moved the location
    assert weather_radar.current() is None
    assert weather_radar.picture("light") is None


def test_the_worker_task_reads_the_radar_only_while_the_page_can_show_it():
    _set("weather.location", LOC)
    with (
        mock.patch.object(weather_now, "wanted", return_value=True),
        mock.patch.object(weather_now, "due", return_value=False),
        mock.patch.object(weather_now, "refresh") as read,
        mock.patch.object(weather_radar, "refresh") as radar,
    ):
        # The radar is drawn on every tick, even when the weather itself is not due.
        assert tasks.helper_weather(0) is False
        assert radar.call_count == 1 and read.call_count == 0
        _set("weather.dashboard", "false")
        tasks.helper_weather(0)
        assert radar.call_count == 1


def test_the_radar_is_drawn_again_only_after_its_interval():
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


def test_the_page_shows_the_radar_from_the_portal_in_both_themes(client):
    _read()
    with mock.patch.object(weather_radar, "_opener", side_effect=AssertionError("no call")):
        page = _get(client, _owner(), "weather_page")
    assert 'data-testid="weather-radar"' in page
    version = int(weather_radar.current()["read_at"].timestamp())
    assert f'src="{reverse("weather_radar")}?v={version}"' in page
    assert f'src="{reverse("weather_radar")}?dark=1&v={version}"' in page
    assert "opengeo" not in page and "tigerweb" not in page  # the browser never asks them
    assert 'alt="Radar loop of rain and snow' in page
    assert 'data-testid="weather-radar-when"' in page
    assert "style=" not in page.split('data-testid="weather-radar"')[1].split("</section>")[0]


def test_no_radar_section_without_a_loop(client):
    _read(radar=False)
    page = _get(client, _owner(), "weather_page")
    assert 'data-testid="weather-radar"' not in page


def test_the_radar_picture_is_served_to_anyone_signed_in(client):
    _read()
    client.force_login(_owner())
    for query, theme in (("", "light"), ("?dark=1", "dark")):
        response = client.get(reverse("weather_radar") + query)
        assert response.status_code == 200
        assert response["Content-Type"] == "image/webp"
        assert response["X-Content-Type-Options"] == "nosniff"
        assert "private" in response["Cache-Control"]
        assert response.content == weather_radar.picture(theme)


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


def test_an_alert_puts_a_warning_sign_on_the_card_that_opens_it_on_the_page(client):
    _read()
    page = _get(client, _owner(), "home")
    assert 'data-testid="weather-card-alert"' in page
    assert 'aria-label="Weather alert: Winter Weather Advisory"' in page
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


def test_the_question_mark_is_on_the_weather_page(client):
    _read()
    page = _get(client, _owner(), "weather_page")
    assert 'data-testid="weather-help-link"' in page
    assert f'href="{reverse("weather_help")}"' in page


def test_the_card_keeps_its_original_look(client):
    """Owner 2026-12-21: "that box is getting too big ... Keep the iconography larger and the
    original feel": the card shows only the sky, temperature, wind and time, plus the sign."""
    _read()
    page = _get(client, _owner(), "home")
    assert 'data-testid="weather-feels"' not in page
    assert 'data-testid="weather-outlook"' not in page
    assert "chance of snow" not in page


def test_after_midnight_the_page_skips_yesterday(client):
    """A reading taken before midnight starts with yesterday's row (SIR-513)."""
    yesterday = timezone.now() - _dt.timedelta(days=1)
    _read(_payload(yesterday))
    me = _owner()
    # Yesterday's row (30/19) is skipped; the next (31/20) is today's.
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
    _set("weather.location", LOC)
    page = _get(client, _owner(), "weather_help")
    assert 'data-testid="weather-help-alerts"' in page
    assert "National Weather Service" in page and "TIGERweb" in page
    _set("weather.location", "51.50, -0.12")  # outside the radar: no radar promised
    page = _get(client, _owner(), "weather_help")
    assert "TIGERweb" not in page and "last hour of radar" not in page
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


def test_a_request_loads_only_its_own_themes_loop():
    """Catch-up #419 (EXP-004): each loop is a megabyte or more."""
    _read()
    asked = []
    backend = type(caches["default"])
    real = backend.get
    with mock.patch.object(
        backend, "get", lambda self, k, *a, **kw: asked.append(k) or real(self, k, *a, **kw)
    ):
        weather_radar.picture("dark")
    assert weather_radar.picture_key("dark") in asked
    assert weather_radar.picture_key("light") not in asked
    assert weather_radar.picture("light") != weather_radar.picture("dark")
