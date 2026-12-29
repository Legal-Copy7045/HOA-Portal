"""The demo seeded once per run and copied for each module (core/tests/seeded_copy.py,
0.92.1, D-SPEED item G).

The copy must be the seed a module would have made for itself: the same rows in
every table, the same printed summary, every stored file readable. Under xdist
(CI, run.py check) these tests use the run's own seed; run alone (no worker) a
module seeds for itself, which the last test checks too.
"""

from __future__ import annotations

import datetime
import io
import json
import os
import time

import pytest
import time_machine
from django.apps import apps
from django.db import connection, models
from django.utils import timezone

from core.scoping import system_access
from core.tests import seeded_copy, template_db


def _needs_the_template():
    if not seeded_copy.enabled():
        pytest.skip("only where the run's migrated template is in use (pytest -n)")


# --- When a kept seed may be reused -------------------------------------------------------


def test_a_seed_is_reused_only_in_its_run_on_its_day_and_while_fresh(monkeypatch):
    monkeypatch.setattr(template_db, "ACTIVE", {"template": "t", "worker": "gw0", "run": "abc123"})
    monkeypatch.setenv("HOA_TEST_SEED_MAX_AGE", "600")
    now = 10_000.0
    good = seeded_copy._mark("2026-12-11", now - 60)
    assert seeded_copy._usable(good, "2026-12-11", now)
    assert not seeded_copy._usable(good, "2026-12-12", now)  # the date moved on
    assert not seeded_copy._usable(seeded_copy._mark("2026-12-11", now - 601), "2026-12-11", now)
    assert not seeded_copy._usable(seeded_copy._mark("2026-12-11", now + 5), "2026-12-11", now)
    other_run = json.loads(good) | {"run": "zzz"}
    assert not seeded_copy._usable(json.dumps(other_run), "2026-12-11", now)
    old_format = json.loads(good) | {"format": "hoa-test-seed/0"}
    assert not seeded_copy._usable(json.dumps(old_format), "2026-12-11", now)
    for broken in (None, "", "not json", "[]"):
        assert not seeded_copy._usable(broken, "2026-12-11", now)


def test_the_seed_is_off_without_the_template_or_when_switched_off(monkeypatch):
    monkeypatch.setattr(template_db, "ACTIVE", None)
    assert not seeded_copy.enabled()
    monkeypatch.setattr(template_db, "ACTIVE", {"template": "t", "worker": "gw0", "run": ""})
    assert not seeded_copy.enabled()  # no run id: a worker started some other way
    monkeypatch.setattr(template_db, "ACTIVE", {"template": "t", "worker": "gw0", "run": "abc"})
    assert seeded_copy.enabled()
    monkeypatch.setenv("HOA_TEST_SEED_SNAPSHOT", "0")
    assert not seeded_copy.enabled()


def test_the_seed_and_copy_names_fit_postgres(monkeypatch):
    monkeypatch.setattr(
        template_db, "ACTIVE", {"template": "x", "worker": "gw13", "run": "0123456789abcdef"}
    )
    noon = datetime.datetime(2026, 12, 24, 12, tzinfo=timezone.get_current_timezone())
    with time_machine.travel(noon):
        name = seeded_copy.seed_name("test_hoa_gw13")
    with time_machine.travel(noon - datetime.timedelta(days=1)):
        assert seeded_copy.seed_name("test_hoa_gw13") != name  # each day has its own (#601)
    assert name == "test_hoa_1224_seed_0123456789ab"
    assert len(name) <= 63 and len("test_hoa_gw13_seed") <= 63


