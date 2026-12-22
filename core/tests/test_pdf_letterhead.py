"""The PDF letterhead (0.52.0): one helper, ``core.pdf.letterhead``, used by
every PDF that carries the association's name at its top. The logo sits left
of the name on one line, vertically centred, about 14 mm high; an SVG logo is
drawn as vector operators, a picture from its full-resolution pixels; no
logo, the name only. The logo keeps D126's sanitising rules."""

from __future__ import annotations

import io
import re
from pathlib import Path

import pytest
from django.core.files.uploadedfile import SimpleUploadedFile
from PIL import Image

from community import branding
from community.tests.factories import LotFactory, make_member
from core import pdf, pdf_svg
from core.policy import SYSTEM

pytestmark = pytest.mark.django_db

ROOT = Path(__file__).resolve().parents[2]
NAME = "Oak Creek Farms Homeowners Association"

# Every module that makes a PDF headed by the association's name.
LETTERHEAD_MODULES = (
    "ledger/letters.py",
    "ledger/cashflow.py",
    "ledger/books/statements.py",
    "ledger/books/tax.py",
    "ledger/books/package.py",
    "compliance/services.py",
    "arc/services.py",
    "arc/form_pdf.py",
    "payments/receipts.py",
    "governance/packets.py",
    "governance/agenda.py",
    "governance/presidents_letter.py",
    "core/report_pdf.py",
)


@pytest.fixture
def board(settings):
    settings.STORAGES = {
        **settings.STORAGES,
        "default": {"BACKEND": "django.core.files.storage.InMemoryStorage"},
    }
    return make_member(board=True, lots=[LotFactory(street_address="1 Alpha Way")])


def _images(data: bytes) -> list:
    from pypdf import PdfReader

    return [image for page in PdfReader(io.BytesIO(data)).pages for image in page.images]


def _content(data: bytes) -> str:
    from pypdf import PdfReader

    return "\n".join(
        page.get_contents().get_data().decode("latin-1")
        for page in PdfReader(io.BytesIO(data)).pages
    )


def _svg(body: bytes, view=b"0 0 40 20") -> SimpleUploadedFile:
    data = b'<svg xmlns="http://www.w3.org/2000/svg" viewBox="' + view + b'">' + body + b"</svg>"
    return SimpleUploadedFile("logo.svg", data, content_type="image/svg+xml")


def _png(size=(1000, 500)) -> SimpleUploadedFile:
    out = io.BytesIO()
    Image.new("RGBA", size, (20, 90, 60, 255)).save(out, "PNG")
    return SimpleUploadedFile("logo.png", out.getvalue(), content_type="image/png")


# --- One helper everywhere ----------------------------------------------------------------


def test_every_pdf_with_a_letterhead_uses_the_one_helper():
    for name in LETTERHEAD_MODULES:
        source = (ROOT / name).read_text()
        # letter_opening() starts with the same letterhead (house style, 0.58.0).
        assert "letterhead(" in source or "letter_opening(" in source, name
    # Nobody draws a logo any other way: no older logo paragraph or option remains.
    for path in ROOT.glob("**/*.py"):
        rel = path.relative_to(ROOT).as_posix()
        if rel.startswith((".venv", "node_modules")) or "/tests/" in rel or rel == "core/pdf.py":
            continue
        source = path.read_text()
        assert "logo_pt" not in source and "logo_paragraphs" not in source, rel
        assert '("logo",' not in source and "LogoBlock(" not in source, rel
    assert not hasattr(pdf, "logo_paragraphs")


