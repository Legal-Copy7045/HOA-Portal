"""The PDF house style (owner 2026-12-01, approved in 0.55.0): every document
the portal prints starts with the shared letterhead (logo beside the
association's name), Helvetica, 11 pt body, consistent margins, paragraphs
with space between them, the contact lines in a footer with "Page x of n" on
documents of more than one page; mailed letters put the recipient where a #10
window envelope shows it (Paper mail's window settings), then the date, a bold
subject line and the salutation. Fictional data only."""

from __future__ import annotations

import datetime
import re
from pathlib import Path
from unittest import mock

import pytest
from django.utils import timezone

from community.models import CommunityProfile
from community.tests.factories import LotFactory, make_member
from core import pdf
from core.policy import SYSTEM
from core.tests.pdftext import pdf_text

pytestmark = pytest.mark.django_db

ROOT = Path(__file__).resolve().parents[2]
NAME = "Oak Creek Farms Homeowners Association"
CONTACT = "c/o Example Management Co. (demo)"

# Every module that makes a PDF, and how it follows the house style. A new
# PDF generator must be added here (test_every_pdf_generator_is_registered).
HOUSE_STYLE = {
    # The signed copy of an online amendment ballot (0.142.0, D-AMEND-COPY): the letterhead,
    # the home and the ballot form as recorded.
    "governance/amendment_copies.py": "a home's signed copy of its online amendment ballot",
    # A mailed announcement's letter to download from its page (0.83.0): the
    # letterhead, no recipient (it is the same letter for every home).
    "comms/owner_comms.py": "a mailed announcement's letter as a PDF (letter_pdf)",
    # Mailed letters: letterhead, the recipient at the envelope window.
    "accounts/rollout.py": "printed invitation letters (welcome letter + code box)",
    "accounts/services.py": "letters asking for an email address",
    "community/welcome_letter.py": "welcome letter preview and copy after a sale",
    "ledger/letters.py": "statements, delinquency notices, payment plan letters",
    "compliance/services.py": "covenant violation notices",
    "arc/services.py": "ARC decision letters",
    "ledger/books/tax.py": "1099 recipient copies and the 1120-H worksheet",
    "comms/papermail.py": "Paper mail letters (placed: letterhead, window, footer)",
    "comms/document_send.py": "the cover page over a mailed document that names nobody",
    # Documents: letterhead and footer.
    "arc/form_pdf.py": "alteration request form",
    "core/emergency_sheet.py": "the emergency access sheet (D-EMERGENCY-SHEET)",
    "core/report_pdf.py": "report PDFs (cover letterhead, own page header and footer, D122)",
    "documents/signing_sheet.py": "the Signing Details sheet (signing footer of its own)",
    "documents/verify_certificate.py": "the public certificate of a signing (D-VERIFY-REDESIGN)",
    "governance/agenda.py": "agenda and minutes",
    "governance/vote_record.py": "board vote record (its code in the footer)",
    "governance/certified_minutes.py": "certified minutes (their code in the footer)",
    "governance/packets.py": "meeting packets",
    "governance/presidents_letter.py": "Annual Board Letter",
    "governance/live_minutes.py": "minutes from the live meeting",
    "governance/attendance_log.py": "a meeting's attendance log, filed with its minutes",
    "ledger/books/audit_export.py": "audit export summary",
    "ledger/books/package.py": "treasurer handover",
    "ledger/books/statements.py": "financial statements",
    "ledger/books/itemized.py": "yearly itemized accounting (9 months actual + 3 budgeted)",
    "ledger/cashflow.py": "cash-flow forecast",
    "ledger/collection_policy.py": "referral packet for counsel",
    "ledger/disbursements.py": "check register",
    "ledger/payment_slips.py": "payment slips",
    "ledger/resale.py": "resale certificate and its attachments",
    "operations/vendor_onboarding.py": "vendor file",
    "operations/work_order_send.py": "work orders",
    "operations/inspection_pdf.py": "inspection records for the township (photo pages follow)",
    "payments/receipts.py": "payment receipts",
    "payments/refund_receipts.py": "refund receipts",
}
MAILED = {
    "accounts/rollout.py",
    "accounts/services.py",
    "community/welcome_letter.py",
    "ledger/letters.py",
    "compliance/services.py",
    "arc/services.py",
    "ledger/books/tax.py",
    "comms/document_send.py",
}
# Not letters: drawn at exact places on stock or envelopes, or stamped pages.
EXEMPT = {
    "operations/vendor_checks.py": "checks on pre-printed check stock (D52, Check printing)",
    "ledger/disbursements.py#checks": "the same check stock and its alignment test",
    "documents/esign_pdf.py": "stamps the signing footer on the original's own pages",
    "arc/form_files.py": "the line above each plan or photo printed behind arc/form_pdf.py's form",
    "documents/esign_seal.py": "a one-line seal test, never printed",
    "comms/inbox_documents.py": "an email's own words kept as a file (D-EMAIL-DOC), not a letter",
    "reports/pdf.py": "builds core/report_pdf.ReportDoc",
    "operations/authorize.py": "builds core/report_pdf.ReportDoc (who authorized a mailing)",
    "operations/service_invoices.py": "builds core/report_pdf.ReportDoc (what a service reported)",
    "comms/paper_statements.py": "each statement is ledger/letters.py's, with its letterhead",
    "governance/amendment_paper.py": "the booklet and coded ballot printed after the cover letter "
    "(governance/paper_voting.py), which carries the letterhead (D-AMEND-PAPER)",
    "governance/amendment_record.py": "an instrument for the county Recorder of Deeds: the "
    "recorder's own first-page format, never the letterhead (D-AMEND-RECORD)",
    "ledger/books/filing.py": "ledger/books/statements.py's pdf_paragraphs (its letterhead), "
    "filed in Documents on each month close",
    "comms/combine.py": "a combined envelope is its parts' own letters (comms/papermail.py), "
    "with their letterhead; an empty page only when nothing is left to print",
    "ledger/opening_statements.py": "ledger/letters.py statement paragraphs, with its letterhead",
    "community/demo/fresh_start.py": "fictional placeholder documents for the demo",
    "community/demo/governing.py": "fictional placeholder documents for the demo",
    "ledger/demo_resale.py": "fictional placeholder documents for the demo",
    "community/demo/states/__init__.py": "fictional placeholder documents for the demo",
    "community/management/commands/seed_demo_operations.py": "fictional demo placeholders",
    "operations/demo_vendor_onboarding.py": "fictional demo uploads",
}
# A mailed letter's top: core.pdf.letter_opening, or the welcome letter's
# (which starts with it).
OPENINGS = ("letter_opening(", "welcome_letter.letter_pdf_paragraphs(")
_RENDERS = re.compile(r"pdf_?\.render(_placed|_positioned)?\(|ReportDoc\(")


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


