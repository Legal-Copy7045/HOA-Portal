"""The complete resale certificate and its issue (0.89.0, owner 2026-12-09, D192).

Items 1 to 17 of 68 Pa.C.S. § 5407(a) in the statute's order (compared with
docs/reference/pa-68-5407.txt); every community-wide answer is a cited
governing rule with no default, and Issue is refused, naming it, until it is
given; item 9 from Renewals; the Declaration, Bylaws and Rules accompany the
certificate; the issuer is the signatory (name, capacity, authority), the
PDF is sealed when a seal is set up and Verify recognizes it; the seller
never issues their own. Fictional data only, no network."""

from __future__ import annotations

import datetime
import io
import re
import socket
import time
from pathlib import Path

import pytest
from django.conf import settings
from django.core.files.uploadedfile import SimpleUploadedFile
from django.urls import reverse
from django.utils import timezone
from pypdf import PdfReader

from audit.models import AuditEvent
from community import docread
from community import services as community
from community.models import CommunityProfile, Office, Person, Role
from community.tests.factories import LotFactory, days_ago, make_member
from core import pdf
from core.policy import SYSTEM
from core.scoping import system_access
from core.workflow import WorkflowError
from documents import esign_seal
from documents import services as documents
from documents.renewal_models import InsurancePolicy, PolicyKind
from ledger import letters, resale, services
from ledger.models import ResaleRequest

pytestmark = pytest.mark.django_db

LEGAL = "Oak Creek Farms Homeowners Association (test)"
ANSWERS = {
    "resale.cert.voting": "neither",
    "resale.cert.master": "no",
    "resale.cert.timeshare": "none",
    "resale.cert.merger": "not_retained",
    "resale.cert.officer_authority": "Bylaws Article V, Section 3 (test)",
    "resale.cert.management_agreement_date": "2025-01-15",
}


@pytest.fixture(autouse=True)
def _rules_before_0870(monkeypatch):
    from core.tests.approval_before import before_0870

    before_0870(monkeypatch, "keys.service_change")


@pytest.fixture(autouse=True)
def _at_high_security_level(high_security_level):
    """The seal fixture below follows the High level's two-person rule."""


@pytest.fixture
def no_network(monkeypatch):
    def refuse(*args, **kwargs):
        raise AssertionError("network access attempted")

    monkeypatch.setattr(socket, "create_connection", refuse)
    monkeypatch.setattr(socket.socket, "connect", refuse)
    monkeypatch.setattr(socket, "getaddrinfo", refuse)


def _pdf_file(name: str, text: str) -> SimpleUploadedFile:
    data = pdf.render([("heading", text), ("normal", "Fictional text for the tests.")], title=text)
    return SimpleUploadedFile(name, data, content_type="application/pdf")


def _person(user):
    with system_access("test"):
        return Person.objects.get(user=user)


def _answer_all(board, skip=()):
    # Item 5's figure (Letters and certificates, before the books start).
    profile = CommunityProfile.get()
    profile.resale_reserves_cents = 2_500_000
    # C-8: items 1 and 12 answered explicitly ("None" is an answer).
    for field_name, _n, _w in resale.EXPLICIT_ITEMS:
        if not (getattr(profile, field_name) or "").strip():
            setattr(profile, field_name, "None")
    profile.save()
    for key, value in ANSWERS.items():
        if key not in skip:
            community.set_rule(
                key=key, value=value, citation="Declaration §1.1 (test)", actor=board
            )


def _insurance(board):
    today = timezone.localdate()
    return InsurancePolicy.objects.create(
        kind=PolicyKind.GENERAL_LIABILITY,
        carrier="Example Mutual Insurance (test)",
        coverage_cents=100_000_000,
        aggregate_cents=200_000_000,
        starts_on=today - datetime.timedelta(days=100),
        ends_on=today + datetime.timedelta(days=265),
        recorded_by=board,
    )


def _governing(board, kinds=("declaration", "bylaws", "rules"), details=True, visibility="owners"):
    titles = {
        "declaration": "Declaration (test)",
        "bylaws": "Bylaws (test)",
        "rules": "Rules and Regulations (test)",
    }
    for kind in kinds:
        doc = documents.create_document(
            title=titles[kind],
            category="governing",
            visibility=visibility,
            file=_pdf_file(f"{kind}.pdf", titles[kind]),
            actor=board,
        )
        docread.add_source(kind, doc, actor=board)
        if details:
            documents.set_governing_details(
                doc,
                amended_through=datetime.date(2024, 6, 1),
                recording_reference=f"Instrument No. 2005-00012{len(kind)} (test)",
                actor=board,
            )


