"""One migrated test database per run, copied for each pytest-xdist worker (D160).

Without this every worker runs the whole `migrate` on its own database, which
on a 14-core machine is fourteen migrations at once. Here the first worker to
arrive migrates a template database (`test_<name>_template`) once per run and
every worker, the first included, gets its own copy with Postgres's
`CREATE DATABASE test_<name>_gw<N> TEMPLATE test_<name>_template`.

A copy is the migrated database byte for byte: the tables, the runtime-role
grants and the append-only triggers the migrations made are in it (the
grant and trigger tests run on these copies, e.g. core/tests/test_append_only.py).
Nothing those migrations set lives outside the database (no `ON DATABASE`
grant, no `ALTER DATABASE`), so nothing is lost in the copy.

The workers take turns through a Postgres advisory lock (held on a connection
to the server's maintenance database, so every worker of every machine using
that server sees it); the template is marked with the run's id (xdist's
`testrunuid`, as the database comment) only once it is complete, so a later
run, or a run that stopped half-way, never uses a stale or half-built one.
`HOA_TEST_DB_TEMPLATE=0` turns this off (each worker migrates its own).
"""

from __future__ import annotations

import hashlib
import os

from django.conf import settings
from django.db import connections

ALIAS = "default"


def wanted(config, aliases, use_migrations: bool, keepdb: bool) -> bool:
    """Only for xdist workers on PostgreSQL with the one database, migrated."""
    if os.environ.get("HOA_TEST_DB_TEMPLATE", "1").strip() == "0":
        return False
    if getattr(config, "workerinput", None) is None or keepdb or not use_migrations:
        return False
    if set(aliases) - {ALIAS}:
        return False
    return connections[ALIAS].vendor == "postgresql"


def template_name(test_name: str, worker: str) -> str:
    """test_hoa_gw3 -> test_hoa_template (the worker suffix pytest-django added)."""
    suffix = f"_{worker}"
    base = test_name[: -len(suffix)] if test_name.endswith(suffix) else test_name
    return f"{base}_template"


def lock_key(name: str) -> int:
    """A stable signed 64-bit advisory-lock key for the template's name."""
    digest = hashlib.sha256(f"hoa-test-template:{name}".encode()).digest()
    return int.from_bytes(digest[:8], "big", signed=True)


def setup(config, verbosity: int, serialize: bool) -> str:
    """Make this worker's database from the run's template; return the name
    the database had before (for teardown)."""
    connection = connections[ALIAS]
    creation = connection.creation
    run_id = config.workerinput["testrunuid"]
    worker = config.workerinput["workerid"]
    old_name = connection.settings_dict["NAME"]
    own = creation._get_test_db_name()
    template = template_name(own, worker)
    quote = connection.ops.quote_name

    with creation._nodb_cursor() as lock:
        lock.execute("SELECT pg_advisory_lock(%s)", [lock_key(template)])
        try:
            lock.execute(
                "SELECT shobj_description(oid, 'pg_database') FROM pg_database WHERE datname = %s",
                [template],
            )
            row = lock.fetchone()
            if not row or row[0] != run_id:
                _build_template(connection, template, run_id, verbosity)
            connection.close()
            if verbosity >= 1:
                creation.log(f"Copying test database {template} to {own}...")
            lock.execute(f"DROP DATABASE IF EXISTS {quote(own)}")
            lock.execute(f"CREATE DATABASE {quote(own)} WITH TEMPLATE {quote(template)}")
        finally:
            lock.execute("SELECT pg_advisory_unlock(%s)", [lock_key(template)])

    connection.close()
    settings.DATABASES[ALIAS]["NAME"] = own
    connection.settings_dict["NAME"] = own
    connection.ensure_connection()
    if serialize:
        connection._test_serialized_contents = creation.serialize_db_to_string()
    return old_name


def _build_template(connection, template: str, run_id: str, verbosity: int) -> None:
    """Migrate the template with Django's own test-database creation, then mark it."""
    test_settings = connection.settings_dict["TEST"]
    own_test_name = test_settings.get("NAME")
    test_settings["NAME"] = template
    try:
        connection.creation.create_test_db(
            verbosity=verbosity, autoclobber=True, serialize=False, keepdb=False
        )
    finally:
        test_settings["NAME"] = own_test_name
    connection.close()
    with connection.creation._nodb_cursor() as cursor:
        cursor.execute(
            f"COMMENT ON DATABASE {connection.ops.quote_name(template)} IS %s",
            [run_id],
        )


def teardown(old_name: str, verbosity: int) -> None:
    """Drop this worker's copy (the template stays until the next run replaces it)."""
    connections[ALIAS].creation.destroy_test_db(old_name, verbosity=verbosity, keepdb=False)
