"""Dates are Eastern local dates (TIME_ZONE America/New_York, owner: "TZ needs to
be EST"). Taking .date() of a stored time gives the UTC date, which is
tomorrow after 7 or 8 pm Eastern; datetime.date.today() follows the server's
clock. Both are banned in product code: use timezone.localdate()."""

import re
from pathlib import Path

from django.conf import settings

BANNED = re.compile(r"\b\w+_at\.date\(\)|\bdate\.today\(\)")
SKIP = (".venv", ".claude", "/tests/", "/migrations/", "regression/")


def test_site_time_zone_is_eastern():
    assert settings.TIME_ZONE == "America/New_York" and settings.USE_TZ


def test_tests_use_eastern_dates_too():
    # A test's "today" from the server clock (UTC) disagrees with the portal's
    # Eastern date for five hours each evening, so the test fails only then.
    offenders = []
    for path in Path(".").rglob("test*.py"):
        text = str(path)
        if any(s in "/" + text for s in (".venv", ".claude")) or path.name == "test_local_dates.py":
            continue
        for n, line in enumerate(path.read_text().splitlines(), 1):
            if re.search(r"\bdate\.today\(\)", line):
                offenders.append(f"{text}:{n}: {line.strip()}")
    assert not offenders, "Use timezone.localdate() in tests:\n" + "\n".join(offenders)


def test_no_utc_or_server_dates_in_product_code():
    offenders = []
    for path in Path(".").rglob("*.py"):
        text = str(path)
        if any(s in "/" + text for s in SKIP):
            continue
        for n, line in enumerate(path.read_text().splitlines(), 1):
            if BANNED.search(line):
                offenders.append(f"{text}:{n}: {line.strip()}")
    assert not offenders, "Use timezone.localdate():\n" + "\n".join(offenders)


# --- The community's own time zone (D124) -----------------------------------------------------

import datetime  # noqa: E402

import pytest  # noqa: E402
import time_machine  # noqa: E402
from django.core.management import call_command  # noqa: E402
from django.core.management.base import BaseCommand  # noqa: E402
from django.test import RequestFactory  # noqa: E402
from django.urls import reverse  # noqa: E402
from django.utils import timezone  # noqa: E402

from audit.models import AuditEvent  # noqa: E402
from community import forms as community_forms  # noqa: E402
from community import services as community  # noqa: E402
from community import site_time  # noqa: E402
from community.tests.factories import make_member  # noqa: E402
from core.middleware import CommunityTimeZoneMiddleware  # noqa: E402

# 03:30 UTC on 1 April 2027: still 31 March in New York (23:30) and Los Angeles,
# already 1 April in Tokyo (12:30).
NEAR_MIDNIGHT_UTC = datetime.datetime(2027, 4, 1, 3, 30, tzinfo=datetime.UTC)


def set_zone(actor, name):
    return community.update_profile(
        legal_name="Oak Creek Farms HOA", fiscal_year_start_month=1, time_zone=name, actor=actor
    )


@pytest.fixture
def board():
    return make_member(board=True)


@pytest.mark.django_db
def test_zone_defaults_to_the_servers_setting():
    assert site_time.name() == settings.TIME_ZONE == "America/New_York"


@pytest.mark.django_db
def test_a_non_new_york_zone_changes_what_today_is(board):
    with time_machine.travel(NEAR_MIDNIGHT_UTC, tick=False):
        with site_time.active():
            assert timezone.localdate() == datetime.date(2027, 3, 31)
        set_zone(board, "Asia/Tokyo")
        with site_time.active():
            assert timezone.localdate() == datetime.date(2027, 4, 1)
            assert timezone.localtime().hour == 12
        # Outside the block the previous (server) zone is back.
        assert timezone.localdate() == datetime.date(2027, 3, 31)


@pytest.mark.django_db
def test_each_request_runs_in_the_community_zone(board):
    set_zone(board, "Asia/Tokyo")
    seen = []

    def view(request):
        from django.http import HttpResponse

        seen.append(timezone.localdate())
        return HttpResponse("ok")

    with time_machine.travel(NEAR_MIDNIGHT_UTC, tick=False):
        CommunityTimeZoneMiddleware(view)(RequestFactory().get("/"))
    assert seen == [datetime.date(2027, 4, 1)]
    assert timezone.get_current_timezone_name() == settings.TIME_ZONE  # not left active


