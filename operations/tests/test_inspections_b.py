"""Inspections and upkeep, the second part (D-INSPECT, owner 2026-12-18):
the rain watch (weather.gov, no key), costs by place and under a contract,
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


def _hours(rain: dict) -> dict:
    """Open-Meteo's answer: yesterday and today, hour by hour (local time,
    each hour labelled by its end), inches."""
    yesterday = FIXED_DAY - datetime.timedelta(days=1)
    times, values = [], []
    for day in (yesterday, FIXED_DAY):
        for h in range(24):
            when = datetime.datetime(day.year, day.month, day.day, h)
            times.append(when.strftime("%Y-%m-%dT%H:%M"))
            values.append(rain.get((day, h), 0.0))
    return {
        "hourly_units": {"time": "iso8601", "precipitation": "inch"},
        "hourly": {"time": times, "precipitation": values},
    }


def _service(answer):
    """A stand-in for api.open-meteo.com that records what it was asked."""
    asked = []

    class Opener:
        def open(self, request, timeout):
            asked.append(request)
            return _Answer(json.dumps(answer).encode())

    return mock.patch.object(weather, "_opener", return_value=Opener()), asked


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
    answer = _hours({(yesterday, h): 0.12 for h in range(1, 13)})  # 1.44 in
    patcher, asked = _service(answer)
    mail.outbox.clear()
    with patcher, django_capture_on_commit_callbacks(execute=True):
        assert rain_watch.check() == 1
    url = asked[0].full_url
    assert url.startswith("https://api.open-meteo.com/v1/forecast?")
    # Only the community's place, rounded to about a kilometre, leaves the portal.
    assert "latitude=40.70" in url and "longitude=-79.80" in url and "past_days=1" in url
    storm = Inspection.objects.get(reason=Reason.STORM)
    assert storm.storm_on == yesterday and storm.rain_hundredths == 144
    assert storm.round_due == yesterday + datetime.timedelta(days=2)
    assert storm.started_by is None and "Open-Meteo" in storm.weather
    assert RainReading.objects.get(station="40.70,-79.80", day=yesterday).hundredths == 144
    heavy = [m for m in mail.outbox if "Heavy rain" in m.subject]
    assert heavy and "Open-Meteo.com" in heavy[0].body
    # Read again: the same storm is never opened twice.
    patcher, _ = _service(answer)
    with patcher:
        assert rain_watch.check() == 0
    assert Inspection.objects.filter(reason=Reason.STORM).count() == 1
    client_inspection = svc.inspections_for(w["board"]).get(pk=storm.pk)
    assert client_inspection == storm


def test_heavy_rain_prompts_the_board_with_the_due_date(w, django_capture_on_commit_callbacks):
    """Steve 2026-12-19: "Prompt the board if a weather event requires the
    inspection": an email with the due date, and My items until it is filed."""
    _set_location("40.70, -79.80")
    yesterday = FIXED_DAY - datetime.timedelta(days=1)
    patcher, _ = _service(_hours({(yesterday, h): 0.2 for h in range(1, 9)}))  # 1.60 in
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
    """core.weather: one lookup for the portal; the rain watch reads fresh and
    leaves it for 30 minutes for everyone else (Acorn's weather)."""
    from django.core.cache import cache

    _set_location("40.70, -79.80")
    cache.delete("weather:40.70,-79.80")
    answer = _hours({})
    answer["current"] = {
        "weather_code": 75,
        "wind_speed_10m": 31.5,
        "wind_gusts_10m": 52.0,
        "precipitation": 0.0,
        "snowfall": 0.8,
    }
    patcher, asked = _service(answer)
    with patcher:
        rain_watch.check()
        now = weather.reading()
        again = weather.reading()
    assert len(asked) == 1  # the rain watch's fresh read, then the kept one
    url = asked[0].full_url
    assert "current=weather_code" in url and "wind_speed_unit=mph" in url
    assert now["current"] == {
        "weather_code": 75.0,
        "wind_mph": 31.5,
        "gusts_mph": 52.0,
        "rain_in": 0.0,
        "snow_in": 0.8,
    }
    assert again["read_at"] == now["read_at"]


def test_light_rain_and_forecast_rain_open_nothing(w):
    _set_location("40.70, -79.80")
    yesterday = FIXED_DAY - datetime.timedelta(days=1)
    # Exactly 1.00 in yesterday (not over), and a forecast storm late today.
    answer = _hours({(yesterday, 8): 1.0, (FIXED_DAY, 23): 3.0})
    patcher, _ = _service(answer)
    with (
        patcher,
        mock.patch.object(rain_watch.timezone, "now", return_value=_at(FIXED_DAY, 7)),
    ):
        assert rain_watch.check() == 0
    assert not Inspection.objects.exists()


def test_no_location_means_no_call(w):
    patcher, asked = _service(_hours({}))
    with patcher:
        assert rain_watch.check() == 0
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
    _set_location("40.70, -79.80")

    class Broken:
        def open(self, request, timeout):
            return _Answer(b"<html>busy</html>")

    with (
        mock.patch.object(weather, "_opener", return_value=Broken()),
        pytest.raises(rain_watch.RainWatchError),
    ):
        rain_watch.check()
    patcher, _ = _service({"error": True, "reason": "Daily API request limit exceeded."})
    with patcher, pytest.raises(rain_watch.RainWatchError):
        rain_watch.check()
    from operations import tasks

    with mock.patch.object(weather, "_opener", return_value=Broken()):
        assert tasks.rain_watch(timestamp=0) == 0


def test_the_overview_shows_the_rain_watch_with_its_credit(client, w):
    _set_location("40.70, -79.80")
    RainReading.objects.create(station="40.70,-79.80", day=FIXED_DAY, hundredths=42)
    client.force_login(w["board"])
    page = client.get(reverse("inspections")).content.decode()
    assert "At 40.70, -79.80" in page and "0.42 in" in page
    assert "Open-Meteo.com (CC BY 4.0)" in page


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
    """SIR-005 (kept for Open-Meteo): the answer must be in inches."""
    _set_location("40.70, -79.80")
    answer = _hours({})
    answer["hourly_units"]["precipitation"] = "mm"
    patcher, _ = _service(answer)
    with patcher, pytest.raises(rain_watch.RainWatchError):
        rain_watch.check()


def test_a_discarded_storm_draft_is_not_opened_again(w, django_capture_on_commit_callbacks):
    """SIR-502: the board discarded it; the next reads leave that day alone."""
    _set_location("40.70, -79.80")
    yesterday = FIXED_DAY - datetime.timedelta(days=1)
    features = _hours({(yesterday, h): 0.12 for h in range(1, 13)})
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
    features = _hours({(yesterday, h): 0.12 for h in range(1, 13)})
    patcher, _ = _service(features)
    mail.outbox.clear()
    with patcher, django_capture_on_commit_callbacks(execute=True):
        assert rain_watch.check() == 1
    assert any("Heavy rain" in m.subject for m in mail.outbox)
