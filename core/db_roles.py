"""Runtime database role grants (decision Q8).

Two Postgres roles:

* the *owner* role runs migrations and owns every table;
* the *app* role (``DB_APP_ROLE``) is what web and worker connect as.

After every ``migrate`` we grant the app role ordinary DML on all tables and
sequences, then revoke UPDATE/DELETE/TRUNCATE on tables registered as
append-only. Because this runs on ``post_migrate`` it covers tables created by
any app, including third-party ones, and it is idempotent.

If ``DB_APP_ROLE`` is empty (e.g. a throwaway single-role database) this is a
no-op; production settings refuse to start without it.
"""

from __future__ import annotations

import logging

from django.conf import settings
from django.db import connections
from psycopg import sql

logger = logging.getLogger(__name__)

# Tables whose rows may only be inserted and read by the app role.
# Concrete AppendOnlyModel subclasses are found automatically; this set is for
# tables without a Django model.
_APPEND_ONLY_TABLES: set[str] = set()


def register_append_only_table(table: str) -> None:
    _APPEND_ONLY_TABLES.add(table)


# Staging tables the app role may insert into, read and delete from, but never
# update: the secret-choice mixing pool (D56). Rows are moved out and deleted.
_INSERT_DELETE_ONLY_TABLES: set[str] = {"governance_pendingsecretchoice"}


def register_insert_delete_only_table(table: str) -> None:
    _INSERT_DELETE_ONLY_TABLES.add(table)


def insert_delete_only_tables() -> frozenset[str]:
    return frozenset(_INSERT_DELETE_ONLY_TABLES)


# Tables the app role may insert into and update (while a record is still a
# draft; a trigger freezes it once final) but never delete from: statement
# imports, final once committed (SEC-005, ledger migration 0031).
_NO_DELETE_TABLES: set[str] = {"ledger_statementimport"}


def no_delete_tables() -> frozenset[str]:
    return frozenset(_NO_DELETE_TABLES)


# Columns only the server's agent (the owner role) writes: the app role may
# update every other column of the table but not these, and may not delete
# the row (a deleted row could be inserted again with a value of web's
# choosing). The agent's public key, which the worker seals the Ubuntu Pro
# token to (0.61.0 review EXP-001; the worker also checks it against the
# agent's own file on the host, core.agent_seal.seal_pinned).
_AGENT_ONLY_COLUMNS: dict[str, frozenset[str]] = {
    "core_updatestatus": frozenset({"agent_public_key"}),
}


def agent_only_columns() -> dict[str, frozenset[str]]:
    return dict(_AGENT_ONLY_COLUMNS)


def append_only_tables() -> frozenset[str]:
    """Every concrete AppendOnlyModel table, plus any registered explicitly."""
    from django.apps import apps
    from simple_history.models import HistoricalChanges

    from core.append_only import AppendOnlyModel

    # django-simple-history tables are append-only by nature: history rows are
    # only ever inserted. Protect them with grants (no trigger needed).
    model_tables = {
        model._meta.db_table
        for model in apps.get_models()
        if issubclass(model, (AppendOnlyModel, HistoricalChanges)) and not model._meta.proxy
    }
    return frozenset(model_tables | _APPEND_ONLY_TABLES)


def apply_runtime_grants(using: str = "default") -> bool:
    role = settings.DB_APP_ROLE
    connection = connections[using]
    if not role or connection.vendor != "postgresql":
        return False
    role_id = sql.Identifier(role)
    statements = [
        sql.SQL("GRANT USAGE ON SCHEMA public TO {}").format(role_id),
        sql.SQL("GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA public TO {}").format(
            role_id
        ),
        sql.SQL("GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA public TO {}").format(role_id),
        sql.SQL("REVOKE TRUNCATE ON ALL TABLES IN SCHEMA public FROM {}").format(role_id),
    ]
    protected = append_only_tables()
    for table in sorted(protected):
        statements.append(
            sql.SQL("REVOKE UPDATE, DELETE, TRUNCATE ON TABLE {} FROM {}").format(
                sql.Identifier(table), role_id
            )
        )
    staging = insert_delete_only_tables() - protected
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT tablename FROM pg_tables WHERE schemaname = current_schema()"
            " AND tablename = ANY(%s)",
            [sorted(staging)],
        )
        existing = {row[0] for row in cursor.fetchall()}
    for table in sorted(staging & existing):
        statements.append(
            sql.SQL("REVOKE UPDATE, TRUNCATE ON TABLE {} FROM {}").format(
                sql.Identifier(table), role_id
            )
        )
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT tablename FROM pg_tables WHERE schemaname = current_schema()"
            " AND tablename = ANY(%s)",
            [sorted(no_delete_tables() - protected)],
        )
        keep = {row[0] for row in cursor.fetchall()}
    for table in sorted(keep):
        statements.append(
            sql.SQL("REVOKE DELETE, TRUNCATE ON TABLE {} FROM {}").format(
                sql.Identifier(table), role_id
            )
        )
    for table, kept in sorted(_AGENT_ONLY_COLUMNS.items()):
        with connection.cursor() as cursor:
            cursor.execute(
                "SELECT column_name FROM information_schema.columns"
                " WHERE table_schema = current_schema() AND table_name = %s"
                " ORDER BY ordinal_position",
                [table],
            )
            columns = [row[0] for row in cursor.fetchall()]
        if not columns:
            continue
        # A table-wide REVOKE also takes back every column grant; then UPDATE
        # on each other column only.
        statements.append(
            sql.SQL("REVOKE UPDATE, DELETE, TRUNCATE ON TABLE {} FROM {}").format(
                sql.Identifier(table), role_id
            )
        )
        others = [c for c in columns if c not in kept]
        if others:
            statements.append(
                sql.SQL("GRANT UPDATE ({}) ON TABLE {} TO {}").format(
                    sql.SQL(", ").join(sql.Identifier(c) for c in others),
                    sql.Identifier(table),
                    role_id,
                )
            )
    # One transaction (CodeRabbit sweep): an interrupted run never leaves
    # the broad GRANT in place without the append-only REVOKEs after it.
    from django.db import transaction

    with transaction.atomic(using=using), connection.cursor() as cursor:
        for statement in statements:
            cursor.execute(statement.as_string(cursor.connection))
    logger.info(
        "db.runtime_grants_applied",
        extra={"append_only_tables": len(protected)},
    )
    return True


def apply_runtime_grants_on_migrate(sender, using: str = "default", **kwargs) -> None:
    # post_migrate fires once per app; only act once per migrate run.
    if sender.name != "core":
        return
    apply_runtime_grants(using=using)