def test_the_real_documents_start_with_the_letterhead(board):
    import datetime
    from types import SimpleNamespace

    from django.utils import timezone

    from community.models import CommunityProfile
    from ledger import cashflow, letters, services
    from ledger.models import EntryKind, LetterKind

    profile = CommunityProfile.get()
    profile.legal_name = NAME
    profile.letterhead = ""
    profile.save()
    lot = LotFactory()
    make_member(lots=[lot])
    services.post_charge(
        lot=lot,
        kind=EntryKind.OTHER_CHARGE,
        amount_cents=12345,
        description="Gate repair share",
        posted_on=timezone.localdate() - datetime.timedelta(days=40),
        actor=SYSTEM,
    )
    documents = {
        "statement": letters.statement_pdf(lot),
        "notice": letters.notice_pdf(lot, LetterKind.FIRST),
        "cashflow": cashflow.pdf(SimpleNamespace(rows=[], notes=()), title="Cash-flow forecast"),
    }
    leaf = "0.1216 0.3529 0.2627 rg"  # the default leaf's green, drawn as a vector
    for label, data in documents.items():
        content = _content(data)
        assert leaf in content, label
        assert f"({NAME}) Tj" in content, label
        assert _images(data) == [], label


def test_the_report_pdf_cover_uses_the_letterhead(board):
    from core.report_pdf import ReportDoc

    doc = ReportDoc(title="Owner balances", org=NAME)
    assert any(isinstance(item, pdf.PlacedLetterhead) for item in doc.pages[0])
    content = _content(pdf.render_placed(doc.pages, title="Report"))
    assert f"({NAME}) Tj" in content and " c\n" in content  # curves: the vector leaf


# --- Vector, sharp pictures, or the name only -----------------------------------------------


def test_an_svg_logo_gives_vector_operators_not_a_raster_image(board):
    branding.set_logo(
        _svg(
            b'<rect x="1" y="1" width="18" height="18" rx="3" fill="#336699"/>'
            b'<circle cx="30" cy="10" r="8" fill="rgb(200,30,30)" stroke="#000" stroke-width="1"/>'
            b'<path d="M2 18 Q10 2 18 18 A4 4 0 0 1 22 18 Z" fill="none" stroke="green"/>'
        ),
        actor=board,
    )
    data = pdf.render([*pdf.letterhead(NAME)])
    content = _content(data)
    assert _images(data) == [] and "/Im1" not in content
    assert "0.2 0.4 0.6 rg" in content and " re\n" not in content  # shapes as paths
    assert re.search(r"(?m)^\S+ \S+ \S+ \S+ \S+ \S+ c$", content)  # Bezier curves
    assert "\nB\n" in content and "\nS\n" in content and "\nf\n" in content
    assert f"({NAME}) Tj" in content


def test_the_logo_is_left_of_the_name_on_one_line_about_11_mm_high(board):
    (_style, block), *_ = pdf.letterhead(NAME)
    width, height = block.logo_size()
    # 11 mm since the compact house style (D180; 14 mm before).
    assert height == pytest.approx(11 / 25.4 * 72) and width == pytest.approx(height)
    ops = pdf._letterhead_ops(block, 54, 700, 504)
    cm = next(o for o in ops if o.endswith(" cm"))
    scale, _b, _c, _d, x, top = (float(v) for v in cm.split()[:6])
    assert x == pytest.approx(54) and top == pytest.approx(700 + height, abs=0.01)
    assert scale * 64 == pytest.approx(height, abs=0.01)  # the leaf's 64-unit viewBox
    td = next(o for o in ops if o.endswith(" Td"))
    tx, ty = (float(v) for v in td.split()[:2])
    assert tx == pytest.approx(54 + width + 10, abs=0.01)  # right of the logo, same line
    size = float(next(o for o in ops if o.startswith("/F2 ")).split()[1])
    cap_middle = ty + 0.718 * size / 2
    assert cap_middle == pytest.approx(700 + height / 2, abs=0.05)  # vertically centred


def test_a_picture_is_its_full_resolution_never_upscaled_or_a_thumbnail(board):
    branding.set_logo(_png((1000, 500)), actor=board)
    (_style, block), *_ = pdf.letterhead(NAME)
    assert isinstance(block.logo, pdf.LogoBlock)
    stored = Image.open(io.BytesIO(branding.logo_png())).size
    assert (block.logo.width_px, block.logo.height_px) == stored  # 1000 x 500 as stored
    branding.set_logo(_png((60, 30)), actor=board)
    (_style, small), *_ = pdf.letterhead(NAME)
    assert (small.logo.width_px, small.logo.height_px) == (60, 30)  # never upscaled
    assert len(_images(pdf.render([("letterhead", small)]))) == 1


