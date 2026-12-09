"""A committed test leaves the rows the data migrations seeded in place (0.86.0 CI fix).

Django's flush at the end of a committed test empties every table. Under
pytest-xdist's ``worksteal`` a worker that ran one can then take other tests
from a busy worker; on CI's shard 1/2 the persona scenarios that read the
Inbox's seeded "Other" tag failed with ``InboxTag.DoesNotExist``. The root
conftest puts the seeded rows back after every committed test
(``core/tests/template_db.py``, ``restore_seeded_rows``)."""

import pytest
from django.core.management import call_command
from django.db import connection

from core.scoping import system_access
from core.tests import seeded_rows

pytestmark = pytest.mark.django_db(transaction=True, serialized_rollback=True)


@pytest.fixture(scope="module", autouse=True)
def _allow_flush(django_db_setup, django_db_blocker):
    """Committed tests are flushed with TRUNCATE, which the append-only
    triggers refuse: switch them off for this module only, as the concurrency
    tests do."""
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


def _other_tag_exists() -> bool:
    from comms.models import InboxTag

    with system_access("test: seeded rows"):
        return InboxTag.objects.filter(name_key="other").exists()


def test_the_seeded_rows_come_back_after_the_flush():
    assert getattr(connection, "_test_serialized_contents", None), (
        "a run with committed tests serializes the migrated database"
    )
    assert _other_tag_exists()
    # What the test's own teardown does.
    call_command("flush", interactive=False, inhibit_post_migrate=True, verbosity=0)
    assert not _other_tag_exists()
    assert seeded_rows.restore_seeded_rows() == 1
    assert _other_tag_exists()
    # Restoring a database that still has its rows changes nothing.
    assert seeded_rows.restore_seeded_rows() == 0


def test_a_new_row_after_the_restore_gets_a_fresh_id():
    """0.89.0: the restored rows keep their ids, so the sequences must move past
    them, or the next row created in a seeded table collides with one."""
    from arc.models import ArcProjectType

    seeded = ArcProjectType.objects.count()
    assert seeded, "the data migration seeds the starter ARC request types"
    call_command("flush", interactive=False, inhibit_post_migrate=True, verbosity=0)
    assert seeded_rows.restore_seeded_rows() == 1
    assert ArcProjectType.objects.count() == seeded
    made = ArcProjectType.objects.create(name="Pergola (fresh id)")
    assert made.pk > max(ArcProjectType.objects.exclude(pk=made.pk).values_list("pk", flat=True))
