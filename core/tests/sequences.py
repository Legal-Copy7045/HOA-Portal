"""Id sequences a test moved are put back at its end (0.89.0, shuffled order).

``core.keep_config.import_data`` and ``accounts.keep_logins.import_data`` end
with Django's ``sequence_reset_sql`` so new rows continue after the kept ids.
Postgres never rolls back ``setval``: a test that imports into an emptied table
leaves that table's sequence at 1 after its transaction rolls the rows back,
and the next test on the worker that inserts there fails on the primary key
(``arc_arcprojecttype_pkey``, ``ledger_glcategory_pkey``, seen under
``--shuffle-seed 186407``). In file order a later import happened to move the
sequence up again, so the leak stayed hidden.

The root conftest wraps ``sequence_reset_sql`` once per process: the first call
in a test notes every sequence's position on that connection, and the
teardown hook puts back the ones that moved. Production code is unchanged.
"""

from __future__ import annotations

_noted: dict[str, dict[str, int | None]] = {}  # alias -> {sequence: last_value}
_installed = False


def _positions(connection) -> dict[str, int | None]:
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT quote_ident(schemaname) || '.' || quote_ident(sequencename), last_value"
            " FROM pg_sequences"
        )
        return dict(cursor.fetchall())


def note(connection) -> None:
    """Remember where every sequence stands, once per test and connection."""
    if connection.vendor != "postgresql" or connection.alias in _noted:
        return
    _noted[connection.alias] = _positions(connection)


def install() -> None:
    """Wrap Postgres's ``sequence_reset_sql`` so a reset is noted before it runs."""
    global _installed
    if _installed:
        return
    from django.db.backends.postgresql.operations import DatabaseOperations

    original = DatabaseOperations.sequence_reset_sql

    def sequence_reset_sql(self, style, model_list):
        note(self.connection)
        return original(self, style, model_list)

    sequence_reset_sql.__wrapped__ = original
    DatabaseOperations.sequence_reset_sql = sequence_reset_sql
    _installed = True


def pending() -> bool:
    return bool(_noted)


def restore() -> list[str]:
    """Put back every sequence that moved since it was noted; return their names."""
    from django.db import connections

    moved: list[str] = []
    try:
        for alias, before in _noted.items():
            connection = connections[alias]
            now = _positions(connection)
            with connection.cursor() as cursor:
                for name, value in before.items():
                    if name not in now or now[name] == value:
                        continue
                    if value is None:  # never used: back to its first value, unused
                        cursor.execute(
                            "SELECT setval(%s, (SELECT start_value FROM pg_sequences"
                            " WHERE quote_ident(schemaname) || '.' || quote_ident(sequencename)"
                            " = %s), false)",
                            [name, name],
                        )
                    else:
                        cursor.execute("SELECT setval(%s, %s, true)", [name, value])
                    moved.append(name)
    finally:
        _noted.clear()
    return moved
