"""Account statements in the compact house style (D180, owner 2026-12-08):
a statement fits the pages expected for its length, every required element
is still in the text, the copy that is mailed keeps the address at the
window and the emailed or downloaded copy is plain, and owners still reach
only their own home's statement. Fictional data only."""

from __future__ import annotations

import datetime
import io
import re

import pytest
from django.urls import reverse
from django.utils import timezone
from pypdf import PdfReader

from community import services as community
from community.models import CommunityProfile
from community.tests.factories import LotFactory, make_member
from core import pdf
from core.policy import SYSTEM
from core.scoping import system_access
from core.tests.pdftext import pdf_text
from ledger import letters, services
from ledger.models import LetterKind

pytestmark = pytest.mark.django_db
TODAY = timezone.localdate()


# The tear-off slip's head: "Paying by check?" beside online payment, "Pay by check:"
# when a check is the only way (friendly wording, 0.86.0).
SLIP_HEADS = ("Paying by check?", "Pay by check:")


@pytest.fixture
def st(settings):
    settings.STORAGES = {
        **settings.STORAGES,
        "default": {"BACKEND": "django.core.files.storage.InMemoryStorage"},
    }
    profile = CommunityProfile.get()
    profile.legal_name = "Oak Creek Farms Homeowners Association"
    profile.letterhead = (
        "Oak Creek Farms Homeowners Association\nc/o Example Management Co. (demo)\n"
        "1 Example Road, Exampletown, PA 00000"
    )
    profile.remit_to = "PO Box 1, Exampletown, PA 00000"
    profile.save()
    community.set_rule(
        key="dues.monthly_cents", value="4500", citation="Declaration (test)", actor=SYSTEM
    )
    board = make_member(board=True)
    lot = LotFactory(street_address="12 Willow Lane")
    other = LotFactory(street_address="14 Willow Lane")
    return {
        "board": board,
        "lot": lot,
        "other": other,
        "owner": make_member(lots=[lot]),
        "owner_b": make_member(lots=[other]),
    }


def _lines(lot, n):
    for i in range(n):
        services.post_charge(
            lot=lot,
            kind="other_charge",
            amount_cents=4500 + i,
            description=f"Monthly dues {i}",
            posted_on=TODAY - datetime.timedelta(days=5 * (n - i)),
            actor=SYSTEM,
        )


def _part_paid(st):
    """A small payment, so "What this amount is made of" doesn't only repeat the activity
    (catch-up #343 leaves it out then) and both tables are on the statement."""
    services.record_payment(
        lot=st["lot"], amount_cents=100, received_on=TODAY, reference="7001", actor=st["board"]
    )


def _pages(data: bytes) -> int:
    return len(PdfReader(io.BytesIO(data)).pages)


# Pages before D180 (measured 2026-12-08): mailed 2 / 3 / 3, emailed 1 / 2 / 3.
@pytest.mark.parametrize(("n", "mailed_pages", "plain_pages"), [(3, 1, 1), (12, 2, 1), (30, 3, 2)])
def test_a_statement_fits_the_expected_pages(st, n, mailed_pages, plain_pages):
    _lines(st["lot"], n)
    assert _pages(letters.statement_pdf(st["lot"], mailed=True)) <= mailed_pages
    assert _pages(letters.statement_pdf(st["lot"])) <= plain_pages


def test_every_required_element_is_still_in_the_text(st):
    _lines(st["lot"], 12)
    _part_paid(st)
    for mailed in (True, False):
        text = pdf_text(letters.statement_pdf(st["lot"], mailed=mailed))
        for element in (
            "Oak Creek Farms Homeowners Association",  # letterhead
            "Account statement as of",
            "12 Willow Lane",  # the recipient's address
            "Account number",
            "Amount due:",
            "What this amount is made of",
            "Monthly dues 11",  # the newest line
            "Monthly dues 0",  # the oldest line
            "Example Management Co.",  # the footer
        ):
            assert element in text, (mailed, element)
        # The slip's head follows online payments (friendly wording, 0.86.0).
        assert any(head in text for head in SLIP_HEADS), mailed


