"""Letters whose first page a print-and-mail service prints the addresses on
(D-ONE-SHEET, owner 2026-12-23: no sheet mailed for an address, and nothing
"overflowing onto second pages in an undignified manner"). Fictional data only."""

from __future__ import annotations

import dataclasses
import io

import pytest
from pypdf import PdfReader

from community.models import CommunityProfile
from core import pdf, pdf_check, pdf_pages

pytestmark = pytest.mark.django_db

LINE = "The board has looked at the road and will mend it in the spring, one side at a time. "


@pytest.fixture(autouse=True)
def association():
    profile = CommunityProfile.get()
    profile.legal_name = "Hillcrest Farms Homeowners Association"
    profile.letterhead = f"{profile.legal_name}\n100 Example Road\nAnytown, PA 19380"
    profile.save()


def _letter(paragraphs: int, *, signers: int = 1, recipient=None, last: str = LINE) -> list:
    out = pdf.letter_opening(
        recipient=recipient or ["Casey Morgan", "12 Lakeview Drive", "Anytown, PA 19380"],
        date="December 23, 2026",
        subject="The road",
        salutation="Dear Casey Morgan:",
        later="Casey Morgan | December 23, 2026",
    )
    out += pdf.paragraphs("\n\n".join([LINE * 3] * (paragraphs - 1) + [last]))
    out += [("keep", ""), ("normal", "Sincerely,"), ("gap", "")]
    cells = [
        pdf.SignatureCell(
            box=pdf.SignatureBox(key=n, width=150, height=24), name=f"Signer {n}", stamp=True
        )
        for n in range(1, signers + 1)
    ]
    return [*out, ("signatures", cells)]


def _placed(data: bytes) -> list[list[tuple[float, float, str]]]:
    """Each page's texts with where they start: (x, points from the top, words)."""
    pages = []
    for page in PdfReader(io.BytesIO(data)).pages:
        found: list = []

        def visit(text, _cm, tm, _font, _size, found=found):
            if text.strip():
                found.append((tm[4], 792 - tm[5], text.strip()))

        page.extract_text(visitor_text=visit)
        pages.append(found)
    return pages


def test_only_the_addresses_are_in_the_zone_the_service_prints_on():
    with pdf.layout(pdf.STAMPED):
        data = pdf.render(_letter(2), title="t")
    inside = " ".join(
        t for x, y, t in _placed(data)[0] if x < pdf.ZONE_RIGHT and y < pdf.ZONE_BOTTOM
    )
    for words in ("100 Example Road", "Casey Morgan", "12 Lakeview Drive"):
        assert words in inside
    for words in ("December 23", "The road", "Dear Casey", "The board"):
        assert words not in inside


def test_the_name_and_date_end_at_the_right_margin():
    with pdf.layout(pdf.STAMPED):
        placed = _placed(pdf.render(_letter(1), title="t"))[0]
    x = next(x for x, _y, t in placed if t == "December 23, 2026")
    assert x + pdf.text_width("December 23, 2026", pdf.SIZE) == pytest.approx(
        pdf.PAGE_W - pdf.HOUSE_MARGIN, abs=0.5
    )


def test_a_long_name_and_address_stay_inside_the_zone():
    recipient = [
        "Alexandria Montgomery-Hillcrest & Christopher Montgomery-Hillcrest",
        "c/o Example Property Management Company of Anytown, Suite 1400",
        "1184 Upper Hillcrest Meadow Lane, Building C",
        "Anytown, PA 19380-1184",
    ]
    with pdf.layout(pdf.STAMPED):
        block = next(p for s, p in _letter(1, recipient=recipient) if s == "address")
    assert " ".join(block.lines) == " ".join(recipient)  # nothing cut
    for line in block.lines:
        assert block.left + pdf.text_width(line, block.size) <= pdf.ZONE_RIGHT
    assert block.top + len(block.lines) * pdf.ADDRESS_LEAD <= pdf.ZONE_BOTTOM + 0.1


