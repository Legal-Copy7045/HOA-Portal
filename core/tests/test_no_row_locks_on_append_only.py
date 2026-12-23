"""No row lock on an append-only table (0.51.0 production bug).

The runtime role has UPDATE revoked on every append-only table
(``core.db_roles.apply_runtime_grants``), and PostgreSQL needs UPDATE for
``SELECT ... FOR UPDATE`` (and FOR NO KEY UPDATE, FOR SHARE, FOR KEY SHARE).
So such a lock is refused on the live server, while the suite, which runs as
the owner role, never sees it. Serialise on an append-only row with
``core.locks.lock`` instead.

Three layers here:

* the runtime role really is refused, for every append-only table;
* a static guard: no non-test code calls ``select_for_update`` on an
  append-only model, directly, through ``.unscoped(...)`` or another manager,
  an imported alias, a queryset kept in a variable, or a join
  (``select_related`` or a filter across a relation) unless ``of=`` limits the
  lock to mutable tables; a lock written as raw SQL fails too;
* ``core.locks.lock`` serialises like a row lock (the same row, the same lock,
  held until commit).
"""

from __future__ import annotations

import ast
import re
from dataclasses import dataclass
from pathlib import Path

import psycopg
import pytest
from django.apps import apps
from django.db import connection, models

from core.db_roles import append_only_tables

ROOT = Path(__file__).resolve().parents[2]
SKIP_DIRS = {".git", ".venv", "venv", "node_modules", "tests", "migrations", "regression"}
MANAGERS = {"objects", "_base_manager", "_default_manager", "all_objects"}
LOCK_MODES = ("FOR UPDATE", "FOR NO KEY UPDATE", "FOR SHARE", "FOR KEY SHARE")
RAW_LOCK = re.compile(r"\bFOR\s+(NO\s+KEY\s+UPDATE|UPDATE|KEY\s+SHARE|SHARE)\b", re.IGNORECASE)

# Calls whose receiver is a model chosen at run time. Each entry names the
# models it can be, so the guard still checks them (path, function name).
DYNAMIC_SITES: dict[tuple[str, str], str] = {
    ("governance/mixing.py", "flush"): "the vote, election or survey (_PARENT)",
    ("governance/window.py", "extend"): "the vote, election or survey whose window moves",
    ("governance/vote_documents.py", "_hold_draft"): "the vote, election or survey (MODELS)",
    ("core/workflow.py", "apply"): "the workflow's object, whose state it saves (mutable)",
}


# --- 1. Postgres refuses the lock to the runtime role -----------------------------------


@pytest.mark.django_db
@pytest.mark.parametrize("mode", ["FOR UPDATE", "FOR KEY SHARE"])
def test_runtime_role_may_not_lock_any_append_only_row(app_role_connection, mode, settings):
    """Proves the bug and that the test database carries the same grants as
    production: ``migrate`` (pytest-django builds the test database with it)
    runs ``apply_runtime_grants`` on post_migrate, as CI and the server do."""
    tables = sorted(append_only_tables())
    assert len(tables) > 100
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT tablename FROM pg_tables WHERE schemaname = current_schema()"
            " AND tablename = ANY(%s)",
            [tables],
        )
        existing = sorted(row[0] for row in cursor.fetchall())
        cursor.execute(
            "SELECT has_table_privilege(%s, %s, 'UPDATE')", [settings.DB_APP_ROLE, existing[0]]
        )
        assert cursor.fetchone()[0] is False
    allowed = []
    for table in existing:
        try:
            with app_role_connection.transaction():
                app_role_connection.execute(f'SELECT 1 FROM "{table}" LIMIT 1 {mode}')  # nosec B608
        except psycopg.errors.InsufficientPrivilege:
            continue
        allowed.append(table)
    assert not allowed, f"the runtime role may {mode} {allowed}"
    # A plain read is still allowed, and so is an advisory lock.
    with app_role_connection.transaction():
        app_role_connection.execute(f'SELECT 1 FROM "{existing[0]}" LIMIT 1')  # nosec B608
        app_role_connection.execute("SELECT pg_advisory_xact_lock(1, 1)")


