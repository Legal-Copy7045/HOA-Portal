"""The small "Go paperless" box beside the address and the pay box whose link
and pay code stand out (owner 2026-12-23), on a statement a print-and-mail
service prints the addresses on. Fictional data only."""

from __future__ import annotations

import io

import pytest
from pypdf import PdfReader

from community.models import CommunityProfile
from core import pdf, pdf_check
from core.qr import matrix
from core.scoping import system_access
from ledger import letters
from ledger.tests.test_statement_one_qr import (  # noqa: F401 - shared fixtures
    CONTACT,
    _login,
    codes_on,
    home,
)
from payments import pay_codes
from payments.tests.test_pay_codes import _open as open_guest
from payments.tests.test_stripe import fake, w  # noqa: F401 - shared fixtures

pytestmark = pytest.mark.django_db
OWNER = ("Casey Morgan", "3 Gamma Way\nAnytown, PA 19380")
FEE = ("This paper statement cost $3.00.",)


def _statement(lot, layout=pdf.STAMPED, **kwargs) -> list:
    with pdf.layout(layout):
        return letters.statement_paragraphs(
            lot, recipient=OWNER, **{"mailed": True, "pay_code": True, **kwargs}
        )[0]


def _paperless(paras):
    return next(p for style, p in paras if style == "letterhead").paperless


def _full_boxes(paras) -> int:
    return sum(style == "prefer_email" for style, _p in paras)


def _number(lot) -> str:
    from community.models import Account

    with system_access("t"):
        return Account.objects.get(lot=lot, closed_on__isnull=True).number


def _places(paras) -> dict[str, tuple[float, float]]:
    """Page one's words with where they start: (x, points from the top)."""
    found: dict = {}

    def visit(text, _cm, tm, _font, size):
        if text.strip():
            found.setdefault(text.strip(), (tm[4], 792 - tm[5], size))

    with pdf.layout(pdf.STAMPED):
        data = pdf.render(paras)
    PdfReader(io.BytesIO(data)).pages[0].extract_text(visitor_text=visit)
    return found


def test_a_home_without_an_account_writes_to_the_board(codes_on):  # noqa: F811
    with _login(False):
        paras = _statement(codes_on["lot"])
    box = _paperless(paras)
    assert (box.lead, box.where) == ("Scan, or write to", CONTACT)
    # The email starts with the account number, so the board knows the home.
    number = _number(codes_on["lot"])
    assert box.modules == matrix(f"mailto:{CONTACT}?subject=Email%20{number}", error="l")
    assert _full_boxes(paras) == 0


def test_a_home_with_an_account_goes_to_the_short_link(codes_on):  # noqa: F811
    with _login(True):
        paras = _statement(codes_on["lot"])
    box = _paperless(paras)
    assert (box.lead, box.where) == ("Scan, or go to", "example.org/email")
    assert box.modules == matrix(pdf.prefer_email_url(), error="l")
    assert _full_boxes(paras) == 0


def test_a_former_owner_writes_to_the_board_whoever_signed_up_since(codes_on):  # noqa: F811
    from django.utils import timezone

    from community.models import Account

    with system_access("t"):
        old = Account.objects.get(lot=codes_on["lot"], closed_on__isnull=True)
        Account.objects.filter(pk=old.pk).update(closed_on=timezone.localdate())
        Account.objects.create(lot=codes_on["lot"], number="NEW-2", opened_on=timezone.localdate())
    # The email notices page has nothing for a former owner to choose.
    with _login(True):
        box = _paperless(_statement(codes_on["lot"], account=old.pk))
    assert box.where == CONTACT
    assert box.modules == matrix(f"mailto:{CONTACT}?subject=Email%20{old.number}", error="l")


def test_an_unusual_address_is_whole_or_not_there(codes_on):  # noqa: F811
    def where(contact):
        CommunityProfile.objects.update(signin_help_contact=contact)
        return pdf.paperless_box("statement", account="001-01", ask_board=True)

    box = where("Pat O'Brien (pat.o'brien@example.org).")
    assert box.where == "pat.o'brien@example.org"
    assert box.modules == matrix(
        "mailto:pat.o%27brien@example.org?subject=Email%20001-01", error="l"
    )
    assert where("pat brien@@example.org") is None


@pytest.mark.parametrize(
    "contact",
    [
        "",
        "the board at 555-0100",
        "the.board.of.directors@hillcrest-farms-homeowners.example.org",
    ],
    ids=["none", "phone", "too_long"],
)
def test_the_full_box_stays_when_the_small_one_cannot_say_it(codes_on, contact):  # noqa: F811
    CommunityProfile.objects.update(signin_help_contact=contact, letter_contact="")
    with _login(False):
        paras = _statement(codes_on["lot"], paper_fee=FEE)
    assert _paperless(paras) is None and _full_boxes(paras) == 1


@pytest.mark.parametrize("layout", [pdf.WINDOW, pdf.PLAIN])
def test_other_copies_keep_the_full_box(codes_on, layout):  # noqa: F811
    with _login(False):
        paras = _statement(codes_on["lot"], layout)
    assert _full_boxes(paras) == 1
    assert "Go paperless" not in str(paras)


def test_an_emailed_copy_has_neither(codes_on):  # noqa: F811
    with _login(False):
        paras = _statement(codes_on["lot"], mailed=False)
    assert _paperless(paras) is None and _full_boxes(paras) == 0


def test_what_the_paper_cost_stands_beside_the_amount_due(codes_on):  # noqa: F811
    with _login(False):
        paras = _statement(codes_on["lot"], paper_fee=FEE)
    styles = [s for s, _p in paras]
    at = paras.index(("note", f"**{FEE[0]}**"))
    assert styles.index("box_start") < at < styles.index("box_end")