@pytest.mark.parametrize("signers", [1, 5])
def test_whatever_the_length_no_page_holds_only_signatures_or_a_stray_line(signers):
    several = 0
    lasts = (LINE, LINE * 2 + LINE[:30], LINE * 3)
    for n, last in ((n, last) for n in range(1, 24) for last in lasts):
        with pdf.layout(pdf.STAMPED):
            data = pdf.render(_letter(n, signers=signers, last=last), title="t")
        pages = PdfReader(io.BytesIO(data)).pages
        several += len(pages) > 1
        for number, page in enumerate(pages, start=1):
            lines = [x for x in page.extract_text().splitlines() if x.strip()]
            text = [x for x in lines if any(w in x for w in ("board", "road", "spring", "side"))]
            assert len(text) >= 2, (n, number, lines)
            if number > 1:
                assert "Casey Morgan | December 23, 2026" in page.extract_text()
        assert "Signer 1" in pages[-1].extract_text()
        assert "Sincerely" in pages[-1].extract_text()
    assert several > 5


def test_a_letter_a_few_lines_over_is_set_a_little_closer():
    with pdf.layout(pdf.STAMPED):
        fits = max(n for n in range(1, 20) if pdf.page_count(_letter(n)) == 1)
        letter = _letter(fits + 1)
        step = pdf.tidy_step(letter)
        assert pdf.page_count(letter) == 2 and step is not None
        assert step["size"] >= pdf.BODY_MIN
        with pdf.tightened(step):
            assert pdf.page_count(letter) == 1
        assert pdf.tidy_step(_letter(fits)) is None  # one that fits is left alone
        assert pdf.page_count(letter) == 2  # and nothing stays closer afterward