def test_the_mailed_copy_keeps_the_window_and_the_emailed_copy_is_plain(st):
    from comms.services import address_window

    win = address_window()

    def first_x(data, text):
        content = PdfReader(io.BytesIO(data)).pages[0].get_contents().get_data().decode("latin-1")
        i = content.index(f"({text}")
        td = content.rfind(" Td", 0, i)
        return float(content[content.rfind("\n", 0, td) + 1 : td].split()[0])

    mailed = letters.statement_pdf(st["lot"], mailed=True)
    plain = letters.statement_pdf(st["lot"])
    assert first_x(mailed, "12 Willow Lane") == pytest.approx(win["left"])
    assert first_x(plain, "12 Willow Lane") == pytest.approx(pdf.HOUSE_MARGIN)
    # A layout the caller chose wins (Paper mail prints the mailed copy).
    with pdf.layout(pdf.WINDOW):
        chosen = letters.statement_pdf(st["lot"])
    assert first_x(chosen, "12 Willow Lane") == pytest.approx(win["left"])


def test_a_notice_keeps_every_element_and_its_statement_is_plain(st):
    _lines(st["lot"], 3)
    _part_paid(st)
    data = letters.notice_pdf(st["lot"], LetterKind.FIRST)
    text = pdf_text(data)
    assert "12 Willow Lane" in text and "Dear " in text and "Sincerely," in text
    assert "Amount due:" in text and "What this amount is made of" in text
    reader = PdfReader(io.BytesIO(data))
    assert len(reader.pages) == 2
    statement = reader.pages[1].get_contents().get_data().decode("latin-1")
    i = statement.index("(12 Willow Lane")
    td = statement.rfind(" Td", 0, i)
    x = float(statement[statement.rfind("\n", 0, td) + 1 : td].split()[0])
    assert x == pytest.approx(pdf.HOUSE_MARGIN)  # page 2 never sits in the window


def test_cross_owner_access_to_statement_pdfs_is_unchanged(st, client):
    client.force_login(st["owner"])
    own = client.get(reverse("my_statement_pdf", args=[st["lot"].pk]))
    assert own.status_code == 200 and own["Content-Type"] == "application/pdf"
    assert client.get(reverse("my_statement_pdf", args=[st["other"].pk])).status_code == 404
    assert client.get(
        reverse("lot_statement_pdf", args=[st["other"].pk, "statement"])
    ).status_code in (
        403,
        404,
    )
    client.force_login(st["owner_b"])
    assert client.get(reverse("my_statement_pdf", args=[st["lot"].pk])).status_code == 404


# --- Tables on one grid (D180, owner 2026-12-08: "make the [...] tables space out so they
# align properly") -------------------------------------------------------------------------

LONG = "Fictional gate and fence repair share for the north entrance, second installment"


def _row_runs(data: bytes) -> list[tuple[float, float, str]]:
    """(x, y, text) of every Courier text run (the tables) in the PDF."""
    import re

    out = []
    for page in PdfReader(io.BytesIO(data)).pages:
        content = page.get_contents().get_data().decode("latin-1")
        for block in re.findall(r"BT\n(.*?)\nET", content, flags=re.S):
            if "/F3 " not in block and "/F4 " not in block:
                continue
            m = re.search(r"([\d.-]+) ([\d.-]+) Td", block)
            runs = re.findall(r"\(((?:\\.|[^\\)])*)\) Tj", block)
            text = "".join(re.sub(r"\\(.)", r"\1", r) for r in runs)
            out.append((float(m.group(1)), float(m.group(2)), text))
    return out


def _end_x(x: float, text: str, upto: int | None = None) -> float:
    """Where the characters up to ``upto`` end (Courier 8.5 pt: 5.1 pt each)."""
    return x + len(text[:upto] if upto is not None else text.rstrip()) * 8.5 * 0.6