def _content(data: bytes) -> list[str]:
    import io

    from pypdf import PdfReader

    return [
        page.get_contents().get_data().decode("latin-1")
        for page in PdfReader(io.BytesIO(data)).pages
    ]


def _position(page: str, text: str) -> tuple[float, float]:
    """Where a text run starts: (x, y) from its Td."""
    font = r"(?:/F\d [\d.]+ Tf\n)?"
    escaped = re.escape(pdf._escape(text))
    m = re.search(rf"BT\n{font}([\d.-]+) ([\d.-]+) Td\n{font}\(" + escaped, page)
    assert m, text
    return float(m.group(1)), float(m.group(2))


def _window():
    from comms.services import address_window

    return address_window()


# --- Every generator is registered and uses the shared helpers ---------------------------


def test_every_pdf_generator_is_registered_and_uses_the_letterhead():
    found = set()
    for path in ROOT.glob("**/*.py"):
        rel = path.relative_to(ROOT).as_posix()
        if rel.startswith((".venv", "node_modules", "regression/")) or "/tests/" in rel:
            continue
        if rel == "core/pdf.py":
            continue
        if _RENDERS.search(path.read_text()):
            found.add(rel)
    exempt = {k.split("#")[0] for k in EXEMPT}
    assert found <= set(HOUSE_STYLE) | exempt, sorted(found - set(HOUSE_STYLE) - exempt)
    for rel in HOUSE_STYLE:
        source = (ROOT / rel).read_text()
        assert any(m in source for m in ("letterhead(", *OPENINGS)), rel
    for rel in MAILED:
        source = (ROOT / rel).read_text()
        assert any(m in source for m in ("address_block(", *OPENINGS)), rel


# --- The shared helpers ------------------------------------------------------------------


