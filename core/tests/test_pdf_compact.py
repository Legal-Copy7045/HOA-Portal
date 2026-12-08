"""The compact house style (D180, owner 2026-12-08: "keep things compressed so
we send as little paper as possible"): tighter top and foot, denser spacing,
never below the readable sizes, and two layouts chosen by what a copy is
for: WINDOW (folded into a window envelope: the recipient exactly at Paper
mail's window, the date and references beside the window, the letter
straight below it; or, for a print-and-mail service that prints the address
itself, its clear zone left empty) and PLAIN (emailed, downloaded, portal:
no window gap). Fictional data only."""

from __future__ import annotations

import datetime
import io
import re

import pytest
from pypdf import PdfReader

from community.models import CommunityProfile
from community.tests.factories import LotFactory, make_member
from core import pdf
from core.tests.pdftext import pdf_text

pytestmark = pytest.mark.django_db
NAME = "Oak Creek Farms Homeowners Association"
CONTACT = "c/o Example Management Co. (demo)"
ZONE = pdf.ClearZone(0.0, 0.0, 4.75 * 72, 3.4 * 72)


@pytest.fixture
def house(settings):
    settings.STORAGES = {
        **settings.STORAGES,
        "default": {"BACKEND": "django.core.files.storage.InMemoryStorage"},
    }
    profile = CommunityProfile.get()
    profile.legal_name = NAME
    profile.letterhead = f"{NAME}\n{CONTACT}\n1 Example Road, Exampletown, PA 00000"
    profile.save()
    return make_member(board=True, lots=[LotFactory(street_address="1 Alpha Way")])


def _letter(body_paragraphs=2):
    paras = pdf.letter_opening(
        recipient=["Pat Example (demo)", "1 Example Lane", "Exampletown, PA 00000"],
        date=datetime.date(2026, 12, 1),
        before_subject=["CERTIFIED AND REGULAR MAIL"],
        subject="RE: A fictional notice",
        salutation="Dear Pat Example (demo):",
    )
    paras += pdf.paragraphs(
        [f"Paragraph {n} of the fictional letter." for n in range(body_paragraphs)]
    )
    return paras + pdf.letter_closing(["Pat Board (demo)", "President"])


def _runs(data: bytes, page: int = 0) -> list[tuple[float, float, str]]:
    """(x, y, text) of every text run on a page."""
    content = PdfReader(io.BytesIO(data)).pages[page].get_contents().get_data().decode("latin-1")
    out = []
    for block in re.findall(r"BT\n(.*?)\nET", content, flags=re.S):
        m = re.search(r"([\d.-]+) ([\d.-]+) Td", block)
        runs = re.findall(r"\(((?:\\.|[^\\)])*)\) Tj", block)
        text = "".join(re.sub(r"\\(.)", r"\1", r) for r in runs)
        if m:
            out.append((float(m.group(1)), float(m.group(2)), text))
    return out


def _at(runs, text):
    found = [(x, y) for x, y, t in runs if t.startswith(text)]
    assert found, text
    return found[0]


def _window():
    from comms.services import address_window

    return address_window()


# --- Readable sizes and printable edges ----------------------------------------------------


def test_no_style_goes_below_the_readable_sizes():
    body = ("normal", "para", "subject", "heading", "title", "subheading", "big")
    for style, (_font, size, lead) in pdf._TEXT.items():
        assert size >= pdf.SMALL_MIN, style
        if style in body:
            assert size >= pdf.BODY_MIN, style
        assert lead >= size, style  # lines never overlap
    assert pdf.SIZE >= pdf.BODY_MIN and pdf.ADDRESS_SIZE >= pdf.BODY_MIN
    assert pdf.FOOTER_SIZE >= pdf.SMALL_MIN and pdf._CAPTION_SIZE >= pdf.BODY_MIN


def test_every_edge_stays_inside_what_printers_and_services_print(house):
    """0.4 inch at the top and foot, 3/4 inch at the sides: inside the
    quarter-inch unprintable border of home printers and print vendors."""
    assert pdf.TOP_EDGE >= 0.4 * 72 and pdf.FOOTER_Y >= 0.375 * 72
    assert pdf.HOUSE_MARGIN >= 0.5 * 72
    long = _letter(body_paragraphs=80)
    data = pdf.render(long)
    pages = len(PdfReader(io.BytesIO(data)).pages)
    assert pages >= 2
    for n in range(pages):
        for x, y, _t in _runs(data, n):
            assert 18 <= x <= pdf.PAGE_W - 18
            assert pdf.FOOTER_Y - 1 <= y <= pdf.PAGE_H - pdf.TOP_EDGE, (n, y)


def test_the_compact_style_fits_more_on_a_page_than_before(house):
    """The same letter takes fewer lines' worth of room: a page holds more
    body lines than the 1-inch, 11/15 pt style did (about 39 lines)."""
    lines = pdf._lines([("para", f"Line {n}.") for n in range(200)], pdf.PAGE_W - 2 * 54)
    first = pdf._layout(lines, pdf.HOUSE_MARGIN)[0]
    assert len([s for s, _p, _y in first if s == "para"]) >= 36  # with the space after each
    per_line = pdf._TEXT["para"][2] + pdf.PARA_SPACE
    assert (pdf.PAGE_H - pdf.TOP_EDGE - pdf.BOTTOM_FLOOR) / per_line > (792 - 72 - 90) / 22


# --- The window layout ------------------------------------------------------------------------


