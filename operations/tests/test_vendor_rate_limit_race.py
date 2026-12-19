"""The vendor form's rate limit counts every hit, even from parallel requests
(whole-codebase review 2026-12-18 L-2). Real concurrent transactions, so these commit."""

import threading

import pytest
from django.core.cache import cache
from django.db import connection

from operations import onboarding_views

CONCURRENT = pytest.mark.django_db(transaction=True, serialized_rollback=True)
HITS = 12


@pytest.fixture(scope="module", autouse=True)
def _allow_flush(django_db_setup, django_db_blocker):
    # Committing tests are emptied with TRUNCATE, which the append-only triggers refuse.
    with django_db_blocker.unblock(), connection.cursor() as cursor:
        cursor.execute(
            "SELECT DISTINCT c.relname FROM pg_trigger t JOIN pg_class c ON c.oid = t.tgrelid "
            "JOIN pg_namespace n ON n.oid = c.relnamespace "
            "WHERE NOT t.tgisinternal AND n.nspname = current_schema()"
        )
        tables = [row[0] for row in cursor.fetchall()]
        for table in tables:
            cursor.execute(f'ALTER TABLE "{table}" DISABLE TRIGGER USER')  # nosec B608
    yield
    with django_db_blocker.unblock(), connection.cursor() as cursor:
        for table in tables:
            cursor.execute(f'ALTER TABLE "{table}" ENABLE TRIGGER USER')  # nosec B608


@CONCURRENT
def test_parallel_hits_are_all_counted():
    key = "race-check-address"
    bucket = onboarding_views._bucket("open_ip", key)
    cache.delete(bucket)
    barrier = threading.Barrier(HITS)
    errors = []

    def hit():
        try:
            barrier.wait()
            onboarding_views.limited("open_ip", key)
        except Exception as exc:  # pragma: no cover - reported below
            errors.append(exc)
        finally:
            connection.close()

    threads = [threading.Thread(target=hit) for _ in range(HITS)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert not errors
    assert cache.get(bucket)["n"] == HITS  # core.rate_limit keeps {"n", "until"}


@CONCURRENT
def test_the_limit_still_trips_after_its_count():
    key = "limit-check-address"
    cache.delete(onboarding_views._bucket("open_token", key))
    limit = onboarding_views.LIMITS["open_token"]
    results = [onboarding_views.limited("open_token", key) for _ in range(limit + 1)]
    assert results[:limit] == [False] * limit
    assert results[limit] is True