@pytest.fixture
def w():
    board = make_member(board=True)
    community.set_rule(
        key="dues.monthly_cents", value="4500", citation="Declaration §7.2 (test)", actor=board
    )
    profile = CommunityProfile.get()
    profile.legal_name = LEGAL
    profile.save()
    lot = LotFactory()
    owner = make_member(lots=[lot])
    treasurer = make_member(board=True)
    with system_access("test: office"):
        from community.models import OfficeHolding

        OfficeHolding.objects.create(
            person=_person(treasurer), office=Office.TREASURER, start_date=days_ago(120)
        )
    return {"board": board, "lot": lot, "owner": owner, "treasurer": treasurer}


@pytest.fixture
def ready(w):
    """Every answer given, a policy in force and the three documents listed."""
    _answer_all(w["board"])
    _insurance(w["board"])
    _governing(w["board"])
    obj = services.request_resale(lot=w["lot"], requester_name="Pat Buyer (test)", actor=w["owner"])
    _answer_certificate(obj, w["treasurer"])
    return {**w, "obj": obj}


def _answer_certificate(obj, who, **changes):
    """Item 11 for the home and the certificate's own answers (D-NEEDS)."""
    from ledger.demo_resale import CERT_ANSWERS

    services.save_disclosures(
        obj, "", actor=who, unit_answer="none_known", answers={**CERT_ANSWERS, **changes}
    )
    obj.refresh_from_db()


def _text(data: bytes) -> str:
    return " ".join(
        " ".join(p.extract_text() or "" for p in PdfReader(io.BytesIO(data)).pages).split()
    )


def _pages(data: bytes) -> list[str]:
    return [" ".join((p.extract_text() or "").split()) for p in PdfReader(io.BytesIO(data)).pages]


def _certificate_pages(data: bytes) -> list[str]:
    pages = _pages(data)
    end = next(i for i, t in enumerate(pages) if "Attachment A:" in t or "Attachment A to" in t)
    return pages[:end]


def _issue(obj, user, request=None):
    with resale.issuing(request):
        return services.RESALE.apply(obj, "issue", actor=user, request=request)


def _stored(obj) -> bytes:
    stored = services.issued_certificate(obj)
    with stored.file.open("rb") as fh:
        return fh.read()


# --- The statute's items, in its order ----------------------------------------------------


def _statute_items() -> dict[int, str]:
    text = (Path(settings.BASE_DIR) / "docs/reference/pa-68-5407.txt").read_text()
    return {int(n): body for n, body in re.findall(r"^\((\d+)\) (.+)$", text, flags=re.M)}


def test_every_statutory_item_has_its_numbered_item_in_the_certificate(ready):
    statute = _statute_items()
    assert sorted(statute) == list(range(1, 18))
    assert [n for n, _phrase in letters.RESALE_ITEMS] == list(range(1, 18))
    text = _text(services.resale_certificate(ready["obj"]))
    found = [int(n) for n in re.findall(r"(?:^| )(\d{1,2})\. (?=[A-Z])", text)]
    for n, phrase in letters.RESALE_ITEMS:
        assert phrase.lower() in statute[n].lower(), (n, phrase)
        item = re.search(rf"(?:^| ){n}\. (.*?)(?= {n + 1}\. [A-Z]|$)", text)
        assert item and phrase.lower() in item.group(1).lower(), (n, phrase)
    assert found[:17] == list(range(1, 18))