def test_the_space_after_a_paragraph_never_starts_a_page_for_the_signatures():
    """The last line ends just above the foot of the page (SIR-503)."""
    for extra in range(120):
        with pdf.layout(pdf.STAMPED):
            letter = _letter(9)
        at = next(i for i, (s, _p) in enumerate(letter) if s == "para")
        for filler in ([("rule", "")] * (extra // 10), [("itemgap", "")] * (extra % 10)):
            letter[at:at] = filler
        with pdf.layout(pdf.STAMPED):
            pages = pdf._layout(pdf._lines(letter, 504), 54)
        for page in pages:
            assert any(s == "para" for s, _p, _y in page), extra


def test_a_wide_logo_and_a_long_name_are_not_cut(monkeypatch):
    size = 250
    logo = pdf.LogoBlock(size * 4, size, b"\x00" * (size * 4 * size * 3))
    real = pdf.letterhead

    def with_logo(*args, **kwargs):
        ((style, head),) = real(*args, **kwargs)
        return [(style, dataclasses.replace(head, logo=logo))]

    monkeypatch.setattr(pdf, "letterhead", with_logo)
    with pdf.layout(pdf.STAMPED):
        head = _letter(1)[0][1]
    names, size = pdf._right_name(head)
    assert " ".join(names) == "Hillcrest Farms Homeowners Association" and size >= 8


def test_a_return_address_the_portal_cannot_read_is_printed_as_written(monkeypatch):
    monkeypatch.setattr("comms.print_mail.sender_address", lambda: None)
    with pdf.layout(pdf.STAMPED):
        text = PdfReader(io.BytesIO(pdf.render(_letter(1), title="t"))).pages[0].extract_text()
    assert "100 Example Road" in text


COLS = [(12, "<"), (pdf.FLEX, "<"), (pdf.MONEY_W, ">")]


def _table(rows: int, before: int) -> list:
    out = pdf.letter_top(recipient=["Casey Morgan", "12 Lakeview Drive"], later="Statement")
    out += [("note", f"Before {n}") for n in range(before)]
    out += [("subheading", "Activity"), ("rowhead", pdf.grid(["Date", "What", "Amount"], COLS))]
    for n in range(rows):
        what = f"entry{n}x " + "that wraps onto a further line " * (3 if n % 4 == 0 else 1)
        out += [("row", x) for x in pdf.grid_rows([f"Jan {n + 1}", what, "$1.00"], COLS)]
    return [*out, ("rowhead", pdf.grid(["", "Total", "$9.00"], COLS))]


@pytest.mark.parametrize("before", [0, 20, 30, 40, 44, 46])
def test_a_table_over_two_pages_repeats_its_heads_and_cuts_no_entry(before):
    for rows in (1, 2, 3, 6, 20, 45, 90):
        with pdf.layout(pdf.STAMPED):
            data = pdf.render(_table(rows, before), title="t")
        pages = [p.extract_text() for p in PdfReader(io.BytesIO(data)).pages]
        seen = []
        for text in pages:
            entries = [n for n in range(rows) if f"entry{n}x" in text]
            seen += entries
            if entries:
                assert text.count("What") == 1, (rows, before)
                assert text.index("What") < text.index(f"entry{entries[0]}x")
                assert len(entries) >= min(rows, 1)
            assert ("Total" not in text) or entries  # never a total on its own
        assert seen == list(range(rows))  # each entry once, in order


def test_a_table_leaves_no_heading_at_the_foot_of_a_page():
    for before in range(20, 60):
        with pdf.layout(pdf.STAMPED):
            data = pdf.render(_table(10, before), title="t")
        for page in PdfReader(io.BytesIO(data)).pages:
            text = page.extract_text()
            if "Activity" in text:
                assert "entry0x" in text and "entry1x" in text, before


def test_other_layouts_are_unchanged_by_a_later_heading():
    for kind in (pdf.WINDOW, pdf.PLAIN):
        with pdf.layout(kind):
            data = pdf.render(_letter(14), title="t")
        assert "Casey Morgan | December" not in PdfReader(io.BytesIO(data)).pages[1].extract_text()


def test_the_copy_that_is_sent_leaves_out_only_the_addresses():
    """Taken out, not covered: PostGrid cancels a letter with anything there."""
    with pdf.layout(pdf.STAMPED):
        data = pdf.render(_letter(14), title="t")
    sent = pdf_pages.clear_address_zone(data)
    ours, theirs = _placed(data), _placed(sent)

    def there(row):
        return row[0] < pdf.ZONE_RIGHT and row[1] < pdf.ZONE_BOTTOM

    assert any(there(row) for row in ours[0]) and pdf_check.address_zone_empty(sent)
    assert theirs == [[row for row in ours[0] if not there(row)], *ours[1:]]
    before, after = (
        [
            x
            for x in PdfReader(io.BytesIO(x)).pages[0].get_contents().get_data().split()
            if x == b"re"
        ]
        for x in (data, sent)
    )
    assert before == after  # no box over them either


def test_the_copy_sent_to_postgrid_carries_no_broken_seal():
    """Its addresses are taken out, so the seal wouldn't hold (SIR-510)."""
    from pypdf import PdfWriter
    from pypdf.generic import ArrayObject, DictionaryObject, NameObject

    from core import pdf_pages

    writer = PdfWriter()
    page = writer.add_blank_page(612, 792)
    field = writer._add_object(DictionaryObject({NameObject("/Subtype"): NameObject("/Widget")}))
    page[NameObject("/Annots")] = ArrayObject([field])
    for key in ("/Perms", "/AcroForm"):
        writer.root_object[NameObject(key)] = DictionaryObject()
    out = io.BytesIO()
    writer.write(out)
    sent = PdfReader(io.BytesIO(pdf_pages.clear_address_zone(out.getvalue())))
    assert "/Perms" not in sent.root_object and "/AcroForm" not in sent.root_object
    assert not sent.pages[0].annotations


def test_an_address_of_many_lines_is_cut_only_when_it_must_be_and_says_so():
    """#533 BUG-002, #537: what doesn't fit is said on the letter's page."""
    short = ["Casey Morgan", "12 Lakeview Drive", "Anytown, PA 19380"]
    assert pdf.window_in_zone(short) and not pdf.address_cut(short)
    assert pdf.window_in_zone([*short, "United States"])  # four lines: moved by a hair
    # Six lines end inside the zone, so they start above the envelope's window.
    six = ["Casey Morgan", "Hillcrest Garden Club", "Building C", "Suite 4", *short[1:]]
    assert not pdf.window_in_zone(six) and not pdf.address_cut(six)
    long = "Example Property Management Company of Upper Hillcrest Meadow Lane"
    five = [long, long, "Building C", *short[1:]]
    block, cut = pdf._stamped_fit(tuple(five), pdf.STAMPED_BODY_TOP)
    assert cut and pdf.address_cut(five) and len(block.lines) == 6
    assert " ".join(block.lines) == " ".join(five)
    # One of the two long lines is on two lines, whole.
    wide = [x for x in block.lines if pdf.text_width(x, block.size) > block.width]
    assert wide == [long]
    assert pdf.address_cut(["Casey" * 20, *short[1:]])  # a single word too long
