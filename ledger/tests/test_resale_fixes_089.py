# ruff: noqa: F811  (the fixtures below are imported from test_resale_issue)
"""0.89.0 security-review fixes to the resale certificate (reviewer ids in each test).

C-1 the certificate is built from the sellers' account pinned at request time, never a
buyer's; B-1 unscanned governing files are never parsed or attached; Q2 Attachment A is
the owner statement in certificate mode (no account number, no payment history); C-8
items 1, 3, 5, 8 and 12 need an answer, and item 2 states assessments only; B-6 a credit
is not counted twice; B-7 amendments follow the base documents in date order; B-8
Attachment A's heading; B-9 notice dates in the community's time zone; B-11 a draft is
"not the issued copy". Fictional data only."""

from __future__ import annotations

import datetime
import io
import re
from unittest import mock

import pytest
from django.core.files.uploadedfile import SimpleUploadedFile
from django.urls import reverse
from django.utils import timezone
from pypdf import PdfReader

from community import docread
from community import services as community
from community.models import CommunityProfile, Person
from community.tests.factories import days_ago, make_member
from core.policy import SYSTEM
from core.scoping import system_access
from core.workflow import WorkflowError
from documents import services as documents
from ledger import letters, resale, services
from ledger.models import ResaleRequest
from ledger.tests.test_resale_issue import (  # noqa: F401  (fixtures)
    _answer_all,
    _governing,
    _insurance,
    _issue,
    _pdf_file,
    _rules_before_0870,
    ready,
    w,
)

pytestmark = pytest.mark.django_db


def _text(data: bytes) -> str:
    pages = PdfReader(io.BytesIO(data)).pages
    return " ".join(" ".join(p.extract_text() or "" for p in pages).split())


def _charge(lot, cents, on, desc, kind="other_charge"):
    return services.post_charge(
        lot=lot, kind=kind, amount_cents=cents, description=desc, posted_on=on, actor=SYSTEM
    )


def _sell(lot, on):
    buyer = make_member()
    with system_access("t"):
        person = Person.objects.get(user=buyer)
    community.transfer_lot(lot, new_owners=[person], transfer_date=on, actor=SYSTEM)
    with system_access("t"):
        return Person.objects.get(user=buyer)


def _assessment_now():
    """This month's assessment, posted the way the portal posts it."""
    today = timezone.localdate()
    services.post_monthly_assessments(year=today.year, month=today.month, actor=SYSTEM)


@pytest.fixture
def owing(ready):
    """The sellers owe a fee (not an assessment) on their account."""
    _charge(ready["lot"], 12345, days_ago(40), "Gate repair share (test)")
    return ready


def _fresh(obj):
    with system_access("t"):
        return ResaleRequest.objects.get(pk=obj.pk)


# --- C-1: the sellers' account, pinned ---------------------------------------------------------


def test_the_request_pins_the_sellers_account(ready):
    from ledger.accounts import current_account_id

    obj = _fresh(ready["obj"])
    assert obj.account_id == current_account_id(ready["lot"].pk)


def test_after_the_transfer_the_buyers_data_never_appears(owing):
    ready = owing
    lot = ready["lot"]
    obj = _fresh(ready["obj"])
    buyer = _sell(lot, days_ago(2))
    _charge(lot, 7777, days_ago(1), "Buyer gate key (test)")
    text = _text(services.resale_certificate(obj))
    assert "Buyer gate key (test)" not in text and "$77.77" not in text
    assert buyer.display_name not in text
    # The sellers' own figures are still there (the fixture's charge on their account).
    assert "$123.45" in text
    # Issue is refused: a new owner asks for their own certificate.
    assert resale.CHANGED_HANDS in resale.issue_problems(obj, ready["treasurer"])
    with pytest.raises(WorkflowError, match="changed hands"):
        _issue(obj, ready["treasurer"])


# --- Q2: Attachment A in certificate mode -------------------------------------------------------