def test_a_letter_has_letterhead_window_address_date_subject_and_spaced_paragraphs(house):
    paras = pdf.letter_opening(
        recipient=["Pat Example", "1 Example Lane", "Exampletown, PA 00000"],
        date=datetime.date(2026, 12, 1),
        subject="Welcome",
        salutation="Dear Pat Example,",
    )
    paras += pdf.paragraphs("First paragraph.\n\nSecond paragraph.")
    paras += pdf.letter_closing(["Pat Board", "President"])
    page = _content(pdf.render(paras))[0]
    assert f"({NAME}) Tj" in page
    win = _window()
    x, y = _position(page, "Pat Example")
    assert x == pytest.approx(win["left"])
    assert y == pytest.approx(pdf.PAGE_H - win["top"] - pdf.ADDRESS_SIZE)  # at the window
    # The date beside the window (D180), the subject right below the window.
    date_x, date_y = _position(page, "December 1, 2026")
    assert date_x == pytest.approx(win["left"] + pdf.WINDOW_W)
    assert pdf.PAGE_H - win["top"] - pdf.WINDOW_H < date_y < pdf.PAGE_H - win["top"]
    assert f"/F2 {pdf._num(pdf.SIZE)} Tf" in page and "(Welcome) Tj" in page  # bold subject
    _sx, subject_y = _position(page, "Welcome")
    window_bottom = pdf.PAGE_H - win["top"] - pdf.WINDOW_H
    assert window_bottom - 2 * pdf.LEADING < subject_y < window_bottom
    _x1, first = _position(page, "First paragraph.")
    _x2, second = _position(page, "Second paragraph.")
    assert first - second == pytest.approx(pdf.LEADING + pdf.PARA_SPACE)  # space between
    # The footer: contact lines, no page number on a one-page letter.
    assert f"{CONTACT} | 1 Example Road, Exampletown, PA 00000" in pdf_text(pdf.render(paras))
    assert "Page 1 of" not in page


def test_page_numbers_restart_for_each_letter_in_a_batch(house):
    long = pdf.paragraphs(["A long paragraph of fictional words. " * 30] * 12)
    batch = [*pdf.letterhead(), *long, ("pagebreak", ""), *pdf.letterhead(), ("para", "Short.")]
    pages = _content(pdf.render(batch))
    n = len(pages) - 1  # the long letter's pages; the short one has one
    assert n >= 2
    assert f"(Page 1 of {n}) Tj" in pages[0] and f"(Page {n} of {n}) Tj" in pages[n - 1]
    assert "(Page " not in pages[-1]  # a one-page letter: no number
    assert all("Example Management Co." in p for p in pages)


def test_paragraphs_wrap_inside_the_right_margin(house):
    text = "Wide words WWWW MMMM mmmm wwww " * 20
    for line in pdf._lines([("para", text), ("normal", text), ("small", text)]):
        style, payload = line
        if style in ("para", "normal", "small") and payload:
            size = pdf._TEXT[style][1]
            assert pdf.text_width(payload.replace("**", ""), size) <= pdf.PAGE_W - 2 * pdf.MARGIN


def test_a_double_window_puts_the_letterhead_and_return_address_in_the_upper_window(house):
    from comms import papermail

    conf = papermail.settings()
    conf.window = "double"
    conf.save()
    paras = pdf.letter_opening(recipient=["Pat Example", "1 Example Lane"], date="Today")
    (_style, head), *_ = paras
    win = _window()
    assert head.place == (win["return_left"], pdf.PAGE_H - win["return_top"])
    assert head.under == (CONTACT, "1 Example Road, Exampletown, PA 00000")
    page = _content(pdf.render(paras))[0]
    x, _y = _position(page, "1 Example Road")
    assert x == pytest.approx(win["return_left"])


def test_a_signed_copy_keeps_its_own_footer(house):
    (_s, block), *_ = pdf.letterhead(footer=False)
    assert block.footer == ()
    page = _content(pdf.render([("letterhead", block), ("normal", "x")]))[0]
    assert CONTACT not in page


def test_user_text_cannot_reach_the_operators_through_the_address(house):
    paras = pdf.address_block(["Pat (Example) \\ ) Tj BT", "1 Lane"])
    page = _content(pdf.render(paras))[0]
    assert "(Pat \\(Example\\) \\\\ \\) Tj BT) Tj" in page


# --- The real letters ----------------------------------------------------------------------