def test_no_logo_gives_just_the_name(board, monkeypatch):
    monkeypatch.setattr(branding, "pdf_logo", lambda: None)
    (_style, block), *_ = pdf.letterhead(NAME)
    assert block.logo is None and block.name == NAME
    data = pdf.render([("letterhead", block), ("normal", "x")])
    content = _content(data)
    assert _images(data) == [] and " cm" not in content
    assert f"({NAME}) Tj" in content


def test_a_logo_that_contains_the_name_prints_without_it_beside(board):
    branding.set_logo(_png(), includes_name=True, actor=board)
    (_style, block), *_ = pdf.letterhead(NAME)
    assert block.logo is not None and block.name == ""


def test_the_stored_svg_is_sanitised_again_before_it_is_drawn(board, monkeypatch):
    """D126: a stored file that no longer passes the sanitiser is not drawn."""
    branding.set_logo(_svg(b'<rect width="40" height="20" fill="#336699"/>'), actor=board)
    hostile = b'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 1 1"><script/></svg>'
    monkeypatch.setattr(branding, "logo_bytes", lambda: hostile)
    assert branding.pdf_logo() is None
    (_style, block), *_ = pdf.letterhead(NAME)
    assert block.logo is None and block.name == NAME


def test_svg_text_is_escaped_and_odd_input_never_reaches_the_operators():
    data = (
        b'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 100 20">'
        b'<text x="0" y="15" font-size="12" font-weight="bold">Oak (Creek) \\ ET</text>'
        b'<path d="M0 0 L1e400 5"/></svg>'
    )
    with pytest.raises(pdf_svg.SvgError):
        pdf_svg.svg_steps(data)
    view, steps = pdf_svg.svg_steps(data.replace(b'<path d="M0 0 L1e400 5"/>', b""))
    logo = pdf.VectorLogo(view, steps)
    ops = pdf._vector_ops(logo, 0, 0, 100, 20)
    assert r"(Oak \(Creek\) \\ ET) Tj" in ops


def test_path_commands_and_transforms_are_understood():
    view, steps = pdf_svg.svg_steps(
        b'<svg xmlns="http://www.w3.org/2000/svg" width="10" height="10">'
        b'<g transform="translate(1 2) scale(2)" fill-opacity="0.5">'
        b'<path d="m1 1h2v2h-2zM5 5c1 0 1 1 2 1s1 1 2 1t1 1a1 1 0 01 1 1"/>'
        b'<polygon points="0,0 1,0 1,1"/><ellipse cx="5" cy="5" rx="2" ry="1"/>'
        b"</g></svg>"
    )
    assert view == (0.0, 0.0, 10.0, 10.0)
    ops = [s[0] for s in steps]
    assert ("cm", 2.0, 0.0, 0.0, 2.0, 1.0, 2.0) in steps
    assert ("gs", 0.5, 1.0) in steps
    assert ops.count("f") == 3 and "c" in ops and "h" in ops
    pdf.VectorLogo(view, steps)  # passes the writer's own checks


def test_a_number_after_a_close_path_is_refused_not_looped_on():
    """CodeRabbit sweep (uploads-pdf): "M0 0Z0" looped for ever; valid
    close-paths, also followed by a new move, still work."""
    head = b'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 10 10">'
    with pytest.raises(pdf_svg.SvgError):
        pdf_svg.svg_steps(head + b'<path d="M0 0Z0"/></svg>')
    for good in (b"M0 0Z", b"M0 0ZM1 1L2 2"):
        _view, steps = pdf_svg.svg_steps(head + b'<path d="' + good + b'"/></svg>')
        assert steps
