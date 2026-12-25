"""The resale certificate PDF's layout and branding (0.89.0, owner review 2026-12-09).

The certificate keeps its signature block whole on the page it ends on and
flows cleanly when typed text is long; the account attached is the owner's
own statement document; every attachment carries the house letterhead; the
letterhead and the body name the association by its legal name; the
reserve's source reads as one plain clause. Items 1 to 17, Issue and the
seal: test_resale_issue.py. Fictional data only."""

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
from ledger import letters, money, resale, services
from ledger.models import EntryKind
from ledger.tests.test_resale_issue import _answer_all, _governing, _insurance

pytestmark = pytest.mark.django_db

LEGAL = "Oak Creek Farms Homeowners Association (test)"
SHORT = "Oak Creek Homeowners Association (test)"


@pytest.fixture(autouse=True)
def _rules_before_0870(monkeypatch):
    from core.tests.approval_before import before_0870

    before_0870(monkeypatch, "keys.service_change")


@pytest.fixture
def w(monkeypatch):
    # Typical data, on the heavy side: three capital items from the reserve
    # plan and capital projects; every answer given, a policy, the documents.
    monkeypatch.setattr(
        services,
        "resale_capital_expenditures",
        lambda today: [
            ("Pool resurfacing (reserve plan, FY2027) (test)", 4_200_000),
            ("Clubhouse roof (reserve plan, FY2028) (test)", 3_100_000),
            ("Entrance sign (capital project, approved) (test)", 650_000),
        ],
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
    profile.resale_capital_expenditures = "Pool resurfacing in fiscal year 2027 (test)"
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
    _answer_all(board)
    _insurance(board)
    _governing(board)
    return {
        "board": board,
        "lot": lot,
        "owner": owner,
        "manager": make_member(roles=[Role.MANAGER]),
    }


def _request(w, name="Pat Buyer (test)", **answers):
    obj = services.request_resale(lot=w["lot"], requester_name=name, actor=w["board"])
    # D-NEEDS: items 3 and 5 are answered on each certificate.
    services.save_disclosures(
        obj,
        "",
        actor=w["board"],
        answers={
            "other_fees": "Resale certificate fee of $150.00 (test)",
            "reserve_designations": "$20,000.00|Pool resurfacing (test)",
            **answers,
        },
    )
    obj.refresh_from_db()
    return obj


def _pages(data: bytes) -> list[str]:
    """Each page's text, whitespace collapsed."""
    return [" ".join((p.extract_text() or "").split()) for p in PdfReader(io.BytesIO(data)).pages]


def _certificate_pages(data: bytes) -> list[str]:
    """The pages of the certificate itself: up to the payoff page (D-PAYOFF)."""
    pages = _pages(data)
    end = next(i for i, t in enumerate(pages) if "PAYOFF STATEMENT" in t)
    return pages[:end]


def _flat(text: str) -> str:
    return " ".join(text.split())


def _certificate_text(data: bytes) -> str:
    return _flat(" ".join(_certificate_pages(data)))


BLOCK = ["Requested by: Pat Buyer (test)", "Draft for review: not issued."]


def test_certificate_with_typical_data_keeps_its_signature_block_whole(w):
    """Items 1 to 17, the notice and the signature block at the house body
    size (owner 2026-12-09: no page limit), the signature block never split."""
    pages = _certificate_pages(services.resale_certificate(_request(w)))
    assert pages[0].startswith(LEGAL)
    assert "HOMEOWNER ASSOCIATION RESALE CERTIFICATE" in pages[0]
    assert all(b in pages[-1] for b in BLOCK)


def test_long_typed_text_flows_onto_the_next_page_with_the_signature_kept_whole(w):
    profile = CommunityProfile.get()
    long = " ".join(
        f"Clause {n}: the association holds a right of first offer on resale of this "
        "fictional unit for thirty days after written notice (test)."
        for n in range(1, 16)
    )
    profile.resale_restraints = long
    profile.save()
    data = services.resale_certificate(_request(w, judgments=long))
    pages = _certificate_pages(data)
    assert len(pages) >= 2
    assert pages[0].startswith(LEGAL)
    assert f"Page 1 of {len(pages)}" in pages[0]
    assert all(b in pages[-1] for b in BLOCK)
    assert not any(b in " ".join(pages[:-1]) for b in BLOCK)
    text = _certificate_text(data)
    assert "Clause 15:" in text and "17. " in text


def test_signature_block_moves_whole_to_the_next_page_when_it_would_split():
    body = [("form", "Line of the certificate.")] * 56
    block = [("form", "Requested by"), ("gap", ""), ("form", "Signature"), ("small", "Note")]
    # Pad until the block would straddle the page edge, then check it moves whole.
    for extra in range(0, 12):
        filled = body + [("form", "More.")] * extra
        kept = resale.keep_together(filled, block)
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
    from ledger.accounts import current_account_id

    # Q2: the same builder, in its resale-certificate mode, for the pinned account.
    with pdf.house_name(LEGAL):
        owner_copy = pdf.render(
            letters.statement_document(
                w["lot"],
                as_of=timezone.localdate(),
                account=current_account_id(w["lot"].pk),
                mode=letters.FOR_RESALE_CERTIFICATE,
            ),
            margin=letters.STATEMENT_MARGIN,
        )
    statement = pdf_text(owner_copy)
    assert "Account statement as of" in statement and "Gate repair share (test)" in statement
    # Word for word, once the one line naming the certificate it is attached to is set aside.
    day = timezone.localdate()
    note = (
        f"Attachment A to the resale certificate for {w['lot'].legal_label} as of "
        f"{day:%B} {day.day}, {day.year}. "
    )
    attached = pdf_text(data)
    assert note in attached
    # B-8: the attachment's own heading, then the note, then the statement.
    assert "Attachment A: Account statement " + note in attached
    assert statement in attached.replace("Attachment A: Account statement " + note, "")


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
    payoff = next(i for i, t in enumerate(pages) if "PAYOFF STATEMENT" in t)
    statement = payoff + 1
    branded = [0, payoff, statement] + [
        i for i, t in enumerate(pages) if re.search(r"Attachment [BDE]: ", t)
    ]
    assert len(branded) == 6
    for i in branded:
        assert pages[i].startswith(LEGAL), (i, pages[i][:80])
        assert "Example Management Co. (test)" in pages[i]  # the house footer
    home = w["lot"].legal_label
    assert f"Attachment A to the resale certificate for {home}" in pages[statement]
    # One name everywhere: the letterhead's shorter first line never prints.
    assert SHORT not in " ".join(pages)
    # The board report's table rows, not the old bare OPEN CHARGES table.
    assert "OPEN CHARGES" not in " ".join(pages)


def test_budget_attachment_is_branded(w, monkeypatch):
    class Line:
        def __init__(self, kind, name, cents):
            self.kind, self.name, self.annual_cents = kind, name, cents
            self.role, self.category = "", None

    class Budget:
        fiscal_year = 2026

        class lines:
            @staticmethod
            def select_related(*names):
                return [Line("income", "Assessments (test)", 2_376_000)]

        def __str__(self):
            return "FY2026 operating budget (test)"

    monkeypatch.setattr(money, "current_budget", lambda on=None: Budget())
    pages = _pages(services.resale_certificate(_request(w)))
    item7 = next(i for i, t in enumerate(pages) if "Attachment C: Current operating budget" in t)
    assert pages[item7].startswith(LEGAL)
    assert "Assessments (test)" in pages[item7]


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
    found = re.search(r"5\. The Association has (.*?) in reserves for capital", text)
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
