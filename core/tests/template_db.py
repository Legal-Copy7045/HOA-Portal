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
that server sees it); the template is marked (the database comment) only once
it is complete, so a run that stopped half-way never leaves a half-built one.

Across runs (0.86.0): the mark is a fingerprint of everything the migrated
database is made from (`fingerprint()`: every migration file, the project
modules the migrations import, this file, the roles script, the installed
packages and their versions, the Postgres server's version, the runtime
role's name). A template whose mark matches is reused as it is, so a run on a
Postgres that keeps its databases skips `migrate` altogether; any change gives
a new fingerprint and a fresh build. CI's Postgres is a throwaway container,
so on the owner's PC (a self-hosted runner) the migrated template is also kept
as a `pg_dump` file in `HOA_TEST_TEMPLATE_STORE` (a folder under the runner's
work directory, set by .github/scripts/test_database.sh), named by the
fingerprint: restored when it exists, written after a fresh build, the
newest few kept. A dump that fails to restore, or a restored template that
is not fully migrated, is removed and the template built afresh; a fresh build
is always the fallback. The dump and restore run inside the container
(`HOA_TEST_PG_CONTAINER`, so the tools match the server), else with the
machine's own pg_dump and pg_restore when they are the server's major version,
else not at all. `HOA_TEST_DB_TEMPLATE=0` turns all of this off (each worker
migrates its own).

A pull request's run (0.92.1, D-SPEED G; the store is read-only there) with no
dump for its own fingerprint restores the kept dump its tree only adds
migrations to and migrates it forward (`_restore_and_migrate`): every dump main's
runs keep carries a manifest (`manifest()`, `<fingerprint>.json`) of the
environment, every migration file and every project module they import; one is
used only when the environment is the same and every migration it applied, and
everything those use of the project's modules, is unchanged (`_used_of`: a migration that
names one function of a models file does not depend on the rest of that file, which most
releases change; a rebuild costs every worker ten minutes). The result is checked as a restored
template is and never stored, so every kept dump is a build from zero.

