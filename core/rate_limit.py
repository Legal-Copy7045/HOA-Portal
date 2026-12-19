"""One fixed-window rate limiter for every "N an hour" limit (catch-up #295, 0.142 release
review SEC-002 and BUG-006).

The cache is the database cache. Its ``incr`` reads then writes, and stores the new count
with the cache's default timeout (5 minutes), so the "per hour" limits counted with
``cache.add`` + ``cache.incr`` reset every 5 minutes; the two that fixed that with
``cache.touch(bucket, 3600)`` on every hit kept the window open for as long as hits kept
coming. Here each bucket holds its count and the moment its window ends, set once when the
window starts and never moved; the bucket is counted under a transaction-scoped advisory lock,
one request at a time.
"""

from __future__ import annotations

import time

from django.core.cache import cache
from django.db import connection, transaction

LOCK = 7_310_030  # pg_advisory_xact_lock namespace for rate-limit buckets


def hit(bucket: str, *, window: int = 3600) -> int:
    """Count one hit in ``bucket``'s current window (``window`` seconds from its first hit)
    and return the count so far in that window."""
    with transaction.atomic():
        with connection.cursor() as cursor:
            cursor.execute("SELECT pg_advisory_xact_lock(%s, hashtext(%s))", [LOCK, bucket])
        now = time.time()
        held = cache.get(bucket)
        if (
            isinstance(held, dict)
            and isinstance(held.get("n"), int)
            and isinstance(held.get("until"), int | float)
            and held["until"] > now
        ):
            count, until = held["n"] + 1, held["until"]
        else:
            count, until = 1, now + window
        cache.set(bucket, {"n": count, "until": until}, timeout=max(1, int(until - now) + 1))
    return count


def over(bucket: str, limit: int, *, window: int = 3600) -> bool:
    """Count one hit; True once the window holds more than ``limit``."""
    return hit(bucket, window=window) > limit
