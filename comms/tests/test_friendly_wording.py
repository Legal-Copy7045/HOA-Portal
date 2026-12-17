"""Owner, 2026-12-08: outgoing messages are warm and plain, and carry none of the
portal's internal terms ("recorded as joint", persona keys, "account contact",
"sign-in required", decision numbers). This guard reads every place that sends
mail (the senders ``test_email_inventory`` finds), the SMS and push builders and
the email templates, and fails on a banned term in their text. Docstrings and
comments are not message text and are skipped.

To allow a term in one message, reword it. The list is short on purpose."""

from __future__ import annotations

import ast
import pathlib
import re

from comms.tests import test_email_inventory as inventory

ROOT = pathlib.Path(__file__).resolve().parents[2]

# Plain, case-insensitive phrases that never belong in text a person receives.
BANNED_PHRASES = (
    "recorded as joint",
    "persona",
    "account contact",
    "ownership type",
    "sign-in required",
    "sign in required",
)
# Patterns: a decision number ("D117", "D-KEYS" style) and an internal key shown in
# square brackets ("[mixed_joint]"). The "[Oak Creek Farms HOA]" prefix is a name,
# not a key, and is added by the mail layer.
BANNED_PATTERNS = (
    re.compile(r"\bD1\d\d\b"),
    re.compile(r"\bD-[A-Z]{3,}\b"),
    re.compile(r"\[[a-z]+(?:_[a-z]+)+\]"),
)
TEMPLATE_GLOBS = (
    "templates/**/email/*.txt",
    "templates/**/email/*.html",
    "templates/**/esign/email_*.txt",
)
# Square brackets in a template are a tell for an unrendered internal key.
TEMPLATE_BRACKET = re.compile(r"\[[^\]\n{}]{1,40}\]")
EXTRA_FILES = ("comms/sms.py", "comms/push.py")


def _strings(tree: ast.AST):
    """Every string literal outside docstrings, with its line."""
    docstrings: set[int] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef | ast.Module):
            body = node.body
            if body and isinstance(body[0], ast.Expr) and isinstance(body[0].value, ast.Constant):
                docstrings.add(id(body[0].value))
    for node in ast.walk(tree):
        is_text = isinstance(node, ast.Constant) and isinstance(node.value, str)
        if is_text and id(node) not in docstrings:
            yield node.lineno, node.value


def _problems(text: str) -> list[str]:
    low = text.lower()
    found = [p for p in BANNED_PHRASES if p in low]
    found += [m.group(0) for pat in BANNED_PATTERNS for m in [pat.search(text)] if m]
    return found


def _sender_functions() -> dict[str, set[str]]:
    by_file: dict[str, set[str]] = {}
    for site in inventory.scan():
        path, _, func = site.partition(":")
        by_file.setdefault(path, set()).add(func)
    for extra in EXTRA_FILES:
        by_file.setdefault(extra, set())
    return by_file


def test_no_internal_terms_in_sender_code():
    bad: list[str] = []
    for rel, funcs in sorted(_sender_functions().items()):
        tree = ast.parse((ROOT / rel).read_text())
        scopes = (
            [tree]
            if not funcs
            else [
                n
                for n in ast.walk(tree)
                if isinstance(n, ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef)
                and n.name in funcs
            ]
        )
        for scope in scopes:
            for line, text in _strings(scope):
                for term in _problems(text):
                    bad.append(f"{rel}:{line}: {term!r}")
    assert not bad, "Internal terms in message text (reword them plainly):\n" + "\n".join(bad)


def test_no_internal_terms_in_email_templates():
    bad: list[str] = []
    for pattern in TEMPLATE_GLOBS:
        for path in sorted(ROOT.glob(pattern)):
            text = re.sub(r"\{% comment %\}.*?\{% endcomment %\}", "", path.read_text(), flags=re.S)
            text = re.sub(r"\{[{%#].*?[}%#]\}", "", text, flags=re.S)
            # Mail-program markup nobody reads (D-EMAIL-THEME): Outlook's conditional
            # comments and the style block's attribute selectors.
            text = re.sub(r"<!--.*?-->", "", text, flags=re.S)
            text = re.sub(r"<style\b.*?</style>", "", text, flags=re.S | re.I)
            for term in _problems(text):
                bad.append(f"{path.relative_to(ROOT)}: {term!r}")
            for m in TEMPLATE_BRACKET.finditer(text):
                bad.append(f"{path.relative_to(ROOT)}: {m.group(0)!r}")
    assert not bad, "Internal terms in email templates:\n" + "\n".join(bad)


def test_the_scan_catches_a_banned_term():
    assert _problems("Co-owner recorded as joint [mixed_joint] changed it")
    assert _problems("Your persona sees this (D117)")
    assert not _problems("Pat from your household changed your RSVP to Going.")
