"""Migrations that break the record chain (D-CHAIN), and how they are found.

A migration that drops, renames or retypes a column of an append-only table
(every concrete ``AppendOnlyModel`` and every django-simple-history table,
``core.db_roles.append_only_tables``), or rewrites or deletes its rows, makes
the nightly records check report a mismatch: the sealed rows can no longer be
read back as they were sealed. Such a migration needs the owner's approval and
a new chain run afterwards (Server tasks -> Start a new records integrity run,
``docs/claude/architecture.md``).

:data:`KNOWN` lists every such migration that shipped, with its release and the
tables it changed; a new one must also say why at the top of its file
(``CHAIN_RESTART = "<reason>"``). ``core/tests/test_migration_chain_guard.py``
fails for any other (0.88.0, after 0.86.0's ``community 0046`` shipped without
either). System status uses :data:`KNOWN` to say that a mismatch on exactly
those tables is the expected result of that schema change.
"""

from __future__ import annotations

import inspect
import re
from dataclasses import dataclass


@dataclass(frozen=True)
class Known:
    release: str
    tables: frozenset[str]
    why: str


# (app, migration) -> what it changed. Before D-CHAIN (0.65.0) nothing was
# sealed, so earlier migrations need no new run; they are listed so the guard
# stays exact.
KNOWN: dict[tuple[str, str], Known] = {
    ("community", "0046_one_delivery_choice"): Known(
        "0.86.0",
        frozenset({"community_historicalcontactprofile"}),
        "removed the statement_emails and statement_paper columns from contact history",
    ),
}

# The words a records check problem uses for a dropped or renamed column.
MISSING_COLUMNS = "sealed column(s) no longer exist"

_WRITE_SQL = re.compile(
    r"""\b(?:UPDATE\s+"?(\w+)"?\s+SET|DELETE\s+FROM\s+"?(\w+)"?|TRUNCATE\s+(?:TABLE\s+)?"?(\w+)"?|"""
    r"""ALTER\s+TABLE\s+(?:ONLY\s+)?"?(\w+)"?\s+(?:DROP\s+COLUMN|RENAME\s+(?:COLUMN\s+)?\w+\s+TO|"""
    r"""ALTER\s+(?:COLUMN\s+)?"?\w+"?\s+(?:SET\s+DATA\s+)?TYPE))""",
    re.I,
)
_GET_MODEL = re.compile(
    r"""(\w+)\s*=\s*apps\.get_model\(\s*["'](\w+)["']\s*,\s*["'](\w+)["']\s*\)"""
)
_WRITES = (".update(", ".save(", ".delete(", "bulk_update(", ".raw(")


def expected_mismatch(problems: list[str]) -> list[Known]:
    """The known schema changes that explain every problem, or [] when any
    problem is something else (never a reason to repair anything)."""
    if not problems:
        return []
    found = []
    for problem in problems:
        table = problem.split(":", 1)[0].strip()
        if MISSING_COLUMNS not in problem:
            return []
        match = next((k for k in KNOWN.values() if table in k.tables), None)
        if match is None:
            return []
        if match not in found:
            found.append(match)
    return found


def _append_only_label(app_label: str, model_name: str, state) -> bool:
    """Whether app_label.model_name is append-only: in today's code, or (a
    model since deleted) by the bases it had in the migration's state."""
    from django.apps import apps
    from simple_history.models import HistoricalChanges

    from core.append_only import AppendOnlyModel

    try:
        model = apps.get_model(app_label, model_name)
    except LookupError:
        model = None
    if model is not None:
        return issubclass(model, (AppendOnlyModel, HistoricalChanges)) and not model._meta.proxy
    model_state = state.models.get((app_label, model_name.lower()))
    if model_state is None:
        return False
    for base in model_state.bases:
        name = base if isinstance(base, str) else getattr(base, "__name__", "")
        if "AppendOnly" in name or "HistoricalChanges" in name:
            return True
    return model_name.lower().startswith("historical")


def _python_writes(code, append_only_models: set[tuple[str, str]]) -> list[str]:
    """Lines of a RunPython function that change or delete rows of an
    append-only model (inserts are fine): a write on a variable bound to one,
    or on a loop variable over one."""
    try:
        source = inspect.getsource(code)
    except (OSError, TypeError):
        return []
    names = {
        var
        for var, app, model in _GET_MODEL.findall(source)
        if (app, model.lower()) in append_only_models
    }
    if not names:
        return []
    loops = set()
    for name in names:
        loops |= set(re.findall(rf"for\s+(\w+)\s+in\s+{name}\b", source))
    watched = names | loops
    out = []
    for line in source.splitlines():
        if not any(w in line for w in _WRITES):
            continue
        if any(re.search(rf"\b{re.escape(n)}\b", line) for n in watched):
            out.append(line.strip())
    return out


def _type_of(field, connection) -> str:
    """The column's type as the chain reads it: a longer or shorter
    varchar, or a foreign key becoming one-to-one, keeps every stored value
    as it was sealed; a new base type does not."""
    if field.is_relation:
        return "relation"
    return re.sub(r"\(.*\)", "", str(field.db_type(connection))).strip()


def breaking_operations(app_label: str, migration, state) -> list[str]:
    """What in ``migration`` breaks the chain of an append-only table, given
    the project state before it."""
    from django.db import connection, migrations

    from core.db_roles import append_only_tables

    tables = append_only_tables()
    models = {(a, m) for (a, m) in state.models if _append_only_label(a, m, state)}
    out = []
    for op in migration.operations:
        if isinstance(op, (migrations.RemoveField, migrations.RenameField)):
            if (app_label, op.model_name.lower()) in models:
                out.append(f"{type(op).__name__} {op.model_name}")
        elif isinstance(op, migrations.AlterField):
            if (app_label, op.model_name.lower()) in models:
                old = state.models[(app_label, op.model_name.lower())].fields.get(op.name)
                if old is not None and _type_of(old, connection) != _type_of(op.field, connection):
                    out.append(f"AlterField {op.model_name}.{op.name} (type)")
        elif isinstance(op, migrations.RunSQL):
            sqls = op.sql if isinstance(op.sql, (list, tuple)) else [op.sql]
            for sql in sqls:
                text = sql if isinstance(sql, str) else str(sql[0] if sql else "")
                for groups in _WRITE_SQL.findall(text):
                    table = next(g for g in groups if g)
                    if table in tables:
                        out.append(f"RunSQL on {table}")
        elif isinstance(op, migrations.RunPython):
            for line in _python_writes(op.code, models):
                out.append(f"RunPython: {line[:80]}")
        state = state.clone()
        op.state_forwards(app_label, state)
    return out


def scan() -> dict[tuple[str, str], list[str]]:
    """Every migration of every app that breaks an append-only table's chain."""
    from django.db.migrations.loader import MigrationLoader

    loader = MigrationLoader(None, ignore_no_migrations=True)
    found = {}
    for key, migration in sorted(loader.disk_migrations.items()):
        state = loader.project_state(key, at_end=False)
        hits = breaking_operations(key[0], migration, state)
        if hits:
            found[key] = hits
    return found