The shared copy (D-CI-HALF, owner 2026-12-22): `HOA_TEST_TEMPLATE_SHARED`, a folder in
the checkout that CI fills from and saves to GitHub's cache (ci.yml). test-template.yml
refreshes main's after every merge, so both of the PC's runners and GitHub's find a
current one; a pull request's run also keeps its own there, for that pull request's
next run only (GitHub keeps a pull request's cache from every other one). It is looked
in beside the store and nothing in it is ever copied into the store. One migrated
forward has no manifest, so it serves only its own fingerprint.
"""

from __future__ import annotations

import ast
import hashlib
import json
import os
import re
import shutil
import subprocess  # nosec B404 - pg_dump and pg_restore of the throwaway test database
import time
from pathlib import Path

from django.conf import settings
from django.db import connections

ALIAS = "default"
ROOT = Path(__file__).resolve().parents[2]
# Bump when the way a template is built or stored changes.
FORMAT = "hoa-test-template/4"
STORE_KEEP = 3
SHARED_NEW = ".new"  # in the shared folder: this run changed it, CI saves it
TOOL_TIMEOUT = 3 * 3600  # no limit under 3 hours (docs/claude/development.md)
# Set once this worker's database is a copy of the run's template: the template's
# name and the worker (core/tests/seeded_copy.py copies the demo seed from it).
ACTIVE: dict[str, str] | None = None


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
    global _CONFIG, ACTIVE
    _CONFIG = config
    connection = connections[ALIAS]
    creation = connection.creation
    worker = config.workerinput["workerid"]
    old_name = connection.settings_dict["NAME"]
    own = creation._get_test_db_name()
    template = template_name(own, worker)
    quote = connection.ops.quote_name

    with creation._nodb_cursor() as lock:
        lock.execute("SELECT version()")
        version = lock.fetchone()[0]
        mark = fingerprint(version)  # outside the lock: every worker works it out at once
        waiting = time.monotonic()
        lock.execute("SELECT pg_advisory_lock(%s)", [lock_key(template)])
        _say(f"{worker}: waited {time.monotonic() - waiting:.1f} s for the template lock")
        try:
            lock.execute(
                "SELECT shobj_description(oid, 'pg_database') FROM pg_database WHERE datname = %s",
                [template],
            )
            row = lock.fetchone()
            if row and row[0] == mark and not _protected(connection, template):
                # 0.86.0 review (B2/E1): a reused template must still carry every
                # append-only trigger; otherwise it is built afresh.
                _say(f"test template {template}: append-only triggers missing; building afresh")
                row = None
            if not row or row[0] != mark:
                started = time.monotonic()
                how = _restore_or_build(connection, lock, template, mark, version, verbosity)
                _say(f"test template {template}: {how} in {time.monotonic() - started:.1f} s")
            connection.close()
            copied = time.monotonic()
            if verbosity >= 1:
                creation.log(f"Copying test database {template} to {own}...")
            lock.execute(f"DROP DATABASE IF EXISTS {quote(own)}")
            lock.execute(f"CREATE DATABASE {quote(own)} WITH TEMPLATE {quote(template)}")
            _say(f"test database {own}: copied in {time.monotonic() - copied:.1f} s")
        finally:
            lock.execute("SELECT pg_advisory_unlock(%s)", [lock_key(template)])

    connection.close()
    settings.DATABASES[ALIAS]["NAME"] = own
    connection.settings_dict["NAME"] = own
    connection.ensure_connection()
    # 0.86.0 review (B2): the runtime role's grants and the append-only and
    # no-delete revokes are applied again on every copy (idempotent), so a
    # restored or reused template never runs the suite with grants that
    # differ from what this code's migrate would give.
    from core.db_roles import apply_runtime_grants

    apply_runtime_grants(using=ALIAS)
    ACTIVE = {
        "template": template,
        "worker": worker,
        "run": str(config.workerinput.get("hoa_test_run_id", "")),
    }
    if serialize:
        connection._test_serialized_contents = creation.serialize_db_to_string()
    return old_name


_CONFIG = None


def _say(text: str) -> None:
    """One line on the worker's own stderr, past pytest's capture so it shows in
    the run's log (CI included): how long the lock wait, the template and the
    copy took. HOA_TEST_TEMPLATE_QUIET=1 silences it."""
    if os.environ.get("HOA_TEST_TEMPLATE_QUIET") == "1":
        return
    import contextlib

    capman = _CONFIG.pluginmanager.getplugin("capturemanager") if _CONFIG else None
    quiet = capman.global_and_fixture_disabled() if capman else contextlib.nullcontext()
    with quiet:
        os.write(2, f"[template_db] {text}\n".encode())


# --- The fingerprint ---------------------------------------------------------------------


def _migration_files() -> list[Path]:
    return sorted(
        p
        for p in ROOT.glob("*/migrations/*.py")
        if not any(part.startswith(".") for part in p.relative_to(ROOT).parts)
    )


def _model_files() -> list[Path]:
    """Every app's models (``models.py``, ``models_*.py``, a ``models/``
    package): the append-only and no-delete registration, the runtime grants
    and the post_migrate hooks read them (0.86.0 review, B2)."""
    out = []
    for pattern in ("*/models.py", "*/models_*.py", "*/models/*.py"):
        out += [
            p
            for p in ROOT.glob(pattern)
            if not any(part.startswith(".") for part in p.relative_to(ROOT).parts)
        ]
    return sorted(set(out))


def _imported_project_files(files: list[Path]) -> set[Path]:
    """The project's own modules the given files import, absolute or relative
    (the append-only trigger SQL, models for field defaults, data-migration
    helpers): a change in them can change what a migration makes without
    changing the migration."""
    found: set[Path] = set()
    for path in files:
        try:
            tree = ast.parse(path.read_text(encoding="utf-8"))
        except (OSError, SyntaxError):
            continue
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                names = [alias.name for alias in node.names]
                anchor = ROOT
            elif isinstance(node, ast.ImportFrom) and (node.module or node.level):
                module = node.module or ""
                names = [module] + [f"{module}.{a.name}".strip(".") for a in node.names]
                anchor = ROOT
                if node.level:
                    anchor = path.parent
                    for _ in range(node.level - 1):
                        anchor = anchor.parent
            else:
                continue
            for name in names:
                if not name:
                    continue
                base = anchor.joinpath(*name.split("."))
                for candidate in (base.with_suffix(".py"), base / "__init__.py"):
                    if candidate.is_file() and "migrations" not in candidate.parts:
                        found.add(candidate.resolve())
    return found


def _packages() -> str:
    """The installed version of every package the requirements pin. Not the others: a PC
    runner's Python keeps packages an earlier pin installed, and no two runners would then
    make the same template (review SIR-524)."""
    from importlib import metadata

    def plain(name: str) -> str:
        return re.sub(r"[-_.]+", "-", name).lower()

    pinned: set[str] = set()
    for path in sorted((ROOT / "requirements").glob("*.txt")):
        text = path.read_text(encoding="utf-8")
        pinned |= {plain(n) for n in re.findall(r"^([A-Za-z0-9][\w.-]*)(?:\[.*?\])?==", text, re.M)}
    # A half-removed package's folder has no name: skipped.
    named = [(d.metadata["Name"], d) for d in metadata.distributions() if d.metadata]
    found = {plain(name): d.version for name, d in named if name}
    return "\n".join(f"{n}=={found[n]}" for n in sorted(found) if not pinned or n in pinned)


def _names_used(tree: ast.AST, module: str) -> set[str] | None:
    """The names a migration uses of ``module`` (dotted), or None when that cannot be told
    from its text (a star import, the module itself handed on)."""
    names: set[str] = set()
    parent, _, last = module.rpartition(".")
    aliases: set[str] = set()  # what the migration calls the module, dotted
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom):
            if node.level:
                return None
            for a in node.names:
                if node.module == module:
                    if a.name == "*":
                        return None
                    names.add(a.name)
                elif node.module == parent and a.name == last:
                    aliases.add(a.asname or last)
        elif isinstance(node, ast.Import):
            aliases |= {a.asname or a.name for a in node.names if a.name == module}
    for alias in aliases:
        seen = used = 0
        for node in ast.walk(tree):
            if isinstance(node, ast.Attribute | ast.Name) and ast.unparse(node) == alias:
                seen += 1
            if isinstance(node, ast.Attribute) and ast.unparse(node.value) == alias:
                used += 1
                names.add(node.attr)
        if seen != used:
            return None
    return names


def _from_elsewhere(node: ast.stmt, made: set[str]) -> set[str]:
    """Names ``node`` reads that neither it, its module's own text nor Python makes."""
    import builtins

    names = [n for n in ast.walk(node) if isinstance(n, ast.Name)]
    own = {n.id for n in names if isinstance(n.ctx, ast.Store)}
    own |= {n.arg for n in ast.walk(node) if isinstance(n, ast.arg)}
    own |= {
        n.name
        for n in ast.walk(node)
        if isinstance(n, ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef | ast.ExceptHandler)
    }
    for n in ast.walk(node):
        if isinstance(n, ast.Import | ast.ImportFrom):
            own |= {(a.asname or a.name).split(".")[0] for a in n.names}
    return {n.id for n in names} - own - made - set(dir(builtins))


