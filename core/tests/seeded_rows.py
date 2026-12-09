"""Rows from data migrations after a committed test (0.86.0 CI fix).

A committed test (``django_db(transaction=True)``) ends with Django's flush,
which empties every table, the rows the data migrations seeded included
(the Inbox's tags, the default settings, the rule library...). Django and
pytest-django run such tests last in a process so nothing runs after them,
but under pytest-xdist's ``worksteal`` a worker that ran one can still take
other tests from a busy worker, and those then find the seeded rows gone
(``InboxTag.DoesNotExist`` in the persona scenarios on CI's shard 1/2).
The root conftest's ``pytest_runtest_teardown`` puts the rows back after every
committed test from the copy serialized when the worker's database was made
(``template_db.setup`` or Django's own set-up), so whatever runs next sees a
freshly migrated database in any order. Kept out of ``template_db.py``, whose
text is part of the template's fingerprint.
"""

from django.db import connections


def committed(item) -> bool:
    """True for a test whose database is committed and flushed at its end."""
    marker = item.get_closest_marker("django_db")
    if marker is not None:
        from pytest_django.fixtures import validate_django_db

        transaction, reset_sequences, *_ = validate_django_db(marker)
        if transaction or reset_sequences:
            return True
    names = getattr(item, "fixturenames", ())
    return any(
        name in names for name in ("transactional_db", "live_server", "django_db_reset_sequences")
    )


def restore_seeded_rows() -> int:
    """Put the migrated database's rows back on every connection that has a
    serialized copy and was emptied; return how many databases were restored.
    A database that still has its rows (the flush did not run) is left alone."""
    from django.contrib.contenttypes.models import ContentType

    restored = 0
    for conn in connections.all(initialized_only=True):
        data = getattr(conn, "_test_serialized_contents", None)
        if not data:
            continue
        if ContentType.objects.using(conn.alias).exists():
            continue  # not flushed: nothing to put back
        conn.creation.deserialize_db_from_string(data)
        _reset_sequences(conn)
        restored += 1
    return restored


def _reset_sequences(conn) -> None:
    """The flush restarts every id sequence and the restored rows keep their own
    ids, so move each sequence past them; otherwise the next row a test creates
    in a seeded table (ARC request types, Inbox tags...) collides with a restored
    one (0.89.0: ``duplicate key`` on ``arc_arcprojecttype`` in whatever test
    ran next on that worker)."""
    from django.apps import apps
    from django.core.management.color import no_style

    # The unwrapped original (core/tests/sequences.py wraps it to note positions a
    # test moved): this reset is the put-back itself and must not be undone by
    # sequences.restore() in the same teardown.
    reset = getattr(type(conn.ops).sequence_reset_sql, "__wrapped__", None)
    models = apps.get_models(include_auto_created=True)
    if reset is not None:
        statements = reset(conn.ops, no_style(), models)
    else:
        statements = conn.ops.sequence_reset_sql(no_style(), models)
    if statements:
        with conn.cursor() as cursor:
            for sql in statements:
                cursor.execute(sql)
