"""The tests a change affects, strongest first (0.87.0, owner 2026-12-08).

    python3 regression/tools/affected_tests.py [--base origin/main] [--cap 2000]

prints one pytest argument per line (a node id or a test file), for CI's
"Affected tests first" step (``pytest @file``) and for a builder's own run. The
selection, in order of strength, each kind only once:

1. the tests that failed in the last run (``HOA_TEST_FAILFAST_FILE``,
   core/tests/failfast.py);
2. test files the change adds or edits;
3. test files that import a changed module, or a ``services.py`` or
   ``models.py`` that imports one (the apps' public faces, one level up), from
   an import map of the repository built now with ``ast``;
4. test files that name a changed template (``app/page.html``), a URL name
   added or removed in a ``urls.py``, or a string literal added or removed in
   the change (12 to 200 characters, at most 300 of them).

Capped at ``--cap`` tests (each file counted by its ``def test_`` lines, at
least one), taking whole kinds in order and, inside the kind that crosses the
cap, the files with the most matches first. Without git, or when the base is
unknown, nothing but the last run's failures is selected; with an empty diff,
the same. Deleted test files are left out (pytest would refuse them).
"""

from __future__ import annotations

import argparse
import ast
import os
import re
import shutil
import subprocess  # nosec B404 - git, with fixed arguments
import sys
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SKIP_DIRS = {".git", ".venv", "venv", "node_modules", "__pycache__", "staticfiles", "media"}
DEFAULT_CAP = 2000
LITERAL_MIN, LITERAL_MAX, LITERALS_MAX = 12, 200, 300
STRING = re.compile(r"""(?P<q>["'])(?P<s>(?:\\.|(?!(?P=q)).){12,200})(?P=q)""")
URL_NAME = re.compile(r"""\bname\s*=\s*["']([\w:.-]+)["']""")


# --- git ------------------------------------------------------------------------------------


def _git(root: Path, *args: str) -> str | None:
    git = shutil.which("git")
    if git is None:
        return None
    try:
        result = subprocess.run(  # nosec B603 - fixed git arguments
            [git, *args], cwd=root, capture_output=True, text=True, timeout=3 * 3600
        )
    except (OSError, subprocess.SubprocessError):
        return None
    return result.stdout if result.returncode == 0 else None


def changed_files(root: Path, base: str, head: str = "HEAD") -> list[str] | None:
    """Paths the change touches (added, edited, renamed or deleted), or None
    when git or the base is unavailable."""
    out = _git(root, "diff", "--name-only", "--no-renames", f"{base}...{head}")
    if out is None:
        out = _git(root, "diff", "--name-only", "--no-renames", base, head)
    return None if out is None else [line for line in out.splitlines() if line.strip()]


def diff_lines(root: Path, base: str, head: str = "HEAD") -> list[tuple[str, str]]:
    """(path, text) of every added or removed line."""
    out = _git(root, "diff", "-U0", "--no-renames", f"{base}...{head}")
    if out is None:
        out = _git(root, "diff", "-U0", "--no-renames", base, head) or ""
    lines, path = [], ""
    for line in out.splitlines():
        if line.startswith("+++ "):
            path = line[6:] if line.startswith("+++ b/") else ""
        elif line.startswith("--- "):
            if line.startswith("--- a/"):
                path = path or line[6:]
        elif line.startswith(("+", "-")) and not line.startswith(("+++", "---")):
            lines.append((path, line[1:]))
    return lines


# --- the repository -------------------------------------------------------------------------


def python_files(root: Path) -> list[Path]:
    out = []
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [d for d in dirnames if d not in SKIP_DIRS and not d.startswith(".")]
        out += [Path(dirpath) / f for f in filenames if f.endswith(".py")]
    return sorted(out)


def is_test_file(rel: str) -> bool:
    name = rel.rsplit("/", 1)[-1]
    return name.startswith("test_") and name.endswith(".py")


def module_name(rel: str) -> str:
    parts = rel[:-3].split("/")
    if parts[-1] == "__init__":
        parts = parts[:-1]
    return ".".join(parts)


def imports_of(path: Path) -> set[str]:
    """Modules a file imports (``from a.b import c`` gives a.b and a.b.c)."""
    try:
        tree = ast.parse(path.read_text(encoding="utf-8"))
    except (OSError, SyntaxError, UnicodeDecodeError, ValueError):
        return set()
    found: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            found |= {alias.name for alias in node.names}
        elif isinstance(node, ast.ImportFrom) and node.module and not node.level:
            found.add(node.module)
            found |= {f"{node.module}.{alias.name}" for alias in node.names}
    return found


def import_map(root: Path) -> dict[str, set[str]]:
    """Repository-relative path -> the modules it imports."""
    return {str(p.relative_to(root)): imports_of(p) for p in python_files(root)}


def _imports_any(imported: set[str], modules: set[str]) -> bool:
    return any(m in modules or any(m.startswith(x + ".") for x in modules) for m in imported)


