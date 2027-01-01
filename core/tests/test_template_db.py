"""One migrated test database, copied for each xdist worker (D160,
core/tests/template_db.py), and kept between runs under a fingerprint of what
it is made from (0.86.0). Under xdist (CI, run.py check) a test checks this
worker's own copy: it is a copy of the template for this code's fingerprint
and has the append-only triggers and the runtime role's grants. The store's
dump and restore are checked with this machine's own tools when they match
the server."""

from __future__ import annotations

import json
import os
from pathlib import Path
from types import SimpleNamespace

import psycopg
import pytest
from django.db import connection

from core.tests import seeded_rows, template_db


def test_the_template_is_named_after_the_test_database_without_the_worker():
    assert template_db.template_name("test_hoa_gw3", "gw3") == "test_hoa_template"
    assert template_db.template_name("test_hoa_b057_gw12", "gw12") == "test_hoa_b057_template"
    assert template_db.template_name("test_hoa", "gw0") == "test_hoa_template"


def test_the_lock_key_is_stable_and_a_signed_64_bit_number():
    key = template_db.lock_key("test_hoa_template")
    assert key == template_db.lock_key("test_hoa_template")
    assert key != template_db.lock_key("test_other_template")
    assert -(2**63) <= key < 2**63


def test_only_xdist_workers_with_migrations_use_the_template(monkeypatch):
    worker = SimpleNamespace(workerinput={"workerid": "gw0", "testrunuid": "r"})
    plain = SimpleNamespace()
    monkeypatch.delenv("HOA_TEST_DB_TEMPLATE", raising=False)
    assert template_db.wanted(worker, {"default"}, True, False)
    assert not template_db.wanted(plain, {"default"}, True, False)  # one process
    assert not template_db.wanted(worker, {"default"}, False, False)  # --nomigrations
    assert not template_db.wanted(worker, {"default"}, True, True)  # --reuse-db
    assert not template_db.wanted(worker, {"default", "other"}, True, False)
    monkeypatch.setenv("HOA_TEST_DB_TEMPLATE", "0")
    assert not template_db.wanted(worker, {"default"}, True, False)


@pytest.mark.django_db
def test_this_workers_copy_has_the_triggers_and_the_grants(request, settings):
    """The copy is the migrated database: the append-only trigger on the audit
    log and the runtime role's insert-but-never-update grant are in it."""
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT count(*) FROM pg_trigger WHERE tgrelid = 'audit_auditevent'::regclass"
            " AND NOT tgisinternal"
        )
        assert cursor.fetchone()[0] >= 1
        cursor.execute(
            "SELECT has_table_privilege(%s, 'audit_auditevent', 'INSERT'),"
            " has_table_privilege(%s, 'audit_auditevent', 'UPDATE'),"
            " has_table_privilege(%s, 'audit_auditevent', 'DELETE')",
            [settings.DB_APP_ROLE] * 3,
        )
        assert cursor.fetchone() == (True, False, False)
    workerinput = getattr(request.config, "workerinput", None)
    if workerinput is None or not template_db.wanted(request.config, {"default"}, True, False):
        return  # one process: pytest-django's own migrated database, checked above
    name = connection.settings_dict["NAME"]
    assert name.endswith("_" + workerinput["workerid"])
    template = template_db.template_name(name, workerinput["workerid"])
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT shobj_description(oid, 'pg_database') FROM pg_database WHERE datname = %s",
            [template],
        )
        (mark,) = cursor.fetchone()
        cursor.execute("SELECT version()")
        assert mark == template_db.fingerprint(cursor.fetchone()[0])


# --- Kept between runs (0.86.0) ------------------------------------------------------------


def test_the_fingerprint_covers_migrations_their_imports_and_the_server(monkeypatch, tmp_path):
    base = template_db.fingerprint("PostgreSQL 16.16")
    assert base.startswith(template_db.FORMAT + ":")
    assert base == template_db.fingerprint("PostgreSQL 16.16")
    assert base != template_db.fingerprint("PostgreSQL 16.17")
    monkeypatch.setenv("HOA_TEST_PG_IMAGE", "postgres:other")
    assert base != template_db.fingerprint("PostgreSQL 16.16")
    monkeypatch.delenv("HOA_TEST_PG_IMAGE")
    # Every app's migrations, and what they import from the project.
    files = template_db._migration_files()
    names = {str(p.relative_to(template_db.ROOT)) for p in files}
    assert "audit/migrations/0001_initial.py" in names
    assert len(files) > 300
    assert not any(".venv" in n for n in names)
    imported = {
        str(p.relative_to(template_db.ROOT)) for p in template_db._imported_project_files(files)
    }
    assert {"core/append_only.py", "community/models.py"} <= imported
    # One more or one fewer of them is a new fingerprint.
    real = template_db._migration_files
    monkeypatch.setattr(template_db, "_migration_files", lambda: real()[1:])
    assert template_db.fingerprint("PostgreSQL 16.16") != base
    monkeypatch.setattr(template_db, "_migration_files", real)
    monkeypatch.setattr(template_db, "_imported_project_files", lambda files: set())
    assert template_db.fingerprint("PostgreSQL 16.16") != base