def test_attachment_a_is_the_statement_in_certificate_mode(owing):
    from ledger.accounts import current_account_id

    ready = owing
    lot = ready["lot"]
    with system_access("t"):
        from community.models import Account

        number = Account.objects.get(pk=current_account_id(lot.pk)).number
    services.record_payment(
        lot=lot, amount_cents=1000, received_on=days_ago(3), actor=ready["board"], reference="77"
    )
    text = _text(services.resale_certificate(_fresh(ready["obj"])))
    attachment = text.split("Attachment A: Account statement")[1].split("Attachment B")[0]
    assert "What this amount is made of" in attachment
    assert number not in attachment and "Account number" not in attachment
    assert "Account activity" not in attachment and "How to pay" not in attachment
    assert "Prepared for a resale certificate" in attachment
    # The owner's own statement keeps both.
    owner = _text(letters.statement_pdf(lot))
    assert number in owner and "Account activity" in owner
    with pytest.raises(ValueError):
        letters.statement_paragraphs(lot, mode="something else")


# --- C-8: explicit answers; item 2 assessments only ---------------------------------------------


@pytest.mark.parametrize("field_name", [f for f, _n, _w in resale.EXPLICIT_ITEMS])
def test_a_blank_explicit_item_refuses_issue(ready, field_name):
    profile = CommunityProfile.get()
    setattr(profile, field_name, "")
    profile.save()
    number = {f: n for f, n, _w in resale.EXPLICIT_ITEMS}[field_name]
    problems = resale.issue_problems(_fresh(ready["obj"]), ready["treasurer"])
    assert any(p.startswith(f"Item {number} (") for p in problems)
    assert "[not yet answered: item" in _text(services.resale_certificate(_fresh(ready["obj"])))


def test_none_typed_is_an_answer(ready):
    assert not any(
        p.startswith("Item ") and "Letters and certificates" in p
        for p in resale.issue_problems(_fresh(ready["obj"]), ready["treasurer"])
    )
    text = _text(services.resale_certificate(_fresh(ready["obj"])))
    assert (
        "first refusal or any other restraint on the free alienability of the Unit known to "
        "the Association unless otherwise stated here: None"
    ) in text


def test_item_2_states_assessments_and_other_amounts_separately(owing):
    ready = owing
    _assessment_now()
    text = _text(services.resale_certificate(_fresh(ready["obj"])))
    assert "currently due and payable from the selling unit owner: $45.00" in text
    assert "Additional information: other amounts currently due from the selling unit owner" in (
        text
    )
    assert "Gate repair share (test)" not in text.split("Additional information: other amounts")[0]
    assert re.search(r"Gate repair share \(test\) \$123\.45; total \$123\.45", text)


# --- B-6: the surplus credit is counted once -----------------------------------------------------


def test_a_surplus_credit_is_not_netted_against_unpaid(ready, monkeypatch):
    _assessment_now()
    monkeypatch.setattr(resale, "surplus_credit_cents", lambda lot, account=None: 3000)
    from ledger import allocation

    monkeypatch.setattr(allocation, "unapplied_credit", lambda *a, **k: 3000)
    f = resale.facts(_fresh(ready["obj"]))
    assert f.unpaid_cents == 4500  # gross: the credit is not subtracted
    assert f.surplus_cents == 3000 and f.other_credit_cents == 0


# --- B-1: unscanned governing files -------------------------------------------------------------


def test_an_unscanned_document_is_never_parsed_or_attached(ready, monkeypatch):
    real = documents.downloadable

    def not_bylaws(version):
        return real(version) and "bylaws" not in version.original_filename

    monkeypatch.setattr(documents, "downloadable", not_bylaws)
    with mock.patch("pypdf.PdfReader", wraps=PdfReader) as reader:
        data = services.resale_certificate(_fresh(ready["obj"]))
    parsed = [c.args[0].getvalue() for c in reader.call_args_list if c.args]
    assert not any(b"Bylaws (test)" in blob and b"Declaration" not in blob for blob in parsed)
    text = _text(data)
    assert "Bylaws, as amended through" in text and "[not yet cleared by the virus scan]" in text
    pages = [" ".join((p.extract_text() or "").split()) for p in PdfReader(io.BytesIO(data)).pages]
    assert not any(p.startswith("Bylaws (test) Fictional text") for p in pages)
    assert any(
        "has not passed its malware scan" in p
        for p in resale.issue_problems(_fresh(ready["obj"]), ready["treasurer"])
    )


# --- B-7: amendments in date order ---------------------------------------------------------------