def test_the_files_a_seed_stored_are_put_back_and_what_was_there_returns():
    from django.core.files.base import ContentFile
    from django.core.files.storage import InMemoryStorage, default_storage

    seeded = InMemoryStorage()
    seeded._save("docs/a.pdf", ContentFile(b"seeded a"))
    seeded._save("b.txt", ContentFile(b"seeded b"))
    files = seeded_copy._all_files(seeded)
    assert files == {"docs/a.pdf": b"seeded a", "b.txt": b"seeded b"}
    import base64

    kept = {n: base64.b64encode(b).decode() for n, b in files.items()}
    default_storage.delete("b.txt")
    default_storage._save("b.txt", ContentFile(b"the worker's own"))
    try:
        with seeded_copy._files_in_store(kept):
            with default_storage.open("docs/a.pdf", "rb") as fh:
                assert fh.read() == b"seeded a"
            with default_storage.open("b.txt", "rb") as fh:
                assert fh.read() == b"seeded b"  # exactly the name the rows carry
        assert not default_storage.exists("docs/a.pdf")
        with default_storage.open("b.txt", "rb") as fh:
            assert fh.read() == b"the worker's own"
    finally:
        default_storage.delete("b.txt")


# --- The copy is the seed a module would have made --------------------------------------
# The two tests below hold the database outside any test transaction (as a module
# fixture does), so they carry no django_db mark; this one makes sure the run sets the
# test databases up even when this file runs alone.


@pytest.mark.django_db
def test_under_xdist_the_worker_database_is_a_copy_of_the_template(request):
    if getattr(request.config, "workerinput", None) is None:
        pytest.skip("only under pytest -n (CI and run.py check run it so)")
    if os.environ.get("HOA_TEST_DB_TEMPLATE", "1").strip() == "0":
        # The readiness run migrates every worker from zero: no template, so no
        # kept seed either; each module seeds its own (0.92.1 readiness finding).
        assert template_db.ACTIVE is None and not seeded_copy.enabled()
        return
    assert seeded_copy.enabled()
    assert template_db.ACTIVE["template"].endswith("_template")
    assert seeded_copy.seed_name(connection.settings_dict["NAME"]).startswith(
        template_db.ACTIVE["template"][: -len("_template")] + f"_{timezone.localdate():%m%d}_seed_"
    )


def _counts() -> dict[str, int]:
    out = {}
    with connection.cursor() as cursor:
        for model in apps.get_models(include_auto_created=True):
            if model._meta.proxy or not model._meta.managed:
                continue
            table = model._meta.db_table
            cursor.execute(f"SELECT count(*) FROM {connection.ops.quote_name(table)}")  # nosec B608
            out[table] = cursor.fetchone()[0]
        # "Posted outside business hours" findings follow the wall clock the seed ran at
        # (ledger.anomalies._off_hours), and the two seeds run minutes apart: a seed either
        # side of the start of business hours finds a different number (#312). Every
        # other finding still counts.
        cursor.execute("SELECT count(*) FROM ledger_anomalyfinding WHERE rule <> 'off_hours'")
        out["ledger_anomalyfinding"] = cursor.fetchone()[0]
    return out


def _files_readable() -> list[str]:
    """Every file a seeded row names opens from this process's store."""
    missing = []
    with system_access("seeded copy test"):
        for model in apps.get_models():
            fields = [f for f in model._meta.get_fields() if isinstance(f, models.FileField)]
            if not fields or model._meta.proxy:
                continue
            for row in model._base_manager.all():
                for field in fields:
                    value = getattr(row, field.name)
                    if value and not value.storage.exists(value.name):
                        missing.append(f"{model._meta.label}.{field.name}: {value.name}")
    return missing


