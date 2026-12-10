"""Inventories of the code that steps around a safety net, each use with its reason.

Two guards (0.90.0) read these, so a new use fails until someone writes down why:

* **Scoping** (``core/scoping_allowlist.yaml``): every ``system_access(...)``,
  ``@internal(...)`` and ``.unscoped(...)`` in production code (not tests,
  migrations or the regression tooling), keyed by file and function, with the
  number of uses and a one-line reason. Reads that have a real actor go through
  ``Model.objects.for_user(actor)`` instead (docs/claude/authorization.md).
* **Safe HTML** (``core/safe_html_allowlist.yaml``): every ``mark_safe(...)``
  in Python, keyed by file and function, and every ``|safe`` / ``|safeseq`` in
  a template, keyed by template and the expression, each with its reason.

Keys never name line numbers, so ordinary edits do not churn the files. A
changed count fails too: the entry's reason has to be read again.

    python3 -m core.guard_inventory --write   # add new entries (reason "TODO"), drop gone ones

``--write`` never invents a reason: the guard refuses "TODO" until a person
replaces it. Standard library plus PyYAML (already a dev requirement).
"""

from __future__ import annotations

import ast
import re
import shutil
import subprocess  # nosec B404 - git ls-files on this checkout
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SCOPING_FILE = ROOT / "core" / "scoping_allowlist.yaml"
SAFE_HTML_FILE = ROOT / "core" / "safe_html_allowlist.yaml"
TODO = "TODO"

SCOPING_CALLS = frozenset({"system_access", "internal", "unscoped"})
SAFE_CALLS = frozenset({"mark_safe"})
SAFE_FILTER = re.compile(r"\{\{\s*(?P<expr>[^{}]*?)\|\s*safe(?:seq)?\b[^{}]*\}\}")


def _tracked(pattern: str) -> list[str]:
    git = shutil.which("git") or "git"
    out = subprocess.run(  # noqa: S603  # nosec B603 - git ls-files, a fixed command
        [git, "ls-files", pattern], cwd=ROOT, capture_output=True, text=True, check=True
    ).stdout
    return sorted(p for p in out.split() if p)


def is_production(path: str) -> bool:
    """Production Python: not tests, test helpers, migrations or the regression tooling."""
    parts = path.split("/")
    name = parts[-1]
    if parts[0] in ("regression", "docs") or "tests" in parts or "migrations" in parts:
        return False
    return not (name.startswith("test_") or name == "conftest.py")


def _calls(path: str, names: frozenset[str]) -> dict[str, dict]:
    """{qualified function: {"uses": n, "said": [literal reasons]}} for one file."""
    tree = ast.parse((ROOT / path).read_text(encoding="utf-8"), filename=path)
    found: dict[str, dict] = {}
    stack: list[str] = []

    class Visitor(ast.NodeVisitor):
        def _scope(self, node):
            stack.append(node.name)
            self.generic_visit(node)
            stack.pop()

        visit_FunctionDef = visit_AsyncFunctionDef = visit_ClassDef = _scope

        def visit_Call(self, node):
            func = node.func
            name = (
                func.attr
                if isinstance(func, ast.Attribute)
                else func.id
                if isinstance(func, ast.Name)
                else None
            )
            if name in names:
                row = found.setdefault(".".join(stack) or "<module>", {"uses": 0, "said": []})
                row["uses"] += 1
                arg = node.args[0] if node.args else None
                literal = isinstance(arg, ast.Constant) and isinstance(arg.value, str)
                if literal and arg.value not in row["said"]:
                    row["said"].append(arg.value)
            self.generic_visit(node)

    Visitor().visit(tree)
    return found


def scan_scoping() -> dict[str, dict[str, dict]]:
    """{file: {function: {"uses", "said"}}} of every scoping bypass in production code."""
    out = {}
    for path in _tracked("*.py"):
        if is_production(path) and (ROOT / path).exists():
            found = _calls(path, SCOPING_CALLS)
            if found:
                out[path] = found
    return out


