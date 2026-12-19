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


def _at(day, hour, minute):
    return datetime.datetime(day.year, day.month, day.day, hour, minute, tzinfo=TZ)


def _feature(when, mm):
    return {
        "properties": {
            "timestamp": when.astimezone(datetime.UTC).isoformat(),
            "precipitationLastHour": {"unitCode": "wmoUnit:mm", "value": mm},
        }
    }


class _Answer(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def _service(features):
    """A stand-in for api.weather.gov that records what it was asked."""
    asked = []

    class Opener:
        def open(self, request, timeout):
            asked.append(request)
            return _Answer(json.dumps({"features": features}).encode())

    return mock.patch.object(rain_watch, "_opener", return_value=Opener()), asked


def _set_station(value):
    from community import services as community

    community.set_rule(key="inspection.rain_station", value=value, actor=SYSTEM)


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


def test_special_reports_never_count_the_same_rain_twice():
    day = FIXED_DAY - datetime.timedelta(days=1)
    obs = [
        (_at(day, 9, 51), 5.0),  # routine: 09:51 back to 08:51
        (_at(day, 10, 18), 4.0),  # special: part of the 10:51 hour
        (_at(day, 10, 35), 9.0),  # special: more of it
        (_at(day, 10, 51), 10.0),  # routine: the whole hour
        (_at(day, 11, 51), 0.0),
        (_at(day, 23, 51), 1.0),
    ]
    totals = rain_watch.daily_hundredths(obs)
    # 5 + 10 + 0 + 1 = 16 mm = 0.63 in.
    assert totals == {day: 63}


def test_the_rain_watch_opens_one_storm_inspection_and_tells_the_board(
    w, django_capture_on_commit_callbacks
):
    _set_station("kpit")
    yesterday = FIXED_DAY - datetime.timedelta(days=1)
    features = [_feature(_at(yesterday, h, 51), 3.0) for h in range(0, 12)]  # 36 mm = 1.42 in
    patcher, asked = _service(features)
    mail.outbox.clear()
    with patcher, django_capture_on_commit_callbacks(execute=True):
        assert rain_watch.check() == 1
    assert asked and asked[0].full_url.startswith("https://api.weather.gov/stations/KPIT/")
    storm = Inspection.objects.get(reason=Reason.STORM)
    assert storm.storm_on == yesterday and storm.rain_hundredths == 142
    assert storm.round_due == yesterday + datetime.timedelta(days=2)
    assert storm.started_by is None
    assert RainReading.objects.get(station="KPIT", day=yesterday).hundredths == 142
    assert any("Heavy rain" in m.subject for m in mail.outbox)
    # Read again: the same storm is never opened twice.
    patcher, _ = _service(features)
    with patcher:
        assert rain_watch.check() == 0
    assert Inspection.objects.filter(reason=Reason.STORM).count() == 1
    # A board member records it like any other.
    client_inspection = svc.inspections_for(w["board"]).get(pk=storm.pk)
    assert client_inspection == storm


def test_light_rain_opens_nothing(w):
    _set_station("KPIT")
    yesterday = FIXED_DAY - datetime.timedelta(days=1)
    patcher, _ = _service([_feature(_at(yesterday, 8, 51), 25.4)])  # exactly 1.00 in: not over
    with patcher:
        assert rain_watch.check() == 0
    assert not Inspection.objects.exists()


def test_no_station_means_no_call(w):
    patcher, asked = _service([])
    with patcher:
        assert rain_watch.check() == 0
    assert asked == []


def test_a_station_must_be_letters_or_digits(w):
    with pytest.raises(ValueError):
        _set_station("K/../x")
    assert not GoverningRule.objects.filter(key="inspection.rain_station").exists()
    with pytest.raises(rain_watch.RainWatchError):
        rain_watch.observations("../x", timezone.now(), timezone.now())


def test_a_bad_answer_from_the_weather_service_is_an_error_not_a_crash(w):
    _set_station("KPIT")

    class Broken:
        def open(self, request, timeout):
            return _Answer(b"<html>busy</html>")

    with (
        mock.patch.object(rain_watch, "_opener", return_value=Broken()),
        pytest.raises(rain_watch.RainWatchError),
    ):
        rain_watch.check()
    from operations import tasks

    with mock.patch.object(rain_watch, "_opener", return_value=Broken()):
        assert tasks.rain_watch(timestamp=0) == 0


def test_the_overview_shows_the_rain_watch(client, w):
    _set_station("KPIT")
    RainReading.objects.create(station="KPIT", day=FIXED_DAY, hundredths=42)
    client.force_login(w["board"])
    page = client.get(reverse("inspections")).content.decode()
    assert "Station KPIT" in page and "0.42 in" in page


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


def test_rain_is_read_in_the_unit_the_service_names(w):
    """SIR-005: metres scaled to millimetres; an unknown unit is skipped."""
    when = _at(FIXED_DAY, 9, 51)
    features = [
        {"properties": {"timestamp": when.isoformat(), "precipitationLastHour": rain}}
        for rain in (
            {"unitCode": "wmoUnit:m", "value": 0.0254},
            {"unitCode": "wmoUnit:in", "value": 1},
            {"value": 2.0},
        )
    ]
    patch, _asked = _service(features)
    with patch:
        got = rain_watch.observations("KPIT", when, when)
    assert [round(mm, 1) for _when, mm in got] == [25.4, 2.0]


def test_a_discarded_storm_draft_is_not_opened_again(w, django_capture_on_commit_callbacks):
    """SIR-502: the board discarded it; the next reads leave that day alone."""
    _set_station("kpit")
    yesterday = FIXED_DAY - datetime.timedelta(days=1)
    features = [_feature(_at(yesterday, h, 51), 3.0) for h in range(0, 12)]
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
    _set_station("kpit")
    yesterday = FIXED_DAY - datetime.timedelta(days=1)
    by_hand = svc.start_inspection(
        w["plan"], actor=w["board"], reason=Reason.STORM, storm_on=yesterday
    )
    svc.discard_inspection(by_hand, actor=w["board"])
    features = [_feature(_at(yesterday, h, 51), 3.0) for h in range(0, 12)]
    patcher, _ = _service(features)
    mail.outbox.clear()
    with patcher, django_capture_on_commit_callbacks(execute=True):
        assert rain_watch.check() == 1
    assert any("Heavy rain" in m.subject for m in mail.outbox)
