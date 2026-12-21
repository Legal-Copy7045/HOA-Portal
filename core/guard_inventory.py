"""Inventories of the code that steps around a safety net, each use with its reason.

Two guards (0.90.0) read these, so a new use fails until someone writes down why:

* **Scoping** (``core/scoping_allowlist.yaml``): every ``system_access(...)``,
  ``@internal(...)`` and ``.unscoped(...)`` in production code (not tests,
  migrations or the regression tooling), keyed by file and function, with the
  number of uses and a one-line reason. Reads that have a real actor go through
  ``Model.objects.for_user(actor)`` instead (docs/claude/authorization.md).
* **Dark-mode colors** (``core/css_color_allowlist.yaml``): every hard-coded hex,
  rgb() or hsl() color in a color, background, border, outline, shadow, fill or
  stroke declaration in ``static/css``, keyed by file and rule, outside the
  token blocks (custom properties), dark-only rules and print styles. Colors
  belong in tokens (``:root`` for light, ``schemes.css`` for dark) so dark mode
  follows; an exception (a white QR backing, a badge pair that is the same in
  both modes) is listed with its reason. Also: a ``:hover`` background is only
  inside ``@media (hover: hover)``, so a tapped row on a phone does not stay lit.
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
CSS_COLOR_FILE = ROOT / "core" / "css_color_allowlist.yaml"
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


CSS_COLOR = re.compile(r"#[0-9a-fA-F]{3,8}\b|\b(?:rgb|hsl)a?\(")
CSS_PROPS = re.compile(
    r"^(?:background(?:-color|-image)?|color|border(?:-[a-z-]+)?|outline(?:-color)?|box-shadow"
    r"|fill|stroke|text-decoration-color|caret-color|accent-color)$"
)
DARK_OR_PRINT = re.compile(r'@media print|prefers-color-scheme:\s*dark|data-theme="dark"')


def css_declarations(text: str) -> list[tuple[list[str], str]]:
    """(the enclosing selectors and at-rules, outermost first; one declaration)."""
    text = re.sub(r"/\*.*?\*/", "", text, flags=re.S)
    stack: list[str] = []
    out = []
    buf = ""
    for ch in text:
        if ch == "{":
            stack.append(" ".join(buf.split()))
            buf = ""
        elif ch == "}":
            if buf.strip() and stack:
                out.append((list(stack), buf.strip()))
            if stack:
                stack.pop()
            buf = ""
        elif ch == ";" and stack and not stack[-1].startswith("@"):
            out.append((list(stack), buf.strip()))
            buf = ""
        else:
            buf += ch
    return out


def css_colors(text: str) -> dict[str, dict]:
    """{"<at-rules> selector { property }": {"uses"}} of hard-coded colors outside
    tokens, dark-only rules and print styles."""
    found: dict[str, dict] = {}
    for stack, decl in css_declarations(text):
        prop, _, value = decl.partition(":")
        prop = prop.strip().lower()
        if not value or prop.startswith("--") or not CSS_PROPS.match(prop):
            continue
        if not CSS_COLOR.search(re.sub(r"var\([^()]*\)", "", value)):
            continue
        if DARK_OR_PRINT.search(" ".join(stack)) or stack[-1] == ":root":
            continue
        key = " ".join([*stack[:-1], stack[-1]]) + " { " + prop + " }"
        found.setdefault(key, {"uses": 0, "said": []})["uses"] += 1
    return found


def hover_backgrounds_outside_media(text: str) -> list[str]:
    """``:hover`` rules that set a background outside ``@media (hover: hover)``
    (dark-only and print rules aside): on a phone a tap leaves them lit."""
    out = []
    for stack, decl in css_declarations(text):
        prop = decl.partition(":")[0].strip().lower()
        if not prop.startswith("background") or ":hover" not in stack[-1]:
            continue
        context = " ".join(stack[:-1])
        if "hover: hover" in context or DARK_OR_PRINT.search(" ".join(stack)):
            continue
        out.append(stack[-1])
    return out


def scan_css_colors() -> dict[str, dict[str, dict]]:
    out = {}
    for path in _tracked("static/css/*.css"):
        found = css_colors((ROOT / path).read_text(encoding="utf-8"))
        if found:
            out[path] = found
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


# 0.91.0 (security review C-6 of 0.90.0): a reason must say more than the
# code's own label. The entries of 2026-12-10 whose reason only repeats the
# label are frozen in this file (left alone, never added to); the list may
# only shrink.
LABEL_FROZEN_FILE = ROOT / "core" / "scoping_label_reasons_frozen.txt"


def _norm(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", str(text).lower()).strip()


def label_only(reason: str, said: list[str]) -> bool:
    """Whether ``reason`` only repeats the code's own labels (``said``): the
    whole reason, or each of its ";"-separated parts, is one of the labels."""
    labels = {_norm(s) for s in said if _norm(s)}
    if not labels:
        return False
    parts = {_norm(p) for p in str(reason).split(";") if _norm(p)}
    return bool(parts) and (parts <= labels or _norm(reason) == _norm("; ".join(said)))


def label_repeats(found: dict, allowed: dict) -> set[str]:
    """Every "file :: function" whose allowlist reason only repeats its label."""
    out = set()
    for path, entries in found.items():
        for key, row in entries.items():
            entry = allowed.get(path, {}).get(key) or {}
            if label_only(entry.get("reason") or "", row["said"]):
                out.add(f"{path} :: {key}")
    return out


def load_frozen_counts(path: Path = LABEL_FROZEN_FILE) -> dict[str, int]:
    """{"file :: function": the uses it had when frozen} (C-3 of the 0.91.0
    review: a new use in a frozen function is not frozen). A line is
    "file :: function :: uses"."""
    if not path.exists():
        return {}
    out = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        key, _sep, uses = line.rpartition(" :: ")
        out[key] = int(uses)
    return out


def load_frozen(path: Path = LABEL_FROZEN_FILE) -> set[str]:
    return set(load_frozen_counts(path))


def frozen_digest(path: Path = LABEL_FROZEN_FILE) -> str:
    """sha256 of the frozen list's sorted lines (counts included)."""
    import hashlib

    rows = sorted(f"{k} :: {n}" for k, n in load_frozen_counts(path).items())
    return hashlib.sha256("\n".join(rows).encode()).hexdigest()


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


CSS_HEADER = """Hard-coded colors in static/css outside tokens, dark-only rules and print styles,
each with its reason (core/guard_inventory.py, the dark-mode color guard). Keyed by
file and rule. Use a token (site.css :root for light, schemes.css for dark) instead
of a new entry. New entry: python3 -m core.guard_inventory --write, then replace TODO."""


def main(argv: list[str]) -> int:
    pairs = (
        (SCOPING_FILE, scan_scoping(), SCOPING_HEADER),
        (SAFE_HTML_FILE, scan_safe_html(), SAFE_HEADER),
        (CSS_COLOR_FILE, scan_css_colors(), CSS_HEADER),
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