def test_the_fingerprint_follows_a_files_content(monkeypatch, tmp_path):
    app = tmp_path / "app" / "migrations"
    app.mkdir(parents=True)
    (app / "0001_initial.py").write_text("from core.append_only import x\n")
    (tmp_path / "core").mkdir()
    (tmp_path / "core" / "append_only.py").write_text("SQL = 1\n")
    monkeypatch.setattr(template_db, "ROOT", tmp_path)
    monkeypatch.setattr(template_db, "__file__", str(app / "0001_initial.py"))
    first = template_db.fingerprint("PostgreSQL 16.16")
    (tmp_path / "core" / "append_only.py").write_text("SQL = 2\n")
    second = template_db.fingerprint("PostgreSQL 16.16")
    (app / "0001_initial.py").write_text("from core.append_only import y\n")
    assert len({first, second, template_db.fingerprint("PostgreSQL 16.16")}) == 3


def test_the_store_is_off_unless_asked_and_names_dumps_by_fingerprint(monkeypatch, tmp_path):
    monkeypatch.delenv("HOA_TEST_TEMPLATE_STORE", raising=False)
    monkeypatch.delenv("HOA_TEST_TEMPLATE_SHARED", raising=False)
    assert template_db.Store.from_environment(connection, "PostgreSQL 16.16") is None
    monkeypatch.setenv("HOA_TEST_TEMPLATE_STORE", str(tmp_path / "store"))
    monkeypatch.setenv("HOA_TEST_PG_CONTAINER", "hoa-ci-postgres-1")
    store = template_db.Store.from_environment(connection, "PostgreSQL 16.16")
    assert store is not None and (tmp_path / "store").is_dir()
    assert oct((tmp_path / "store").stat().st_mode & 0o777) == "0o700"
    assert store.path_for("hoa-test-template/2:abc123").name == "abc123.dump"


def test_the_container_tools_get_the_password_from_the_environment_only(tmp_path):
    # A password unlike the user name, host or database: a local database whose
    # password equals its user name (hoa_owner:hoa_owner) put the password in
    # "-U <user>" and failed this check (full check 2026-12-17, UNIT-20389).
    from types import SimpleNamespace

    settings = dict(connection.settings_dict, PASSWORD="pw-only-in-the-environment")  # nosec B106 - a throwaway test value
    store = template_db.Store(
        tmp_path, SimpleNamespace(settings_dict=settings), container="hoa-ci-postgres-7"
    )
    command, env = store._command("pg_dump", ["-Fc", "-d", "test_hoa_template"])
    assert command[1:7] == ["exec", "-i", "-e", "PGPASSWORD", "hoa-ci-postgres-7", "pg_dump"]
    assert command[-2:] == ["-d", "test_hoa_template"]
    assert env["PGPASSWORD"] == store.password
    assert not any(store.password and store.password in part for part in command)


def test_a_dump_the_other_runner_removed_never_stops_a_run(tmp_path, monkeypatch):
    """Catch-up #419 (SIR-509): two runners on one PC share the store."""
    from types import SimpleNamespace

    store = template_db.Store(tmp_path, SimpleNamespace(settings_dict=connection.settings_dict))
    kept = tmp_path / "a.dump"
    kept.write_bytes(b"x")
    gone = tmp_path / "gone.dump"
    listed = []

    def glob(self, pattern):
        listed.append(self)
        return iter([kept, gone])

    monkeypatch.setattr(type(tmp_path), "glob", glob)
    store.prune(keep=kept)
    assert kept.exists() and listed == [tmp_path]