def test_item_wording_follows_the_official_text(ready):
    text = _text(services.resale_certificate(ready["obj"]))
    assert "limited common elements" in text and "limited common facilities" not in text
    assert "violations of applicable governmental requirements" in text
    assert "hazardous conditions pursuant to section 5402(a)(27)" in text
    assert "No units may be owned in time-share estates" in text
    assert (
        "maximum number of time-share estates that may be created in the planned community is "
        "not applicable"
    ) in text
    assert "The Declaration provides for neither cumulative voting nor class voting" in text
    # The Declaration, Bylaws and Rules accompany it: not a numbered item.
    assert "Accompanying documents (68 Pa.C.S. § 5407(a)):" in text
    assert "13. A copy of the Declaration" not in text
    # The old reliance note is gone; the notice to the purchaser is there.
    assert "before it is relied upon" not in text
    assert "A purchaser is not liable for any unpaid assessment or fee greater than" in text
    assert "It is not a payoff statement." in text


def test_timeshare_with_units_reads_as_one_sentence(ready):
    board = ready["board"]
    community.set_rule(
        key="resale.cert.timeshare", value="some", citation="Decl. §2 (t)", actor=board
    )
    community.set_rule(
        key="resale.cert.timeshare_units",
        value="Lots 1 to 4 (test)",
        citation="Decl. §2 (t)",
        actor=board,
    )
    community.set_rule(
        key="resale.cert.timeshare_max", value="8", citation="Decl. §2 (t)", actor=board
    )
    text = _text(services.resale_certificate(ready["obj"]))
    assert (
        "The following units may be owned in time-share estates: Lots 1 to 4 (test), and the "
        "maximum number of time-share estates that may be created in the planned community is 8."
    ) in text


# --- Issue is refused until every answer is given -------------------------------------------


@pytest.mark.parametrize(
    "key",
    sorted(
        k
        for k in ANSWERS
        if k.startswith("resale.cert.")
        and k not in ("resale.cert.officer_authority", "resale.cert.management_agreement_date")
    ),
)
def test_an_unanswered_item_refuses_issue_and_names_it(w, key):
    _answer_all(w["board"], skip=(key,))
    _insurance(w["board"])
    _governing(w["board"])
    obj = services.request_resale(lot=w["lot"], requester_name="Pat (test)", actor=w["owner"])
    _answer_certificate(obj, w["treasurer"])
    obj.refresh_from_db()
    label = resale._label(key)
    assert any(label in p for p in resale.issue_problems(obj, w["treasurer"]))
    with pytest.raises(WorkflowError, match=re.escape(label)):
        _issue(obj, w["treasurer"])
    obj.refresh_from_db()
    assert obj.state != "issued"
    # The draft never prints a silent "None" for it.
    assert "[not yet answered" in _text(services.resale_certificate(obj))


def test_a_stated_answer_needs_its_details(ready):
    _answer_certificate(ready["obj"], ready["treasurer"], hazardous_answer="stated")
    assert any(
        p.startswith("Item 11 (hazardous conditions") and "describe what is known" in p
        for p in resale.issue_problems(ready["obj"], ready["treasurer"])
    )


def test_item_11_for_the_home_must_be_answered(w):
    _answer_all(w["board"])
    _insurance(w["board"])
    _governing(w["board"])
    obj = services.request_resale(lot=w["lot"], requester_name="Pat (test)", actor=w["owner"])
    assert resale.UNIT_ANSWER in resale.issue_problems(obj, w["treasurer"])
    with pytest.raises(WorkflowError):
        _issue(obj, w["treasurer"])


def test_no_insurance_policy_needs_an_explicit_answer(w):
    _answer_all(w["board"])
    _governing(w["board"])
    obj = services.request_resale(lot=w["lot"], requester_name="Pat (test)", actor=w["owner"])
    _answer_certificate(obj, w["treasurer"])
    obj.refresh_from_db()
    assert resale.RENEWALS_FIRST in resale.issue_problems(obj, w["treasurer"])
    # "None" is a valid answer when it is true, but only an explicit one.
    community.set_rule(
        key="resale.cert.no_insurance", value="none", citation="Board (test)", actor=w["board"]
    )
    assert resale.RENEWALS_FIRST not in resale.issue_problems(obj, w["treasurer"])
    text = _text(services.resale_certificate(obj))
    assert (
        "9. Insurance coverage provided for the benefit of unit owners: The Association maintains "
        "no insurance for the benefit of unit owners."
    ) in text


def test_no_reserve_figure_refuses_issue(ready):
    profile = CommunityProfile.get()
    profile.resale_reserves_cents = None
    profile.save()
    assert resale.RESERVE_FIRST in resale.issue_problems(ready["obj"], ready["treasurer"])
    assert "[not yet answered: no reserve balance is recorded]" in _text(
        services.resale_certificate(ready["obj"])
    )