def _names_in(node: ast.AST) -> set[str]:
    return {n.id for n in ast.walk(node) if isinstance(n, ast.Name)}


def _used_of(path: Path, names: set[str]) -> str | None:
    """A hash of ``names`` in the module at ``path`` and of every other definition of that
    module they use, or None when one of them is not plainly there."""
    try:
        body = ast.parse(path.read_text(encoding="utf-8")).body
    except (OSError, SyntaxError):
        return None
    made: dict[str, list[ast.stmt]] = {}
    stars: list[ast.stmt] = []
    for node in body:
        if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef):
            found = {node.name}
        elif isinstance(node, ast.Import | ast.ImportFrom):
            found = {(a.asname or a.name).split(".")[0] for a in node.names}
            if "*" in found:
                stars.append(node)
                continue
        else:  # an assignment, or a block that makes names (if, try, with, for)
            found = {
                n.id
                for n in ast.walk(node)
                if isinstance(n, ast.Name) and isinstance(n.ctx, ast.Store)
            }
            found |= {
                n.name
                for n in ast.walk(node)
                if isinstance(n, ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef)
            }
            # It makes no name: it may change one that was imported (``REG.update(...)``).
            found = found or _names_in(node)
        for name in found:
            made.setdefault(name, []).append(node)
    # ``X.update(...)``, a loop that fills X, a call or a decorator that does: each statement counts
    # as part of everything of this module it reaches. (A class body or default argument
    # that does is not followed: no module migrations use has one.)
    plain = (ast.Import, ast.ImportFrom)
    own = {n for n, nodes in made.items() if not any(isinstance(x, plain) for x in nodes)}
    reads = {n: set().union(*(_names_in(x) for x in made[n])) & own for n in own}
    definition = (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)
    for node in body:
        if isinstance(node, plain):
            continue
        parts_read = node.decorator_list if isinstance(node, definition) else [node]
        reached = set().union(*(_names_in(x) for x in parts_read)) & own
        if not isinstance(node, ast.Assign | ast.AnnAssign) or any(
            isinstance(n, ast.Call) for n in ast.walk(node)
        ):
            todo_reach = list(reached)
            while todo_reach:
                more = reads[todo_reach.pop()] - reached
                reached |= more
                todo_reach += more
        for name in reached:
            if node not in made[name]:
                made[name].append(node)
    if not names <= set(made):
        return None
    todo, seen = sorted(names), set(names)
    parts: dict[int, str] = {}  # by place in the file
    while todo:
        for node in made[todo.pop()]:
            place = body.index(node)
            if place in parts:
                continue
            parts[place] = ast.dump(node)
            used = {n.id for n in ast.walk(node) if isinstance(n, ast.Name)} & set(made)
            # A name inside a text counts too (getattr, a model named by its text).
            used |= {
                n.value
                for n in ast.walk(node)
                if isinstance(n, ast.Constant) and isinstance(n.value, str) and n.value in made
            }
            todo += sorted(used - seen)
            seen |= used
            if stars and _from_elsewhere(node, set(made)):
                return None  # it may come from a star import
    for star in stars:  # one that makes a name used here again
        source = ROOT.joinpath(*(star.module or "").split(".")).with_suffix(".py")
        if star.level or not source.is_file():
            return None
        if seen & set(re.findall(r"^(?:def|class|)\s*(\w+)", source.read_text("utf-8"), re.M)):
            return None
    text = "\0".join(parts[place] for place in sorted(parts))
    return "names:" + hashlib.sha256(text.encode()).hexdigest()