def test_the_store_keeps_the_newest_dumps(tmp_path):
    store = template_db.Store(tmp_path, connection)
    for i in range(5):
        dump = tmp_path / f"d{i}.dump"
        dump.write_bytes(b"x")
        os.utime(dump, (1000 + i, 1000 + i))
    store.prune(keep=tmp_path / "d0.dump")
    kept = sorted(p.name for p in tmp_path.glob("*.dump"))
    assert kept == ["d0.dump", "d3.dump", "d4.dump"]


def _local_store(tmp_path):
    with connection.cursor() as cursor:
        cursor.execute("SELECT version()")
        version = cursor.fetchone()[0]
    store = template_db.Store(tmp_path, connection)
    if not store.local_tools_match(version):
        pytest.skip("no pg_dump and pg_restore of the server's version on this machine")
    return store


@pytest.mark.django_db
def test_a_stored_template_restores_fully_migrated_and_a_broken_one_is_refused(tmp_path, settings):
    """Dump this worker's own migrated database, restore it under a new name:
    every migration is recorded there, with the grants and triggers; a dump
    that is not one fails to restore (the template is then built afresh)."""
    store = _local_store(tmp_path)
    own = connection.settings_dict["NAME"]
    copy = f"{own}_restored"[:60]
    mark = "hoa-test-template/2:check"
    quote = connection.ops.quote_name
    store.save(own, mark)
    dump = store.path_for(mark)
    assert dump.is_file() and oct(dump.stat().st_mode & 0o777) == "0o600"
    assert not list(tmp_path.glob(".*.part"))
    with connection.creation._nodb_cursor() as cursor:
        try:
            template_db._restore(connection, cursor, copy, store, dump)
            assert template_db._fully_migrated(connection, copy)
            p = connection.settings_dict
            with psycopg.connect(
                host=p.get("HOST") or "localhost",
                port=p.get("PORT") or 5432,
                dbname=copy,
                user=p["USER"],
                password=p.get("PASSWORD") or "",
            ) as other:
                triggers = other.execute(
                    "SELECT count(*) FROM pg_trigger WHERE tgrelid = "
                    "'audit_auditevent'::regclass AND NOT tgisinternal"
                ).fetchone()[0]
                grants = other.execute(
                    "SELECT has_table_privilege(%s, 'audit_auditevent', 'INSERT'),"
                    " has_table_privilege(%s, 'audit_auditevent', 'UPDATE')",
                    [settings.DB_APP_ROLE] * 2,
                ).fetchone()
            assert triggers >= 1 and grants == (True, False)
            broken = tmp_path / "broken.dump"
            broken.write_bytes(b"not a dump")
            with pytest.raises(RuntimeError):
                template_db._restore(connection, cursor, copy, store, broken)
            cursor.execute("SELECT 1 FROM pg_database WHERE datname = %s", [copy])
            assert cursor.fetchone() is None  # dropped again, for a fresh build
        finally:
            cursor.execute(f"DROP DATABASE IF EXISTS {quote(copy)} WITH (FORCE)")


# --- 0.86.0 release review B2/E1 --------------------------------------------------------


def test_the_fingerprint_covers_the_models_and_the_grant_hooks():
    """The runtime grants, the append-only and no-delete registration and the
    post_migrate hook come from the models, core/db_roles.py and core/apps.py:
    all of them (and what they import, relative imports too) are fingerprinted."""
    models = {str(p.relative_to(template_db.ROOT)) for p in template_db._model_files()}
    assert {"community/models.py", "audit/models.py", "comms/models_owner_comms.py"} <= models
    imported = {
        str(p.relative_to(template_db.ROOT))
        for p in template_db._imported_project_files(
            [template_db.ROOT / "core" / "db_roles.py", template_db.ROOT / "core" / "apps.py"]
        )
    }
    assert "core/db_roles.py" in imported  # core/apps.py imports it


def test_a_relative_import_and_a_models_change_are_new_fingerprints(monkeypatch, tmp_path):
    app = tmp_path / "app"
    (app / "migrations").mkdir(parents=True)
    (app / "migrations" / "0001_initial.py").write_text("x = 1\n")
    (app / "models.py").write_text("from .helpers import RULE\n")
    (app / "helpers.py").write_text("RULE = 1\n")
    monkeypatch.setattr(template_db, "ROOT", tmp_path)
    monkeypatch.setattr(template_db, "__file__", str(app / "migrations" / "0001_initial.py"))
    found = template_db._imported_project_files([app / "models.py"])
    assert (app / "helpers.py").resolve() in found
    first = template_db.fingerprint("PostgreSQL 16.16")
    (app / "helpers.py").write_text("RULE = 2\n")
    second = template_db.fingerprint("PostgreSQL 16.16")
    (app / "models.py").write_text("from .helpers import RULE  # changed\n")
    assert len({first, second, template_db.fingerprint("PostgreSQL 16.16")}) == 3


