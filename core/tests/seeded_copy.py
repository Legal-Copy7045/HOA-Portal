"""The oak_creek demo seeded once per run and copied for each module that uses it
(D-SPEED item G, 0.92.1).

Before this, every module whose tests read the full demo community
(``community/tests/test_demo_coverage.py``, ``core/tests/test_waiting_strip_sweep.py``)
ran ``seed_demo`` itself inside a transaction rolled back at the module's end,
once on every pytest-xdist worker that picked up one of its tests: 50 to 75 s
each, about 28 times in a 14-worker CI run.

Now the first worker that needs it seeds a database of its own (``test_<name>_seed_<run>``,
copied from the run's migrated template, ``core/tests/template_db.py``) under a
Postgres advisory lock, exactly as ``seed_demo`` runs anywhere: the same command,
the same settings (``SEED_DEMO_ALLOWED=True``, ``VENDOR_DOCUMENT_KEY=""``), its
printed summary and the files it stored kept beside it. Each module then gets a
copy of that database (``CREATE DATABASE ... TEMPLATE``, under a second), the
files put back in the worker's in-memory file store, the summary printed to the
module's ``stdout``; its tests run on the copy inside one transaction rolled back
at the end, as before; then the connection goes back to the worker's own
database and the copy is dropped. What the tests read is what the seed made:
nothing in any test's assertions changes.

A seed is reused only within one run, on the date it was made (the clock the
code uses, so ``--now`` and a run crossing midnight seed again) and for at most
``HOA_TEST_SEED_MAX_AGE`` seconds (default 600: a module that seeded for
itself already ran its tests minutes after its seed), else it is made afresh.

Only where the migrated template is in use (xdist workers on PostgreSQL,
``template_db.ACTIVE``); otherwise, with ``HOA_TEST_DB_TEMPLATE=0`` (the release
readiness run, every worker migrating from zero) or ``HOA_TEST_SEED_SNAPSHOT=0``,
each module seeds for itself inside its transaction exactly as before.
"""

from __future__ import annotations

import base64
import contextlib
import datetime
import hashlib
import io
import json
import os
import tempfile
import time
from pathlib import Path

from django.conf import settings
from django.db import connections, transaction

from core.tests import clock, template_db

ALIAS = template_db.ALIAS
# Bump when the way a seed is made or kept changes.
FORMAT = "hoa-test-seed/3"  # 3: the kept files name the moment the seed was ready
DATASET = "oak_creek"


def enabled() -> bool:
    """A kept seed is used: the run's migrated template is in use on this worker."""
    if os.environ.get("HOA_TEST_SEED_SNAPSHOT", "1").strip() == "0":
        return False
    if template_db.ACTIVE is None or not _run_id():
        return False
    return names_fit(connections[ALIAS].settings_dict["NAME"])


def max_age() -> float:
    try:
        return float(os.environ.get("HOA_TEST_SEED_MAX_AGE", "600"))
    except ValueError:
        return 600.0


def _seed_settings():
    from django.test import override_settings

    return override_settings(SEED_DEMO_ALLOWED=True, VENDOR_DOCUMENT_KEY="")


@contextlib.contextmanager
def demo_module(stdout=None):
    """The full demo for one module, rolled back at the end.

    Inside, the default connection holds the seeded community in an open
    transaction (a test's own transaction is a savepoint within it); ``seed_demo``'s
    summary is written to ``stdout``. Needs the database unblocked (a module
    fixture's ``django_db_blocker.unblock()``).

    Gives the moment the seed was ready: the seed is made on one day
    (``core/tests/clock.py``), and a test that uses it after midnight runs
    ``clock.at`` that moment (0.120.1)."""
    out = stdout if stdout is not None else io.StringIO()
    if not enabled():
        atomic = transaction.atomic()
        atomic.__enter__()
        try:
            from django.core.management import call_command

            with _seed_settings(), clock.one_day():
                call_command("seed_demo", stdout=out)
                ready = clock.ready()
            yield ready
        finally:
            transaction.set_rollback(True)
            atomic.__exit__(None, None, None)
        return
    with _copy_of_the_seed(out) as ready:
        atomic = transaction.atomic()
        atomic.__enter__()
        try:
            yield ready
        finally:
            transaction.set_rollback(True)
            atomic.__exit__(None, None, None)


# --- The run's seed and each module's copy -------------------------------------------------


def seed_name(own: str) -> str:
    """test_hoa_gw3 -> test_hoa_1224_seed_<run> (one per run, server and day: near midnight
    some tests are still on the day before, and neither day's seed may drop the other's, #601)."""
    from django.utils import timezone

    base = template_db.template_name(own, _worker())[: -len("_template")]
    return f"{base}_{timezone.localdate():%m%d}_seed_{_run_id()}"


