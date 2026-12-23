"""Tests that depend on today's date freeze it (First-pass quality 3, owner
2026-12-09).

A helper whose answer follows the calendar (month ends, statements, the next
charges, a collection timeline, "the year so far") and that reads today's date
when it is not given one passes or fails with the day the suite runs: on the
31st, the 1st, in February or across New Year. A test calling such a helper
either gives it the date or runs on a fixed day: the root conftest's
``fixed_day`` fixture (``pytestmark = pytest.mark.usefixtures("fixed_day")``),
or time_machine (``time_machine.travel`` as a decorator, a ``with`` block or in
a fixture the test uses, or the ``time_machine`` fixture).

The heuristic, found by reading the code rather than by running it:

* date-dependent helpers: public module-level functions outside the tests with
  a ``today``/``on``/``as_of``/``now``/``day`` parameter that defaults to None
  and is filled from the clock (``timezone.localdate()``, ``timezone.now()`` or
  ``localtime()``), whose body does calendar arithmetic (``.month``, ``.year``,
  ``replace(day=...)``, ``monthrange``, weekdays, adding months);
* a call is one by its imported name (``from ledger import dues`` then
  ``dues.current_amount(...)``, or the function imported itself) that leaves
  that parameter out.

A call that cannot be frozen goes in ``ALLOWED`` with its reason.
"""

from __future__ import annotations

import ast
import functools
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SKIP = (".venv", ".claude", "/tests/", "/migrations/", "regression/", "scripts/", "infra/")
DATE_PARAMS = ("today", "on", "as_of", "now", "day")
CLOCK = re.compile(r"localdate\(\)|timezone\.now\(\)|localtime\(\)")
CALENDAR = re.compile(
    r"\.month\b|\.year\b|replace\(day|monthrange|month_end|month_start|weekday\(\)"
    r"|isoweekday|relativedelta|add_months"
    r"|go_live\.paused_words"  # writes the end of a pause as month, day, year
)
FREEZERS = ("fixed_day", "time_machine")

# "path::test" -> why it calls a date-dependent helper on the real date.
ALLOWED: dict[str, str] = {
    "ledger/tests/test_money_067.py::_short": (
        "builds the expected wording with the same helper the page uses, on the same "
        "clock, so the test and the page agree on whether the year shows on any day"
    ),
}


def _module_name(path: Path) -> str:
    return ".".join(path.relative_to(ROOT).with_suffix("").parts)


@functools.cache
def date_dependent_helpers() -> dict[tuple[str, str], tuple[str, int | None]]:
    """(module, function) -> (date parameter, its position or None)."""
    found = {}
    for path in sorted(ROOT.rglob("*.py")):
        rel = "/" + str(path.relative_to(ROOT))
        if any(part in rel for part in SKIP):
            continue
        text = path.read_text()
        try:
            tree = ast.parse(text)
        except SyntaxError:
            continue
        for node in tree.body:
            if not isinstance(node, ast.FunctionDef) or node.name.startswith("_"):
                continue
            args = node.args.args + node.args.kwonlyargs
            pad = [None] * (len(node.args.args) - len(node.args.defaults))
            defaults = pad + list(node.args.defaults) + list(node.args.kw_defaults)
            source = ast.get_source_segment(text, node) or ""
            if not (CLOCK.search(source) and CALENDAR.search(source)):
                continue
            for i, (arg, default) in enumerate(zip(args, defaults, strict=True)):
                if (
                    arg.arg in DATE_PARAMS
                    and isinstance(default, ast.Constant)
                    and default.value is None
                ):
                    position = i if i < len(node.args.args) else None
                    found[(_module_name(path), node.name)] = (arg.arg, position)
                    break
    return found


def _mentions_freezer(node) -> bool:
    text = ast.unparse(node)
    return any(word in text for word in FREEZERS) or "travel(" in text


def _imports(tree) -> dict[str, str]:
    names = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module and not node.level:
            for alias in node.names:
                names[alias.asname or alias.name] = f"{node.module}.{alias.name}"
        elif isinstance(node, ast.Import):
            for alias in node.names:
                if alias.asname:
                    names[alias.asname] = alias.name
    return names


def _is_fixture(node) -> bool:
    return any("fixture" in ast.unparse(d) for d in node.decorator_list)


def _freezing_fixtures(tree) -> set[str]:
    """The module's fixtures that freeze the clock (or use one that does)."""
    fixtures = {
        n.name: n
        for n in ast.walk(tree)
        if isinstance(n, ast.FunctionDef | ast.AsyncFunctionDef) and _is_fixture(n)
    }
    freezing = {name for name, node in fixtures.items() if _mentions_freezer(node)}
    changed = True
    while changed:
        changed = False
        for name, node in fixtures.items():
            if name not in freezing and {a.arg for a in node.args.args} & freezing:
                freezing.add(name)
                changed = True
    return freezing


def _module_frozen(tree, freezing: set[str]) -> bool:
    for node in tree.body:
        marks = isinstance(node, ast.Assign) and any(
            getattr(t, "id", "") == "pytestmark" for t in node.targets
        )
        if marks and _mentions_freezer(node.value):
            return True
        if _autouse_freezer(node, freezing):
            return True
    return False


