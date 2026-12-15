"""Every generated letter can go through the print-and-mail service (owner
2026-12-12; comms/letter_routes.py). No database: the code and templates
are read as text."""

from __future__ import annotations

import ast
import functools
import pathlib
import re

from comms import letter_routes as lr
from comms import sendable
from comms.models import MailingKind
from core import pdf

ROOT = pathlib.Path(__file__).resolve().parents[2]
SKIP_DIRS = {"tests", "migrations", "regression", "scripts", "node_modules", "static", "docs"}


def _python_files():
    for path in sorted(ROOT.rglob("*.py")):
        rel = path.relative_to(ROOT)
        if set(rel.parts[:-1]) & SKIP_DIRS or rel.parts[0].startswith("."):
            continue
        if rel.as_posix() in ("core/pdf.py", "conftest.py", "manage.py"):
            continue
        yield rel.as_posix(), path


class _Calls(ast.NodeVisitor):
    """The top-level functions that call ``pdf.<part>(...)`` (or a bare
    ``<part>(...)`` imported from core.pdf) for a letter part."""

    def __init__(self, rel: str):
        self.rel = rel
        self.stack: list[str] = []
        self.found: set[str] = set()

    def visit_FunctionDef(self, node):
        self.stack.append(node.name)
        self.generic_visit(node)
        self.stack.pop()

    visit_AsyncFunctionDef = visit_FunctionDef

    def visit_Call(self, node):
        func = node.func
        name = func.attr if isinstance(func, ast.Attribute) else getattr(func, "id", None)
        base = getattr(func, "value", None)
        is_pdf = isinstance(func, ast.Name) or (isinstance(base, ast.Name) and base.id == "pdf")
        if name in lr.LETTER_PARTS and is_pdf and self.stack:
            self.found.add(f"{self.rel}:{self.stack[0]}")
        self.generic_visit(node)


def _functions_in(rel: str, text: str) -> set[str]:
    try:
        tree = ast.parse(text)
    except SyntaxError:
        return set()
    visitor = _Calls(rel)
    visitor.visit(tree)
    return visitor.found


@functools.cache
def _letter_functions() -> frozenset[str]:
    """ "path:function" of every function calling a ``core.pdf`` letter part."""
    found: set[str] = set()
    for rel, path in _python_files():
        found |= _functions_in(rel, path.read_text(encoding="utf-8"))
    return frozenset(found)


@functools.cache
def _sources() -> tuple[str, ...]:
    texts = [p.read_text(encoding="utf-8") for p in (ROOT / "templates").rglob("*.html")]
    texts += [p.read_text(encoding="utf-8") for _rel, p in _python_files()]
    return tuple(texts)


def _offered(kind: str) -> bool:
    """A page offers ``{% send_document "<kind>" %}``, or code sends it with
    ``document_send.send("<kind>", ...)`` (a batch action)."""
    tag = re.compile(r"\{%\s*send_document\s+\"" + re.escape(kind) + r"\"")
    call = re.compile(r"document_send\.send\(\s*\"" + re.escape(kind) + r"\"")
    return any(tag.search(t) or call.search(t) for t in _sources())


def test_every_letter_generator_has_a_mail_route():
    missing = sorted(_letter_functions() - set(lr.GENERATORS))
    assert not missing, (
        "These functions make a letter (they use core.pdf's letter parts) but are not in "
        "comms/letter_routes.py GENERATORS. Give each a Send by paper mail (a comms.sendable kind "
        "offered with {% send_document %}), make it as a Paper mail mailing, or state why it "
        f"is not mailed: {missing}"
    )


def test_the_list_has_no_stale_entries():
    stale = sorted(set(lr.GENERATORS) - _letter_functions())
    assert not stale, f"No longer make a letter (remove from GENERATORS): {stale}"


def test_every_route_is_real():
    paper_kinds = {k for k, _ in MailingKind.choices}
    mailed = {(r, w) for r, w in lr.GENERATORS.values() if r in (lr.DOCUMENT, lr.PAPER_MAIL)}
    for name, (route, what) in {**lr.GENERATORS, **lr.PREFER_EMAIL_ROUTES}.items():
        assert route in (lr.DOCUMENT, lr.PAPER_MAIL, lr.MAILER, lr.PART, lr.NOT_MAILED), name
        if route == lr.DOCUMENT:
            assert what in sendable.KINDS, f"{name}: no comms.sendable kind {what!r}"
            assert _offered(what), f"{name}: kind {what!r} has no Send by paper mail on any page"
        elif route == lr.PAPER_MAIL:
            assert what in paper_kinds, f"{name}: {what!r} is not a Paper mail kind"
        elif route == lr.PART:
            assert any(w == what for _r, w in mailed), f"{name}: {what!r} has no mailed entry"
        elif route == lr.NOT_MAILED:
            assert what.strip(), f"{name}: say why it is not mailed"


def test_every_prefer_email_kind_has_a_route():
    kinds = set(pdf.PREFER_EMAIL_KINDS) | set(pdf.POST_ONLY_KINDS)
    assert kinds == set(lr.PREFER_EMAIL_ROUTES), (
        "core.pdf's prefer-email kinds and comms/letter_routes.py PREFER_EMAIL_ROUTES differ: "
        f"{sorted(kinds ^ set(lr.PREFER_EMAIL_ROUTES))}"
    )


def test_every_sendable_kind_can_be_mailed_from_somewhere():
    for kind in sendable.KINDS:
        assert _offered(kind), f"comms.sendable kind {kind!r} is offered nowhere"


def test_the_guard_finds_a_new_letter():
    """A function using a letter part is found (and so must be listed)."""
    text = "from core import pdf\n\n\ndef new_letter():\n    return pdf.letter_closing()\n"
    assert _functions_in("x/new.py", text) == {"x/new.py:new_letter"}
    assert "x/new.py:new_letter" not in lr.GENERATORS