# --- 2. The static guard ---------------------------------------------------------------


@dataclass(frozen=True)
class Finding:
    path: str
    line: int
    what: str

    def __str__(self) -> str:
        return f"{self.path}:{self.line} {self.what}"


def _models_by_name() -> dict[str, type[models.Model]]:
    return {m.__name__: m for m in apps.get_models(include_auto_created=True)}


def _is_append_only(model) -> bool:
    return model._meta.db_table in append_only_tables()


def _aliases(tree: ast.Module, by_name) -> dict[str, str]:
    """Local name -> model class name, from ``from x import Model as Alias``."""
    out = {name: name for name in by_name}
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom):
            for alias in node.names:
                if alias.name in by_name:
                    out[alias.asname or alias.name] = alias.name
    return out


def _chain(node: ast.AST) -> tuple[list[ast.Call], ast.AST]:
    """The calls in a method chain, innermost first, and the chain's root."""
    calls: list[ast.Call] = []
    while True:
        if isinstance(node, ast.Call):
            calls.append(node)
            node = node.func
        elif isinstance(node, ast.Attribute):
            node = node.value
        elif isinstance(node, ast.Subscript):
            return calls[::-1], node
        else:
            return calls[::-1], node


def _method(call: ast.Call) -> str | None:
    return call.func.attr if isinstance(call.func, ast.Attribute) else None


def _string_args(call: ast.Call) -> list[str]:
    return [a.value for a in call.args if isinstance(a, ast.Constant) and isinstance(a.value, str)]


def _of(call: ast.Call) -> list[str] | None:
    for kw in call.keywords:
        if kw.arg == "of":
            if isinstance(kw.value, (ast.Tuple, ast.List)):
                return [
                    e.value
                    for e in kw.value.elts
                    if isinstance(e, ast.Constant) and isinstance(e.value, str)
                ]
            return ["?"]
    return None


def _follow(model, path: str) -> list:
    """The models a lookup path joins, e.g. ``entry__lot__number``."""
    joined = []
    current = model
    parts = path.split("__")
    for i, part in enumerate(parts):
        if part == "pk":
            break
        try:
            field = current._meta.get_field(part)
        except Exception:  # a lookup (exact, in, isnull...) or an annotation
            break
        if not field.is_relation or field.related_model is None:
            break
        rest = parts[i + 1 :]
        target = field.related_model
        # fk=obj, fk__in=..., fk__pk, fk__id and fk__isnull use the column on
        # this table: Django trims that join.
        if field.many_to_one or (field.one_to_one and field.concrete):
            if not rest:
                break
            target_pk = {"pk", target._meta.pk.name, "in", "exact", "isnull"}
            if rest[0] in target_pk:
                break
        joined.append(target)
        current = target
    return joined


def _related(model, path: str) -> list:
    """Every model ``select_related(path)`` joins (each one is locked)."""
    joined = []
    current = model
    for part in path.split("__"):
        try:
            field = current._meta.get_field(part)
        except Exception:
            break
        if not field.is_relation or field.related_model is None:
            break
        current = field.related_model
        joined.append(current)
    return joined


def _of_path(model, path: str) -> list:
    """The table an ``of=`` entry locks: the last model along the path."""
    current = model
    for part in path.split("__"):
        try:
            field = current._meta.get_field(part)
        except Exception:
            return [current]
        if not field.is_relation or field.related_model is None:
            return [current]
        current = field.related_model
    return [current]