# Re-runs the whole demo seed (D-CI-HALF): on a pull request only when demo code changes.
@pytest.mark.demo_rebuild
def test_a_module_copy_holds_what_its_own_seed_would(django_db_setup, django_db_blocker):
    """The copy against a module's own seed, both from the run's migrated template:
    the same row count in every table, the same summary, every file readable."""
    _needs_the_template()
    own = connection.settings_dict["NAME"]
    with django_db_blocker.unblock():
        copied = io.StringIO()
        with seeded_copy.demo_module(copied):
            assert connection.settings_dict["NAME"] == f"{own}_seed"
            from community.models import Lot

            with system_access("seeded copy test"):
                assert Lot.objects.exists()
            from_copy = _counts()
            copy_missing = _files_readable()
        assert connection.settings_dict["NAME"] == own
        with connection.creation._nodb_cursor() as cursor:
            cursor.execute("SELECT 1 FROM pg_database WHERE datname = %s", [f"{own}_seed"])
            assert cursor.fetchone() is None  # the module's copy is dropped at its end

        # The same seed made the old way, on a fresh copy of the template.
        fresh = f"{own}_own_seed"
        template = template_db.ACTIVE["template"]
        quote = connection.ops.quote_name
        connection.close()
        with connection.creation._nodb_cursor() as lock:
            lock.execute("SELECT pg_advisory_lock(%s)", [template_db.lock_key(template)])
            try:
                lock.execute(f"DROP DATABASE IF EXISTS {quote(fresh)}")
                lock.execute(f"CREATE DATABASE {quote(fresh)} WITH TEMPLATE {quote(template)}")
            finally:
                lock.execute("SELECT pg_advisory_unlock(%s)", [template_db.lock_key(template)])
        from django.core.files.storage import InMemoryStorage

        try:
            seeded_copy._point_at(connection, fresh)
            from core.db_roles import apply_runtime_grants

            apply_runtime_grants(using="default")
            own_out = io.StringIO()
            with (
                seeded_copy._store_swapped(InMemoryStorage()),
                pytest.MonkeyPatch.context() as mp,
            ):
                mp.setattr(seeded_copy, "enabled", lambda: False)
                with seeded_copy.demo_module(own_out):
                    from_own = _counts()
                    own_missing = _files_readable()
        finally:
            seeded_copy._point_at(connection, own)
            connection.close()
            with connection.creation._nodb_cursor() as cursor:
                cursor.execute(f"DROP DATABASE IF EXISTS {quote(fresh)} WITH (FORCE)")
            connection.ensure_connection()
    differ = {t: (from_copy[t], from_own[t]) for t in from_copy if from_copy[t] != from_own[t]}
    assert not differ, differ
    assert sum(from_copy.values()) > 1000  # the full demo, not an empty register
    assert copied.getvalue() == own_out.getvalue() and copied.getvalue().strip()
    assert copy_missing == own_missing


def test_a_second_module_reuses_the_runs_seed(django_db_setup, django_db_blocker):
    _needs_the_template()
    own = connection.settings_dict["NAME"]
    seed = seeded_copy.seed_name(own)

    def made() -> float:
        with connection.creation._nodb_cursor() as cursor:
            cursor.execute(
                "SELECT shobj_description(oid, 'pg_database') FROM pg_database WHERE datname = %s",
                [seed],
            )
            return json.loads(cursor.fetchone()[0])["made"]

    with django_db_blocker.unblock():
        with seeded_copy.demo_module():
            pass
        first = made()
        started = time.monotonic()
        with seeded_copy.demo_module():
            pass
        assert made() == first  # the same seed, copied again
        assert time.monotonic() - started < 30  # a copy, not a seed (seeding takes a minute)


def test_a_name_postgres_would_cut_turns_the_kept_seed_off(monkeypatch):
    # 0.92.1 review BUG-002: Postgres cuts names at 63 bytes, so a long database
    # name could make a copy's DROP reach another database; the seed is not used.
    monkeypatch.setattr(
        template_db, "ACTIVE", {"template": "x", "worker": "gw1", "run": "0123456789abcdef"}
    )
    assert seeded_copy.names_fit("test_hoa_gw1")
    assert not seeded_copy.names_fit("test_" + "x" * 55 + "_gw1")


def test_the_seed_files_live_in_a_folder_of_this_users_own(tmp_path, monkeypatch):
    # 0.92.1 review EXP-002, BUG-003: the CI job's temp folder, mode 0700, never
    # a folder another account made.
    import os

    monkeypatch.setenv("RUNNER_TEMP", str(tmp_path))
    folder = seeded_copy._own_seed_dir()
    assert folder.parent == tmp_path and folder.name == f"hoa-test-seed-{os.getuid()}"
    assert folder.stat().st_mode & 0o777 == 0o700
    assert seeded_copy._files_path("s").parent == folder
