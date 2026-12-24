"""D117 (item 2): nothing on the portal tells anyone to run a script or an OS
command. The system admin is assumed to have no OS access: emails, pages, help,
notifications and health messages say the in-app way (Server tasks, Keys and
connections, System status, Settings) or "ask whoever manages the server".

Scans every template and every string literal in the apps' Python modules
(docstrings and comments are not shown to anyone). Allowed: docs/ and infra/
(runbooks and the server's own scripts), tests, migrations, the regression
tooling, and management commands (their text appears only in the terminal of
whoever runs the command, never on a page or in an email).
"""

from __future__ import annotations

import ast
import re
from pathlib import Path

from django.conf import settings

ROOT = Path(settings.BASE_DIR)
PATTERN = re.compile(
    r"\bsudo\b|\.sh\b|\bdocker\b|/opt/|systemctl|manage\.py|\binfra/|journalctl|crontab"
    r"|/etc/|/var/|\.env\b|\bssh\b|\bbash\b",
    re.IGNORECASE,
)
# The printed emergency sheet (D-EMERGENCY-SHEET, owner 2026-12-22) names the commands to
# type when no page opens. Its page and emails still name none: test_emergency_sheet.py
# (test_the_page_names_no_command, test_the_email_goes_once_then_monthly_and_names_the_part).
# community/manuals.py holds the filter that keeps such words out of the assistant's quotes.
ALLOWED_FILES = {"core/emergency_sheet.py", "community/manuals.py"}
ALLOWED_DIRS = {
    "docs",
    "infra",
    "tests",
    "migrations",
    "regression",
    "management",
    "scripts",
    "settings",
    ".venv",
    ".claude",
    "node_modules",
    "staticfiles",
    ".git",
    ".github",
    "docker",
}


def _skipped(path: Path) -> bool:
    parts = set(path.relative_to(ROOT).parts)
    return (
        bool(parts & ALLOWED_DIRS)
        or path.relative_to(ROOT).as_posix() in ALLOWED_FILES
        or path.name.startswith("test_")
        or path.name
        in {
            "conftest.py",
            "manage.py",
        }
    )


def _template_hits() -> list[str]:
    hits = []
    for path in sorted((ROOT / "templates").rglob("*")):
        if path.suffix not in {".html", ".txt"}:
            continue
        for number, line in enumerate(path.read_text().splitlines(), 1):
            if PATTERN.search(line):
                hits.append(f"{path.relative_to(ROOT)}:{number}: {line.strip()[:100]}")
    return hits


def _docstring_ids(tree: ast.AST) -> set[int]:
    ids = set()
    for node in ast.walk(tree):
        if (
            isinstance(node, ast.Module | ast.ClassDef | ast.FunctionDef | ast.AsyncFunctionDef)
            and node.body
            and isinstance(node.body[0], ast.Expr)
            and isinstance(getattr(node.body[0], "value", None), ast.Constant)
        ):
            ids.add(id(node.body[0].value))
    return ids


def _python_hits() -> list[str]:
    hits = []
    for path in sorted(ROOT.rglob("*.py")):
        if _skipped(path):
            continue
        tree = ast.parse(path.read_text())
        docs = _docstring_ids(tree)
        for node in ast.walk(tree):
            if (
                isinstance(node, ast.Constant)
                and isinstance(node.value, str)
                and id(node) not in docs
                and PATTERN.search(node.value)
            ):
                hits.append(f"{path.relative_to(ROOT)}:{node.lineno}: {node.value.strip()[:100]!r}")
    return hits


def test_no_template_mentions_a_script_or_os_command():
    assert _template_hits() == []


def test_no_page_email_or_health_text_in_python_mentions_a_script_or_os_command():
    assert _python_hits() == []


def test_the_scan_catches_what_it_should():
    for text in (
        "run sudo bash infra/poc/set-usps.sh",
        "python manage.py check_stripe",
        "docker compose exec worker",
        "systemctl restart portal",
        "look in /opt/portal",
    ):
        assert PATTERN.search(text), text
    assert not PATTERN.search("Keys and connections, Server tasks and System status")