def test_every_append_only_model_has_its_two_triggers_listed():
    triggers = template_db.append_only_triggers()
    assert ("audit_auditevent", "audit_auditevent_append_only_row") in triggers
    assert ("audit_auditevent", "audit_auditevent_append_only_truncate") in triggers


@pytest.mark.django_db
def test_a_template_missing_an_append_only_trigger_is_not_used():
    """This worker's migrated copy carries every append-only trigger; a database
    without them (here an empty one) or one that cannot be opened is refused,
    so it is built afresh instead (0.86.0 review, B2/E1)."""
    own = connection.settings_dict["NAME"]
    assert template_db._protected(connection, own)
    empty = f"{own}_unprotected"[:60]
    quote = connection.ops.quote_name
    with connection.creation._nodb_cursor() as cursor:
        try:
            cursor.execute(f"DROP DATABASE IF EXISTS {quote(empty)}")
            # From template0: nobody can be connected to it, as another worker making a
            # database, or a check of the server, can be to template1 at that moment (#497).
            cursor.execute(f"CREATE DATABASE {quote(empty)} TEMPLATE template0")
            assert not template_db._protected(connection, empty)
        finally:
            cursor.execute(f"DROP DATABASE IF EXISTS {quote(empty)} WITH (FORCE)")
    assert not template_db._protected(connection, f"{own}_missing"[:60])


def test_only_mains_own_runs_write_the_store(monkeypatch, tmp_path):
    """E1 (0.86.0 review): a pull request's run may read a stored template but
    never writes one; the CI script says which runs may write."""
    monkeypatch.setenv("HOA_TEST_TEMPLATE_STORE", str(tmp_path / "store"))
    monkeypatch.setenv("HOA_TEST_PG_CONTAINER", "hoa-ci-postgres-1")
    monkeypatch.setenv("HOA_TEST_TEMPLATE_STORE_WRITE", "0")
    fake = SimpleNamespace(settings_dict={"USER": "hoa_owner"})
    store = template_db.Store.from_environment(fake, "PostgreSQL 16.16")
    assert store is not None and not store.writable
    with pytest.raises(RuntimeError):
        store.save("test_hoa_template", "hoa-test-template/3:abc")
    monkeypatch.setenv("HOA_TEST_TEMPLATE_STORE_WRITE", "1")
    assert template_db.Store.from_environment(fake, "PostgreSQL 16.16").writable
    script = (template_db.ROOT / ".github" / "scripts" / "test_database.sh").read_text()
    assert 'if [ "${GITHUB_REF:-}" = "refs/heads/main" ]; then' in script
    assert "schedule | workflow_dispatch | push) write=1 ;;" in script
    assert 'echo "HOA_TEST_TEMPLATE_STORE_WRITE=$write"' in script


def _shared_store(monkeypatch, tmp_path, *, store=True, write="0"):
    monkeypatch.setattr(template_db, "ROOT", tmp_path)
    monkeypatch.setenv("HOA_TEST_TEMPLATE_SHARED", "out/shared")
    monkeypatch.setenv("HOA_TEST_TEMPLATE_STORE", str(tmp_path / "store") if store else "")
    monkeypatch.setenv("HOA_TEST_TEMPLATE_STORE_WRITE", write)
    monkeypatch.setenv("HOA_TEST_PG_CONTAINER", "hoa-ci-postgres-1")
    fake = SimpleNamespace(settings_dict={"USER": "hoa_owner"})
    return template_db.Store.from_environment(fake, "PostgreSQL 16.16")


def test_a_pull_requests_own_copy_never_reaches_the_kept_store(monkeypatch, tmp_path):
    """D-CI-HALF 2026-12-22: a pull request keeps its template for its own next run, in the
    shared folder only; the store every run on the PC reads stays main's."""
    store = _shared_store(monkeypatch, tmp_path)
    monkeypatch.setattr(store, "_command", lambda tool, args: (["true"], {}))
    with pytest.raises(RuntimeError):
        store.save("t", "hoa-test-template/3:abc")
    with pytest.raises(RuntimeError):
        store.save("t", "hoa-test-template/3:abc", None, tmp_path / "elsewhere")
    store.save("t", "hoa-test-template/3:abc", {"a": 1}, store.shared)
    assert (store.shared / "abc.dump").is_file() and (store.shared / "abc.json").is_file()
    store.share(store.shared / "abc.dump")
    assert list(store.folder.iterdir()) == []
    # GitHub's runners have no store: the shared copy alone, never writable as a store.
    alone = _shared_store(monkeypatch, tmp_path, store=False, write="1")
    assert alone.folder == alone.shared and not alone.writable
    assert alone.folders() == [alone.shared]


