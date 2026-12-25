"""Inspections and upkeep, the second part (D-INSPECT, owner 2026-12-18):
the rain watch (Pirate Weather), costs by place and under a contract,
the owners' short status on Our community, and Declaration § 3.3 through the
violation process. The weather service is never called: its answers are
made up here. Fictional data only.
"""

from __future__ import annotations

import datetime
import io
import json
from unittest import mock

import pytest
from django.core import mail
from django.urls import reverse
from django.utils import timezone

from community.models import CommonArea, GoverningRule, Role
from community.tests.factories import LotFactory, make_member
from compliance.models import Violation, ViolationCategory
from core import weather
from core.policy import SYSTEM
from operations import inspections as svc
from operations import rain_watch
from operations.inspection_models import (
    Finding,
    FindingState,
    Inspection,
    RainReading,
    Reason,
)
from operations.models import ExpenseCategory, Invoice, Vendor

pytestmark = [pytest.mark.django_db, pytest.mark.usefixtures("fixed_day")]

FIXED_DAY = datetime.date(2027, 4, 20)
TZ = timezone.get_default_timezone()


def _at(day, hour, minute=0):
    return datetime.datetime(day.year, day.month, day.day, hour, minute, tzinfo=TZ)


class _Answer(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def _past(rain: dict) -> dict:
    """The historic service's answer for yesterday: hour by hour (each hour
    by its start, UNIX time), inches of liquid precipitation."""
    yesterday = FIXED_DAY - datetime.timedelta(days=1)
    return {
        "flags": {"units": "us"},
        "hourly": {
            "data": [
                {
                    "time": int(_at(yesterday, h).timestamp()),
                    "liquidAccumulation": rain.get(h, 0.0),
                    "precipIntensity": rain.get(h, 0.0),
                }
                for h in range(24)
            ]
        },
    }


def _now(today_in=0.0, **current) -> dict:
    """The forecast service's current conditions, with today's rain so far."""
    return {
        "flags": {"units": "us"},
        "currently": {
            "icon": "rain",
            "summary": "Rain",
            "temperature": 51.3,
            "windSpeed": 9.5,
            "windGust": 21.0,
            "precipIntensity": 0.05,
            "currentDayLiquid": today_in,
            **current,
        },
    }


def _service(past, now=None):
    """A stand-in for both Pirate Weather hosts that records what it was asked."""
    asked = []
    now = now if now is not None else _now()

    class Opener:
        def open(self, request, timeout):
            asked.append(request)
            host = request.full_url.split("/")[2]
            return _Answer(json.dumps(past if host.startswith("timemachine") else now).encode())

    return mock.patch.object(weather, "_opener", return_value=Opener()), asked


@pytest.fixture(autouse=True)
def _weather_key(settings):
    from django.core.cache import cache

    settings.PIRATE_WEATHER_API_KEY = "demo0weather0key0fictional"
    cache.delete("weather:40.70,-79.80")


def _set_location(value):
    from community import services as community

    community.set_rule(key="weather.location", value=value, actor=SYSTEM)


@pytest.fixture
def w():
    board = make_member(board=True)
    owner = make_member(lots=[LotFactory(street_address="12 Heron Lane")])
    basin = CommonArea.objects.create(name="Stormwater basin (demo)", kind="stormwater")
    plan = svc.save_plan(
        actor=board, places=[basin], **{**svc.TEMPLATES["stormwater"], "rain_hundredths": 100}
    )
    return {"board": board, "owner": owner, "basin": basin, "plan": plan}


# --- Adding up a day's rain ----------------------------------------------------------------


def test_only_hours_already_past_count_never_the_forecast():
    yesterday = FIXED_DAY - datetime.timedelta(days=1)
    hours = [
        (_at(yesterday, 1), 0.5),  # 00:00-01:00 yesterday
        (_at(FIXED_DAY, 0), 0.25),  # 23:00-24:00 yesterday (labelled by its end)
        (_at(FIXED_DAY, 9), 0.4),  # this morning
        (_at(FIXED_DAY, 15), 2.0),  # a forecast: later today
    ]
    totals = rain_watch.daily_hundredths(hours, now=_at(FIXED_DAY, 12))
    assert totals == {yesterday: 75, FIXED_DAY: 40}


def test_the_rain_watch_opens_one_storm_inspection_and_tells_the_board(
    w, django_capture_on_commit_callbacks
):
    _set_location("40.7012, -79.8049")
    yesterday = FIXED_DAY - datetime.timedelta(days=1)
    past = _past(dict.fromkeys(range(1, 13), 0.12))  # 1.44 in
    patcher, asked = _service(past)
    mail.outbox.clear()
    with patcher, django_capture_on_commit_callbacks(execute=True):
        assert rain_watch.check() == 1
    urls = sorted(r.full_url for r in asked)
    assert len(urls) == 2  # yesterday's hours, today's rain so far: nothing else
    assert urls[0].startswith("https://api.pirateweather.net/forecast/key-in-header/40.70,-79.80?")
    noon = int(_at(yesterday, 12).timestamp())
    assert urls[1].startswith(
        f"https://timemachine.pirateweather.net/forecast/key-in-header/40.70,-79.80,{noon}?"
    )
    # The key travels in the header, never in the address (so in no log).
    for request in asked:
        assert request.get_header("Apikey") == "demo0weather0key0fictional"
        assert "demo0weather0key0fictional" not in request.full_url
        assert "units=us" in request.full_url
    storm = Inspection.objects.get(reason=Reason.STORM)
    assert storm.storm_on == yesterday and storm.rain_hundredths == 144
    assert storm.round_due == yesterday + datetime.timedelta(days=2)
    assert storm.started_by is None and "Pirate Weather" in storm.weather
    assert RainReading.objects.get(station="40.70,-79.80", day=yesterday).hundredths == 144
    heavy = [m for m in mail.outbox if "Heavy rain" in m.subject]
    # No data credit in the email: it is on the Help page (owner 2026-12-19).
    assert heavy and "Pirate Weather" not in heavy[0].body
    # Read again: the same storm is never opened twice.
    patcher, _ = _service(past)
    with patcher:
        assert rain_watch.check() == 0
    assert Inspection.objects.filter(reason=Reason.STORM).count() == 1
    client_inspection = svc.inspections_for(w["board"]).get(pk=storm.pk)
    assert client_inspection == storm


def test_heavy_rain_today_opens_its_inspection_the_same_day(w, django_capture_on_commit_callbacks):
    _set_location("40.70, -79.80")
    patcher, _ = _service(_past({}), _now(today_in=1.31))
    with patcher, django_capture_on_commit_callbacks(execute=True):
        assert rain_watch.check() == 1
    storm = Inspection.objects.get(reason=Reason.STORM)
    assert storm.storm_on == FIXED_DAY and storm.rain_hundredths == 131
    assert RainReading.objects.get(day=FIXED_DAY).hundredths == 131


def test_heavy_rain_prompts_the_board_with_the_due_date(w, django_capture_on_commit_callbacks):
    """Owner 2026-12-19: "Prompt the board if a weather event requires the
    inspection": an email with the due date, and My items until it is filed."""
    _set_location("40.70, -79.80")
    yesterday = FIXED_DAY - datetime.timedelta(days=1)
    patcher, _ = _service(_past(dict.fromkeys(range(1, 9), 0.2)))  # 1.60 in
    mail.outbox.clear()
    with patcher, django_capture_on_commit_callbacks(execute=True):
        assert rain_watch.check() == 1
    due = yesterday + datetime.timedelta(days=2)
    heavy = [m for m in mail.outbox if "Heavy rain" in m.subject]
    assert heavy and f"{due:%B} {due.day}" in heavy[0].subject
    assert w["board"].email in heavy[0].to
    items = [i for i in svc.my_items(w["board"]) if i.area == "Inspections"]
    assert any(i.due == due and "After-storm" in i.title for i in items)
    storm = Inspection.objects.get(reason=Reason.STORM)
    _answer = {i["key"]: {"result": "ok", "note": ""} for i in w["plan"].checklist}
    svc.save_answers(storm, actor=w["board"], answers=_answer, rating="good")
    svc.file_inspection(storm, actor=w["board"])
    items = [i for i in svc.my_items(w["board"]) if i.area == "Inspections"]
    assert not any("After-storm" in i.title for i in items)


def test_one_cached_read_serves_the_current_weather_too(w):
    """core.weather: one lookup for the portal; the rain watch reads the
    current weather fresh and leaves it 30 minutes for the helper."""
    _set_location("40.70, -79.80")
    patcher, asked = _service(_past({}), _now(icon="snow-night", summary="Snow  and\nwind"))
    with patcher:
        rain_watch.check()
        now = weather.reading()
        again = weather.reading()
    assert len(asked) == 2  # the rain watch's two reads; the helper's come from the cache
    assert now["current"] == {
        "temp_f": 51.3,
        "wind_mph": 9.5,
        "gusts_mph": 21.0,
        "rain_in": 0.05,
        "icon": "snow-night",
        "summary": "Snow and wind",
        "is_day": False,
    }
    assert now["today_in"] == 0.0
    assert again["read_at"] == now["read_at"]


def test_web_never_asks_the_weather_service_without_the_key(w, settings):
    """D-KEYS: web cannot open the key; with nothing kept it shows no weather."""
    _set_location("40.70, -79.80")
    settings.PIRATE_WEATHER_API_KEY = ""
    patcher, asked = _service(_past({}))
    with patcher:
        assert weather.reading() is None
        assert rain_watch.check() == 0
    assert asked == []


def test_a_strange_icon_or_long_summary_is_never_passed_on(w):
    _set_location("40.70, -79.80")
    odd = _now(icon="<script>", summary="x" * 500, temperature="hot", windSpeed=True)
    patcher, _ = _service(_past({}), odd)
    with patcher:
        current = weather.reading(fresh=True)["current"]
    assert current["icon"] == "" and current["is_day"] is None
    assert len(current["summary"]) == 80
    assert current["temp_f"] is None and current["wind_mph"] is None


def test_light_rain_and_forecast_rain_open_nothing(w):
    _set_location("40.70, -79.80")
    # Exactly 1.00 in yesterday (not over), and hours not yet over today. No rain
    # so far today: with some, the two days together are one storm over the amount
    # (test_missed_mornings.py).
    past = _past({8: 1.0})
    patcher, _ = _service(past, _now(today_in=0.0))
    with patcher:
        assert rain_watch.check() == 0
    assert not Inspection.objects.exists()
    late = [(_at(FIXED_DAY, 23), 3.0)]
    assert rain_watch.daily_hundredths(late, now=_at(FIXED_DAY, 7)) == {}


def test_a_short_historic_answer_keeps_yesterdays_total_and_opens_nothing(w):
    """Stand-in review SIR-001/501: an answer missing some of yesterday's hours
    is not a reading: the evening's total stays and nothing opens."""
    _set_location("40.70, -79.80")
    yesterday = FIXED_DAY - datetime.timedelta(days=1)
    RainReading.objects.create(station="40.70,-79.80", day=yesterday, hundredths=150)
    short = _past({})
    short["hourly"]["data"] = short["hourly"]["data"][:20]
    for answer in (short, {"flags": {"units": "us"}}):
        patcher, _ = _service(answer)
        with patcher:
            assert rain_watch.check() == 0
        assert RainReading.objects.get(day=yesterday).hundredths == 150


def test_one_host_failing_still_reads_the_other(w, django_capture_on_commit_callbacks):
    """SIR-502: the historic host down still reads today's rain."""
    import urllib.error

    _set_location("40.70, -79.80")
    now = json.dumps(_now(today_in=1.25)).encode()

    class HalfDown:
        def open(self, request, timeout):
            if "timemachine" in request.full_url:
                raise urllib.error.HTTPError(request.full_url, 503, "Busy", {}, None)
            return _Answer(now)

    with (
        mock.patch.object(weather, "_opener", return_value=HalfDown()),
        django_capture_on_commit_callbacks(execute=True),
    ):
        assert rain_watch.check() == 1
    assert Inspection.objects.get(reason=Reason.STORM).storm_on == FIXED_DAY


def test_a_day_with_a_clock_change_needs_its_own_number_of_hours():
    assert rain_watch._hours_in(datetime.date(2027, 3, 14)) == 23
    assert rain_watch._hours_in(datetime.date(2027, 11, 7)) == 25
    assert rain_watch._hours_in(datetime.date(2027, 4, 19)) == 24


def _day_hours(day, count):
    """``count`` hours (end, inches) ending at ``day``'s next midnight, one an hour, in UTC."""
    from django.utils import timezone

    tz = timezone.get_current_timezone()
    end = datetime.datetime.combine(day + datetime.timedelta(days=1), datetime.time(0), tzinfo=tz)
    end = end.astimezone(datetime.UTC)
    return [(end - datetime.timedelta(hours=n), 0.0) for n in range(count)]


@pytest.mark.parametrize(
    ("day", "rows", "whole"),
    [
        (datetime.date(2027, 11, 7), 25, True),
        (datetime.date(2027, 11, 7), 24, True),  # catch-up #332: the service answers 24 rows
        (datetime.date(2027, 11, 7), 23, False),
        (datetime.date(2027, 3, 14), 23, True),
        (datetime.date(2027, 3, 14), 22, False),
        (datetime.date(2027, 4, 19), 24, True),
        (datetime.date(2027, 4, 19), 23, False),
    ],
    ids=["fall-25", "fall-24", "fall-23", "spring-23", "spring-22", "plain-24", "plain-23"],
)
def test_a_clock_change_day_is_whole_with_the_hours_that_ended_in_it(day, rows, whole):
    assert rain_watch._whole_day(_day_hours(day, rows), day) is whole


def test_a_day_missing_its_last_hour_is_not_whole():
    day = datetime.date(2027, 4, 19)
    assert not rain_watch._whole_day(_day_hours(day, 25)[1:], day)


def test_no_location_means_no_call(w):
    patcher, asked = _service(_past({}))
    with patcher:
        assert rain_watch.check() == 0
        assert weather.reading() is None
    assert asked == []


def test_a_location_must_be_latitude_then_longitude(w):
    for bad in ("KPIT", "40.7", "91, 10", "40.7, -190", "40.7; -79.8", "x, y"):
        with pytest.raises(ValueError):
            _set_location(bad)
    assert not GoverningRule.objects.filter(key="weather.location").exists()
    assert rain_watch.parse_location(" 40.70 , -79.80 ") == (40.7, -79.8)


def test_the_old_station_setting_is_retired():
    from community.rules import REGISTRY, RETIRED

    assert "inspection.rain_station" in RETIRED
    assert "inspection.rain_station" not in REGISTRY


def test_a_bad_answer_from_the_weather_service_is_an_error_not_a_crash(w):
    import urllib.error

    _set_location("40.70, -79.80")

    class Broken:
        def open(self, request, timeout):
            return _Answer(b"<html>busy</html>")

    with (
        mock.patch.object(weather, "_opener", return_value=Broken()),
        pytest.raises(rain_watch.RainWatchError),
    ):
        rain_watch.check()
    refused = {"message": "Forbidden"}
    patcher, _ = _service(refused, refused)
    with patcher, pytest.raises(rain_watch.RainWatchError):
        rain_watch.check()

    class Refused:
        def open(self, request, timeout):
            raise urllib.error.HTTPError(request.full_url, 403, "Forbidden", {}, None)

    with (
        mock.patch.object(weather, "_opener", return_value=Refused()),
        pytest.raises(rain_watch.RainWatchError, match="refused the key") as caught,
    ):
        rain_watch.check()
    # The request, and so the key in its header, is not chained to the error.
    assert caught.value.__cause__ is None and caught.value.__suppress_context__
    from operations import tasks

    with mock.patch.object(weather, "_opener", return_value=Broken()):
        assert tasks.rain_watch(timestamp=0) == 0


def test_the_overview_shows_the_rain_watch_without_a_credit(client, w, settings):
    _set_location("40.70, -79.80")
    RainReading.objects.create(station="40.70,-79.80", day=FIXED_DAY, hundredths=42)
    client.force_login(w["board"])
    page = client.get(reverse("inspections")).content.decode()
    assert "At 40.70, -79.80" in page and "0.42 in" in page
    assert "Pirate Weather" not in page and "Waiting for the weather key" not in page
    settings.PIRATE_WEATHER_API_KEY = ""
    page = client.get(reverse("inspections")).content.decode()
    assert "Waiting for the weather key" in page


def test_the_weather_credit_is_on_the_help_page(client, w):
    client.force_login(w["owner"])
    assert "help-weather-credit" not in client.get(reverse("help")).content.decode()
    _set_location("40.70, -79.80")
    page = client.get(reverse("help")).content.decode()
    assert "help-weather-credit" in page and "https://pirateweather.net/" in page


def test_the_weather_key_is_the_workers_only_and_checked_for_shape():
    from core import credential_checks, credentials

    assert "PIRATE_WEATHER_API_KEY" in credentials.WORKER_ONLY
    assert credentials.BY_KEY["weather"].fields[0].secret
    assert "weather" in credential_checks.TESTERS
    bad = {"PIRATE_WEATHER_API_KEY": "abc\r\nX-Evil: 1"}
    assert any(
        "Pirate Weather key" in p for p in credential_checks._d136_problems("weather", bad, bad)
    )
    good = {"PIRATE_WEATHER_API_KEY": "demo0weather0key0fictional"}
    assert not credential_checks._d136_problems("weather", good, good)


# --- Costs ----------------------------------------------------------------------------------


def test_costs_count_the_contract_and_the_places_work_orders(w):
    from operations import services as ops

    board = w["board"]
    cat = ExpenseCategory.objects.create(code="5100", name="Pond and stormwater")
    vendor = Vendor.objects.create(name="Basin Care (demo)")
    contract = ops.create_contract(
        vendor=vendor,
        title="Basin mowing (demo)",
        category=cat,
        schedule="monthly",
        amount_cap_cents=50000,
        starts_on=FIXED_DAY.replace(day=1),
        citation="Board resolution (demo)",
        actor=board,
    )
    plan = svc.save_plan(
        actor=board,
        places=[w["basin"]],
        contract=contract,
        **svc.TEMPLATES["sweeping"],
    )
    wo = ops.create_work_order(title="Clear outlet", common_area=w["basin"], actor=board)
    for number, kwargs, cents, state in (
        ("C1", {"contract": contract}, 20000, "approved"),
        ("W1", {"work_order": wo}, 15000, "paid"),
        ("W2", {"work_order": wo}, 9900, "draft"),
    ):
        Invoice.objects.create(
            vendor=vendor,
            number=number,
            invoice_date=FIXED_DAY,
            amount_cents=cents,
            category=cat,
            state=state,
            entered_by=board,
            **kwargs,
        )
    spent = svc.costs(plans=[plan], year=FIXED_DAY.year)
    assert spent["total"] == 35000
    rows = svc.costs_by_place(FIXED_DAY.year)
    assert [(r["place"].name, r["total"]) for r in rows] == [("Stormwater basin (demo)", 35000)]


# --- What owners see ------------------------------------------------------------------------


def test_owners_see_a_short_status_and_nothing_more(client, w):
    board = w["board"]
    inspection = svc.start_inspection(w["plan"], actor=board)
    answers = {i["key"]: {"result": "ok", "note": ""} for i in w["plan"].checklist}
    key = w["plan"].checklist[1]["key"]
    answers[key] = {"result": "problem", "note": "Secret detail about 12 Heron Lane"}
    svc.save_answers(inspection, actor=board, answers=answers, rating="fair")
    from django.core.files.uploadedfile import SimpleUploadedFile
    from PIL import Image

    out = io.BytesIO()
    Image.new("RGB", (400, 300), (10, 90, 30)).save(out, "JPEG")
    svc.add_photo(
        inspection,
        actor=board,
        uploaded=SimpleUploadedFile("b.jpg", out.getvalue(), content_type="image/jpeg"),
        item_key=key,
    )
    svc.file_inspection(inspection, actor=board)
    client.force_login(w["owner"])
    page = client.get(reverse("our_community")).content.decode()
    assert 'data-testid="oc-upkeep"' in page
    assert "Stormwater basin (demo)" in page
    assert "1 being fixed" in page
    assert "(Fair)" in page
    assert "Secret detail" not in page
    assert client.get(reverse("inspection_detail", args=[inspection.pk])).status_code == 403
    ask = f'href="{reverse("records_requests")}"'
    assert ask in page  # an owner may ask for the full records
    # The auditor sees the card but may not file a records request: no link to
    # a page that would refuse them (CI page crawl, PR 236).
    client.force_login(make_member(roles=[Role.AUDITOR]))
    page = client.get(reverse("our_community")).content.decode()
    assert 'data-testid="oc-upkeep"' in page and ask not in page


# --- Declaration § 3.3 ----------------------------------------------------------------------


def _filed_problem(w):
    board = w["board"]
    inspection = svc.start_inspection(w["plan"], actor=board)
    answers = {i["key"]: {"result": "ok", "note": ""} for i in w["plan"].checklist}
    key = w["plan"].checklist[0]["key"]
    answers[key] = {"result": "problem", "note": "A fence across the swale"}
    svc.save_answers(inspection, actor=board, answers=answers, rating="poor")
    from django.core.files.uploadedfile import SimpleUploadedFile
    from PIL import Image

    out = io.BytesIO()
    Image.new("RGB", (400, 300), (90, 90, 30)).save(out, "JPEG")
    svc.add_photo(
        inspection,
        actor=board,
        uploaded=SimpleUploadedFile("f.jpg", out.getvalue(), content_type="image/jpeg"),
        item_key=key,
    )
    svc.file_inspection(inspection, actor=board)
    return Finding.objects.get(inspection=inspection)


def test_an_owners_obstruction_goes_through_the_violation_process(client, w):
    finding = _filed_problem(w)
    from community.models import Ownership

    lot = Ownership.objects.unscoped("test").filter(person=w["owner"].person).first().lot
    client.force_login(w["owner"])
    url = reverse(
        "inspection_finding_action", args=[finding.inspection_id, finding.pk, "violation"]
    )
    assert client.post(url, {"lot": lot.pk}).status_code in (403, 404)
    assert not Violation.objects.unscoped("test").exists()
    client.force_login(w["board"])
    response = client.post(url, {"lot": lot.pk})
    violation = Violation.objects.unscoped("test").get()
    assert response["Location"] == reverse("violation_detail", args=[violation.pk])
    assert violation.category == ViolationCategory.STORMWATER
    assert violation.lot_id == lot.pk
    assert "§ 3.3" in violation.description and "fence across the swale" in violation.description
    finding.refresh_from_db()
    assert finding.violation_id == violation.pk
    # The finding still needs its own fix; a second violation is refused.
    assert finding.state == FindingState.OPEN
    client.post(url, {"lot": lot.pk})
    assert Violation.objects.unscoped("test").count() == 1


def test_the_manager_may_start_it_but_never_closes_the_finding(w):
    from django.core.exceptions import PermissionDenied

    manager = make_member(roles=[Role.MANAGER])
    finding = _filed_problem(w)
    lot = LotFactory(street_address="14 Heron Lane")
    svc.finding_to_violation(finding, lot=lot, actor=manager)
    with pytest.raises(PermissionDenied):
        svc.close_finding(finding, actor=manager, note="Owner will fix")


def test_rain_in_another_unit_is_refused_not_guessed(w):
    """SIR-005 (kept for Pirate Weather): the answer must be in US units."""
    _set_location("40.70, -79.80")
    answer = _past({})
    answer["flags"]["units"] = "si"
    patcher, _ = _service(answer, {**_now(), "flags": {"units": "si"}})
    with patcher, pytest.raises(rain_watch.RainWatchError):
        rain_watch.check()


def test_a_discarded_storm_draft_is_not_opened_again(w, django_capture_on_commit_callbacks):
    """SIR-502: the board discarded it; the next reads leave that day alone."""
    _set_location("40.70, -79.80")
    features = _past(dict.fromkeys(range(1, 13), 0.12))
    patcher, _ = _service(features)
    with patcher, django_capture_on_commit_callbacks(execute=True):
        assert rain_watch.check() == 1
    storm = Inspection.objects.get(reason=Reason.STORM)
    svc.discard_inspection(storm, actor=w["board"])
    mail.outbox.clear()
    patcher, _ = _service(features)
    with patcher, django_capture_on_commit_callbacks(execute=True):
        assert rain_watch.check() == 0
    assert Inspection.objects.filter(reason=Reason.STORM).count() == 1
    assert not any("Heavy rain" in m.subject for m in mail.outbox)


def test_a_discarded_hand_logged_storm_never_stops_the_rain_watch(
    w, django_capture_on_commit_callbacks
):
    """SIR-601: only a draft the watch opened itself keeps it from that day."""
    _set_location("40.70, -79.80")
    yesterday = FIXED_DAY - datetime.timedelta(days=1)
    by_hand = svc.start_inspection(
        w["plan"], actor=w["board"], reason=Reason.STORM, storm_on=yesterday
    )
    svc.discard_inspection(by_hand, actor=w["board"])
    features = _past(dict.fromkeys(range(1, 13), 0.12))
    patcher, _ = _service(features)
    mail.outbox.clear()
    with patcher, django_capture_on_commit_callbacks(execute=True):
        assert rain_watch.check() == 1
    assert any("Heavy rain" in m.subject for m in mail.outbox)
