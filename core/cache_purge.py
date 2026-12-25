"""Deleting the shared cache's expired rows (catch-up #325, release 0.145 stand-in SIR-512).

The cache is Django's database cache (``CACHES["default"]``, table ``hoa_cache``). Django
removes an expired row only when it is read again or a cull runs, and a cull runs only past
``MAX_ENTRIES`` (a million), so rows nobody reads again would stay. The nightly task
``core.tasks.purge_expired_cache`` deletes them; a live entry is never touched."""

from __future__ import annotations

from django.conf import settings
from django.db import connection
from django.utils import timezone


def purge(now=None) -> int:
    """Delete the cache rows already expired; how many went."""
    config = settings.CACHES["default"]
    if not config["BACKEND"].endswith("DatabaseCache"):
        return 0
    table = connection.ops.quote_name(config["LOCATION"])
    sql = f"DELETE FROM {table} WHERE expires < %s"  # noqa: S608  # nosec B608 - settings' table
    with connection.cursor() as cursor:
        cursor.execute(sql, [now or timezone.now()])
        return cursor.rowcount
