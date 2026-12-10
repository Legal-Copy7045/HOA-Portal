"""A test that resets id sequences leaves them where it found them (0.89.0).

Found by the shuffled run (seed 186407): a keep_config import into an emptied
table set its sequence to 1, the rollback brought the rows back but not the
sequence, and later tests failed on ``arc_arcprojecttype_pkey`` and
``ledger_glcategory_pkey``. See core/tests/sequences.py.
"""

import pytest
from django.core.management.color import no_style
from django.db import connection, transaction
from psycopg import sql

from arc.models import ArcProjectType
from core.tests import sequences

pytestmark = pytest.mark.django_db


def _position(model):
    with connection.cursor() as cursor:
        cursor.execute("SELECT pg_get_serial_sequence(%s, 'id')", [model._meta.db_table])
        schema, _, name = cursor.fetchone()[0].rpartition(".")
        query = sql.SQL("SELECT last_value, is_called FROM {}").format(
            sql.Identifier(schema.strip('"'), name.strip('"'))
        )
        cursor.execute(query.as_string(cursor.connection))
        return cursor.fetchone()


def _reset(model):
    with connection.cursor() as cursor:
        for statement in connection.ops.sequence_reset_sql(no_style(), [model]):
            cursor.execute(statement)


def test_the_conftest_wraps_the_sequence_reset():
    from django.db.backends.postgresql.operations import DatabaseOperations

    assert hasattr(DatabaseOperations.sequence_reset_sql, "__wrapped__")


def test_a_reset_into_an_emptied_table_is_put_back():
    ArcProjectType.objects.create(name="Sequence probe")  # the sequence is in use
    before = _position(ArcProjectType)
    ArcProjectType.objects.all().delete()
    _reset(ArcProjectType)
    assert _position(ArcProjectType) != before  # rewound, and setval is never rolled back
    assert sequences.pending()

    moved = sequences.restore()

    assert any("arc_arcprojecttype" in name for name in moved)
    assert _position(ArcProjectType) == before
    assert not sequences.pending()


def test_after_the_put_back_a_new_row_does_not_collide_with_the_seeded_ones():
    seeded = list(ArcProjectType.objects.values_list("pk", flat=True))
    assert seeded, "the data migration seeds the project types"
    with transaction.atomic():
        ArcProjectType.objects.all().delete()
        _reset(ArcProjectType)  # sequence back to 1
        transaction.set_rollback(True)
    sequences.restore()

    made = ArcProjectType.objects.create(name="After the put back")

    assert made.pk not in seeded


def test_nothing_is_noted_when_no_test_resets_a_sequence():
    ArcProjectType.objects.create(name="Ordinary insert")

    assert not sequences.pending()
