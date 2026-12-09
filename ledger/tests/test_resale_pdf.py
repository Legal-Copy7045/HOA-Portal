"""The resale certificate PDF (0.89.0, owner review 2026-12-09).

The certificate (letterhead, items 1-13, Requested by, signature and date
lines, the note) fits on page 1 with typical data and flows onto page 2
cleanly with long data; the account attached is the owner's own statement
document; every attachment carries the house letterhead; the letterhead and
the body name the association by its legal name; the reserve's source reads
as one plain clause. Fictional data only."""

import datetime
import io
import re

import pytest
from django.urls import reverse
from django.utils import timezone
from pypdf import PdfReader

from community import services as community
from community.models import CommunityProfile, Role
from community.tests.factories import LotFactory, make_member
from core import pdf
from core.policy import SYSTEM
from core.tests.pdftext import pdf_text
from ledger import letters, money, services
from ledger.models import EntryKind

pytestmark = pytest.mark.django_db

LEGAL = "Oak Creek Farms Homeowners Association (test)"
SHORT = "Oak Creek Homeowners Association (test)"

# Every statutory sentence of the certificate, word for word (68 Pa.C.S. § 5407):
# the layout may change, the wording may not.
STATUTORY = [
    "This certificate is provided pursuant to the provisions of Section 5407 of the "
    "Pennsylvania Uniform Planned Community Act.",
    "1. The sale of the Unit is not subject to any right of first refusal or any other "
    "restraint on the free alienability of the Unit known to the Association unless "
    "otherwise stated here:",
    "2. The regular monthly common expense assessment of the Unit is",
    "As of the date of this certificate, there are no unpaid common expenses or special "
    "assessments currently due and payable by the Unit owner except as otherwise stated here:",
    "As of the date of this certificate, there are no surplus fund credits applicable to the "
    "Unit except as otherwise stated here:",
    "3. No other fees are presently due to the Association by the Unit owner(s) except as "
    "otherwise stated here:",
    "The Unit owner is personally responsible for all County, Township and School real estate "
    "taxes on the Unit as well as all utilities furnished to the individual unit.",
    "4. As of the date of this certificate no capital expenditures are proposed by the "
    "Association for the current or the two next succeeding fiscal years unless otherwise "
    "stated here:",
    "reserved for capital expenditures. Those reserves have not been specifically designated "
    "by the Association for specified projects unless otherwise stated here:",
    "6. The most recent regularly prepared balance sheet and income and expense statement, if "
    "any, of the Association",
    "is attached hereto and incorporated herein by reference.",
    "7. The current operating budget of the Association",
    "8. At present, there exist no judgments against the Association known to it, nor are "
    "there any pending lawsuits known to the Association to which it is a party unless "
    "otherwise stated here:",
    "9. Pursuant to the requirements of the Uniform Planned Community Act, the Association "
    "maintains public liability insurance of the common facilities in the amount of",
    "10. The Executive Board of the Association has no knowledge of any alterations or "
    "improvements to the above referenced Unit or the limited common facilities assigned "
    "thereto that are in violation of any provision of the Declaration unless otherwise "
    "stated here:",
    "11. The Executive Board has received no notice from a governmental agency of any "
    "violation of environmental, health or building codes with respect to the Unit, the "
    "limited common facilities assigned thereto or any other portion of the planned "
    "community which has not been corrected unless otherwise stated here:",
    "12. No leasehold estate affects the planned community unless otherwise stated here "
    "(with its remaining term and the provisions governing any extension or renewal):",
    "13. A copy of the Declaration (other than the plats and plans), the Bylaws and the Rules "
    "and Regulations of the Association is furnished with this certificate:",
]