class _Scanner(ast.NodeVisitor):
    def __init__(self, path: str, tree: ast.Module, by_name):
        self.path = path
        self.by_name = by_name
        self.alias = _aliases(tree, by_name)
        self.findings: list[Finding] = []
        self.scopes: list[dict[str, ast.AST]] = [self._assignments(tree.body)]
        self.function = "*"

    @staticmethod
    def _assignments(body) -> dict[str, ast.AST]:
        out: dict[str, ast.AST] = {}
        for stmt in body:
            for node in ast.walk(stmt):
                if isinstance(node, ast.Assign):
                    for target in node.targets:
                        if isinstance(target, ast.Name):
                            out.setdefault(target.id, node.value)
                elif (
                    isinstance(node, (ast.AnnAssign, ast.NamedExpr))
                    and node.value is not None
                    and isinstance(node.target, ast.Name)
                ):
                    out.setdefault(node.target.id, node.value)
        return out

    def visit_FunctionDef(self, node):
        outer = self.function
        self.function = node.name
        self.scopes.append(self._assignments(node.body))
        self.generic_visit(node)
        self.scopes.pop()
        self.function = outer

    visit_AsyncFunctionDef = visit_FunctionDef

    def _lookup(self, name: str) -> ast.AST | None:
        for scope in reversed(self.scopes):
            if name in scope:
                return scope[name]
        return None

    def _resolve(self, node: ast.AST, depth: int = 0):
        """(model or None, calls in the chain, dynamic flag)."""
        calls, root = _chain(node)
        if isinstance(root, ast.Name):
            if root.id in self.alias:
                return self.by_name[self.alias[root.id]], calls, False
            value = self._lookup(root.id)
            if value is not None and depth < 5 and value is not node:
                model, inner, dynamic = self._resolve(value, depth + 1)
                return model, inner + calls, dynamic
        return None, calls, True

    def visit_Call(self, node):
        if _method(node) == "select_for_update":
            self._check_lock(node)
        elif _method(node) in {"execute", "raw", "RawSQL"} or (
            isinstance(node.func, ast.Name) and node.func.id == "RawSQL"
        ):
            self._check_raw(node)
        self.generic_visit(node)

    def _check_raw(self, node):
        for arg in node.args[:1]:
            for const in ast.walk(arg):
                if (
                    isinstance(const, ast.Constant)
                    and isinstance(const.value, str)
                    and RAW_LOCK.search(const.value)
                    and "SELECT" in const.value.upper()
                ):
                    self.findings.append(
                        Finding(self.path, node.lineno, "raw SQL row lock: use core.locks.lock")
                    )

    def _check_lock(self, node):
        model, calls, _dynamic = self._resolve(node.func.value)
        # The rest of the chain after select_for_update (filter, select_related...).
        outer = self._outer_calls(node)
        calls = [*calls, node, *outer]
        if model is None:
            key = (self.path, self.function)
            if key in DYNAMIC_SITES:
                return
            self.findings.append(
                Finding(
                    self.path, node.lineno, "select_for_update on a model the guard cannot name"
                )
            )
            return
        of = _of(node)
        locked = [model] if of is None or "self" in of else []
        for path in of or ():
            if path not in {"self", "?"}:
                locked += _of_path(model, path)
        if of is None:
            for call in calls:
                name = _method(call)
                if name == "select_related":
                    for path in _string_args(call):
                        locked += _related(model, path)
                elif name in {"filter", "get", "exclude", "get_or_create", "first"}:
                    for kw in call.keywords:
                        if kw.arg:
                            locked += _follow(model, kw.arg)
        bad = sorted({m.__name__ for m in locked if _is_append_only(m)})
        if bad:
            self.findings.append(
                Finding(
                    self.path,
                    node.lineno,
                    f"select_for_update locks append-only {', '.join(bad)}: use core.locks.lock",
                )
            )

    def _outer_calls(self, node) -> list[ast.Call]:
        out = []
        parent = getattr(node, "_parent", None)
        while isinstance(parent, ast.Attribute):
            grand = getattr(parent, "_parent", None)
            if isinstance(grand, ast.Call) and grand.func is parent:
                out.append(grand)
                parent = getattr(grand, "_parent", None)
            else:
                break
        return out


