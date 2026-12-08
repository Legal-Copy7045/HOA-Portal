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
# Legal notices whose friendly rewording waits for the owner's approval (0.86.0
# integration): they keep main's wording, "sign-in required" included, until
# docs/reviews/friendly-wording-legal-rows.patch is applied, which also empties
# this list. Only that one phrase is allowed, only in these places.
AWAITING_LEGAL_APPROVAL = {
    "governance/elections.py:_email_nominee",
    "governance/elections.py:_email_new_close",
    "governance/presidents_letter.py:send_emails",
    "governance/window.py:_notify_extension",
    "templates/governance/email/presidents_letter.html",
}
WAIVED_PHRASES = ("sign-in required",)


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


def _problems(text: str, *, waived: tuple[str, ...] = ()) -> list[str]:
    low = text.lower()
    found = [p for p in BANNED_PHRASES if p in low and p not in waived]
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
            name = f"{rel}:{getattr(scope, 'name', '')}"
            waived = WAIVED_PHRASES if name in AWAITING_LEGAL_APPROVAL else ()
            for line, text in _strings(scope):
                for term in _problems(text, waived=waived):
                    bad.append(f"{rel}:{line}: {term!r}")
    assert not bad, "Internal terms in message text (reword them plainly):\n" + "\n".join(bad)


def test_no_internal_terms_in_email_templates():
    bad: list[str] = []
    for pattern in TEMPLATE_GLOBS:
        for path in sorted(ROOT.glob(pattern)):
            text = re.sub(r"\{% comment %\}.*?\{% endcomment %\}", "", path.read_text(), flags=re.S)
            text = re.sub(r"\{[{%#].*?[}%#]\}", "", text, flags=re.S)
            rel = str(path.relative_to(ROOT))
            waived = WAIVED_PHRASES if rel in AWAITING_LEGAL_APPROVAL else ()
            for term in _problems(text, waived=waived):
                bad.append(f"{path.relative_to(ROOT)}: {term!r}")
            for m in TEMPLATE_BRACKET.finditer(text):
                bad.append(f"{path.relative_to(ROOT)}: {m.group(0)!r}")
    assert not bad, "Internal terms in email templates:\n" + "\n".join(bad)


def test_the_scan_catches_a_banned_term():
    assert _problems("Co-owner recorded as joint [mixed_joint] changed it")
    assert _problems("Your persona sees this (D117)")
    assert not _problems("Pat from your household changed your RSVP to Going.")


def test_the_legal_waiver_is_narrow():
    """Only "sign-in required", only in the listed legal notices, and every
    listed place still exists (a stale entry would hide nothing but mislead)."""
    assert _problems("Open it (sign-in required) [mixed_joint]", waived=WAIVED_PHRASES) == [
        "[mixed_joint]"
    ]
    assert _problems("persona", waived=WAIVED_PHRASES) == ["persona"]
    senders = _sender_functions()
    for entry in AWAITING_LEGAL_APPROVAL:
        path, _, func = entry.partition(":")
        assert (ROOT / path).exists(), entry
        if func:
            assert func in senders.get(path, set()), entry