def _run_id() -> str:
    raw = (template_db.ACTIVE or {}).get("run", "")
    return "".join(c for c in raw.lower() if c.isalnum())[:12]


def _worker() -> str:
    return (template_db.ACTIVE or {}).get("worker", "")


def _seed_dir() -> Path:
    """The seeds' files: the CI job's own temp folder where there is one, else a
    folder of this user's own in the system temp (0.92.1 review EXP-002,
    BUG-003: never a shared folder another account made or can read)."""
    root = Path(os.environ.get("RUNNER_TEMP") or tempfile.gettempdir())
    return root / f"hoa-test-seed-{os.getuid()}"


def _own_seed_dir() -> Path:
    folder = _seed_dir()
    folder.mkdir(parents=True, exist_ok=True, mode=0o700)
    if folder.is_symlink() or folder.stat().st_uid != os.getuid():
        raise RuntimeError(f"{folder} is not this user's own folder")
    folder.chmod(0o700)
    return folder


def _files_path(seed: str) -> Path:
    return _seed_dir() / f"{seed}.json"


# Postgres cuts names at 63 bytes: a longer derived name could point at another
# database (0.92.1 review BUG-002), so the kept seed is then not used.
MAX_NAME = 63


def names_fit(own: str) -> bool:
    return len(seed_name(own).encode()) <= MAX_NAME and len(f"{own}_seed".encode()) <= MAX_NAME


def _mark(day: str, made: float) -> str:
    return json.dumps({"format": FORMAT, "run": _run_id(), "day": day, "made": made})


def _usable(comment: str | None, day: str, now: float) -> bool:
    try:
        mark = json.loads(comment or "")
    except ValueError:
        return False
    return (
        isinstance(mark, dict)
        and mark.get("format") == FORMAT
        and mark.get("run") == _run_id()
        and mark.get("day") == day
        and 0 <= now - float(mark.get("made", 0)) <= max_age()
    )


def _lock_key(name: str) -> int:
    digest = hashlib.sha256(f"hoa-test-seed:{name}".encode()).digest()
    return int.from_bytes(digest[:8], "big", signed=True)


def _point_at(connection, name: str) -> None:
    connection.close()
    settings.DATABASES[ALIAS]["NAME"] = name
    connection.settings_dict["NAME"] = name
    connection.ensure_connection()


@contextlib.contextmanager
def _copy_of_the_seed(out):
    from django.utils import timezone

    connection = connections[ALIAS]
    own = connection.settings_dict["NAME"]
    seed = seed_name(own)
    copy = f"{own}_seed"
    quote = connection.ops.quote_name
    day = timezone.localdate().isoformat()
    connection.close()
    with connection.creation._nodb_cursor() as lock:
        waiting = time.monotonic()
        lock.execute("SELECT pg_advisory_lock(%s)", [_lock_key(seed)])
        waited = time.monotonic() - waiting
        try:
            lock.execute(
                "SELECT shobj_description(oid, 'pg_database') FROM pg_database WHERE datname = %s",
                [seed],
            )
            row = lock.fetchone()
            if not (row and _usable(row[0], day, time.time()) and _files_path(seed).is_file()):
                started = time.monotonic()
                _make_seed(connection, lock, own, seed, day)
                template_db._say(
                    f"{_worker()}: demo seed {seed} made in {time.monotonic() - started:.1f} s"
                    f" (waited {waited:.1f} s)"
                )
            copied = time.monotonic()
            lock.execute(f"DROP DATABASE IF EXISTS {quote(copy)}")
            lock.execute(f"CREATE DATABASE {quote(copy)} WITH TEMPLATE {quote(seed)}")
            took = time.monotonic() - copied
            # Read under the lock: a later re-seed replaces the file.
            kept = json.loads(_files_path(seed).read_text(encoding="utf-8"))
        finally:
            lock.execute("SELECT pg_advisory_unlock(%s)", [_lock_key(seed)])
    try:
        _point_at(connection, copy)
        template_db._say(f"{_worker()}: demo copy {copy} in {took:.1f} s")
        with _files_in_store(kept["files"]):
            out.write(kept["stdout"])
            yield datetime.datetime.fromisoformat(kept["ready"])
    finally:
        _point_at(connection, own)
        connection.close()
        with connection.creation._nodb_cursor() as cursor:
            cursor.execute(f"DROP DATABASE IF EXISTS {quote(copy)}")
        connection.ensure_connection()