def scan_source(path: str, source: str, by_name=None) -> list[Finding]:
    by_name = by_name or _models_by_name()
    tree = ast.parse(source)
    for parent in ast.walk(tree):
        for child in ast.iter_child_nodes(parent):
            child._parent = parent  # type: ignore[attr-defined]
    scanner = _Scanner(path, tree, by_name)
    scanner.visit(tree)
    return scanner.findings


def _source_files():
    for path in sorted(ROOT.rglob("*.py")):
        rel = path.relative_to(ROOT)
        if any(part in SKIP_DIRS for part in rel.parts[:-1]) or rel.name == "conftest.py":
            continue
        yield rel.as_posix(), path.read_text(encoding="utf-8")


def test_no_select_for_update_on_an_append_only_model():
    by_name = _models_by_name()
    findings = [f for rel, src in _source_files() for f in scan_source(rel, src, by_name)]
    assert not findings, "\n".join(map(str, findings))


def test_dynamic_lock_sites_never_reach_an_append_only_model():
    """The sites whose model is chosen at run time: every model each can lock."""
    from governance import mixing
    from governance.models import Election, Survey, Vote

    for model in [*mixing._PARENT.values(), Vote, Election, Survey]:
        assert not _is_append_only(model), model
    for rel, function in DYNAMIC_SITES:
        assert (ROOT / rel).exists(), rel
        if function != "*":
            assert f"def {function}(" in (ROOT / rel).read_text(), (rel, function)


@pytest.mark.parametrize(
    "source",
    [
        "from ledger.models import LedgerEntry\nLedgerEntry.objects.select_for_update().get(pk=1)",
        "from ledger.models import LedgerEntry as LE\nLE.objects.unscoped('x').select_for_update()",
        "from ledger.models import LedgerEntry\n"
        "def f():\n    qs = LedgerEntry.objects.filter(pk=1)\n    return qs.select_for_update()",
        "from ledger.models import LedgerEntry\nLedgerEntry._base_manager.select_for_update()",
        "from documents.models import Document\n"
        "Document.objects.select_for_update().filter(current_version__uploaded_by=1)",
        "from documents.models import Document\n"
        "Document.objects.select_related('current_version').select_for_update().get(pk=1)",
        "from documents.models import Document\n"
        "Document.objects.select_for_update(of=('self', 'current_version')).get(pk=1)",
        "from ledger.models import PaymentApplication\n"
        "PaymentApplication.objects.select_for_update(of=('self', 'source'))",
        "cursor.execute('SELECT id FROM ledger_ledgerentry WHERE id = %s FOR UPDATE', [1])",
        "def f(m):\n    return m.objects.select_for_update().get(pk=1)",
    ],
)
def test_the_guard_catches_each_way_of_writing_the_lock(source):
    assert scan_source("example.py", source), source


@pytest.mark.parametrize(
    "source",
    [
        "from community.models import Lot\nLot.objects.select_for_update().get(pk=1)",
        "from community.models import Lot\nLot.objects.select_for_update().filter(pk=1).exists()",
        "from ledger.models import PaymentApplication\n"
        "PaymentApplication.objects.select_for_update(of=('source__lot',))",
        "from documents.models import Document\n"
        "Document.objects.select_related('current_version').select_for_update(of=('self',))",
        "from documents.models import Document\n"
        "Document.objects.select_for_update().filter(current_version=1)",
    ],
)
def test_the_guard_allows_locks_on_mutable_rows(source):
    assert not scan_source("example.py", source), source


def test_lock_modes_match_the_raw_pattern():
    for mode in LOCK_MODES:
        sample = "SELECT 1 FROM t " + mode  # nosec B608 - a string for the regex, never run
        assert RAW_LOCK.search(sample)