def _paper_owner(house, name="Paper Owner (demo)", street="7 Fictional Lane"):
    from community import services as community
    from core import features

    features.set_feature("paper_invitations", True, actor=house)
    person = community.record_person(display_name=name, email="", actor=SYSTEM)
    lot = LotFactory(street_address=street)
    community.record_ownership(
        person=person, lot=lot, start_date=datetime.date(2026, 1, 1), actor=SYSTEM
    )
    return person, lot


@mock.patch("accounts.tasks.send_invitation.defer")
def test_the_invitation_letter_is_in_the_house_style(_defer, house):
    from accounts import rollout
    from community import welcome_letter

    welcome_letter.save(
        subject="Welcome home",
        body="A printed welcome for {home}.\n\nA second paragraph of the welcome.\n\nThank you.",
        actor=house,
    )
    person, _lot = _paper_owner(house)
    data, n = rollout.print_letters([person.pk], actor=house)
    assert n == 1
    first, second = _content(data)  # two pages: the letter, then Getting started
    win = _window()
    assert f"({NAME}) Tj" in first and f"({NAME}) Tj" in second  # both letterheaded
    x, _y = _position(first, "Paper Owner (demo)")
    assert x == pytest.approx(win["left"])  # the address block at the window
    _x, street_y = _position(first, "7 Fictional Lane")
    text = pdf_text(data)
    assert pdf.long_date(timezone.localdate()) in text  # the date
    assert "Welcome home" in text and "Dear Paper Owner (demo)," in text
    _x1, top = _position(first, "A printed welcome for 7 Fictional Lane.")
    _x2, below = _position(first, "A second paragraph of the welcome.")
    assert top - below == pytest.approx(pdf.LEADING + pdf.PARA_SPACE)  # paragraphs
    assert top < street_y and "(Sincerely,) Tj" in first
    assert "(Page 1 of 2) Tj" in first and "(Page 2 of 2) Tj" in second
    # Page 2: the shaded code box with the code and QR, sign-up steps, paying.
    assert "Getting started with the owner portal" in second
    assert "0.95 g" in second and re.search(r"\((?:[A-Z0-9]{2,4}-){2,3}[A-Z0-9]{2,4}\) Tj", second)
    assert (
        "Scan to activate your account" in text
        and "expires on" in text
        and "Activating your account" in text
    )
    assert "Paying your" in text
    assert "0.95 g" not in first and "Scan to activate your account" not in first
    assert CONTACT in text  # the footer


@mock.patch("accounts.tasks.send_invitation.defer")
def test_with_the_default_wording_the_letter_is_one_page_and_each_owner_gets_two(_defer, house):
    from accounts import rollout

    a, _ = _paper_owner(house, "Owner A (demo)", "1 Fictional Lane")
    b, _ = _paper_owner(house, "Owner B (demo)", "2 Fictional Lane")
    data, n = rollout.print_letters([a.pk, b.pk], actor=house)
    pages = _content(data)
    assert n == 2 and len(pages) == 4  # each owner's two pages together
    for letter, start in ((a, 0), (b, 2)):
        assert pdf._escape(letter.display_name) in pages[start]  # the letter page
        assert "Activate your" in pages[start]  # owners already here (D-LAUNCH-LETTER)
        assert "Getting started" in pages[start + 1]
        assert "(Page 1 of 2) Tj" in pages[start] and "(Page 2 of 2) Tj" in pages[start + 1]


def test_mailed_letters_put_the_owner_at_the_window(house):
    from compliance.models import Violation
    from ledger import letters
    from ledger.models import LetterKind

    lot = LotFactory(street_address="9 Window Way")
    make_member(lots=[lot])
    win = _window()
    docs = {
        "statement": letters.statement_pdf(lot, mailed=True),
        "notice": letters.notice_pdf(lot, LetterKind.FIRST),
    }
    with mock.patch("compliance.services.rule_with_citation", return_value=(14, "")):
        from core.scoping import system_access

        with system_access("test"):
            v = Violation(
                lot=lot,
                category=Violation._meta.get_field("category").choices[0][0],
                description="Fictional trash cans at the curb.",
                observed_on=datetime.date(2026, 11, 1),
            )
        from compliance.services import notice_letter

        docs["violation"] = notice_letter(v)
    for label, data in docs.items():
        page = _content(data)[0]
        x, y = _position(page, "9 Window Way")
        assert x == pytest.approx(win["left"]), label
        assert pdf.PAGE_H - win["top"] - pdf.WINDOW_H < y < pdf.PAGE_H - win["top"], label
        assert f"({NAME}) Tj" in page, label


