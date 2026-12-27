"""Scheduled jobs follow the community's time zone (0.48.0, D125,
core/schedule.py): "nightly at 02:30" means 02:30 where the homes are."""

from __future__ import annotations

import datetime
import re
import zoneinfo

import croniter
import pytest
from procrastinate.contrib.django import app

from community import site_time
from core import schedule
from core.tests.test_local_dates import set_zone

FIXED_HOUR = re.compile(r"^\S+ \d+ ")


@pytest.fixture(autouse=True)
def _back_to_the_default():
    yield
    site_time.reset()
    schedule.apply_zone(site_time.server_default())


def test_every_job_at_a_clock_time_is_read_in_the_community_zone():
    fixed = [
        key for key, pt in app.periodic_registry.periodic_tasks.items() if FIXED_HOUR.match(pt.cron)
    ]
    assert fixed, "no daily jobs found"
    assert set(fixed) <= set(schedule.LOCAL), set(fixed) - set(schedule.LOCAL)
    # Every few minutes or hourly: the zone does not matter.
    for key, pt in app.periodic_registry.periodic_tasks.items():
        if key not in schedule.LOCAL:
            assert not FIXED_HOUR.match(pt.cron), key


def test_the_cron_hour_is_the_communitys_hour():
    key = ("ledger.tasks.monthly_assessments_check", "")
    for zone in ("America/New_York", "Asia/Tokyo", "America/Los_Angeles"):
        schedule.apply_zone(zone)
        pt = app.periodic_registry.periodic_tasks[key]
        assert pt.tzinfo == zoneinfo.ZoneInfo(zone)
        start = datetime.datetime(2027, 3, 1, tzinfo=datetime.UTC).astimezone(pt.tzinfo)
        nxt = croniter.croniter(pt.cron, start).get_next(datetime.datetime)
        assert (nxt.hour, nxt.minute) == (7, 15)  # 07:15 community time, whatever the zone
    assert schedule.apply_zone("America/Los_Angeles") == 0  # nothing left to change


@pytest.mark.django_db
def test_a_saved_zone_reaches_the_scheduler_with_the_heartbeat():
    from community.tests.factories import make_member
    from core.tasks import worker_heartbeat

    set_zone(make_member(board=True), "Asia/Tokyo")
    worker_heartbeat.func(0)
    rows = {(r["task"], r["periodic_id"]): r for r in schedule.schedule()}
    assert rows[("ledger.tasks.late_fees", "")]["zone"] == "Asia/Tokyo"
    assert rows[("core.tasks.worker_heartbeat", "")]["zone"] == "UTC"


def test_the_simulation_fires_daily_jobs_at_community_time():
    from regression.simulation.clock import Cron

    times = Cron("30 2 * * *", tz="America/New_York").fire_times(datetime.date(2027, 1, 15))
    assert [t.hour for t in times] == [7]  # 02:30 EST is 07:30 UTC
    summer = Cron("30 2 * * *", tz="America/New_York").fire_times(datetime.date(2027, 7, 15))
    assert [(t.hour, t.minute) for t in summer] == [(6, 30)]
    assert [t.hour for t in Cron("30 2 * * *").fire_times(datetime.date(2027, 1, 15))] == [2]