def test_the_shared_copy_is_found_beside_the_kept_store(monkeypatch, tmp_path):
    store = _shared_store(monkeypatch, tmp_path)
    mark = "hoa-test-template/3:abc"
    assert store.dumps_for(mark) == []
    (store.shared / "abc.dump").write_bytes(b"x")
    assert store.dumps_for(mark) == [store.shared / "abc.dump"]
    (store.folder / "abc.dump").write_bytes(b"x")
    assert store.dumps_for(mark) == [store.folder / "abc.dump", store.shared / "abc.dump"]
    # The newer main template to add migrations to may be in either; one without a
    # manifest (a pull request's, migrated forward) is never built on.
    now = _manifest(migrations={"a/migrations/0001_m.py": "1", "a/migrations/0002_m.py": "2"})
    assert store.best_base(now) is None
    base = _manifest(migrations={"a/migrations/0001_m.py": "1"}, imported={})
    store.manifest_path(store.shared / "abc.dump").write_text(json.dumps(base))
    assert store.best_base(now) == (store.shared / "abc.dump", 1)


def test_the_shared_copy_is_marked_new_only_when_it_changed(monkeypatch, tmp_path):
    store = _shared_store(monkeypatch, tmp_path, write="1")
    new = store.shared / template_db.SHARED_NEW
    dump = store.folder / "abc.dump"
    dump.write_bytes(b"x")
    store.manifest_path(dump).write_text("{}")
    store.share(dump)
    assert new.is_file() and (store.shared / "abc.json").read_text() == "{}"
    new.unlink()
    store.share(dump)  # already there: CI saves nothing again
    assert not new.exists()


def test_only_pinned_packages_make_the_template(monkeypatch, tmp_path):
    """Review SIR-524: a package an earlier pin left on one PC runner is no difference."""
    from importlib import metadata

    (tmp_path / "requirements").mkdir()
    (tmp_path / "requirements" / "base.txt").write_text("django==5.2.1 \\\n    --hash=sha256:0\n")
    monkeypatch.setattr(template_db, "ROOT", tmp_path)

    def installed(**packages):
        found = [SimpleNamespace(metadata={"Name": n}, version=v) for n, v in packages.items()]
        monkeypatch.setattr(metadata, "distributions", lambda: found)
        return template_db._packages()

    assert installed(Django="5.2.1", left_over="1") == installed(Django="5.2.1") == "django==5.2.1"
    assert installed(Django="5.2.2") != installed(Django="5.2.1")
    half_removed = [SimpleNamespace(metadata=m, version=None) for m in (None, {"Name": None})]
    monkeypatch.setattr(metadata, "distributions", lambda: half_removed)
    assert template_db._packages() == ""


class _Item:
    def __init__(self, mark=None, fixturenames=()):
        self._mark = mark
        self.fixturenames = list(fixturenames)

    def get_closest_marker(self, name):
        return self._mark if name == "django_db" else None


def test_committed_tests_are_the_ones_flushed_at_their_end():
    """The root conftest puts the seeded rows back after these (0.86.0 CI fix)."""
    assert seeded_rows.committed(_Item(pytest.mark.django_db(transaction=True).mark))
    assert seeded_rows.committed(_Item(pytest.mark.django_db(reset_sequences=True).mark))
    assert seeded_rows.committed(_Item(fixturenames=["transactional_db"]))
    assert seeded_rows.committed(_Item(fixturenames=["live_server"]))
    assert not seeded_rows.committed(_Item(pytest.mark.django_db.mark))
    assert not seeded_rows.committed(_Item(fixturenames=["db"]))
    assert not seeded_rows.committed(_Item())


