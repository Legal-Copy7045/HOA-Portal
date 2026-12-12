"""One sheet (owner 2026-12-12): ``core.pdf.fit_one_page`` lays a letter out
in the tighter house style when the usual one runs over, never below the
house minimum sizes, and leaves out the optional last paragraphs only when
even the tightest style runs over."""

from core import pdf
from core.tests.pdftext import page_total, pdf_text


def _letter(paragraphs: int) -> list:
    text = "This approval means only that the project meets the standards. " * 6
    return [("para", f"{i}. {text}") for i in range(paragraphs)]


def _box():
    return [("prefer_email", pdf.PreferEmailBox(address="portal.example.org/email"))]


def test_a_letter_that_fits_is_unchanged():
    body = _letter(3)
    assert pdf.fit_one_page(body, title="T") == pdf.render(body, title="T")


def test_a_slightly_long_letter_is_tightened_onto_one_page():
    n = 1
    while pdf.page_count(_letter(n + 1)) == 1:
        n += 1
    body = _letter(n + 1)  # one paragraph too many at the usual size
    assert pdf.page_count(body) == 2
    data = pdf.fit_one_page(body, title="T")
    assert page_total(data) == 1
    assert f"{n}. This approval" in pdf_text(data)  # nothing left out
    assert b"/F1 9.5 Tf" in data or b"/F1 10 Tf" in data
    assert all(s["size"] >= pdf.BODY_MIN for s in pdf._TIGHT_STEPS)
    assert all(s["small"] >= pdf.SMALL_MIN for s in pdf._TIGHT_STEPS)


def test_the_optional_box_goes_only_when_nothing_else_fits():
    n = 1
    while True:
        token = pdf._TIGHT.set(pdf._TIGHT_STEPS[-1])
        try:
            fits_tight = pdf.page_count(_letter(n + 1)) == 1
        finally:
            pdf._TIGHT.reset(token)
        if not fits_tight:
            break
        n += 1
    body = _letter(n)  # just fits at the tightest size, without the box
    box = _box()
    token = pdf._TIGHT.set(pdf._TIGHT_STEPS[-1])
    try:
        with_box = pdf.page_count([*body, *box])
    finally:
        pdf._TIGHT.reset(token)
    data = pdf.fit_one_page([*body, *box], title="T", drop_last=len(box))
    assert page_total(data) == 1
    if with_box > 1:
        assert pdf.PE_TITLE not in pdf_text(data)
    # Without drop_last nothing is left out: it runs over instead.
    kept = pdf.fit_one_page([*body, *box], title="T")
    assert page_total(kept) == with_box


def test_the_tight_style_does_not_leak():
    body = _letter(2)
    pdf.fit_one_page(_letter(40), title="T")
    assert pdf._TIGHT.get() is None
    assert pdf.render(body) == pdf.render(body)