def test_both_statement_tables_share_one_grid_with_short_and_long_descriptions(st):
    _lines(st["lot"], 3)
    services.post_charge(
        lot=st["lot"], kind="other_charge", amount_cents=123456, description=LONG, actor=SYSTEM
    )
    _part_paid(st)
    data = letters.statement_pdf(st["lot"], mailed=True)
    runs = _row_runs(data)
    text_right = pdf.PAGE_W - letters.STATEMENT_MARGIN
    head_made = next(r for r in runs if r[2].startswith("Charge "))
    head_act = next(r for r in runs if r[2].startswith("Date "))
    # Same left edge, the last column ending at the text's right edge.
    assert head_made[0] == head_act[0] == pytest.approx(letters.STATEMENT_MARGIN)
    for x, _y, t in (head_made, head_act):
        assert text_right - 5.1 <= _end_x(x, t) <= text_right + 0.01

    # The amount columns end at the same x in both tables: the last two
    # money columns of "What this amount is made of" ("Charged", "Left to
    # pay") line up with "Payments" and "Balance" in "Account activity".
    def column_end(text, word):
        return text.index(word) + len(word)

    made, act = head_made[2], head_act[2]
    assert column_end(made, "Left to pay") == column_end(act, "Balance") == pdf.ROW_CHARS
    assert column_end(made, "Charged") == column_end(act, "Payments")
    # Every row of either table: amounts right-aligned on the same columns,
    # nothing running past the right edge, the long description wrapped
    # within its column (never into the amounts).
    money = re.compile(r"-?\$[\d,]+\.\d\d")
    ends = {pdf.ROW_CHARS, pdf.ROW_CHARS - pdf.MONEY_W - pdf.COL_GAP}
    ends.add(pdf.ROW_CHARS - 2 * (pdf.MONEY_W + pdf.COL_GAP))
    rows = [r for r in runs if r[0] == pytest.approx(letters.STATEMENT_MARGIN)]
    for x, _y, t in rows:
        assert _end_x(x, t) <= text_right + 0.01, t
        if t.startswith((*SLIP_HEADS, "Send this slip")):
            continue
        for m in money.finditer(t):
            assert m.end() in ends, (t, m.group())
    wrapped = [t for _x, _y, t in rows if "north entrance" in t or "second installment" in t]
    assert wrapped, "the long description is kept, wrapped"
    assert all(not money.search(t) or "$1,234.56" in t for t in wrapped)


def test_the_slip_keeps_labels_and_values_in_two_aligned_columns(st):
    from community.models import Ownership, Person

    with system_access("test"):
        own = Ownership.objects.filter(lot=st["lot"]).first()
        Person.objects.filter(pk=own.person_id).update(
            display_name="Alexandria Montgomery-Fitzwilliam and Bartholomew Worthington (demo)"
        )
    _lines(st["lot"], 3)
    paras, _balance = letters.statement_paragraphs(st["lot"])
    slip = [t for s, t in paras if s in ("row", "rowhead")]
    head = next(t for t in slip if t.startswith(SLIP_HEADS))
    due = next(t for t in slip if "due:" in t)
    enclosed = next(t for t in slip if "Amount enclosed:" in t)
    # The labels start in one column, the values end at the right edge.
    starts = {head.index("Account number:"), enclosed.index("Amount enclosed:")}
    starts.add(due.index("Past due:") if "Past due:" in due else due.index("Amount due:"))
    assert len(starts) == 1
    name_cell = due[: starts.pop()].rstrip()
    assert name_cell.endswith(pdf.ELLIPSIS) and "Bartholomew Worthington (demo)" not in due
    for t in (head, due, enclosed):
        assert len(t) == pdf.ROW_CHARS  # the value ends at the right edge
    assert "[" not in due  # never a placeholder running into the label


def test_a_long_cell_ends_with_an_ellipsis_never_in_the_next_column():
    cols = [(pdf.FLEX, "<"), (17, "<"), (16, ">")]
    row = pdf.grid([LONG + " " + LONG, "Past due:", "$45.00"], cols)
    assert len(row) == pdf.ROW_CHARS
    flex = pdf.ROW_CHARS - 17 - 16 - 2 * pdf.COL_GAP
    assert row[:flex].rstrip().endswith(pdf.ELLIPSIS)
    assert row[flex + pdf.COL_GAP :].startswith("Past due:")
    assert row.endswith("$45.00")
    # Cut at a word, not mid-word.
    assert row[:flex].rstrip()[:-1].split(" ")[-1] in LONG.split(" ")
    wrapped = pdf.grid_rows(["Dec 1", LONG, "$1.00"], [(12, "<"), (pdf.FLEX, "<"), (12, ">")])
    assert len(wrapped) == 1 or all(len(r) <= pdf.ROW_CHARS for r in wrapped)
    assert " ".join(r[14 : pdf.ROW_CHARS - 14].strip() for r in wrapped).split() == LONG.split()
