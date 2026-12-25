"""Every mailed PDF is one size: US letter portrait (0.106.0, owner
2026-12-13). PostGrid refused a resale certificate with
``pdf_inconsistent_page_dimensions_error``: a landscape page among letter
pages. ``core.pdf_pages.letter_portrait`` puts every page on a portrait
sheet (a landscape page turned a quarter turn, not shrunk) and
``papermail.one_letter_pdf``, the one copy every print-and-mail service gets
(``print_mail.service_letter``), always passes through it."""

from __future__ import annotations

import ast
import io
import pathlib

import pytest
from pypdf import PdfReader, PdfWriter

from comms import letter_routes as lr
from core import pdf, pdf_pages

ROOT = pathlib.Path(__file__).resolve().parents[2]


def _mixed() -> bytes:
    """A letter page with text, then landscape letter, A4, landscape legal and
    a letter page shown turned (/Rotate 90)."""
    letter = pdf.render([("heading", "Portrait page (test)")], title="t")
    writer = PdfWriter()
    writer.append(PdfReader(io.BytesIO(letter)))
    writer.add_blank_page(width=792, height=612)
    writer.add_blank_page(width=595, height=842)
    writer.add_blank_page(width=1008, height=612)
    writer.append(PdfReader(io.BytesIO(letter)))
    writer.pages[-1].rotate(90)
    out = io.BytesIO()
    writer.write(out)
    return out.getvalue()


def test_every_page_ends_up_letter_portrait():
    data = _mixed()
    assert not pdf_pages.is_uniform_letter(data)
    out = pdf_pages.letter_portrait(data)
    assert pdf_pages.sizes(out) == [(612.0, 792.0)] * 5
    assert "Portrait page (test)" in PdfReader(io.BytesIO(out)).pages[0].extract_text()


def test_a_letter_landscape_page_is_turned_not_shrunk():
    """A wide table on its own sheet, turned 90°: its own scale (owner)."""
    letter = pdf.render([("heading", "Wide table (test)")], title="t")
    writer = PdfWriter(clone_from=PdfReader(io.BytesIO(letter)))
    writer.pages[0].mediabox.upper_right = (792, 612)
    out = io.BytesIO()
    writer.write(out)
    page = PdfReader(io.BytesIO(pdf_pages.letter_portrait(out.getvalue()))).pages[0]
    contents = page.get_contents().get_data().decode("latin-1")
    # The quarter turn (cm 0 1 -1 0 ...) with no scale: 1.0 factors only.
    first = contents.split(" cm", 1)[0].split()
    a, b, c, d = (round(float(x), 6) for x in first[-6:-2])
    assert (a, b, c, d) == (0.0, 1.0, -1.0, 0.0)


def test_a_letter_portrait_file_is_left_as_it_is():
    letter = pdf.render([("heading", "Unchanged (test)")], title="t")
    assert pdf_pages.letter_portrait(letter) is letter


def test_a_pdf_past_the_page_cap_is_not_reworked(monkeypatch):
    """0.106.0 review EXP-007: the page-turning step has a page cap."""
    monkeypatch.setattr(pdf_pages, "MAX_PAGES", 3)
    data = _mixed()  # five pages, three of them not letter portrait
    assert pdf_pages.letter_portrait(data) is data
    monkeypatch.setattr(pdf_pages, "MAX_PAGES", 5)
    assert pdf_pages.is_uniform_letter(pdf_pages.letter_portrait(data))


def test_every_house_letter_is_letter_portrait():
    """The house letter parts (``core.pdf``) draw on letter portrait."""
    assert (pdf.PAGE_W, pdf.PAGE_H) == (pdf_pages.PAGE_W, pdf_pages.PAGE_H)


def _function(rel: str, name: str) -> ast.FunctionDef:
    tree = ast.parse((ROOT / rel).read_text(encoding="utf-8"))
    return next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == name)


def test_the_copy_every_service_prints_is_made_letter_portrait():
    """Guard: ``one_letter_pdf`` (listed in letter_routes as the mailer) calls
    ``pdf_pages.letter_portrait``, and every PDF print_mail hands a service
    comes from ``service_letter``, which is ``one_letter_pdf``."""
    assert lr.GENERATORS["comms/papermail.py:_one_letter_pdf"][0] == lr.MAILER
    body = ast.dump(_function("comms/papermail.py", "one_letter_pdf"))
    assert "letter_portrait" in body
    service = ast.dump(_function("comms/print_mail.py", "service_letter"))
    assert "one_letter_pdf" in service
    tree = ast.parse((ROOT / "comms/print_mail.py").read_text(encoding="utf-8"))
    sends = 0
    for node in ast.walk(tree):
        if isinstance(node, ast.Assign) and any(
            isinstance(t, ast.Tuple) and any(getattr(e, "id", "") == "pdf_bytes" for e in t.elts)
            for t in node.targets
        ):
            sends += 1
            assert ast.unparse(node.value).startswith("(made.pdf, "), ast.unparse(node)
        if isinstance(node, ast.Assign) and any(
            getattr(t, "id", "") == "made" for t in node.targets
        ):
            assert getattr(node.value.func, "id", "") == "service_letter", ast.unparse(node)
    assert sends >= 2  # PostGrid and DocuPost, Click2Mail


@pytest.mark.django_db
def test_a_document_mailing_with_mixed_pages_goes_out_letter_portrait(monkeypatch):
    """Any letter, whatever its generator, reaches the service one size."""
    from comms import document_send, papermail, print_mail
    from comms.tests.test_document_send import w as _w  # noqa: F401

    monkeypatch.setattr(document_send, "render_letter", lambda *a, **k: _mixed())
    monkeypatch.setattr(papermail, "document_spec", lambda m: {"kind": "x", "key": "1"})
    mailing = papermail.Mailing(subject="t")
    made = print_mail.service_letter(mailing, {"owner_names": "t", "address": "t"})
    data, pages = made.pdf, made.pages
    assert not made.own_page  # nothing kept the addresses' place free on this one
    assert pages == 5
    assert pdf_pages.is_uniform_letter(data)