def importers(imap: dict[str, set[str]], changed_modules: set[str]) -> set[str]:
    """Test files importing a changed module, or a services.py / models.py that does."""
    if not changed_modules:
        return set()
    faces = {
        module_name(rel)
        for rel, imported in imap.items()
        if rel.rsplit("/", 1)[-1] in ("services.py", "models.py")
        and module_name(rel) not in changed_modules
        and _imports_any(imported, changed_modules)
    }
    wanted = changed_modules | faces
    return {
        rel
        for rel, imported in imap.items()
        if is_test_file(rel) and _imports_any(imported, wanted)
    }


def tests_per_file(root: Path, rel: str) -> int:
    try:
        text = (root / rel).read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return 1
    return max(1, len(re.findall(r"^\s*(?:async\s+)?def test_", text, re.M)))


# --- names a change touches -----------------------------------------------------------------


def template_names(changed: list[str]) -> set[str]:
    """``app/templates/app/page.html`` -> ``app/page.html``."""
    out = set()
    for rel in changed:
        if "/templates/" in f"/{rel}" and rel.endswith((".html", ".txt", ".xml", ".md")):
            out.add(rel.split("templates/", 1)[1])
    return out


def url_names(lines: list[tuple[str, str]]) -> set[str]:
    return {m for path, text in lines if path.endswith("urls.py") for m in URL_NAME.findall(text)}


def literals(lines: list[tuple[str, str]]) -> list[str]:
    """String literals added or removed in Python and template files."""
    found: list[str] = []
    for path, text in lines:
        if not path.endswith((".py", ".html", ".txt")) or is_test_file(path):
            continue
        for m in STRING.finditer(text):
            value = m.group("s")
            if "\\" in value or "{" in value or not re.search(r"[A-Za-z]{3}", value):
                continue
            if LITERAL_MIN <= len(value) <= LITERAL_MAX and value not in found:
                found.append(value)
    return found[:LITERALS_MAX]


def mentions(root: Path, tests: list[str], needles: set[str] | list[str]) -> Counter:
    """Test file -> how many of the needles it names."""
    hits: Counter = Counter()
    if not needles:
        return hits
    for rel in tests:
        try:
            text = (root / rel).read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            continue
        n = sum(1 for needle in needles if needle in text)
        if n:
            hits[rel] = n
    return hits


# --- the selection ---------------------------------------------------------------------------


def last_failed() -> list[str]:
    try:
        sys.path.insert(0, str(ROOT))
        from core.tests import failfast
    except ImportError:
        return []
    # This shard's own list (CI's step sets SHARD; 0.87.0 review, B6).
    return failfast.read(failfast.file_from_environment(os.environ.get("SHARD")))


def select(root: Path, base: str | None, cap: int = DEFAULT_CAP, failed=None) -> list[str]:
    return selection(root, base, cap, failed)[0]


def selection(
    root: Path, base: str | None, cap: int = DEFAULT_CAP, failed=None, head: str = "HEAD"
) -> tuple[list[str], bool]:
    """(the selection, whether it is whole): False when the cap cut it short or
    git could not compare ``base`` with ``head``."""
    failed = list(failed if failed is not None else last_failed())
    chosen: list[str] = []
    counts = 0

    def take(group: list[str], weight=lambda rel: 1) -> bool:
        nonlocal counts
        for arg in group:
            if arg in chosen or any(arg.startswith(c + "::") for c in chosen):
                continue
            n = weight(arg)
            if counts + n > cap and chosen:
                return False
            chosen.append(arg)
            counts += n
        return True

    if not take(failed[:cap]) or len(failed) > cap:
        return chosen, False
    changed = changed_files(root, base, head) if base else None
    if changed is None:
        return chosen, False
    if not changed:
        return chosen, True
    existing = [rel for rel in changed if (root / rel).is_file()]
    imap = import_map(root)
    tests = sorted(rel for rel in imap if is_test_file(rel))
    count = lambda rel: tests_per_file(root, rel)  # noqa: E731
    kinds: list[list[str]] = [sorted(rel for rel in existing if is_test_file(rel))]
    modules = {
        module_name(rel)
        for rel in changed
        if rel.endswith(".py") and not rel.startswith("regression/tools/")
    }  # changed test modules too: other tests import their helpers (D-CI-HALF review SIR-502)
    kinds.append(sorted(importers(imap, modules)))
    lines = diff_lines(root, base, head)
    named = mentions(root, tests, template_names(changed) | url_names(lines))
    named.update(mentions(root, tests, literals(lines)))
    kinds.append([rel for rel, _n in sorted(named.items(), key=lambda kv: (-kv[1], kv[0]))])
    for group in kinds:
        if not take(group, count):
            return chosen, False
    return chosen, True


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--base", default="origin/main", help="what the change is compared with")
    parser.add_argument("--cap", type=int, default=DEFAULT_CAP, help="at most this many tests")
    parser.add_argument("--root", default=str(ROOT))
    args = parser.parse_args(argv)
    for arg in select(Path(args.root), args.base or None, max(1, args.cap)):
        print(arg)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