def _make_seed(connection, lock, own: str, seed: str, day: str) -> None:
    """Seed the run's demo database afresh: the migrated template, the runtime grants
    applied again (as on every worker's copy), then ``seed_demo`` committed."""
    from django.core.files.storage import InMemoryStorage
    from django.core.management import call_command

    from core.db_roles import apply_runtime_grants

    quote = connection.ops.quote_name
    template = template_db.ACTIVE["template"]
    lock.execute(f"DROP DATABASE IF EXISTS {quote(seed)}")
    lock.execute(f"CREATE DATABASE {quote(seed)} WITH TEMPLATE {quote(template)}")
    out = io.StringIO()
    fresh = InMemoryStorage()
    try:
        _point_at(connection, seed)
        apply_runtime_grants(using=ALIAS)
        with _store_swapped(fresh), _seed_settings(), clock.one_day(), transaction.atomic():
            call_command("seed_demo", stdout=out)
            ready = clock.ready()
            # A module seeded inside its own transaction, never committed, so
            # nothing waiting for a commit ever ran (an audit row, a queued task):
            # dropped here too, so the kept seed holds exactly the same rows.
            connections[ALIAS].run_on_commit = []
        files = _all_files(fresh)
    except BaseException:
        _point_at(connection, own)
        connection.close()
        lock.execute(f"DROP DATABASE IF EXISTS {quote(seed)}")
        raise
    _point_at(connection, own)
    connection.close()
    path = _files_path(seed)
    _own_seed_dir()
    tmp = path.with_suffix(".tmp")
    tmp.write_text(
        json.dumps(
            {
                "stdout": out.getvalue(),
                "ready": ready.isoformat(),
                "files": {n: base64.b64encode(b).decode("ascii") for n, b in files.items()},
            }
        ),
        encoding="utf-8",
    )
    tmp.replace(path)
    lock.execute(f"COMMENT ON DATABASE {quote(seed)} IS %s", [_mark(day, time.time())])


# --- Files the seed stored (the test settings' in-memory store is per process) ------------


@contextlib.contextmanager
def _store_swapped(store):
    """``seed_demo`` writes into ``store`` (an empty in-memory store), so exactly
    the files it made are kept."""
    from django.core.files.storage import default_storage, storages

    had_wrapped = default_storage._wrapped
    had = storages._storages.get("default")
    storages._storages["default"] = store
    default_storage._wrapped = store
    try:
        yield
    finally:
        default_storage._wrapped = had_wrapped
        if had is None:
            storages._storages.pop("default", None)
        else:
            storages._storages["default"] = had


def _all_files(store) -> dict[str, bytes]:
    found: dict[str, bytes] = {}

    def walk(path: str) -> None:
        dirs, files = store.listdir(path)
        for name in files:
            full = f"{path}/{name}" if path else name
            with store.open(full, "rb") as fh:
                found[full] = fh.read()
        for name in dirs:
            walk(f"{path}/{name}" if path else name)

    walk("")
    return found


@contextlib.contextmanager
def _files_in_store(files: dict[str, str]):
    """Put the seed's files in this worker's store under their exact names (the
    rows name them), and put back what was there before at the end."""
    from django.core.files.base import ContentFile
    from django.core.files.storage import default_storage

    before: dict[str, bytes | None] = {}
    for name, data in files.items():
        if default_storage.exists(name):
            with default_storage.open(name, "rb") as fh:
                before[name] = fh.read()
        else:
            before[name] = None
        default_storage.delete(name)
        default_storage._save(name, ContentFile(base64.b64decode(data)))
    try:
        yield
    finally:
        for name, old in before.items():
            default_storage.delete(name)
            if old is not None:
                default_storage._save(name, ContentFile(old))


# --- At the end of the run ---------------------------------------------------------------


def drop_run_seeds(run_id: str) -> None:
    """Drop this run's seed databases and files (the controlling process, at the
    end of the run). Best effort: a later run never reads another run's seed."""
    run = "".join(c for c in run_id.lower() if c.isalnum())[:12]
    if not run:
        return
    for path in _seed_dir().glob(f"*_seed_{run}.json"):
        path.unlink(missing_ok=True)
    import psycopg

    params = settings.DATABASES[ALIAS]
    try:
        with psycopg.connect(
            host=params.get("HOST") or "localhost",
            port=params.get("PORT") or 5432,
            dbname="postgres",
            user=params["USER"],
            password=params.get("PASSWORD") or "",
            autocommit=True,
        ) as conn:
            names = [
                r[0]
                for r in conn.execute(
                    "SELECT datname FROM pg_database WHERE datname LIKE %s",
                    [f"%\\_seed\\_{run}"],
                ).fetchall()
            ]
            from psycopg import sql

            for name in names:
                conn.execute(sql.SQL("DROP DATABASE IF EXISTS {}").format(sql.Identifier(name)))
    except Exception:
        return
