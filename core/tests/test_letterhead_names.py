"""The letterhead names the association from Community setup, never from code
(0.89.0, owner 2026-12-09).

Ordinary letters and statements head the page with the first line of the
letterhead (Letters and certificates, also on the setup wizard); legal
documents (the resale certificate and its attachments) with the legal name
(``pdf.house_name``). A guard: no module that builds a letterhead, and no
letter template, carries an association's name as a string."""

from __future__ import annotations

import ast
import io
import re
from pathlib import Path

import pytest
from django.conf import settings
from django.urls import reverse
from pypdf import PdfReader

from community.models import CommunityProfile
from community.tests.factories import LotFactory, make_member
from core import pdf

pytestmark = pytest.mark.django_db

ROOT = Path(settings.BASE_DIR)
NAME = re.compile(r"\b(Homeowners|Owners|Property Owners|Community) Association\b|Oak Creek")
SKIP_PARTS = {"tests", "migrations", "demo", ".venv", "regression", "node_modules"}


def _builders() -> list[Path]:
    """Production modules that build a letterhead or a letter's top."""
    out = []
    for path in ROOT.rglob("*.py"):
        rel = path.relative_to(ROOT)
        if SKIP_PARTS & set(rel.parts) or rel.name.startswith(("demo_", "seed_")):
            continue
        text = path.read_text(encoding="utf-8")
        if "letterhead(" in text or "letter_top(" in text or "house_name(" in text:
            out.append(path)
    return out


def _strings(path: Path) -> list[tuple[int, str]]:
    """String constants that are not docstrings or comments."""
    tree = ast.parse(path.read_text(encoding="utf-8"))
    docs = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Module | ast.ClassDef | ast.FunctionDef | ast.AsyncFunctionDef):
            body = getattr(node, "body", [])
            if body and isinstance(body[0], ast.Expr) and isinstance(body[0].value, ast.Constant):
                docs.add(id(body[0].value))
    return [
        (n.lineno, n.value)
        for n in ast.walk(tree)
        if isinstance(n, ast.Constant) and isinstance(n.value, str) and id(n) not in docs
    ]


def test_no_letterhead_builder_hard_codes_an_association_name():
    builders = _builders()
    assert len(builders) >= 5, [str(b) for b in builders]  # the scan finds them
    found = [
        f"{b.relative_to(ROOT)}:{line}: {text[:60]!r}"
        for b in builders
        for line, text in _strings(b)
        if NAME.search(text) and not text.lstrip().startswith("e.g.")
    ]
    assert not found, found


def test_no_letter_template_hard_codes_an_association_name():
    found = []
    for path in (ROOT / "templates").rglob("*.html"):
        if "letter" not in path.name and "pdf" not in path.name:
            continue
        for n, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
            if NAME.search(line) and "e.g." not in line and "placeholder" not in line:
                found.append(f"{path.relative_to(ROOT)}:{n}")
    assert not found, found


def _first_text(data: bytes) -> str:
    return " ".join((PdfReader(io.BytesIO(data)).pages[0].extract_text() or "").split())


def test_the_letterheads_follow_the_settings():
    from ledger import letters, services
    from ledger.tests.test_resale_issue import _answer_all, _governing, _insurance

    board = make_member(board=True)
    lot = LotFactory()
    owner = make_member(lots=[lot])
    profile = CommunityProfile.get()
    profile.legal_name = "Willow Bend Homeowners Association, Inc. (test)"
    profile.letterhead = "Willow Bend HOA (test)\n1 Example Road, Exampletown, PA 00000"
    profile.save()
    _answer_all(board)
    _insurance(board)
    _governing(board)
    obj = services.request_resale(lot=lot, requester_name="Pat (test)", actor=owner)
    # The owner statement: the letterhead's first line.
    assert _first_text(letters.statement_pdf(lot)).startswith("Willow Bend HOA (test)")
    # The resale certificate (a legal document): the legal name.
    assert _first_text(services.resale_certificate(obj)).startswith(
        "Willow Bend Homeowners Association, Inc. (test)"
    )
    # Change the settings: both follow.
    profile.legal_name = "Cedar Run Community Association (test)"
    profile.letterhead = "Cedar Run (test)\n2 Example Road, Exampletown, PA 00000"
    profile.save()
    assert _first_text(letters.statement_pdf(lot)).startswith("Cedar Run (test)")
    assert _first_text(services.resale_certificate(obj)).startswith(
        "Cedar Run Community Association (test)"
    )


def test_the_settings_pages_say_legal_documents_use_the_legal_name(client):
    board = make_member(board=True)
    profile = CommunityProfile.get()
    profile.legal_name = "Willow Bend Homeowners Association, Inc. (test)"
    profile.letterhead = "Willow Bend HOA (test)"
    profile.save()
    note = pdf.legal_name_note()
    assert note == (
        "Legal documents such as resale certificates use the legal name: "
        "Willow Bend Homeowners Association, Inc. (test)."
    )
    client.force_login(board)
    page = client.get(reverse("letters_settings")).content.decode()
    assert 'data-testid="legal-name-note"' in page
    profile.letterhead = "Willow Bend Homeowners Association, Inc. (test)\nLine two"
    profile.save()
    assert pdf.legal_name_note() == ""