def test_item_9_describes_the_policy_from_renewals(ready):
    text = _text(services.resale_certificate(ready["obj"]))
    assert (
        "9. Insurance coverage provided for the benefit of unit owners: General liability with "
        "Example Mutual Insurance (test), $1,000,000.00 per occurrence, $2,000,000.00 aggregate"
    ) in text
    assert "Attachment D: Insurance coverage" in text


@pytest.mark.parametrize("missing", ["declaration", "bylaws", "rules"])
def test_a_missing_governing_document_refuses_issue_naming_it(w, missing):
    _answer_all(w["board"])
    _insurance(w["board"])
    _governing(w["board"], kinds=[k for k in ("declaration", "bylaws", "rules") if k != missing])
    obj = services.request_resale(lot=w["lot"], requester_name="Pat (test)", actor=w["owner"])
    _answer_certificate(obj, w["treasurer"])
    obj.refresh_from_db()
    name = dict(resale.ACCOMPANYING)[missing].split(" (")[0]
    assert any(name in p and "not listed" in p for p in resale.issue_problems(obj, w["treasurer"]))


def test_a_board_only_governing_document_refuses_issue_and_never_rides_along(w):
    """Aikido #9 (owner 2026-12-16: block): a Declaration listed while still
    "Board only" stops Issue, and the certificate never carries its pages."""
    _answer_all(w["board"])
    _insurance(w["board"])
    _governing(w["board"], visibility="board")
    obj = services.request_resale(lot=w["lot"], requester_name="Pat (test)", actor=w["owner"])
    _answer_certificate(obj, w["treasurer"])
    obj.refresh_from_db()
    problems = [str(p) for p in resale.issue_problems(obj, w["treasurer"])]
    assert sum("shared with the board only" in p for p in problems) == 3
    cert = services.resale_certificate(obj)
    assert resale._append_documents(cert) == cert  # nothing board-only appended


def test_a_governing_document_without_its_amendment_date_refuses_issue(w):
    _answer_all(w["board"])
    _insurance(w["board"])
    _governing(w["board"], details=False)
    obj = services.request_resale(lot=w["lot"], requester_name="Pat (test)", actor=w["owner"])
    _answer_certificate(obj, w["treasurer"])
    obj.refresh_from_db()
    problems = resale.issue_problems(obj, w["treasurer"])
    assert sum("amended through" in p and "recording reference" in p for p in problems) == 3
    assert "[not yet answered: amended through]" in _text(services.resale_certificate(obj))


def test_accompanying_documents_list_amendment_date_and_recording(ready):
    text = _text(services.resale_certificate(ready["obj"]))
    assert (
        "Declaration (other than the plats and plans), as amended through June 1, 2024, "
        "recorded at Instrument No. 2005-000121"
    ) in text


def test_the_document_page_sets_amended_through_and_recording(client, w):
    from documents.models import Document

    _governing(w["board"], kinds=["bylaws"], details=False)
    with system_access("test"):
        doc = Document.objects.get(title="Bylaws (test)")
    client.force_login(w["board"])
    page = client.get(reverse("document_detail", args=[doc.pk])).content.decode()
    assert 'data-testid="governing-details"' in page
    client.post(
        reverse("document_set_date", args=[doc.pk]),
        {
            "section": "governing",
            "amended_through": "2025-03-01",
            "recording_reference": "Instrument No. 2005-000999 (test)",
        },
    )
    with system_access("test"):
        doc.refresh_from_db()
    assert doc.amended_through == datetime.date(2025, 3, 1)
    assert doc.recording_reference == "Instrument No. 2005-000999 (test)"
    # An owner cannot set them.
    client.force_login(w["owner"])
    response = client.post(
        reverse("document_set_date", args=[doc.pk]),
        {"section": "governing", "amended_through": "2020-01-01", "recording_reference": "x"},
    )
    assert response.status_code in (403, 404)
    with system_access("test"):
        doc.refresh_from_db()
    assert doc.amended_through == datetime.date(2025, 3, 1)