@pytest.mark.django_db
def test_background_jobs_use_the_community_zone(board, monkeypatch):
    """The monthly posting job asks which month it is: near midnight UTC on
    1 April that is March for New York and April for Tokyo."""
    from ledger import tasks

    community.set_rule(key="dues.auto_post", value="true", citation="t", actor=board)
    seen = []
    monkeypatch.setattr(
        tasks, "post_monthly_assessments", lambda **kw: seen.append((kw["year"], kw["month"])) or 0
    )
    with time_machine.travel(NEAR_MIDNIGHT_UTC, tick=False):
        tasks.monthly_assessments(0)
        set_zone(board, "Asia/Tokyo")
        tasks.monthly_assessments(0)
    assert seen == [(2027, 3), (2027, 4)]
    # Every job is wrapped, not just that one.
    assert hasattr(tasks.late_fees.func, "__wrapped__")


@pytest.mark.django_db
def test_management_commands_use_the_community_zone(board):
    set_zone(board, "Asia/Tokyo")
    seen = []

    class Probe(BaseCommand):
        def handle(self, *args, **options):
            seen.append(timezone.get_current_timezone_name())

    call_command(Probe())
    assert seen == ["Asia/Tokyo"]
    assert timezone.get_current_timezone_name() == settings.TIME_ZONE


@pytest.mark.django_db
def test_changing_the_zone_is_audited_and_validated(board):
    set_zone(board, "America/Chicago")
    event = AuditEvent.objects.get(action="community.time_zone_changed")
    assert event.metadata == {"from": "America/New_York", "to": "America/Chicago"}
    assert site_time.name() == "America/Chicago"
    set_zone(board, "America/Chicago")  # unchanged: no second event
    assert AuditEvent.objects.filter(action="community.time_zone_changed").count() == 1
    with pytest.raises(community.CommunityError):
        set_zone(board, "Mars/Olympus_Mons")
    form = community_forms.ProfileForm(
        {"legal_name": "X", "fiscal_year_start_month": 1, "time_zone": "Nowhere/Land"}
    )
    assert not form.is_valid() and "time_zone" in form.errors


@pytest.mark.django_db
def test_the_page_offers_a_searchable_list_and_warns_after_a_change(client, board):
    client.force_login(board)
    page = client.get(reverse("community_settings")).content.decode()
    assert '<datalist id="time_zone-zones">' in page and "America/Denver" in page
    assert 'value="America/New_York"' in page
    data = {
        "legal_name": "Oak Creek Farms HOA",
        "fiscal_year_start_month": 1,
        "time_zone": "America/Los_Angeles",
    }
    response = client.post(reverse("community_profile_save"), data, follow=True)
    text = response.content.decode()
    assert "The time zone changed from America/New_York to America/Los_Angeles" in text
    assert "3 hours earlier" in text and "Scheduled jobs" in text


def test_regression_reports_fall_back_to_the_community_zone(monkeypatch):
    import importlib.util
    import sys

    root = Path(__file__).resolve().parents[2] / "regression"
    sys.path.insert(0, str(root))
    try:
        spec = importlib.util.spec_from_file_location("regression_run_tz", root / "run.py")
        run = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(run)
    finally:
        sys.path.remove(str(root))

    class Done:
        stdout = "noise\nTZ=Europe/Paris\n"

    monkeypatch.delenv("REPORT_TZ", raising=False)
    monkeypatch.setattr(run.subprocess, "run", lambda *a, **k: Done())
    assert run.report_tz() == "Europe/Paris"
    monkeypatch.setenv("REPORT_TZ", "Asia/Tokyo")
    assert run.report_tz() == "Asia/Tokyo"  # the environment wins
    monkeypatch.delenv("REPORT_TZ")
    Done.stdout = "no zone printed"
    assert run.report_tz() == run.standard.profile().get("report_tz", "UTC")


def test_no_product_code_reads_the_servers_zone_directly():
    """Everything shows the community's zone (D124): only community/site_time.py
    and the settings may name settings.TIME_ZONE."""
    offenders = []
    for path in Path(".").rglob("*.py"):
        text = str(path)
        if any(s in "/" + text for s in SKIP) or text in (
            "community/site_time.py",
            "core/tests/test_local_dates.py",
        ):
            continue
        if "core/settings/" in text:
            continue
        for n, line in enumerate(path.read_text().splitlines(), 1):
            if "settings.TIME_ZONE" in line:
                offenders.append(f"{text}:{n}: {line.strip()}")
    assert not offenders, "Use community.site_time.name():\n" + "\n".join(offenders)