def test_amendments_follow_the_base_documents_in_date_order(ready):
    board = ready["board"]
    for title, through in (
        ("Second amendment (test)", datetime.date(2025, 5, 1)),
        ("First amendment (test)", datetime.date(2023, 2, 1)),
    ):
        doc = documents.create_document(
            title=title,
            category="governing",
            visibility="owners",
            file=_pdf_file(f"{title[:5]}.pdf", title),
            actor=board,
        )
        docread.add_source("amendment", doc, actor=board)
        documents.set_governing_details(
            doc, amended_through=through, recording_reference="Instrument (test)", actor=board
        )
    text = _text(services.resale_certificate(_fresh(ready["obj"])))
    listed = text.split("Accompanying documents")[1]
    assert listed.index("Rules and Regulations") < listed.index("First amendment (test)")
    assert listed.index("First amendment (test)") < listed.index("Second amendment (test)")
    pages = [
        " ".join((p.extract_text() or "").split())
        for p in PdfReader(io.BytesIO(services.resale_certificate(_fresh(ready["obj"])))).pages
    ]
    assert pages[-2].startswith("First amendment (test)")
    assert pages[-1].startswith("Second amendment (test)")


# --- B-8, B-9 -------------------------------------------------------------------------------------


def test_attachment_a_always_has_its_heading(ready):
    text = _text(services.resale_certificate(_fresh(ready["obj"])))
    assert "Attachment A: Account statement" in text


def test_notice_dates_are_the_communitys_date(ready, settings):
    """B-9: a notice sent late in the evening reads as that local day."""
    from compliance.models import Violation

    # 04:30 UTC on Nov 4 is the evening of Nov 3 in the community's time zone.
    late = datetime.datetime(2026, 11, 4, 4, 30, tzinfo=datetime.UTC)
    with system_access("t"):
        Violation.objects.create(
            lot=ready["lot"],
            category="unapproved",
            description="Fictional (test)",
            reported_by=ready["board"],
            state="noticed",
            noticed_at=late,
        )
    text = _text(services.resale_certificate(_fresh(ready["obj"])))
    item10 = re.search(r" 10\. (.*?) 11\. ", text).group(1)
    assert "(notice of November 3, 2026)" in item10, item10


# --- B-11: a draft is not the issued copy ---------------------------------------------------------


def _verify(client, user, data: bytes) -> str:
    client.force_login(user)
    return client.post(
        reverse("signature_verify"),
        {"copy": SimpleUploadedFile("copy.pdf", data, content_type="application/pdf")},
    ).content.decode()


def test_verify_calls_a_draft_not_the_issued_copy(client, ready):
    draft = services.resale_certificate(_fresh(ready["obj"]))
    page = _verify(client, ready["board"], draft)
    assert 'data-testid="verify-resale-draft"' in page and "not the issued copy" in page
    _issue(_fresh(ready["obj"]), ready["treasurer"])
    page = _verify(client, ready["board"], draft)
    assert 'data-testid="verify-resale-draft"' in page
    assert 'data-testid="verify-resale-tampered"' not in page


def test_verify_tells_a_neighbor_nothing_about_a_made_up_title(client, ready):
    """0.108 review EXP-001: a PDF that only names a certificate in its title
    (lot-numbered, so easy to guess) tells someone who does not prepare
    certificates nothing about whether that home has a resale request; the
    exact issued file still reads Genuine for anyone."""
    from community.tests.factories import LotFactory, make_member

    draft = services.resale_certificate(_fresh(ready["obj"]))
    neighbor = make_member(lots=[LotFactory()])
    page = _verify(client, neighbor, draft)
    assert 'data-testid="verify-resale-draft"' not in page
    assert _fresh(ready["obj"]).number_label not in page
    _issue(_fresh(ready["obj"]), ready["treasurer"])
    from ledger.services import issued_certificate

    with issued_certificate(_fresh(ready["obj"])).file.open("rb") as fh:
        issued = fh.read()
    page = _verify(client, neighbor, issued)
    assert 'data-testid="verify-resale-genuine"' in page
    page = _verify(client, neighbor, issued + b"\n%%EOF\n")
    assert 'data-testid="verify-resale-tampered"' not in page