def _imported_marks(migrations: list[Path]) -> dict[str, str]:
    """For every project module these migrations import: a hash of what they use of it, or
    of the whole file when that cannot be told."""
    wanted: dict[Path, set[str] | None] = {}
    for migration in migrations:
        imported = _imported_project_files([migration])  # none when it cannot be read
        if not imported:
            continue
        tree = ast.parse(migration.read_text(encoding="utf-8"))
        for path in imported:
            module = ".".join(path.relative_to(ROOT).with_suffix("").parts)
            names = _names_used(tree, module)
            before = wanted.get(path, set())
            wanted[path] = None if names is None or before is None else before | names
    return {
        str(path.relative_to(ROOT)): (names and _used_of(path, names)) or _sha(path)
        for path, names in sorted(wanted.items())
    }


def fingerprint(server_version: str) -> str:
    """What the migrated template is made from, hashed (see the module's text)."""
    digest = hashlib.sha256(FORMAT.encode())
    migrations = _migration_files()
    models = _model_files()
    hooks = [ROOT / "core" / "db_roles.py", ROOT / "core" / "apps.py"]
    sources = sorted(
        {
            *migrations,
            *_imported_project_files(migrations),
            *models,
            *_imported_project_files([*models, *hooks]),
            *hooks,
            Path(__file__).resolve(),
            ROOT / "docker" / "postgres" / "init-roles.sh",
        }
    )
    for path in sources:
        digest.update(b"\0" + str(path.relative_to(ROOT)).encode() + b"\0")
        digest.update(path.read_bytes() if path.is_file() else b"<missing>")
    for part in (
        _packages(),
        server_version,
        os.environ.get("HOA_TEST_PG_IMAGE", ""),
        str(getattr(settings, "DB_APP_ROLE", "") or ""),
    ):
        digest.update(b"\0" + part.encode())
    return f"{FORMAT}:{digest.hexdigest()[:40]}"