def test_window_layout_keeps_the_address_at_the_window_and_starts_right_below(house):
    data = pdf.render(_letter())
    runs = _runs(data)
    win = _window()
    x, y = _at(runs, "Pat Example (demo)")
    assert x == pytest.approx(win["left"])
    assert y == pytest.approx(pdf.PAGE_H - win["top"] - pdf.ADDRESS_SIZE)
    # The date and the mailing line beside the window, not below it.
    dx, dy = _at(runs, "December 1, 2026")
    assert dx == pytest.approx(win["left"] + pdf.WINDOW_W)
    assert pdf.PAGE_H - win["top"] - pdf.WINDOW_H < dy < pdf.PAGE_H - win["top"]
    cx, _cy = _at(runs, "CERTIFIED AND REGULAR MAIL")
    assert cx == pytest.approx(dx)
    # The subject straight below the window, no extra gap.
    _sx, sy = _at(runs, "RE: A fictional notice")
    bottom = pdf.PAGE_H - win["top"] - pdf.WINDOW_H
    assert bottom - 2 * pdf.LEADING < sy < bottom
    # Nothing else of the letter shows through the window.
    left, right = win["left"] - 9, win["left"] + pdf.WINDOW_W - 9
    for rx, ry, t in runs:
        inside = left <= rx < right and bottom < ry < pdf.PAGE_H - win["top"] + 2
        assert not inside or t in ("Pat Example (demo)", "1 Example Lane", "Exampletown, PA 00000")


def test_a_window_at_the_far_right_puts_the_date_below_it(house):
    from decimal import Decimal

    from comms.models import PaperMailSettings

    conf = PaperMailSettings.get()
    conf.address_left_in = Decimal("4.50")
    conf.save()
    runs = _runs(pdf.render(_letter()))
    win = _window()
    dx, dy = _at(runs, "December 1, 2026")
    assert dx == pytest.approx(pdf.HOUSE_MARGIN)
    assert dy < pdf.PAGE_H - win["top"] - pdf.WINDOW_H


def test_a_service_clear_zone_is_left_empty_and_the_letter_starts_below_it(house):
    with pdf.layout(pdf.WINDOW, clear_zone=ZONE):
        paras = _letter()
    data = pdf.render(paras)
    runs = _runs(data)
    for x, y, t in runs:
        in_zone = x < ZONE.right and pdf.PAGE_H - y < ZONE.bottom
        assert not in_zone, t
    assert "1 Example Lane" not in pdf_text(data)  # the service prints the address
    # The letterhead and the date beside the zone, at the top right.
    dx, dy = _at(runs, "December 1, 2026")
    assert dx > ZONE.right and pdf.PAGE_H - dy < ZONE.bottom
    nx, _ny = _at(runs, "Oak Creek Farms")
    assert nx == pytest.approx(dx)  # the name, wrapped, never cut
    assert NAME in pdf_text(data)
    _sx, sy = _at(runs, "RE: A fictional notice")
    assert pdf.PAGE_H - ZONE.bottom - 2 * pdf.LEADING < sy < pdf.PAGE_H - ZONE.bottom


def test_a_clear_zone_belongs_to_the_window_layout_only():
    with pytest.raises(ValueError), pdf.layout(pdf.PLAIN, clear_zone=ZONE):
        pass
    with pytest.raises(ValueError), pdf.layout("folded"):
        pass
    with pytest.raises(ValueError):
        pdf.ClearZone(0, 0, 10, 10)  # too small to hold an address


# --- The plain layout --------------------------------------------------------------------------


def test_plain_layout_has_no_window_gap(house):
    with pdf.plain_layout():
        paras = _letter()
    data = pdf.render(paras)
    runs = _runs(data)
    x, y = _at(runs, "Pat Example (demo)")
    assert x == pytest.approx(pdf.HOUSE_MARGIN)  # under the letterhead, at the margin
    assert pdf.PAGE_H - y < 1.3 * 72  # within 1.3 inch of the top
    dx, dy = _at(runs, "December 1, 2026")
    assert dx == pytest.approx(pdf.PLAIN_SIDE_LEFT) and dy == pytest.approx(y, abs=1)
    _sx, sy = _at(runs, "RE: A fictional notice")
    win = _window()
    assert sy > pdf.PAGE_H - win["top"] - pdf.WINDOW_H + 72  # an inch higher than the window
    # Every word of the window copy is in the plain copy too.
    window_text = pdf_text(pdf.render(_letter()))
    plain_text = pdf_text(data)
    assert sorted(window_text.split()) == sorted(plain_text.split())


def test_default_layout_does_not_override_a_chosen_one(house):
    with pdf.layout(pdf.WINDOW), pdf.default_layout(pdf.PLAIN):
        assert pdf.current_layout() == (pdf.WINDOW, None)
    with pdf.default_layout(pdf.PLAIN):
        assert pdf.current_layout() == (pdf.PLAIN, None)
    assert pdf.current_layout() == (pdf.WINDOW, None)  # outside: the window


def test_user_text_beside_the_window_is_escaped(house):
    paras = pdf.address_block(["Pat", "1 Lane"], side=["Ref (x) \\ ) Tj BT"])
    content = (
        PdfReader(io.BytesIO(pdf.render(paras)))
        .pages[0]
        .get_contents()
        .get_data()
        .decode("latin-1")
    )
    assert "(Ref \\(x\\) \\\\ \\) Tj BT) Tj" in content