def scan_safe_html() -> dict[str, dict[str, dict]]:
    """{file: {function or expression: {"uses"}}}: mark_safe in Python, |safe in templates."""
    out: dict[str, dict[str, dict]] = {}
    for path in _tracked("*.py"):
        if is_production(path) and (ROOT / path).exists():
            found = _calls(path, SAFE_CALLS)
            if found:
                out[path] = found
    for path in _tracked("*.html") + _tracked("*.txt"):
        if "/tests/" in path or path.startswith(("docs/", "regression/")):
            continue
        text = (ROOT / path).read_text(encoding="utf-8", errors="replace")
        for match in SAFE_FILTER.finditer(text):
            expr = " ".join(match.group("expr").split())
            row = out.setdefault(path, {}).setdefault(expr, {"uses": 0, "said": []})
            row["uses"] += 1
    return out


def load(path: Path) -> dict[str, dict[str, dict]]:
    import yaml

    if not path.exists():
        return {}
    data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    return {f: dict(entries or {}) for f, entries in data.items()}


def problems(found: dict, allowed: dict) -> list[str]:
    """What the allowlist does not cover, or covers wrongly. Empty when they agree."""
    out = []
    for path, entries in sorted(found.items()):
        for key, row in sorted(entries.items()):
            entry = allowed.get(path, {}).get(key)
            if entry is None:
                out.append(f"new: {path} :: {key} ({row['uses']} use(s)) has no reason")
                continue
            if entry.get("uses") != row["uses"]:
                out.append(
                    f"changed: {path} :: {key} now has {row['uses']} use(s), the allowlist "
                    f"says {entry.get('uses')}: read the reason again and update the count"
                )
            reason = str(entry.get("reason") or "").strip()
            if not reason or reason.upper().startswith(TODO) or "\n" in reason:
                out.append(f"no reason: {path} :: {key} needs a one-line reason")
    for path, entries in sorted(allowed.items()):
        for key in sorted(entries):
            if key not in found.get(path, {}):
                out.append(f"stale: {path} :: {key} is no longer in the code; remove it")
    return out


def _quote(text: str) -> str:
    return '"' + text.replace("\\", "\\\\").replace('"', '\\"') + '"'


def dump(found: dict, allowed: dict, header: str) -> str:
    """The allowlist text: one line per entry, existing reasons kept, new ones TODO."""
    lines = [*(f"# {h}" if h else "#" for h in header.splitlines()), ""]
    for path in sorted(found):
        lines.append(f"{_quote(path)}:")
        for key in sorted(found[path]):
            row = found[path][key]
            old = allowed.get(path, {}).get(key) or {}
            reason = str(old.get("reason") or "").strip()
            if not reason:
                said = "; ".join(row["said"])[:160]
                reason = f"{TODO}: {said}" if said else TODO
            lines.append(f"  {_quote(key)}: {{uses: {row['uses']}, reason: {_quote(reason)}}}")
    return "\n".join(lines) + "\n"


SCOPING_HEADER = """Scoping bypasses in production code, each with its reason
(core/guard_inventory.py).
Keyed by file and function; "uses" is the number of system_access / @internal /
.unscoped calls there. A read with a real actor uses Model.objects.for_user(actor)
instead. New entry: python3 -m core.guard_inventory --write, then replace TODO."""

SAFE_HEADER = """Unescaped HTML, each with its reason (core/guard_inventory.py): mark_safe in Python
(keyed by file and function) and |safe in templates (keyed by template and expression).
Every piece must be escaped or built by our own code. New entry: python3 -m
core.guard_inventory --write, then replace TODO."""


def main(argv: list[str]) -> int:
    pairs = (
        (SCOPING_FILE, scan_scoping(), SCOPING_HEADER),
        (SAFE_HTML_FILE, scan_safe_html(), SAFE_HEADER),
    )
    status = 0
    for path, found, header in pairs:
        allowed = load(path)
        if "--write" in argv:
            path.write_text(dump(found, allowed, header), encoding="utf-8")
        issues = problems(found, load(path))
        uses = sum(r["uses"] for entries in found.values() for r in entries.values())
        keys = sum(len(entries) for entries in found.values())
        print(f"{path.relative_to(ROOT)}: {uses} uses in {keys} entries, {len(issues)} to fix")
        for issue in issues[:50]:
            print("  " + issue)
        status = status or (1 if issues else 0)
    return status


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
