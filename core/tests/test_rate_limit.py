"""One fixed-window rate limiter (catch-up #295, 0.142 release review SEC-002 and BUG-006):
an hour's limit lasts the hour from the first hit, whatever the database cache's 5-minute
default timeout, and hits never stretch the window."""

from __future__ import annotations

import datetime

import pytest
import time_machine
from django.core.cache import cache

from core import rate_limit

pytestmark = pytest.mark.django_db

START = datetime.datetime(2026, 12, 19, 15, 0, tzinfo=datetime.UTC)


@pytest.fixture(autouse=True)
def _clean():
    cache.delete("t:bucket")
    yield
    cache.delete("t:bucket")


def test_an_hours_limit_holds_past_the_caches_five_minute_default():
    with time_machine.travel(START, tick=False) as clock:
        for _ in range(3):
            rate_limit.hit("t:bucket")
        clock.shift(datetime.timedelta(minutes=10))  # incr used to reset it after 5 minutes
        assert rate_limit.hit("t:bucket") == 4
        clock.shift(datetime.timedelta(minutes=45))
        assert rate_limit.over("t:bucket", 4)  # the 5th hit in the same hour


def test_hits_never_stretch_the_window():
    with time_machine.travel(START, tick=False) as clock:
        rate_limit.hit("t:bucket")
        for _ in range(11):  # a hit every 5 minutes for most of the hour
            clock.shift(datetime.timedelta(minutes=5))
            rate_limit.hit("t:bucket")
        clock.shift(datetime.timedelta(minutes=5, seconds=2))
        # The hour from the first hit has ended: a new window starts at 1.
        assert rate_limit.hit("t:bucket") == 1


def test_a_shorter_window_and_a_bad_stored_value_start_afresh():
    with time_machine.travel(START, tick=False) as clock:
        assert rate_limit.hit("t:bucket", window=600) == 1
        clock.shift(datetime.timedelta(seconds=599))
        assert rate_limit.hit("t:bucket", window=600) == 2
        clock.shift(datetime.timedelta(seconds=2))
        assert rate_limit.hit("t:bucket", window=600) == 1
    cache.set("t:bucket", 7, timeout=3600)  # an old plain counter
    assert rate_limit.hit("t:bucket") == 1


def test_no_per_hour_limit_counts_with_cache_incr_any_more():
    from pathlib import Path

    root = Path(__file__).resolve().parents[2]
    found = [
        str(path.relative_to(root))
        for app in ("accounts", "community", "core", "documents", "governance", "operations")
        for path in (root / app).rglob("*.py")
        if "/tests/" not in str(path)
        and path.name != "rate_limit.py"
        and "cache.incr(" in path.read_text(encoding="utf-8")
    ]
    assert found == []


def test_a_visitor_filling_the_cache_never_wipes_a_live_counter():
    """Release 0.145 security review BUG-001 / SEC-001: with Django's default 300 entries,
    a third of the keys were culled once passed, so 300 failed sign-ins wiped every lockout
    and limit. Live counters (axes, allauth, core.rate_limit) now outlast that."""
    from django.conf import settings

    assert settings.CACHES["default"]["OPTIONS"]["MAX_ENTRIES"] >= 100_000
    rate_limit.hit("t:bucket")
    # The fillers sort after the bucket, so a cull at the old 300 would take the bucket
    # (review SIR-513).
    keys = [f"zz-filler-{i}" for i in range(320)]
    try:
        for key in keys:
            cache.set(key, 1, 300)
        assert rate_limit.over("t:bucket", 1, window=3600)
    finally:
        cache.delete_many(keys)
