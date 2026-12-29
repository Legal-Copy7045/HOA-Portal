"""Tests stay on one day when a run crosses midnight (0.120.1, core/tests/clock.py).

0.115.0's first CI run failed at 05:00 UTC (midnight in the community) on a test
that straddled midnight, the persona world built before midnight and read after,
and the demo seed crossing midnight. Each case is replayed here on a chosen clock."""

import datetime
import time
from pathlib import Path

import pytest
import time_machine
from django.utils import timezone

from community.tests.factories import days_ago
from core.tests import clock

ROOT = Path(__file__).resolve().parents[2]
ZONE = timezone.get_default_timezone()


def _local(day: datetime.date, hour: int, minute: int, second: float = 0):
    whole = int(second)
    return datetime.datetime.combine(
        day,
        datetime.time(hour, minute, whole, int((second - whole) * 1_000_000)),
        tzinfo=ZONE,
    )


DAY = datetime.date(2026, 12, 15)


def test_a_test_begun_just_before_midnight_reads_one_day_throughout():
    # The co-owner test: days_ago(10) before and after midnight gave two days.
    with time_machine.travel(_local(DAY, 23, 59, 59.95), tick=True), clock.one_day():
        first = days_ago(10)
        time.sleep(0.1)  # past the real midnight
        assert days_ago(10) == first == DAY - datetime.timedelta(days=10)
        assert timezone.localtime() >= _local(DAY, 23, 30)
        assert timezone.localtime() < _local(DAY, 23, 31)


def test_earlier_in_the_day_the_clock_is_left_alone():
    with time_machine.travel(_local(DAY, 23, 29, 50), tick=False), clock.one_day():
        assert timezone.localtime() == _local(DAY, 23, 29, 50)
    with time_machine.travel(_local(DAY, 0, 0, 1), tick=False), clock.one_day():
        assert timezone.localtime() == _local(DAY, 0, 0, 1)


def test_the_last_stretch_is_longer_than_a_seed_or_a_world_takes():
    assert datetime.timedelta(minutes=30) <= clock.LAST_STRETCH


def test_a_world_built_before_midnight_is_read_on_its_own_day_after_it():
    # The persona world: the sale "30 days ago" was a day earlier after midnight.
    with time_machine.travel(_local(DAY, 23, 40), tick=False):
        ready = clock.ready()
    with time_machine.travel(_local(DAY + datetime.timedelta(days=1), 0, 20), tick=True):
        with clock.at(ready):
            assert timezone.localdate() == DAY
            assert ready <= timezone.localtime() < ready + datetime.timedelta(minutes=1)
        assert timezone.localdate() == DAY + datetime.timedelta(days=1)


def test_on_the_worlds_own_day_the_clock_is_left_alone():
    with time_machine.travel(_local(DAY, 9, 0), tick=False):
        ready = clock.ready()
    with time_machine.travel(_local(DAY, 15, 0), tick=False), clock.at(ready):
        assert timezone.localtime() == _local(DAY, 15, 0)
    with time_machine.travel(_local(DAY, 15, 0), tick=False), clock.at(None):
        assert timezone.localtime() == _local(DAY, 15, 0)


def test_a_test_in_the_last_half_hour_never_runs_before_its_world_was_ready():
    """Catch-up #447: the world was built from 11:30 PM to 11:34 PM of a held clock;
    the next test's clock is put back to 11:30 PM, before the world's rows."""
    with time_machine.travel(_local(DAY, 23, 34), tick=False):
        ready = clock.ready()
    with (
        time_machine.travel(_local(DAY, 23, 52), tick=False),
        clock.one_day(),
        clock.at(ready),
    ):
        assert ready <= timezone.localtime() < ready + datetime.timedelta(minutes=1)


def test_the_root_conftest_keeps_every_test_on_one_day():
    text = (ROOT / "conftest.py").read_text(encoding="utf-8")
    fixture = text[text.index("def _clock_on_the_modules_today") :]
    fixture = fixture[: fixture.index("\n@pytest.fixture")]
    assert "clock.one_day()" in fixture


def test_shared_worlds_are_built_on_one_day_and_read_on_it():
    # The persona world and the demo seed's users (module-scoped) hold the clock.
    scenarios = (ROOT / "regression/scenarios/conftest.py").read_text(encoding="utf-8")
    assert "clock.one_day()" in scenarios and "clock.at(_persona_world.ready)" in scenarios
    seeded = (ROOT / "core/tests/seeded_copy.py").read_text(encoding="utf-8")
    assert seeded.count("clock.one_day()") == 2  # both ways of seeding
    for user in ("community/tests/test_demo_coverage.py", "core/tests/test_waiting_strip_sweep.py"):
        text = (ROOT / user).read_text(encoding="utf-8")
        assert "demo_module(" in text and "clock.at(ready)" in text, user
    # Any other module that takes the demo seed holds the clock the same way.
    for path in ROOT.rglob("test_*.py"):
        if ".venv" in path.parts or path.name in ("test_seeded_copy.py", "test_clock.py"):
            continue
        text = path.read_text(encoding="utf-8")
        if "seeded_copy.demo_module(" in text:
            assert "clock.at(" in text, f"{path}: hold the clock at the seed's moment"


@pytest.mark.django_db
def test_the_mail_hold_began_before_any_test_whose_clock_is_put_back(django_db_use_migrations):
    """#598 to #605: near midnight a held message was older than the hold itself. Also in the
    rows put back after a committed test."""
    import json

    from django.db import connection
    from django.utils import timezone
    from django.utils.dateparse import parse_datetime

    from comms.models import MailHold

    if not django_db_use_migrations:
        return  # no migration switched it on
    before = timezone.now() - 2 * clock.LAST_STRETCH
    assert MailHold.get().since < before
    kept = json.loads(getattr(connection, "_test_serialized_contents", None) or "[]")
    for row in (r for r in kept if r["model"] == "comms.mailhold"):
        assert parse_datetime(row["fields"]["since"]) < before