def test_every_committed_test_rolls_back_from_the_serialized_copy():
    """The seeded rows are put back from the copy serialized when the
    worker's database was made, and only a ``serialized_rollback`` flush
    leaves the tables empty for it (without it Django's flush re-creates the
    content types, which the copy would clash with). So every committed
    test in the suite asks for it."""
    import re

    root = Path(__file__).resolve().parents[2]
    # A marker or a mark kept in a name, at the start of a line (not a
    # quoted example, as in regression/scenarios/test_scenario_quality.py).
    pattern = re.compile(r"^[ \t]*(?:\w+\s*=\s*|@)pytest\.mark\.django_db\(([^)]*)\)", re.M)
    uses_fixture = re.compile(r"^[ \t]*def \w+\([^)]*\btransactional_db\b", re.M)
    missing = []
    for path in root.rglob("test_*.py"):
        if ".venv" in path.parts or "node_modules" in path.parts:
            continue
        text = path.read_text(encoding="utf-8")
        for m in pattern.finditer(text):
            args = m.group(1)
            if re.search(r"\btransaction\s*=\s*True", args) and not re.search(
                r"\bserialized_rollback\s*=\s*True", args
            ):
                missing.append(f"{path.relative_to(root)}: django_db({args})")
        if uses_fixture.search(text):
            missing.append(f"{path.relative_to(root)}: transactional_db")
    assert not missing, missing


# --- 0.92.1 (D-SPEED G): a pull request restores main's template and migrates forward ----


def _manifest(**over):
    now = {
        "format": template_db.FORMAT,
        "environment": "env",
        "migrations": {"a/migrations/0001_x.py": "1", "a/migrations/0002_y.py": "2"},
        "imported": {},
    }
    return now | over


def test_a_branch_extends_a_kept_template_only_by_adding_migrations(monkeypatch):
    used: dict[str, str] = {}
    monkeypatch.setattr(template_db, "_imported_marks", lambda files: dict(used))
    now = _manifest()
    base = _manifest(migrations={"a/migrations/0001_x.py": "1"})
    assert template_db.extends(base, now)
    assert template_db.extends(now, now)  # nothing new: a plain restore
    edited = _manifest(migrations={"a/migrations/0001_x.py": "changed"})
    assert not template_db.extends(edited, now)  # an applied migration was edited
    removed = _manifest(migrations={**now["migrations"], "a/migrations/0003_z.py": "3"})
    assert not template_db.extends(removed, now)  # the branch lacks one the base applied
    assert not template_db.extends(_manifest(environment="other"), now)  # packages, server...
    assert not template_db.extends(_manifest(format="hoa-test-template/0"), now)
    assert not template_db.extends(_manifest(migrations={}), now)
    # What a migration uses of the project's modules must be unchanged.
    used["a/models.py"] = "names:1"
    assert template_db.extends(base | {"imported": {"a/models.py": "names:1"}}, now)
    assert not template_db.extends(base | {"imported": {"a/models.py": "names:0"}}, now)


MODELS = """
import uuid
from a.extra import *

LIMIT = 3


def _name(row):
    return f"{uuid.uuid4()}{LIMIT}"


def other():
    return 1


class Row:
    pass
"""


def _tree(tmp_path, migration: str, models: str = MODELS) -> Path:
    folder = tmp_path / "a" / "migrations"
    folder.mkdir(parents=True, exist_ok=True)
    (tmp_path / "a" / "models.py").write_text(models)
    (tmp_path / "a" / "extra.py").write_text("def unrelated():\n    return 1\n")
    (folder / "0001_x.py").write_text(migration)
    return folder / "0001_x.py"


@pytest.mark.parametrize(
    "migration",
    [
        "import a.models\nkey = a.models._name\n",
        "from a.models import _name\n",
        "from a import models\nkey = models._name\n",
        "import a.models as m\nkey = m._name\n",
    ],
    ids=["module", "name", "from-package", "alias"],
)
def test_a_migration_depends_only_on_what_it_uses_of_a_module(tmp_path, monkeypatch, migration):
    """A release that changes another part of a models file keeps main's template: nine of the 25
    releases up to 0.239.0 rebuilt it (ten minutes for every worker), one of them had to."""
    monkeypatch.setattr(template_db, "ROOT", tmp_path)
    file = _tree(tmp_path, migration)
    before = template_db._imported_marks([file])
    assert before["a/models.py"].startswith("names:")

    def after(old: str, new: str) -> bool:
        assert old in MODELS
        _tree(tmp_path, migration, MODELS.replace(old, new))
        return template_db._imported_marks([file]) == before

    assert after("return 1", "return 2")  # another function
    assert after("class Row:", "class Row2:")
    assert not after("uuid.uuid4()", "uuid.uuid1()")  # the one it names
    assert not after("LIMIT = 3", "LIMIT = 4")  # and what that uses
    assert not after("import uuid", "import uuid  \nuuid = None")
    # The star import now makes the name too: which one counts? The whole file, then.
    _tree(tmp_path, migration)
    (tmp_path / "a" / "extra.py").write_text("def _name(row):\n    return 1\n")
    assert not template_db._imported_marks([file])["a/models.py"].startswith("names:")