def _sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest() if path.is_file() else "<missing>"


def _environment_mark(server_version: str) -> str:
    """Everything a template is made from except the project's own migrations and
    the modules they import: this format, the roles script, the installed packages
    (their migrations included), the server and its image, the runtime role."""
    digest = hashlib.sha256(FORMAT.encode())
    for part in (
        _sha(ROOT / "docker" / "postgres" / "init-roles.sh"),
        _packages(),
        server_version,
        os.environ.get("HOA_TEST_PG_IMAGE", ""),
        str(getattr(settings, "DB_APP_ROLE", "") or ""),
    ):
        digest.update(b"\0" + part.encode())
    return digest.hexdigest()[:40]


def manifest(server_version: str) -> dict:
    """What a kept dump was migrated from, file by file (``<fingerprint>.json`` beside
    it): a later run whose migrations only add to these can restore it and apply
    just the new ones (``_restore_and_migrate``)."""
    migrations = _migration_files()
    return {
        "format": FORMAT,
        "environment": _environment_mark(server_version),
        "migrations": {str(p.relative_to(ROOT)): _sha(p) for p in migrations},
        "imported": _imported_marks(migrations),
    }


def extends(base: dict, now: dict) -> bool:
    """``now`` only adds migrations to ``base``: the same environment, every migration
    the base applied still on disk byte for byte, and everything those migrations use of
    the project's modules unchanged (a data migration reads it when it runs)."""
    if base.get("format") != now["format"] or base.get("environment") != now["environment"]:
        return False
    old = base.get("migrations")
    imported = base.get("imported")
    if not isinstance(old, dict) or not isinstance(imported, dict) or not old:
        return False
    if any(now["migrations"].get(path) != sha for path, sha in old.items()):
        return False
    return _imported_marks([ROOT / path for path in old]) == imported


# --- Building, restoring and storing the template ------------------------------------------


def _restore_or_build(
    connection, lock, template: str, mark: str, server_version: str, verbosity: int
) -> str:
    """Make the template for this fingerprint: from the store when it has a dump
    that restores into a fully migrated database, otherwise by migrating (and
    then storing it). Returns how, for the log line."""
    store = Store.from_environment(connection, server_version)
    if store is not None:
        for dump in store.dumps_for(mark):
            try:
                _restore(connection, lock, template, store, dump)
                if not _fully_migrated(connection, template):
                    reason = "not fully migrated"
                elif not _protected(connection, template):
                    reason = "append-only triggers missing"
                else:
                    _mark(lock, connection, template, mark)
                    store.share(dump)
                    return f"restored from {dump.name}"
            except (OSError, subprocess.SubprocessError, RuntimeError) as exc:
                reason = f"{type(exc).__name__}: {str(exc)[-300:]}"
            _say(f"stored template {dump.name} not used ({reason}); building afresh")
            dump.unlink(missing_ok=True)
            store.manifest_path(dump).unlink(missing_ok=True)
        if not store.writable:
            # A pull request's run (0.92.1, D-SPEED G): main's newest kept template
            # whose migrations this branch only adds to, plus the new ones. Never
            # stored, so every kept dump stays a build from zero.
            how = _restore_and_migrate(connection, lock, template, mark, store, server_version)
            if how:
                _save_shared(store, template, mark, None)
                return how
    _build_template(connection, template, mark, verbosity)
    if store is None:
        return "migrated"
    if not store.writable:
        _save_shared(store, template, mark, manifest(server_version))
        return "migrated (the store is read-only for this run)"
    try:
        store.save(template, mark, manifest(server_version))
        store.share(store.path_for(mark))
    except (OSError, subprocess.SubprocessError, RuntimeError) as exc:
        _say(f"template not stored ({type(exc).__name__}: {str(exc)[-300:]})")
        return "migrated"
    return f"migrated and stored as {store.path_for(mark).name}"