@pytest.mark.parametrize(("accept", "by_check"), [("yes", True), ("no", False)])
@mock.patch("accounts.tasks.send_invitation.defer")
def test_the_getting_started_page_names_checks_only_while_they_are_accepted(
    _defer, house, accept, by_check
):
    """D161 with D166: the invitation's paying paragraph follows
    payments.services.checks_accepted(); with neither checks nor online
    payments the owner is told to contact the board."""
    from accounts import rollout
    from community import services as community

    profile = CommunityProfile.get()
    profile.remit_to = "PO Box 1, Exampletown, PA 00000"
    profile.save()
    community.set_rule(
        key="payments.accept_checks", value=accept, citation="Board resolution", actor=SYSTEM
    )
    person, _lot = _paper_owner(house)
    data, _n = rollout.print_letters([person.pk], actor=house)
    text = pdf_text(data)
    assert ("Make it payable to" in text) is by_check
    assert ("PO Box 1, Exampletown" in text) is by_check
    assert ("contact the board to arrange payment" in text) is not by_check


# --- BUG-002 (0.58.0 review): every window position Paper mail allows renders ----------


def _set_window(left, top, *, double=False):
    from decimal import Decimal

    from comms.models import PaperMailSettings, WindowStyle

    conf = PaperMailSettings.get()
    conf.address_left_in = Decimal(left)
    conf.address_top_in = Decimal(top)
    conf.return_left_in = Decimal(left)
    if double:
        conf.window = WindowStyle.DOUBLE
    conf.save()


def _every_letter_kind(lot):
    from community import welcome_letter
    from compliance.models import Violation
    from compliance.services import notice_letter
    from core.scoping import system_access
    from ledger import letters
    from ledger.models import LetterKind

    docs = {"statement": letters.statement_pdf(lot, mailed=True)}
    for kind in (LetterKind.FIRST, LetterKind.SECOND, LetterKind.FINAL):
        docs[f"notice-{kind}"] = letters.notice_pdf(lot, kind)
    with system_access("test"):
        from community.models import Ownership

        own = Ownership.objects.filter(lot=lot).select_related("person").first()
        with pdf.layout(pdf.WINDOW):  # emailed copies are plain (D180)
            docs["welcome"] = welcome_letter._owner_pdf(own.person, lot)
    with mock.patch("compliance.services.rule_with_citation", return_value=(14, "")):
        with system_access("test"):
            v = Violation(
                lot=lot,
                category=Violation._meta.get_field("category").choices[0][0],
                description="Fictional trash cans at the curb.",
                observed_on=datetime.date(2026, 11, 1),
            )
        docs["violation"] = notice_letter(v)
    return docs


@pytest.mark.parametrize("double", [False, True])
@pytest.mark.parametrize(
    ("left", "top"), [("0.25", "0.50"), ("4.50", "0.50"), ("0.25", "5.00"), ("4.50", "5.00")]
)
def test_every_window_position_paper_mail_allows_renders_every_letter(house, left, top, double):
    from comms import papermail

    low_left, high_left = papermail._LIMITS["address_left_in"]
    low_top, high_top = papermail._LIMITS["address_top_in"]
    assert str(low_left) == "0.25" and str(high_left) == "4.50"
    assert str(low_top) == "0.50" and str(high_top) == "5.00"
    lot = LotFactory(street_address="9 Window Way")
    make_member(lots=[lot])
    _set_window(left, top, double=double)
    win = _window()
    for label, data in _every_letter_kind(lot).items():
        page = _content(data)[0]
        x, _y = _position(page, "9 Window Way")
        assert x == pytest.approx(win["left"]), label
    # The block narrows to stay inside the page at the far right.
    (_k, block), *_ = pdf.address_block(["A", "B"])
    assert block.left + block.width <= pdf.PAGE_W - 18


def test_a_window_outside_the_layout_is_clamped_with_a_warning_not_an_error(house, caplog):
    with (
        mock.patch(
            "core.pdf._envelope_window",
            return_value={"left": 9 * 72, "top": -5, "double": False},
        ),
        caplog.at_level("WARNING", logger="core.pdf"),
    ):
        (_k, block), *_ = pdf.address_block(["Someone", "1 Alpha Way"])
    assert block.left == pdf.ADDRESS_LEFT_MAX and block.top == pdf.ADDRESS_TOP_MIN
    assert "pdf.address_window_clamped" in caplog.text