def test_the_manager_needs_the_management_agreement_date(ready):
    community_manager = make_member(roles=[Role.MANAGER])
    who = resale.signatory(community_manager)
    assert who.authority == (
        "Community manager under the management agreement dated January 15, 2025"
    )
    assert who.capacity == f"Community manager, {LEGAL}" and not who.problem


def test_without_the_agreement_date_the_manager_cannot_issue(w):
    _answer_all(w["board"], skip=("resale.cert.management_agreement_date",))
    community_manager = make_member(roles=[Role.MANAGER])
    assert "management agreement" in resale.signatory(community_manager).problem


# --- The issuer signs (D192) -------------------------------------------------------------------


def test_issue_fills_the_signature_block_with_name_capacity_and_authority(ready, no_network):
    _issue(ready["obj"], ready["treasurer"])
    with system_access("test"):
        obj = ResaleRequest.objects.get(pk=ready["obj"].pk)
    name = _person(ready["treasurer"]).display_name
    assert obj.state == "issued" and obj.issuer_name == name
    assert obj.issuer_capacity == f"Treasurer, {LEGAL}"
    assert obj.issuer_authority.startswith("Treasurer, elected ")
    assert obj.issuer_authority.endswith("under Bylaws Article V, Section 3 (test)")
    data = _stored(obj)
    text = _text(data)
    assert f"Issued on behalf of {LEGAL} by: {name}, Treasurer, {LEGAL}." in text
    assert "Authority: Treasurer, elected " in text and "Signed electronically on " in text
    assert obj.issued_sha256 == resale.sha256(data)
    # No seal set up: issued unsealed, with the ink line as the fallback.
    assert not obj.sealed and "This file is not sealed" in text
    # Audit: ids and the capacity kind only, never a name.
    event = AuditEvent.objects.filter(action="resale.certificate_signed").latest("id")
    assert event.metadata["resale_id"] == obj.pk and event.metadata["capacity_kind"] == "office"
    assert name not in str(event.metadata)


def test_the_seller_cannot_issue_their_own(ready):
    """Own matters (D65): a board member selling their home never issues it."""
    seller = ready["treasurer"]
    community.record_ownership(
        person=_person(seller), lot=ready["lot"], start_date=days_ago(30), actor=SYSTEM
    )
    with pytest.raises(WorkflowError):
        _issue(ready["obj"], seller)
    with system_access("test"):
        assert ResaleRequest.objects.get(pk=ready["obj"].pk).state != "issued"


@pytest.fixture
def seal_on(w):
    from core import credentials

    admin = make_member(roles=[Role.SYSADMIN])
    change = esign_seal.save_certificate(admin, esign_seal.make_self_signed(), source="self_signed")
    if change.approvals_needed:
        credentials.decide(w["board"], change, "approve")
    credentials.forget()
    return esign_seal.configured()


def _verify(client, user, data: bytes) -> str:
    client.force_login(user)
    return client.post(
        reverse("signature_verify"),
        {"copy": SimpleUploadedFile("copy.pdf", data, content_type="application/pdf")},
    ).content.decode()


def test_sealed_certificate_validates_and_verify_detects_tampering(
    client, ready, seal_on, no_network
):
    from core import credentials

    _issue(ready["obj"], ready["treasurer"])
    with system_access("test"):
        obj = ResaleRequest.objects.get(pk=ready["obj"].pk)
    data = _stored(obj)
    assert obj.sealed and obj.seal_certificate_sha256 == seal_on.sha256
    status = esign_seal.validate(data, trust_pem=credentials.get(esign_seal.CERT_NAME))
    assert status.present and status.intact and status.unchanged
    assert f"seal certificate fingerprint {seal_on.sha256[:16]}" in _text(data)
    page = _verify(client, ready["board"], data)
    assert 'data-testid="verify-resale-genuine"' in page and "digital seal is intact" in page
    tampered = data + b"\n%%EOF\n"
    page = _verify(client, ready["board"], tampered)
    assert 'data-testid="verify-resale-tampered"' in page and "added to the end" in page


def test_a_phone_code_session_never_issues(ready, rf, monkeypatch):
    import accounts.new_methods as nm

    request = rf.post("/")
    request.user = ready["treasurer"]
    request.session = {}
    monkeypatch.setattr(nm, "phone_session", lambda req, user: True)
    with pytest.raises(WorkflowError, match="phone code"):
        _issue(ready["obj"], ready["treasurer"], request=request)