@pytest.fixture
def w(monkeypatch):
    # Typical data, on the heavy side: three capital items from the reserve
    # plan and capital projects, and five governing documents on file.
    monkeypatch.setattr(
        services,
        "resale_capital_expenditures",
        lambda today: [
            ("Pool resurfacing (reserve plan, FY2027) (test)", 4_200_000),
            ("Clubhouse roof (reserve plan, FY2028) (test)", 3_100_000),
            ("Entrance sign (capital project, approved) (test)", 650_000),
        ],
    )
    monkeypatch.setattr(
        services,
        "_governing_titles",
        lambda: (
            "Declaration (test); Bylaws (test); Rules and Regulations (test); "
            "Architectural Guidelines (test); Collection Policy (test)"
        ),
    )
    board = make_member(board=True)
    community.set_rule(
        key="dues.monthly_cents", value="4500", citation="Declaration §7.2 (test)", actor=board
    )
    profile = CommunityProfile.get()
    # The owner's dev site: the letterhead's first line differs from the
    # legal name (the visible mismatch of 2026-12-09).
    profile.legal_name = LEGAL
    profile.letterhead = (
        f"{SHORT}\nc/o Example Management Co. (test)\n1 Example Road, Exampletown, PA 00000"
    )
    profile.letter_contact = "Example Management Co. (test) at 555-0100"
    profile.resale_insurance_company = "Example Mutual Insurance (test)"
    profile.resale_insurance_cents = 100_000_000
    profile.resale_other_fees = "Resale certificate fee of $150.00 (test)"
    profile.resale_capital_expenditures = "Pool resurfacing in fiscal year 2027 (test)"
    profile.resale_reserve_designations = "$20,000.00|Pool resurfacing (test)"
    profile.save()
    lot = LotFactory()
    owner = make_member(lots=[lot])
    services.post_charge(
        lot=lot,
        kind=EntryKind.OTHER_CHARGE,
        amount_cents=12345,
        description="Gate repair share (test)",
        posted_on=timezone.localdate() - datetime.timedelta(days=40),
        actor=SYSTEM,
    )
    return {
        "board": board,
        "lot": lot,
        "owner": owner,
        "manager": make_member(roles=[Role.MANAGER]),
    }


def _request(w, name="Pat Buyer (test)"):
    return services.request_resale(lot=w["lot"], requester_name=name, actor=w["board"])


def _pages(data: bytes) -> list[str]:
    """Each page's text, whitespace collapsed."""
    return [" ".join((p.extract_text() or "").split()) for p in PdfReader(io.BytesIO(data)).pages]


def _certificate_pages(data: bytes) -> list[str]:
    """The pages of the certificate itself: up to the attached statement."""
    pages = _pages(data)
    end = next(i for i, t in enumerate(pages) if "Account statement as of" in t)
    return pages[:end]


def _flat(text: str) -> str:
    return " ".join(text.split())


def _certificate_text(data: bytes) -> str:
    return _flat(" ".join(_certificate_pages(data)))


def test_typical_certificate_is_one_page_with_everything_on_it(w):
    data = services.resale_certificate(_request(w))
    pages = _certificate_pages(data)
    assert len(pages) == 1, [len(p) for p in pages]
    page = pages[0]
    for heading in (
        LEGAL,
        "HOMEOWNER ASSOCIATION RESALE CERTIFICATE",
        "Requested by: Pat Buyer (test)",
        f"For {LEGAL}",
        "Date",
        "68 Pa.C.S. § 5407 requires before it is relied upon.",
    ):
        assert heading in page, heading
    for n in range(1, 14):
        assert f"{n}. " in page, n


def test_every_statutory_sentence_is_word_for_word(w):
    text = pdf_text(services.resale_certificate(_request(w)))
    for sentence in STATUTORY:
        assert sentence in text, sentence


def test_long_typed_text_flows_onto_page_two_with_the_signature_kept_whole(w):
    profile = CommunityProfile.get()
    long = " ".join(
        f"Clause {n}: the association holds a right of first offer on resale of this "
        "fictional unit for thirty days after written notice (test)."
        for n in range(1, 16)
    )
    profile.resale_restraints = long
    profile.resale_judgments = long
    profile.save()
    data = services.resale_certificate(_request(w))
    pages = _certificate_pages(data)
    assert len(pages) == 2
    first, second = pages
    assert first.startswith(LEGAL) and "HOMEOWNER ASSOCIATION RESALE CERTIFICATE" in first
    assert "Page 1 of 2" in first and "Page 2 of 2" in second
    # The signature block is whole on the page it lands on.
    block = ["Requested by: Pat Buyer (test)", f"For {LEGAL}", "relied upon."]
    assert all(b in second for b in block) or all(b in first for b in block)
    assert not any(b in first for b in block) or not any(b in second for b in block)
    # Nothing statutory is lost in the flow.
    text = _flat(pdf_text(data))
    for sentence in STATUTORY:
        assert sentence in text, sentence
    assert "Clause 15:" in _certificate_text(data)


def test_signature_block_moves_whole_to_the_next_page_when_it_would_split():
    body = [("form", "Line of the certificate.")] * 56
    block = [("form", "Requested by"), ("gap", ""), ("form", "Signature"), ("small", "Note")]
    # Pad until the block would straddle the page edge, then check it moves whole.
    for extra in range(0, 12):
        filled = body + [("form", "More.")] * extra
        kept = services._keep_together(filled, block)
        pages = pdf.page_count([*filled, *kept])
        if kept[0][0] == "pagebreak":
            assert pages == pdf.page_count(filled) + 1
            assert pdf.page_count([*filled, *block]) > pdf.page_count(filled)
        else:
            assert pages == pdf.page_count(filled)


