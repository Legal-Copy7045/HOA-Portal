"""D170 (0.60.0 review EXP-002): every service that authorizes a board
decision with a shared first/second approval permission says which it is
(``second=``). Without it the board permissions' narrowing was skipped (the
"no context: a page drawing a button" case), so a narrowed-out director could
still void approved invoices, decline refunds or decide change orders."""

from __future__ import annotations

import ast
from pathlib import Path

from core import board_matrix

ROOT = Path(__file__).resolve().parents[2]
# Services only: pages and templates draw buttons without context on purpose.
SERVICE_FILES = [
    p
    for app in ("operations", "ledger", "governance", "community", "core", "comms", "documents")
    for p in (ROOT / app).glob("*.py")
    if not p.name.endswith("_views.py") and p.name not in {"views.py", "templatetags.py"}
]


def _missing_second() -> list[str]:
    found = []
    for path in SERVICE_FILES:
        tree = ast.parse(path.read_text())
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            name = getattr(node.func, "id", None) or getattr(node.func, "attr", None)
            if name != "require" or len(node.args) < 2:
                continue
            action = node.args[1]
            shared = board_matrix.SHARED_SECOND
            if not (isinstance(action, ast.Constant) and action.value in shared):
                continue
            if not any(k.arg == "second" for k in node.keywords):
                found.append(f"{path.relative_to(ROOT)}:{node.lineno} {action.value}")
    return found


def test_every_service_require_of_a_shared_approval_says_first_or_second():
    assert not _missing_second(), _missing_second()