def _autouse_freezer(node, freezing: set[str]) -> bool:
    return (
        isinstance(node, ast.FunctionDef)
        and node.name in freezing
        and any("autouse=True" in ast.unparse(d) for d in node.decorator_list)
    )


def _scope_frozen(node, freezing: set[str]) -> bool:
    if any(_mentions_freezer(d) for d in node.decorator_list):
        return True
    if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef):
        requested = {a.arg for a in node.args.args}
        if requested & (set(FREEZERS) | freezing):
            return True
    return isinstance(node, ast.ClassDef) and any(
        _autouse_freezer(item, freezing) for item in node.body
    )


def _inside_freezing_with(call, scope) -> bool:
    for node in ast.walk(scope):
        freezes = isinstance(node, ast.With | ast.AsyncWith) and any(
            _mentions_freezer(item.context_expr) for item in node.items
        )
        if freezes and any(child is call for child in ast.walk(node)):
            return True
    return False


def calls_in(tree, rel: str, helpers) -> list[str]:
    """The module's calls of a date-dependent helper on the real date."""
    names = _imports(tree)
    freezing = _freezing_fixtures(tree)
    if _module_frozen(tree, freezing):
        return []
    out = []

    def visit(node, stack):
        if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef):
            if _scope_frozen(node, freezing):
                return
            stack = [*stack, node]
        if isinstance(node, ast.Call):
            func, full = node.func, None
            if isinstance(func, ast.Name):
                full = names.get(func.id)
            elif isinstance(func, ast.Attribute) and isinstance(func.value, ast.Name):
                base = names.get(func.value.id)
                full = f"{base}.{func.attr}" if base else None
            module, _, name = (full or "").rpartition(".")
            spec = helpers.get((module, name))
            if spec:
                param, position = spec
                given = any(k.arg in (param, None) for k in node.keywords) or (
                    position is not None and len(node.args) > position
                )
                if not given and not any(_inside_freezing_with(node, s) for s in stack):
                    where = stack[-1].name if stack else "<module>"
                    out.append(f"{rel}:{node.lineno} {rel}::{where} -> {full}")
        for child in ast.iter_child_nodes(node):
            visit(child, stack)

    visit(tree, [])
    return out


def unfrozen_calls(helpers=None) -> list[str]:
    """ "path:line path::test -> module.helper" for every call on the real date."""
    helpers = date_dependent_helpers() if helpers is None else helpers
    out = []
    for path in sorted(ROOT.rglob("test*.py")):
        rel = str(path.relative_to(ROOT))
        if any(part in "/" + rel for part in (".venv", ".claude")):
            continue
        out += calls_in(ast.parse(path.read_text()), rel, helpers)
    return out


def test_the_heuristic_finds_the_known_date_dependent_helpers():
    helpers = date_dependent_helpers()
    for known in (
        ("ledger.collection_policy", "timeline"),
        ("ledger.services", "upcoming_charges"),
        ("ledger.dues", "current_amount"),
    ):
        assert known in helpers, known
    assert len(helpers) >= 15


def test_the_heuristic_sees_each_way_of_freezing():
    tree = ast.parse(
        "import time_machine\n"
        "from ledger import dues\n"
        "@pytest.fixture\n"
        "def frozen():\n"
        "    with time_machine.travel(X):\n"
        "        yield\n"
        "def test_a():\n"
        "    dues.current_amount(lot)\n"
        "def test_b(frozen):\n"
        "    dues.current_amount(lot)\n"
        "def test_c(fixed_day):\n"
        "    dues.current_amount(lot)\n"
        "def test_d():\n"
        "    with time_machine.travel(X):\n"
        "        dues.current_amount(lot)\n"
        "def test_e():\n"
        "    dues.current_amount(lot, today=X)\n"
    )
    helpers = {("ledger.dues", "current_amount"): ("today", 1)}
    found = calls_in(tree, "x/tests/test_x.py", helpers)
    assert [line.split(" ")[1] for line in found] == ["x/tests/test_x.py::test_a"]
    marked = ast.parse('pytestmark = pytest.mark.usefixtures("fixed_day")\n' + ast.unparse(tree))
    assert calls_in(marked, "x/tests/test_x.py", helpers) == []


def test_every_date_dependent_helper_runs_on_a_fixed_day():
    """List of calls that read the real date; freeze the test (``fixed_day``) or
    give the helper its date. ALLOWED needs a reason for each entry."""
    found = unfrozen_calls()
    flagged = {line.split(" ")[1] for line in found}
    unexplained = [line for line in found if line.split(" ")[1] not in ALLOWED]
    assert not unexplained, (
        "These tests call a date-dependent helper on the real date: use the fixed_day "
        "fixture (pytestmark = pytest.mark.usefixtures('fixed_day')) or pass the date:\n"
        + "\n".join(unexplained)
    )
    stale = sorted(set(ALLOWED) - flagged)
    assert not stale, f"ALLOWED entries no longer needed: {stale}"


def test_every_allowed_entry_has_a_reason():
    for key, reason in ALLOWED.items():
        assert "::" in key and len(reason.split()) >= 5, key