def test_a_fresh_authenticator_check_is_recorded_as_the_method(client, ready):
    user = ready["treasurer"]
    client.force_login(user)
    session = client.session
    session["account_authentication_methods"] = [
        {"method": "mfa", "type": "totp", "at": time.time(), "reauthenticated": True}
    ]
    session.save()
    response = client.post(reverse("resale_action", args=[ready["obj"].pk, "issue"]))
    assert response.status_code == 302
    with system_access("test"):
        obj = ResaleRequest.objects.get(pk=ready["obj"].pk)
    assert obj.state == "issued" and obj.issued_method == "authenticator"


# --- Attachments and layout -------------------------------------------------------------------


def test_attachments_are_lettered_and_documents_appended(ready):
    data = services.resale_certificate(ready["obj"])
    text = _text(data)
    for title in (
        "Attachment A to the resale certificate",
        "Attachment B: Cash position by fund",
        "Attachment D: Insurance coverage",
        "Attachment E: Accompanying documents",
    ):
        assert title in text, title
    assert (
        "Balance sheet and income and expense statement" not in text.split("Attachment B:")[1][:80]
    )
    # The three documents' own pages follow Attachment E.
    for title in ("Declaration (test)", "Bylaws (test)", "Rules and Regulations (test)"):
        assert title in _pages(data)[-3] + _pages(data)[-2] + _pages(data)[-1]


def test_special_assessments_are_disclosed_as_additional_information(ready, monkeypatch):
    monkeypatch.setattr(
        resale,
        "special_assessment_schedule",
        lambda lot, account=None: [
            {
                "title": "Pool repair (test)",
                "share_cents": 60000,
                "installments": [
                    {
                        "number": 1,
                        "due_on": datetime.date(2026, 11, 1),
                        "cents": 10000,
                        "billed": True,
                        "open_cents": 10000,
                    },
                    {
                        "number": 2,
                        "due_on": datetime.date(2027, 1, 1),
                        "cents": 50000,
                        "billed": False,
                        "open_cents": None,
                    },
                ],
            }
        ],
    )
    text = _text(services.resale_certificate(ready["obj"]))
    assert "Additional information: special assessments" in text
    assert "Pool repair (test): the Unit's share $600.00 in 2 installment(s)" in text
    assert "not yet billed 1 ($500.00), due Jan 1, 2027" in text


def _items_whole(pages: list[str]) -> list[int]:
    """The numbered items (1 to 17) whose text is split across two pages."""
    text = " ".join(pages)
    split = []
    for n in range(1, 18):
        found = re.search(
            rf"(?:^| )({n}\. .*?)(?= {n + 1}\. [A-Z]| Additional information| Accompanying|$)", text
        )
        assert found, n
        body = re.sub(r" Page \d+ of \d+.*?$", "", found.group(1))
        if not any(body[:200] in p and body[-60:] in p for p in pages):
            split.append(n)
    return split


def test_the_certificate_flows_cleanly(ready):
    """Owner 2026-12-09: no page limit; the house body size; every item and
    the signature block whole on one page; "Page x of n"; no near-empty page."""
    pages = _certificate_pages(services.resale_certificate(ready["obj"]))
    assert len(pages) >= 2
    for i, page in enumerate(pages, 1):
        assert f"Page {i} of {len(pages)}" in page
    assert _items_whole(pages) == []
    block = ["Requested by: Pat Buyer (test) on", "Draft for review: not issued."]
    assert all(b in pages[-1] for b in block)
    assert all(len(p) > 400 for p in pages[:-1]), [len(p) for p in pages]
    assert pdf.FORM_SIZE == pdf.SIZE


def test_requested_date_and_item_4_by_year(ready):
    from ledger.books import periods

    text = _text(services.resale_certificate(ready["obj"]))
    day = timezone.localdate()
    assert f"Requested by: Pat Buyer (test) on {day:%B} {day.day}, {day.year}" in text
    fy = periods.fiscal_year_of(day)
    assert (
        f"fiscal year {fy}: None; fiscal year {fy + 1}: None; fiscal year {fy + 2}: None"
    ) in text