def test_attached_account_is_the_owner_statement_document(w):
    """The account attached is produced by the owner statement's own builder,
    as of the certificate's date: the two cannot diverge."""
    obj = _request(w)
    data = services.resale_certificate(obj)
    with pdf.house_name(LEGAL):
        owner_copy = letters.statement_pdf(w["lot"], as_of=timezone.localdate())
    statement = pdf_text(owner_copy)
    assert "Account statement as of" in statement and "Gate repair share (test)" in statement
    assert statement in pdf_text(data)


def test_attached_account_follows_any_change_to_the_statement_builder(w, monkeypatch):
    """A change to the statement document shows in the certificate: it is
    called, not copied."""
    real = letters.statement_paragraphs
    calls = []

    def marked(lot, **kwargs):
        calls.append(kwargs.get("as_of"))
        paras, bal = real(lot, **kwargs)
        return [*paras, ("note", "Marker line from the statement builder (test).")], bal

    monkeypatch.setattr(letters, "statement_paragraphs", marked)
    data = services.resale_certificate(_request(w))
    assert calls == [timezone.localdate()]
    assert "Marker line from the statement builder (test)." in pdf_text(data)


def test_every_attachment_is_branded_with_the_legal_name(w):
    data = services.resale_certificate(_request(w))
    pages = _pages(data)
    statement = next(i for i, t in enumerate(pages) if "Account statement as of" in t)
    item6 = next(i for i, t in enumerate(pages) if "item 6." in t)
    for i in (0, statement, item6):
        assert pages[i].startswith(LEGAL), (i, pages[i][:80])
        assert "Example Management Co. (test)" in pages[i]  # the house footer
    assert "Financial statements: typed figures" in pages[item6]
    assert (
        f"Attachment to the resale certificate for {w['lot'].legal_label}, item 6."
        in (pages[item6])
    )
    # One name everywhere: the letterhead's shorter first line never prints.
    assert SHORT not in " ".join(pages)
    # The board report's table rows, not the old bare OPEN CHARGES table.
    assert "OPEN CHARGES" not in " ".join(pages)


def test_budget_attachment_is_branded(w, monkeypatch):
    class Line:
        def __init__(self, kind, name, cents):
            self.kind, self.name, self.annual_cents = kind, name, cents

    class Budget:
        fiscal_year = 2026

        class lines:
            @staticmethod
            def all():
                return [Line("income", "Assessments (test)", 2_376_000)]

        def __str__(self):
            return "FY2026 operating budget (test)"

    monkeypatch.setattr(money, "current_budget", lambda on=None: Budget())
    monkeypatch.setattr(services, "budget_vs_actual", lambda b: {"rows": []})
    pages = _pages(services.resale_certificate(_request(w)))
    item7 = next(i for i, t in enumerate(pages) if "item 7." in t)
    assert pages[item7].startswith(LEGAL)
    assert "Current operating budget" in pages[item7] and "Assessments (test)" in pages[item7]


def test_reserve_source_is_one_plain_clause(w, monkeypatch):
    class Pos:
        from_books, closed, reserve = True, False, 1_234_500
        as_of = datetime.date(2026, 12, 9)

    assert services.resale_source_clause(Pos) == (
        "per the books as of Dec 9, 2026; no month has been closed yet"
    )
    Pos.closed, Pos.as_of = True, datetime.date(2026, 10, 31)
    assert services.resale_source_clause(Pos) == (
        "per the books as of the end of October 2026, the last month closed"
    )
    text = _certificate_text(services.resale_certificate(_request(w)))
    found = re.search(r"5\. The Association has (.*?) reserved for capital", text)
    assert found, text[:400]
    # One pair of brackets at most, and no lowercased month.
    assert found.group(1).count("(") <= 1
    assert not re.search(r"\b(jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)\b", found.group(1))


def test_house_name_override_is_scoped():
    with pdf.house_name("Example Legal Name (test)"):
        (_s, inside), *_ = pdf.letterhead()
    (_s, outside), *_ = pdf.letterhead()
    assert inside.name == "Example Legal Name (test)"
    assert outside.name != "Example Legal Name (test)"


def test_form_style_is_never_below_the_house_minimum():
    assert pdf.FORM_SIZE >= pdf.BODY_MIN


def test_who_may_download_is_unchanged(client, w):
    """Authorization is unchanged: the board downloads a draft; the owner of
    another home gets 404; the requesting owner sees it only once issued."""
    obj = _request(w)
    url = reverse("resale_pdf", args=[obj.pk])
    client.force_login(w["board"])
    response = client.get(url)
    assert response.status_code == 200 and response["Content-Type"] == "application/pdf"
    other = make_member(lots=[LotFactory()])
    client.force_login(other)
    assert client.get(url).status_code == 404
    client.force_login(w["owner"])
    assert client.get(url).status_code == 404