@pytest.mark.parametrize(
    ("migration", "models"),
    [
        ("from a.models import *\n", MODELS),
        ("import a.models\nhelper(a.models)\n", MODELS),  # the module itself handed on
        ("from a.models import gone\n", MODELS),
        ("from a.models import _name\n", MODELS.replace("LIMIT}", "FROM_EXTRA}")),
    ],
    ids=["star", "handed-on", "missing", "from-a-star"],
)
def test_what_cannot_be_told_from_the_text_counts_the_whole_file(
    tmp_path, monkeypatch, migration, models
):
    monkeypatch.setattr(template_db, "ROOT", tmp_path)
    file = _tree(tmp_path, migration, models)
    sha = template_db._sha(tmp_path / "a" / "models.py")
    assert template_db._imported_marks([file])["a/models.py"] == sha


@pytest.mark.parametrize(
    "fill",
    [
        "for a in ({}):\n    X.append(a)\n",
        "X.extend([k for k in ({})])\n",
        "def fill():\n    X.extend(({}))\nfill()\n",
        "def reg(f):\n    X.append(f)\n    return f\n@reg\ndef other():\n    return ({})\n",
        "GOT = X.extend(({}))\n",
    ],
    ids=["loop", "comprehension", "helper", "decorator", "assigned"],
)
def test_a_statement_that_fills_what_a_migration_uses_counts(tmp_path, fill):
    file = tmp_path / "models.py"
    marks = []
    for values in ("1, 2", "1, 2, 3"):
        file.write_text("X = []\n" + fill.format(values))
        marks.append(template_db._used_of(file, {"X"}))
    assert None not in marks and marks[0] != marks[1]


@pytest.mark.parametrize("change", ["X.update(a={})\n", "X['a'] = {}\n"], ids=["call", "item"])
def test_a_statement_that_changes_an_imported_name_counts(tmp_path, change):
    file = tmp_path / "models.py"
    marks = []
    for value in (1, 2):
        file.write_text("from b import X\n" + change.format(value))
        marks.append(template_db._used_of(file, {"X"}))
    assert None not in marks and marks[0] != marks[1]


def test_every_module_todays_migrations_import_is_read_by_name():
    """A new migration that makes a whole models file count again costs a release ten minutes."""
    marks = template_db._imported_marks(template_db._migration_files())
    whole = {path for path, mark in marks.items() if not mark.startswith("names:")}
    assert whole <= {"governance/__init__.py"}  # empty


def test_the_manifest_lists_every_migration_and_what_they_import():
    made = template_db.manifest("PostgreSQL 16.0 test")
    assert len(made["migrations"]) == len(template_db._migration_files()) > 100
    assert all(sha != "<missing>" for sha in made["migrations"].values())
    assert "core/append_only.py" in made["imported"]
    assert made["environment"] == template_db._environment_mark("PostgreSQL 16.0 test")
    assert made["environment"] != template_db._environment_mark("PostgreSQL 17.0 test")
    assert template_db.extends(made, made)


def test_the_store_picks_the_kept_dump_with_the_most_migrations(tmp_path):
    store = template_db.Store(tmp_path, connection)
    now = _manifest(
        migrations={f"a/migrations/000{i}_m.py": str(i) for i in range(1, 6)},
    )

    def keep(name, count, **over):
        dump = tmp_path / f"{name}.dump"
        dump.write_bytes(b"x")
        migrations = {f"a/migrations/000{i}_m.py": str(i) for i in range(1, count + 1)}
        manifest = _manifest(migrations=migrations) | over
        store.manifest_path(dump).write_text(json.dumps(manifest))

    keep("older", 2)
    keep("newer", 4)
    keep("other_server", 5, environment="other")
    (tmp_path / "no_manifest.dump").write_bytes(b"x")  # kept before 0.92.1
    best = store.best_base(now)
    assert best == (tmp_path / "newer.dump", 4)
    assert store.best_base(_manifest(environment="nothing")) is None