def test_surplus_credits_are_only_surplus_distributions(ready, monkeypatch):
    """Item 2 states § 5313 surplus credits (always, "None" when none); any
    other credit is on Attachment A, not item 2."""
    from ledger import allocation

    monkeypatch.setattr(allocation, "unapplied_credit", lambda *a, **k: 5000)
    text = _text(services.resale_certificate(ready["obj"]))
    assert "pursuant to section 5313: None." in text
    assert "Account credit (not a surplus fund credit): $50.00." in text
    monkeypatch.setattr(resale, "surplus_credit_cents", lambda lot, account=None: 3000)
    text = _text(services.resale_certificate(ready["obj"]))
    assert "pursuant to section 5313: $30.00." in text
    assert "Account credit (not a surplus fund credit): $20.00." in text


def test_item_10_is_alterations_only(ready):
    from compliance.models import Violation

    with system_access("test"):
        for category in ("unapproved", "trash"):
            Violation.objects.create(
                lot=ready["lot"],
                category=category,
                description="Fictional (test)",
                reported_by=ready["board"],
                state="noticed",
                noticed_at=timezone.now(),
            )
    text = _text(services.resale_certificate(ready["obj"]))
    item10 = re.search(r" 10\. (.*?) 11\. ", text).group(1)
    assert "Unapproved architectural change" in item10 and "Trash" not in item10
    assert "Additional information: other notices and reported matters on file" in text
    assert "Trash and recycling (notice of" in text.split("reported matters on file")[1]


def test_who_may_download_is_unchanged(client, ready):
    url = reverse("resale_pdf", args=[ready["obj"].pk])
    client.force_login(ready["board"])
    assert client.get(url).status_code == 200
    client.force_login(make_member(lots=[LotFactory()]))
    assert client.get(url).status_code == 404
    client.force_login(ready["owner"])
    assert client.get(url).status_code == 404


def test_the_page_lists_what_issue_needs(client, w):
    obj = services.request_resale(lot=w["lot"], requester_name="Pat (test)", actor=w["owner"])
    client.force_login(w["treasurer"])
    page = client.get(reverse("resale_detail", args=[obj.pk])).content.decode()
    assert 'data-testid="resale-issue-needs"' in page
    assert "Item 9 needs the insurance: add the policy under Renewals" in page


def _landscape_pdf(name: str, text: str) -> SimpleUploadedFile:
    """A governing document whose second page is a wide (landscape) plat."""
    from pypdf import PdfWriter

    portrait = pdf.render([("heading", text)], title=text)
    writer = PdfWriter()
    writer.append(PdfReader(io.BytesIO(portrait)))
    writer.add_blank_page(width=792, height=612)
    out = io.BytesIO()
    writer.write(out)
    return SimpleUploadedFile(name, out.getvalue(), content_type="application/pdf")


def test_a_landscape_page_in_a_document_is_turned_onto_a_letter_sheet(ready, monkeypatch):
    """0.106.0 (owner 2026-12-13): PostGrid refused the certificate for a page
    11 inches wide among 8.5 x 11 pages. Every page is letter portrait."""
    from core import pdf_pages

    doc = documents.create_document(
        title="Site plan (test)",
        category="governing",
        visibility="owners",
        file=_landscape_pdf("plan.pdf", "Site plan (test)"),
        actor=ready["board"],
    )
    monkeypatch.setattr(
        resale,
        "governing_documents",
        lambda: [("Site plan", doc, None)],
    )
    monkeypatch.setattr(resale, "_cleared", lambda d: True)
    data = services.resale_certificate(ready["obj"])
    assert (792.0, 612.0) not in pdf_pages.sizes(data)
    assert pdf_pages.is_uniform_letter(data)


def test_verify_reads_the_lot_numbered_title_however_the_pdf_writes_it():
    """0.108: a certificate's PDF title names "<lot>-<NN>"; the PDF writes the
    hyphen as an octal escape, and Verify reads both spellings."""
    from documents.esign import RESALE_TITLE as compiled

    for title in (b"/Title (Resale certificate 117\\05502)", b"Resale certificate 117-02"):
        found = compiled.search(title)
        assert found.group(2) == b"117" and found.group(3) == b"02"
    found = compiled.search(b"Resale certificate draft 45)")
    assert found.group(1) and found.group(2) == b"45" and found.group(3) is None
