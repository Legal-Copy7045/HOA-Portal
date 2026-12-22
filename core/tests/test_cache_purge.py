"""Catch-up #325 (release 0.145 stand-in SIR-512): the nightly task deletes the shared
cache's expired rows and leaves live ones."""

from __future__ import annotations

import datetime

import pytest
from django.core.cache import cache
from django.db import connection
from django.utils import timezone

from core import cache_purge
from core.tasks import purge_expired_cache

pytestmark = pytest.mark.django_db


def _keys() -> int:
    with connection.cursor() as cursor:
        cursor.execute("SELECT count(*) FROM hoa_cache")
        return cursor.fetchone()[0]


def test_expired_rows_go_and_live_ones_stay():
    cache.clear()
    cache.set("catchup325-live", 1, timeout=3600)
    cache.set("catchup325-old", 1, timeout=60)
    assert _keys() == 2
    later = timezone.now() + datetime.timedelta(minutes=5)
    assert cache_purge.purge(now=later) == 1
    assert _keys() == 1 and cache.get("catchup325-live") == 1


def test_the_nightly_task_runs_it():
    cache.clear()
    cache.set("catchup325-gone", 1, timeout=1)
    with connection.cursor() as cursor:
        cursor.execute(
            "UPDATE hoa_cache SET expires = %s", [timezone.now() - datetime.timedelta(days=1)]
        )
    assert purge_expired_cache(timestamp=0) == 1
    assert _keys() == 0