def _save_shared(store: Store, template: str, mark: str, made_from: dict | None) -> None:
    """Keep this template in the shared copy; a fault only costs the next run its time."""
    if store.shared is None:
        return
    try:
        store.save(template, mark, made_from, store.shared)
    except (OSError, subprocess.SubprocessError, RuntimeError) as exc:
        _say(f"template not shared ({type(exc).__name__}: {str(exc)[-300:]})")


def _build_template(connection, template: str, mark: str, verbosity: int) -> None:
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
        _mark(cursor, connection, template, mark)


def _restore_and_migrate(
    connection, lock, template: str, mark: str, store: Store, server_version: str
) -> str:
    """Restore the kept dump this tree extends with the most migrations, then
    ``migrate`` it forward; checked like any restored template (fully migrated,
    every append-only trigger). Returns how, or "" when there is none or it failed
    (the caller builds from zero)."""
    now = manifest(server_version)
    best = store.best_base(now)
    if best is None:
        return ""
    dump, applied = best
    new = len(now["migrations"]) - applied
    try:
        _restore(connection, lock, template, store, dump)
        _migrate_forward(connection, template)
        if not _fully_migrated(connection, template):
            reason = "not fully migrated"
        elif not _protected(connection, template):
            reason = "append-only triggers missing"
        else:
            _mark(lock, connection, template, mark)
            return f"restored from {dump.name} and migrated {new} newer migration files"
    except Exception as exc:  # any failure: build from zero
        reason = f"{type(exc).__name__}: {str(exc)[-300:]}"
    _say(f"stored template {dump.name} plus new migrations not used ({reason}); building afresh")
    lock.execute(f"DROP DATABASE IF EXISTS {connection.ops.quote_name(template)}")
    return ""


def _migrate_forward(connection, template: str) -> None:
    """``migrate`` on the restored template, as Django's test set-up runs it."""
    from django.core.management import call_command

    own = connection.settings_dict["NAME"]
    connection.close()
    settings.DATABASES[ALIAS]["NAME"] = template
    connection.settings_dict["NAME"] = template
    try:
        call_command("migrate", verbosity=0, interactive=False, database=ALIAS, run_syncdb=True)
    finally:
        connection.close()
        settings.DATABASES[ALIAS]["NAME"] = own
        connection.settings_dict["NAME"] = own


def _mark(cursor, connection, template: str, mark: str) -> None:
    cursor.execute(f"COMMENT ON DATABASE {connection.ops.quote_name(template)} IS %s", [mark])


def _restore(connection, lock, template: str, store: Store, dump: Path) -> None:
    quote = connection.ops.quote_name
    owner = connection.settings_dict["USER"]
    lock.execute(f"DROP DATABASE IF EXISTS {quote(template)}")
    lock.execute(f"CREATE DATABASE {quote(template)} OWNER {quote(owner)}")
    try:
        store.restore(template, dump)
    except BaseException:
        lock.execute(f"DROP DATABASE IF EXISTS {quote(template)}")
        raise


def _connect(connection, template: str):
    import psycopg

    params = connection.settings_dict
    return psycopg.connect(
        host=params.get("HOST") or "localhost",
        port=params.get("PORT") or 5432,
        dbname=template,
        user=params["USER"],
        password=params.get("PASSWORD") or "",
        autocommit=True,
    )


def _fully_migrated(connection, template: str) -> bool:
    """Every migration on disk (every app's, Django's and the packages' too) is
    recorded as applied in the restored template."""
    from django.db.migrations.loader import MigrationLoader

    wanted = set(MigrationLoader(None, ignore_no_migrations=True).graph.nodes)
    with _connect(connection, template) as conn:
        applied = set(conn.execute("SELECT app, name FROM django_migrations").fetchall())
    return bool(wanted) and wanted <= applied


def append_only_triggers() -> set[tuple[str, str]]:
    """(table, trigger) for every append-only model: the row and the TRUNCATE
    trigger its migration installs (core/append_only.py)."""
    from django.apps import apps

    from core.append_only import AppendOnlyModel

    out: set[tuple[str, str]] = set()
    for model in apps.get_models():
        if issubclass(model, AppendOnlyModel) and not model._meta.proxy:
            table = model._meta.db_table
            out |= {(table, f"{table}_append_only_row"), (table, f"{table}_append_only_truncate")}
    return out