def test_pruning_removes_a_dumps_manifest_with_it(tmp_path):
    store = template_db.Store(tmp_path, connection)
    for i in range(4):
        dump = tmp_path / f"d{i}.dump"
        dump.write_bytes(b"x")
        store.manifest_path(dump).write_text("{}")
        os.utime(dump, (1000 + i, 1000 + i))
    store.prune(keep=tmp_path / "d3.dump")
    assert sorted(p.name for p in tmp_path.iterdir()) == [
        "d1.dump",
        "d1.json",
        "d2.dump",
        "d2.json",
        "d3.dump",
        "d3.json",
    ]


def _unapply_a_leaf(name: str) -> str | None:
    """Unapply one project migration that can be reversed on database ``name``;
    return its file's path (relative), or None."""
    from django.core.management import call_command
    from django.db.migrations.loader import MigrationLoader

    loader = MigrationLoader(None, ignore_no_migrations=True)
    project = {p.parent.parent.name for p in template_db._migration_files()}
    own = connection.settings_dict["NAME"]
    for app, migration in sorted(loader.graph.leaf_nodes()):
        if app not in project:
            continue
        node = loader.graph.node_map[(app, migration)]
        parents = [p for p in node.parents if p.key[0] == app]
        if len(parents) != 1:
            continue
        if loader.graph.backwards_plan((app, migration)) != [(app, migration)]:
            continue  # taking it back would take other apps' migrations with it
        connection.close()
        settings_name = connection.settings_dict
        settings_name["NAME"] = name
        try:
            call_command("migrate", app, parents[0].key[1], verbosity=0, interactive=False)
        except Exception:  # noqa: S112  # nosec B112 - an irreversible one: try the next app
            continue
        finally:
            connection.close()
            settings_name["NAME"] = own
        module = loader.disk_migrations[(app, migration)].__module__
        return module.replace(".", "/") + ".py"
    return None


def test_a_kept_template_is_restored_and_migrated_forward(
    tmp_path, monkeypatch, django_db_setup, django_db_blocker
):
    """A dump that lacks this tree's newest migration is restored and migrated
    forward to a fully migrated, protected template; one that this tree does not
    extend is not used."""
    with django_db_blocker.unblock():
        store = _local_store(tmp_path)
        own = connection.settings_dict["NAME"]
        source = (template_db.ACTIVE or {}).get("template", own)
        older = f"{own}_older"[:60]
        target = f"{own}_forward"[:60]
        quote = connection.ops.quote_name
        with connection.cursor() as cursor:
            cursor.execute("SELECT version()")
            version = cursor.fetchone()[0]
        connection.close()
        with connection.creation._nodb_cursor() as cursor:
            try:
                cursor.execute("SELECT pg_advisory_lock(%s)", [template_db.lock_key(source)])
                try:
                    cursor.execute(f"CREATE DATABASE {quote(older)} WITH TEMPLATE {quote(source)}")
                finally:
                    cursor.execute("SELECT pg_advisory_unlock(%s)", [template_db.lock_key(source)])
                leaf = _unapply_a_leaf(older)
                if leaf is None:
                    pytest.fail("no reversible leaf migration to take back")
                made_from = template_db.manifest(version)
                assert leaf in made_from["migrations"]
                del made_from["migrations"][leaf]
                store.save(older, "hoa-test-template/3:older", made_from)
                how = template_db._restore_and_migrate(
                    connection, cursor, target, "hoa-test-template/3:forward", store, version
                )
                assert how.startswith("restored from older.dump and migrated 1 newer"), how
                assert template_db._fully_migrated(connection, target)
                assert template_db._protected(connection, target)
                cursor.execute(
                    "SELECT shobj_description(oid, 'pg_database') FROM pg_database"
                    " WHERE datname = %s",
                    [target],
                )
                assert cursor.fetchone()[0] == "hoa-test-template/3:forward"
                # A tree that edited a migration the dump applied: not used.
                edited = made_from | {
                    "migrations": dict.fromkeys(made_from["migrations"], "edited")
                }
                monkeypatch.setattr(template_db, "manifest", lambda v: edited)
                again = template_db._restore_and_migrate(
                    connection, cursor, target, "x:y", store, version
                )
                assert again == ""
            finally:
                cursor.execute(f"DROP DATABASE IF EXISTS {quote(older)} WITH (FORCE)")
                cursor.execute(f"DROP DATABASE IF EXISTS {quote(target)} WITH (FORCE)")
        connection.ensure_connection()
