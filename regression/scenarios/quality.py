"""The persona suite's quality bar, checked by reading the scenarios' source
(``test_scenario_quality.py``; owner, 2026-12-08: "no quick and dirty").

For every test in ``regression/scenarios/test_*.py`` marked
``@pytest.mark.scenario``:

1. **An outcome, not just a status.** At least one assertion that is not
   about a status code alone: a record, an audit event, an email or letter,
   or what the page says. An assertion is *status-only* when it mentions
   ``status_code``, a name starting with ``status`` or ``REFUSED`` and
   nothing that reads state (rule 2's words).
2. **A refusal leaves nothing behind.** A test that expects a refusal
   (``pytest.raises``, 403 or 404, ``REFUSED``) also asserts on state:
   ``effects`` (``nothing_changed()``, ``audit``, ``emailed``, ``mailings``...),
   a database read (``.objects``, ``.exists()``, ``.count()``), or the state
   of the record it tried to change (``.state``, ``.status``, ``.enabled``...).

Assertions in a module-level helper the test calls count as the test's own
(one level). A test that cannot meet the bar carries
``@pytest.mark.quality_exempt("why")``; the reason is required.
"""

from __future__ import annotations

import ast
from dataclasses import dataclass
from pathlib import Path

HERE = Path(__file__).resolve().parent
STATUS_WORDS = ("status_code", "REFUSED")
STATE_WORDS = {
    "effects",
    "nothing_changed",
    "changes",
    "emailed",
    "emails",
    "letters_for",
    "mailings",
    "audit",
    "runs",
    "objects",
    "exists",
    "count",
    "state",
    "assignment",
    "enabled",
    "refresh_from_db",
    "removed",
    "answer",
    "_ballots",
    "called",
    "call_count",
}
REFUSAL_CODES = {403, 404}


@dataclass
class Problem:
    file: str
    test: str
    rule: str

    def __str__(self) -> str:
        return f"{self.file}::{self.test}: {self.rule}"


def _words(node: ast.AST) -> set[str]:
    out = set()
    for n in ast.walk(node):
        if isinstance(n, ast.Name):
            out.add(n.id)
        elif isinstance(n, ast.Attribute):
            out.add(n.attr)
    return out


def _is_status_word(word: str) -> bool:
    return word in STATUS_WORDS or word.startswith("status")


def _asserts(fn: ast.AST) -> list[ast.Assert]:
    return [n for n in ast.walk(fn) if isinstance(n, ast.Assert)]


def _calls(fn: ast.AST) -> set[str]:
    return {
        n.func.id for n in ast.walk(fn) if isinstance(n, ast.Call) and isinstance(n.func, ast.Name)
    }


def _decorators(fn: ast.FunctionDef) -> list[str]:
    return [ast.unparse(d) for d in fn.decorator_list]


def _expects_refusal(fn: ast.AST) -> bool:
    for n in ast.walk(fn):
        if isinstance(n, ast.Attribute) and n.attr == "raises":
            return True
        if isinstance(n, ast.Name) and n.id == "REFUSED":
            return True
        if isinstance(n, ast.Constant) and n.value in REFUSAL_CODES:
            return True
    return False


def check_source(source: str, file: str = "<scenario>") -> list[Problem]:
    tree = ast.parse(source)
    helpers = {
        n.name: n
        for n in tree.body
        if isinstance(n, ast.FunctionDef) and not n.name.startswith("test_")
    }
    problems = []
    for fn in tree.body:
        if not isinstance(fn, ast.FunctionDef) or not fn.name.startswith("test_"):
            continue
        decorators = _decorators(fn)
        if not any("mark.scenario(" in d for d in decorators):
            continue
        exempt = next((d for d in decorators if "quality_exempt(" in d), None)
        if exempt is not None:
            if "quality_exempt()" in exempt.replace(" ", ""):
                problems.append(Problem(file, fn.name, "quality_exempt needs its reason"))
            continue
        bodies = [fn] + [helpers[c] for c in _calls(fn) if c in helpers]
        asserts = [a for body in bodies for a in _asserts(body)]
        words_per_assert = [_words(a.test) for a in asserts]
        outcome = [
            w for w in words_per_assert if not any(_is_status_word(x) for x in w) or w & STATE_WORDS
        ]
        if not outcome:
            problems.append(
                Problem(file, fn.name, "asserts only a status code: assert an outcome too")
            )
            continue
        if _expects_refusal(fn):
            state = any(w & STATE_WORDS for w in words_per_assert) or any(
                (_words(b) & {"objects", "nothing_changed"}) for b in bodies[1:]
            )
            if not state:
                problems.append(
                    Problem(
                        file,
                        fn.name,
                        "a refusal must also assert that nothing changed "
                        "(effects.nothing_changed(), a database read, or the record's state)",
                    )
                )
    return problems


def check(folder: Path = HERE) -> list[Problem]:
    problems = []
    for path in sorted(folder.glob("test_*.py")):
        problems += check_source(path.read_text(encoding="utf-8"), path.name)
    return problems