def _protected(connection, template: str) -> bool:
    """The template carries every append-only trigger (0.86.0 review, B2/E1): a
    restored dump or a kept template that lost one is never used."""
    wanted = append_only_triggers()
    try:
        with _connect(connection, template) as conn:
            found = set(
                conn.execute(
                    "SELECT c.relname, t.tgname FROM pg_trigger t"
                    " JOIN pg_class c ON c.oid = t.tgrelid WHERE NOT t.tgisinternal"
                ).fetchall()
            )
    except Exception:  # a template that cannot be read is not used
        return False
    return bool(wanted) and wanted <= found


class Store:
    """Template dumps kept on disk between runs, one per fingerprint."""

    def __init__(
        self,
        folder: Path,
        connection,
        container: str = "",
        writable: bool = True,
        shared: Path | None = None,
    ):
        self.folder = folder
        self.shared = shared
        self.container = container
        # 0.86.0 review (E1): only main's own runs write dumps
        # (HOA_TEST_TEMPLATE_STORE_WRITE, .github/scripts/test_database.sh).
        self.writable = writable
        params = connection.settings_dict
        self.user = params["USER"]
        self.password = params.get("PASSWORD") or ""
        self.host = params.get("HOST") or "localhost"
        self.port = str(params.get("PORT") or 5432)

    @classmethod
    def from_environment(cls, connection, server_version: str) -> Store | None:
        folder = os.environ.get("HOA_TEST_TEMPLATE_STORE", "").strip()
        shared = os.environ.get("HOA_TEST_TEMPLATE_SHARED", "").strip()
        if not folder and not shared:
            return None
        container = os.environ.get("HOA_TEST_PG_CONTAINER", "").strip()
        # Only the shared copy (GitHub's runners): there is no store to write.
        writable = bool(folder)
        writable = writable and os.environ.get("HOA_TEST_TEMPLATE_STORE_WRITE", "1").strip() == "1"
        both = ROOT / shared if shared else None
        store = cls(Path(folder) if folder else both, connection, container, writable, both)
        if not container and not store.local_tools_match(server_version):
            _say("template store off: no container and no pg_dump of the server's version")
            return None
        for made in store.folders():
            made.mkdir(parents=True, exist_ok=True, mode=0o700)
        return store

    def folders(self) -> list[Path]:
        extra = [self.shared] if self.shared is not None and self.shared != self.folder else []
        return [self.folder, *extra]

    def local_tools_match(self, server_version: str) -> bool:
        """pg_dump and pg_restore on this machine of the server's major version
        (``server_version`` is ``SELECT version()``: "PostgreSQL 16.16 ...")."""
        tools = [shutil.which("pg_dump"), shutil.which("pg_restore")]
        if not all(tools):
            return False
        server_major = server_version.split()[1].split(".")[0]
        for tool in tools:
            out = subprocess.run(  # noqa: S603  # nosec B603 - a fixed tool, no shell
                [tool, "--version"], capture_output=True, text=True, timeout=60
            ).stdout
            words = out.split()
            if not words or words[-1].split(".")[0] != server_major:
                return False
        return True

    def path_for(self, mark: str) -> Path:
        return self.folder / f"{mark.split(':', 1)[1]}.dump"

    def dumps_for(self, mark: str) -> list[Path]:
        """The dumps of this fingerprint: the store's, then the shared copy's."""
        name = self.path_for(mark).name
        return [f / name for f in self.folders() if (f / name).is_file()]

    def share(self, dump: Path) -> None:
        """Put a dump of the store in the shared copy too (it may leave the store, never
        the other way round)."""
        if self.shared is None or dump.parent == self.shared or not dump.is_file():
            return
        target = self.shared / dump.name
        if target.is_file():
            return
        try:
            shutil.copyfile(dump, target)
            if self.manifest_path(dump).is_file():
                shutil.copyfile(self.manifest_path(dump), self.manifest_path(target))
            self.prune(keep=target)
            (self.shared / SHARED_NEW).touch()
        except OSError as exc:
            _say(f"template not shared ({type(exc).__name__})")

    @staticmethod
    def manifest_path(dump: Path) -> Path:
        return dump.with_suffix(".json")

    def best_base(self, now: dict) -> tuple[Path, int] | None:
        """The kept dump with a manifest that ``now`` extends, with the most
        migrations (the fewest left to apply)."""
        best: tuple[Path, int] | None = None
        for dump in [d for f in self.folders() for d in f.glob("*.dump")]:
            try:
                base = json.loads(self.manifest_path(dump).read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            if not isinstance(base, dict) or not extends(base, now):
                continue
            count = len(base["migrations"])
            if best is None or count > best[1]:
                best = (dump, count)
        return best

    def _command(self, tool: str, args: list[str]) -> tuple[list[str], dict]:
        env = {**os.environ, "PGPASSWORD": self.password}
        if self.container:
            # The password reaches the container through the environment
            # (``-e NAME`` with no value), never the command line.
            docker = shutil.which("docker") or "docker"
            command = [docker, "exec", "-i", "-e", "PGPASSWORD", self.container, tool]
            return [*command, "-U", self.user, *args], env
        return [tool, "-h", self.host, "-p", self.port, "-U", self.user, *args], env

    def restore(self, template: str, dump: Path) -> None:
        command, env = self._command(
            "pg_restore",
            ["--no-password", "--exit-on-error", "-d", template],
        )
        with dump.open("rb") as stdin:
            result = subprocess.run(  # noqa: S603  # nosec B603 - fixed tools, no shell
                command, stdin=stdin, capture_output=True, env=env, timeout=TOOL_TIMEOUT
            )
        if result.returncode != 0:
            raise RuntimeError(result.stderr.decode(errors="replace"))

    def save(
        self, template: str, mark: str, made_from: dict | None = None, folder: Path | None = None
    ) -> None:
        """Into the store (main's own runs only), or into the shared copy when given."""
        if folder is None and not self.writable:
            raise RuntimeError("the template store is read-only for this run")
        if folder is not None and folder != self.shared:
            raise RuntimeError("only the shared copy may be named")
        target = (folder or self.folder) / self.path_for(mark).name
        partial = target.with_name(f".{target.name}.{os.getpid()}.part")
        command, env = self._command("pg_dump", ["--no-password", "-Fc", "-d", template])
        try:
            with partial.open("wb") as stdout:
                result = subprocess.run(  # noqa: S603  # nosec B603 - fixed tools, no shell
                    command, stdout=stdout, stderr=subprocess.PIPE, env=env, timeout=TOOL_TIMEOUT
                )
            if result.returncode != 0:
                raise RuntimeError(result.stderr.decode(errors="replace"))
            partial.chmod(0o600)
            partial.replace(target)
        finally:
            partial.unlink(missing_ok=True)
        if made_from is not None:
            sidecar = self.manifest_path(target)
            sidecar.write_text(json.dumps(made_from, sort_keys=True), encoding="utf-8")
            sidecar.chmod(0o600)
        self.prune(keep=target)
        if folder is not None:
            (folder / SHARED_NEW).touch()

    def prune(self, keep: Path) -> None:
        """Keep the newest few dumps (other branches' fingerprints too)."""

        def saved_at(path: Path) -> float:
            try:
                return path.stat().st_mtime
            except FileNotFoundError:  # the PC's other runner pruned it just now (#419 SIR-509)
                return 0.0

        dumps = sorted(keep.parent.glob("*.dump"), key=saved_at, reverse=True)
        for old in [d for d in dumps if d != keep][STORE_KEEP - 1 :]:
            old.unlink(missing_ok=True)
            self.manifest_path(old).unlink(missing_ok=True)


def teardown(old_name: str, verbosity: int) -> None:
    """Drop this worker's copy (the template stays until the next run replaces it)."""
    global ACTIVE
    ACTIVE = None
    connections[ALIAS].creation.destroy_test_db(old_name, verbosity=verbosity, keepdb=False)