@pytest.mark.parametrize("login", [True, False])
def test_the_box_is_level_with_the_address_and_clear_of_it(codes_on, login):  # noqa: F811
    with _login(login):
        paras = _statement(codes_on["lot"], paper_fee=FEE)
    box = _paperless(paras)
    left = pdf.PAGE_W - pdf.HOUSE_MARGIN - box.width
    assert left > pdf.ZONE_RIGHT + 36  # white space between
    # No finer than prints: 0.6 inch, and a phone reads its squares.
    assert len(box.modules) * box.module_pt >= 0.6 * 72 - 0.01 and box.module_pt >= 1.3
    places = _places(paras)
    x, y, _size = places["Go paperless"]
    assert x > left and pdf.PAPERLESS_TOP < y < pdf.PAPERLESS_TOP + box.height
    with pdf.layout(pdf.STAMPED):
        data = pdf.render(paras)
    assert pdf_check.statement_problem(data, [OWNER[0], *OWNER[1].splitlines()]) == ""


def test_a_long_home_label_moves_the_box_down():
    head = pdf.Letterhead(name="Hillcrest", place=(500, 760), right=True, lines=("Home",) * 2)
    box = pdf.PaperlessBox(matrix("mailto:a@example.org", error="l"), "Scan, or write to", "a")
    short = pdf._right_head_height(_with(head, box))
    long = pdf._right_head_height(_with(head, box, lines=("Home",) * 9))
    assert short == pdf.PAPERLESS_TOP - pdf.TOP_EDGE + box.height < long


def _with(head, box, **more):
    import dataclasses

    return dataclasses.replace(head, paperless=box, **more)


def test_only_a_box_is_taken():
    good = matrix("https://example.org/email", error="l")
    with pytest.raises(TypeError):
        pdf.Letterhead(name="Hillcrest", paperless="Go paperless")
    with pytest.raises(TypeError):
        pdf.PaperlessBox(good, "Scan", None)
    with pytest.raises(ValueError):
        pdf.PaperlessBox(((1, 0),), "Scan", "example.org")


# --- The pay box ---------------------------------------------------------------------------


def test_the_link_and_the_pay_code_are_the_largest_words(codes_on):  # noqa: F811
    with _login(False):
        paras = _statement(codes_on["lot"])
    qr = next(p for s, p in paras if s == "qr")
    (_go, address), (_yours, code) = qr.steps
    places = _places(paras)
    assert places[address][1] == places[code][1]  # side by side
    assert places[address][2] == places[code][2] == 15
    assert places[address][2] > 1.5 * places["Scan, or go to"][2]
    # The box is as tall as its code: nothing on the page moved.
    assert pdf._height("qr", qr, pdf.PAGE_W - 2 * pdf.HOUSE_MARGIN) == qr.side + 8


def test_the_surcharge_is_named_on_paper_and_limited_on_the_pay_page(
    client,
    codes_on,  # noqa: F811
    monkeypatch,
):
    monkeypatch.setattr(pay_codes, "_signed_up_since", lambda row: False)
    with _login(False):
        paras = _statement(codes_on["lot"])
    words = " ".join(next(p for s, p in paras if s == "qr").words)
    assert "Credit card: surcharge up to 3%." in words
    open_guest(client, pay_codes.issue(codes_on["lot"]))
    page = client.get("/pay/home/", follow=True).content.decode()
    assert "surcharge, never more than our cost of accepting the card" in page


def test_a_long_address_is_whole_and_under_the_code():
    steps = (
        ("Scan, or go to", "a-very-long-name-for-a-portal.homeowners.example.org/pay"),
        ("Your pay code", "ABCD-EFGH-JKLM-NPQR"),
    )
    good = matrix("https://example.org/pay")
    block = pdf.QrBlock(good, caption=("**Pay online**", "small " * 60), steps=steps)
    width = pdf.PAGE_W - 2 * pdf.HOUSE_MARGIN
    ops = "\n".join(pdf._qr_ops(block, 54, 700, width))
    assert all(f"({large}) Tj" in ops for _lead, large in steps) and "..." not in ops
    size, beside, _small = pdf._steps_layout(block, width)
    assert not beside and size >= 9
    lowest = min(float(line.split()[1]) for line in ops.splitlines() if line.endswith(" Td"))
    assert lowest > 700 - pdf._height("qr", block, width)


@pytest.mark.parametrize("steps", ["go", (("one",),), (("a", 1),), (("a", "b"),) * 3])
def test_steps_are_pairs_of_words(steps):
    with pytest.raises(ValueError):
        pdf.QrBlock(matrix("https://example.org/pay"), steps=steps)


def test_a_portal_address_wider_than_the_pay_box_goes_on_below():
    """#547: it ended in "...", so nobody could type it."""
    large = "w" * 63 + ".example.org/pay"
    steps = (("Scan, or go to", large), ("Your pay code", "ABCD-EFGH-JKLM-NPQR"))
    block = pdf.QrBlock(
        matrix("https://example.org/pay"), caption=("**Pay online**", "small"), steps=steps
    )
    width = pdf.PAGE_W - 2 * pdf.HOUSE_MARGIN
    ops = "\n".join(pdf._qr_ops(block, 54, 700, width))
    size, beside, _small = pdf._steps_layout(block, width)
    first, *more = pdf._steps_rows(block, width, size, beside)[0]
    assert more and "".join([first, *more]) == large and "..." not in ops
    assert all(f"({line}) Tj" in ops for line in (first, *more, "ABCD-EFGH-JKLM-NPQR"))
    lowest = min(float(line.split()[1]) for line in ops.splitlines() if line.endswith(" Td"))
    assert lowest > 700 - pdf._height("qr", block, width)
