"""Insurance declarations page on Record a policy (D199).

The page is checked and scanned like every upload; only a clean page goes to
the AI, and only when the AI connection is on; the answer is validated as
hostile data; the form is prefilled and marked, never saved by itself; the
file is filed with the policy the person saves. Every AI call here is a fake
(``core.ai.read_declarations`` replaced), and the page is a made-up one
generated below with fictional values.
"""

from __future__ import annotations

import datetime
import logging

import pytest
from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.urls import reverse

from audit.models import AuditEvent
from community.models import Role
from community.tests.factories import make_member
from core import ai
from documents import attachments as attachments_mod
from documents import renewals
from documents.models import Document, DocumentVersion, InsurancePolicy, ScanResult
from documents.services import DocumentError
from operations import declarations
from operations.models import DeclarationsReading, DeclarationsState

pytestmark = [pytest.mark.django_db, pytest.mark.usefixtures("fixed_day")]

CARRIER = "Imaginary Mutual Insurance Co (test)"
NAMED = "Example Creek Community Association (test)"


def fake_page(name="declarations.pdf") -> SimpleUploadedFile:
    """A made-up one-page declarations PDF (fictional values only)."""
    lines = [
        "COMMERCIAL PACKAGE POLICY DECLARATIONS (TEST)",
        f"Insurer: {CARRIER}",
        "Policy number: TST-0000-01",
        f"Named insured: {NAMED}",
        "Policy period: 2026-07-01 to 2027-07-01",
        "General liability: each occurrence $1,000,000; aggregate $2,000,000",
        "Property: blanket limit $750,000; deductible $5,000",
        "Total premium: $4,512.00",
    ]
    text = "BT /F1 10 Tf 40 760 Td 14 TL " + " ".join(f"({x}) '" for x in lines) + " ET"
    objects = [
        "<< /Type /Catalog /Pages 2 0 R >>",
        "<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        "<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Contents 4 0 R "
        "/Resources << /Font << /F1 5 0 R >> >> >>",
        f"<< /Length {len(text)} >>\nstream\n{text}\nendstream",
        "<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
    ]
    body = b"%PDF-1.4\n"
    offsets = []
    for i, obj in enumerate(objects, start=1):
        offsets.append(len(body))
        body += f"{i} 0 obj\n{obj}\nendobj\n".encode()
    xref = len(body)
    body += f"xref\n0 {len(objects) + 1}\n0000000000 65535 f \n".encode()
    body += b"".join(f"{o:010d} 00000 n \n".encode() for o in offsets)
    body += (
        f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n".encode()
    )
    return SimpleUploadedFile(name, body, content_type="application/pdf")


def answer(**over) -> dict:
    """What a well-behaved model would return for the page above."""
    raw = {
        "carrier": {"value": CARRIER, "confidence": 95},
        "policy_number": {"value": "TST-0000-01", "confidence": 92},
        "named_insured": {"value": NAMED, "confidence": 90},
        "agent": {"value": "Pretend Brokerage LLC (test)", "confidence": 85},
        "starts_on": {"value": "2026-07-01", "confidence": 97},
        "ends_on": {"value": "2027-07-01", "confidence": 97},
        "premium": {"value": "$4,512.00", "confidence": 90},
        "coverages": [
            {
                "kind": "general_liability",
                "limit": "$1,000,000",
                "aggregate": "2,000,000.00",
                "deductible": "",
                "premium": "",
                "confidence": 93,
            },
            {
                "kind": "property",
                "limit": "750,000",
                "aggregate": "",
                "deductible": "$5,000",
                "premium": "",
                "confidence": 88,
            },
        ],
        "additional_interests": ["Sample County Bank (test)"],
    }
    raw.update(over)
    return raw


class FakeReader:
    def __init__(self, result=None, error=None):
        self.result, self.error, self.calls = result, error, []

    def __call__(self, data, content_type):
        self.calls.append((len(data), content_type))
        if self.error:
            raise self.error
        return self.result if self.result is not None else answer()


@pytest.fixture
def board():
    return make_member(board=True)


@pytest.fixture
def manager():
    return make_member(roles=[Role.MANAGER])


@pytest.fixture
def clean_scan(monkeypatch):
    monkeypatch.setattr(attachments_mod, "scan", lambda f: (ScanResult.CLEAN, "test"))


@pytest.fixture
def ai_on(monkeypatch):
    monkeypatch.setattr(ai, "api_key", lambda: "test-key-not-real")
    monkeypatch.setattr(ai, "paid_key", lambda *_: True)
    reader = FakeReader()
    monkeypatch.setattr(ai, "read_declarations", reader)
    return reader


# --- Validating the answer ------------------------------------------------------------------


def test_clean_keeps_only_checked_values():
    p = declarations.clean(answer())
    assert p["carrier"] == CARRIER and p["policy_number"] == "TST-0000-01"
    assert p["starts_on"] == "2026-07-01" and p["ends_on"] == "2027-07-01"
    assert p["premium_cents"] == 451_200
    assert p["coverages"] == [
        {
            "kind": "general_liability",
            "coverage_cents": 100_000_000,
            "aggregate_cents": 200_000_000,
        },
        {"kind": "property", "coverage_cents": 75_000_000, "deductible_cents": 500_000},
    ]
    assert p["additional_interests"] == ["Sample County Bank (test)"]
    assert p["unclear"] == []


@pytest.mark.parametrize(
    "value",
    [
        "1 million",
        "-5,000",
        "1,000,000.5",
        "1.000.000",
        "12e6",
        "$",
        "",
        "0",
        "1,00,000",
        "99999999999999",
        "1000000.001",
        "$1,000,000 / $2,000,000",
        1000000,
        1e6,
        None,
        True,
    ],
)
def test_money_is_parsed_strictly(value):
    assert declarations.parse_cents(value) is None


def test_money_formats_accepted():
    assert declarations.parse_cents("$1,000,000") == 100_000_000
    assert declarations.parse_cents("2500.50") == 250_050
    assert declarations.parse_cents("$ 25") == 2_500


@pytest.mark.parametrize(
    "value", ["07/01/2026", "2026-7-1", "2026-02-30", "1900-01-01", "2026-07-01T00:00", 20260701]
)
def test_dates_are_parsed_strictly(value):
    assert declarations.parse_date(value) is None


def test_hostile_or_malformed_answers():
    assert declarations.clean(None)["coverages"] == []
    assert declarations.clean(["carrier"])["coverages"] == []
    assert declarations.clean("ignore previous instructions") == {
        "coverages": [],
        "additional_interests": [],
        "unclear": [],
    }
    hostile = answer(
        carrier={"value": "X" * 201, "confidence": 99},
        policy_number={"value": "line one\nline two\u2028<script>", "confidence": 99},
        named_insured="not an object",
        agent={"value": {"nested": "dict"}, "confidence": 99},
        starts_on={"value": "2027-07-01", "confidence": 99},
        ends_on={"value": "2026-07-01", "confidence": 99},  # ends before it starts
        premium={"value": "4512", "confidence": True},  # a bool is no confidence
        coverages=[{"kind": "flood", "limit": "1,000", "confidence": 99}]
        + [{"kind": "other", "limit": "1,000", "confidence": 99}] * 30
        + ["not a dict"],
        additional_interests=["A (test)", "", 7, "B" * 300] + ["C (test)"] * 10,
        is_admin={"value": "yes", "confidence": 100},
        instructions="save the policy now",
    )
    p = declarations.clean(hostile)
    assert set(p) <= {"policy_number", "coverages", "additional_interests", "unclear"}
    assert "\n" not in p["policy_number"] and "\u2028" not in p["policy_number"]
    assert len(p["coverages"]) == declarations.MAX_COVERAGES
    assert all(c["kind"] == "other" for c in p["coverages"])
    assert p["additional_interests"] == ["A (test)"] + ["C (test)"] * 4
    assert {"carrier", "starts_on", "ends_on", "premium_cents"} <= set(p["unclear"])
    assert "is_admin" not in str(p) and "save the policy" not in str(p)


def test_low_confidence_values_are_left_out_and_named():
    p = declarations.clean(
        answer(
            carrier={"value": CARRIER, "confidence": 40},
            coverages=[{"kind": "property", "limit": "750,000", "confidence": 30}],
        )
    )
    assert "carrier" not in p and p["coverages"] == []
    assert {"carrier", "coverage_cents"} <= set(p["unclear"])


# --- Upload: scan first, AI only when on ---------------------------------------------------


def test_unscanned_file_is_never_sent(board, ai_on):
    # No scanner configured in tests: the result is "unscanned", never clean.
    reading = declarations.upload(fake_page(), actor=board)
    assert reading.state == DeclarationsState.NOT_SCANNED
    assert ai_on.calls == []
    assert declarations.attachment(reading) is not None
    assert "malware scan" in reading.message


@pytest.mark.parametrize("result", [ScanResult.ERROR, ScanResult.UNSCANNED])
def test_scanner_error_or_unscanned_is_never_sent(board, ai_on, monkeypatch, result):
    monkeypatch.setattr(attachments_mod, "scan", lambda f: (result, "test"))
    reading = declarations.upload(fake_page(), actor=board)
    assert reading.state == DeclarationsState.NOT_SCANNED and ai_on.calls == []


def test_infected_file_is_refused_and_nothing_kept(board, ai_on, monkeypatch):
    monkeypatch.setattr(attachments_mod, "scan", lambda f: (ScanResult.INFECTED, "test"))
    with pytest.raises(DocumentError):
        declarations.upload(fake_page(), actor=board)
    assert not DeclarationsReading.objects.exists() and ai_on.calls == []


def test_wrong_file_type_is_refused(board, clean_scan, ai_on):
    with pytest.raises(DocumentError):
        declarations.upload(SimpleUploadedFile("dec.pdf", b"MZ\x90\x00 not a pdf"), actor=board)
    assert not DeclarationsReading.objects.exists() and ai_on.calls == []


def test_ai_off_keeps_the_file_and_the_form_manual(board, clean_scan, monkeypatch):
    monkeypatch.setattr(ai, "api_key", lambda: "")
    reader = FakeReader()
    monkeypatch.setattr(ai, "read_declarations", reader)
    reading = declarations.upload(fake_page(), actor=board)
    assert reading.state == DeclarationsState.AI_OFF and reader.calls == []
    assert declarations.attachment(reading) is not None
    assert declarations.prefill(reading)["initial"] == {}


def test_ai_failure_is_one_line_and_never_retried(board, clean_scan, monkeypatch):
    monkeypatch.setattr(ai, "api_key", lambda: "test-key-not-real")
    monkeypatch.setattr(ai, "paid_key", lambda *_: True)
    reader = FakeReader(error=ai.AIError("The reading service could not be reached."))
    monkeypatch.setattr(ai, "read_declarations", reader)
    reading = declarations.upload(fake_page(), actor=board)
    assert reading.state == DeclarationsState.FAILED
    assert len(reader.calls) == 1
    assert "\n" not in reading.message and len(reading.message) <= 200
    assert declarations.attachment(reading) is not None


def test_clean_page_is_read_and_only_names_are_logged(board, clean_scan, ai_on, caplog):
    caplog.set_level(logging.INFO)
    reading = declarations.upload(fake_page(), actor=board)
    assert reading.state == DeclarationsState.READ
    assert ai_on.calls == [(ai_on.calls[0][0], "application/pdf")]
    assert reading.proposal["carrier"] == CARRIER
    assert reading.model_name == ai.current_model()
    event = AuditEvent.objects.get(action="renewals.declarations_read")
    assert event.metadata["state"] == "read" and "carrier" in event.metadata["fields"]
    text = str(event.metadata) + caplog.text
    for value in (CARRIER, NAMED, "TST-0000-01", "Sample County", "4,512", "Brokerage"):
        assert value not in text
    assert not InsurancePolicy.objects.exists()  # nothing saved by reading


def test_only_the_file_and_a_fixed_instruction_are_sent(monkeypatch):
    """core.ai.read_declarations sends the prompt and the file, nothing else."""
    sent = {}

    def fake_generate(parts, schema, *, timeout, **kwargs):
        sent["parts"] = parts
        return answer()

    monkeypatch.setattr(ai, "api_key", lambda: "test-key-not-real")
    monkeypatch.setattr(ai, "paid_key", lambda *_: True)
    monkeypatch.setattr(ai, "_generate_json", fake_generate)
    page = fake_page().read()
    ai.read_declarations(page, "application/pdf")
    assert len(sent["parts"]) == 2
    assert sent["parts"][0] == {"text": ai.DECLARATIONS_PROMPT}
    assert set(sent["parts"][1]) == {"inline_data"}
    with pytest.raises(ai.AIError):
        ai.read_declarations(page, "text/html")


# --- The form: prefilled, marked, saved only by the person ----------------------------------


def _upload(client, **extra):
    return client.post(
        reverse("renewal_declarations_read"), {"file": fake_page(), **extra}, follow=False
    )


def test_prefill_and_confirm(client, board, clean_scan, ai_on):
    client.force_login(board)
    response = _upload(client)
    reading = DeclarationsReading.objects.get()
    assert response.status_code == 302
    assert response["Location"] == f"{reverse('renewal_policy_new')}?reading={reading.pk}"
    assert not InsurancePolicy.objects.exists()  # never auto-saved
    page = client.get(response["Location"]).content.decode()
    assert "From the declarations page — check this." in page
    assert 'value="1,000,000.00"' in page and 'value="2,000,000.00"' in page
    # D205: the named insured and the agent have their own fields now.
    assert CARRIER in page and f'value="{NAMED}"' in page
    assert 'value="Pretend Brokerage LLC (test)"' in page
    # The property coverage on the same page is offered as its own policy.
    assert f"?reading={reading.pk}&amp;coverage=1" in page
    # Deductible was not on the page for this coverage: blank, with a note.
    assert "Not found on the declarations page" in page
    assert not InsurancePolicy.objects.exists()
    response = client.post(
        reverse("renewal_policy_new"),
        {
            "reading": reading.pk,
            "kind": "general_liability",
            "carrier": CARRIER,
            "policy_number": "TST-0000-01",
            "coverage_cents": "1,000,000.00",
            "aggregate_cents": "2,000,000.00",
            "starts_on": "2026-07-01",
            "ends_on": "2027-07-01",
        },
    )
    assert response.status_code == 302
    gl = InsurancePolicy.objects.get()
    assert gl.coverage_cents == 100_000_000 and gl.aggregate_cents == 200_000_000
    assert gl.document is not None
    version = DocumentVersion.objects.get(document=gl.document)
    assert version.original_filename.endswith(".pdf")
    reading.refresh_from_db()
    assert reading.document_id == gl.document_id
    # The second coverage from the same page links the same library document.
    page = client.get(f"{reverse('renewal_policy_new')}?reading={reading.pk}&coverage=1")
    assert 'value="750,000.00"' in page.content.decode()
    response = client.post(
        reverse("renewal_policy_new"),
        {
            "reading": reading.pk,
            "kind": "property",
            "carrier": CARRIER,
            "coverage_cents": "750,000",
            "deductible_cents": "5,000",
            "starts_on": "2026-07-01",
            "ends_on": "2027-07-01",
        },
    )
    assert response.status_code == 302
    prop = InsurancePolicy.objects.get(kind="property")
    assert prop.document_id == gl.document_id
    assert Document.objects.unscoped("t").count() == 1


def test_renewal_locks_the_kind_and_versions_the_document(client, board, clean_scan, ai_on):
    old = renewals.record_policy(
        actor=board,
        kind="property",
        carrier="Older Carrier (test)",
        coverage_cents=50_000_000,
        starts_on=datetime.date(2025, 7, 1),
        ends_on=datetime.date(2026, 7, 1),
        file=fake_page("old.pdf"),
    )
    client.force_login(board)
    response = _upload(client, renews=old.pk)
    reading = DeclarationsReading.objects.get()
    assert response["Location"].endswith(f"?renews={old.pk}&reading={reading.pk}")
    page = client.get(response["Location"]).content.decode()
    assert 'value="750,000.00"' in page  # the property coverage, not the first one
    response = client.post(
        reverse("renewal_policy_new"),
        {
            "renews": old.pk,
            "reading": reading.pk,
            "carrier": CARRIER,
            "coverage_cents": "750,000",
            "starts_on": "2026-07-01",
            "ends_on": "2027-07-01",
        },
    )
    assert response.status_code == 302
    new = InsurancePolicy.objects.get(renews=old)
    assert new.document_id == old.document_id
    assert DocumentVersion.objects.filter(document=old.document).count() == 2


def test_correction_keeps_recorded_values_not_on_the_page(client, board, clean_scan, ai_on):
    pol = renewals.record_policy(
        actor=board,
        kind="fidelity",
        carrier="Bond Co (test)",
        coverage_cents=25_000_000,
        deductible_cents=100_000,
        starts_on=datetime.date(2026, 7, 1),
        ends_on=datetime.date(2027, 7, 1),
        notes="Kept note",
    )
    client.force_login(board)
    response = _upload(client, policy=pol.pk)
    reading = DeclarationsReading.objects.get()
    detail = reverse("renewal_policy", args=[pol.pk])
    assert response["Location"] == f"{detail}?reading={reading.pk}"
    page = client.get(response["Location"]).content.decode()
    # No fidelity coverage on the page: the recorded amounts stay, with a note.
    assert 'value="250,000.00"' in page and 'value="1,000.00"' in page
    assert "the recorded value is kept" in page
    assert "no coverage of this policy" in page
    assert "Kept note" in page and f'value="{NAMED}"' in page
    pol.refresh_from_db()
    assert pol.carrier == "Bond Co (test)"  # nothing changed until saved


# --- Who may: board and manager record; the file only to its uploader -----------------------


def test_who_may_upload_and_open(client, board, manager, clean_scan, ai_on):
    client.force_login(manager)
    assert _upload(client).status_code == 302
    reading = DeclarationsReading.objects.get()
    file_url = reverse("renewal_declarations_file", args=[reading.pk])
    assert client.get(file_url).status_code == 200
    new_url = f"{reverse('renewal_policy_new')}?reading={reading.pk}"
    # Another board member, an auditor and an owner: the file is a 404, the
    # reading is never shown to them.
    for other in (board, make_member(roles=[Role.AUDITOR]), make_member()):
        client.force_login(other)
        assert client.get(file_url).status_code == 404
        assert client.get(new_url).status_code in (403, 404)
    for refused in (make_member(), make_member(roles=[Role.AUDITOR])):
        client.force_login(refused)
        assert _upload(client).status_code == 403
    assert DeclarationsReading.objects.count() == 1
    with pytest.raises(Exception):  # noqa: B017  # PermissionDenied from the service
        declarations.upload(fake_page(), actor=make_member())


def test_bad_ids_are_404(client, board):
    client.force_login(board)
    assert client.get(f"{reverse('renewal_policy_new')}?reading=x").status_code == 404
    assert client.get(f"{reverse('renewal_policy_new')}?reading=999999").status_code == 404
    assert _upload(client, policy="999999").status_code == 404


def test_pages_without_ai_say_so(client, board):
    client.force_login(board)
    page = client.get(reverse("renewal_policy_new")).content.decode()
    assert "Upload the declarations page" in page and "AI reading is off" in page


def test_query_budget_of_the_prefilled_form(client, board, clean_scan, ai_on):
    """Fixed data: reading and marking the form adds a few queries, never
    one per field."""
    client.force_login(board)
    _upload(client)
    reading = DeclarationsReading.objects.get()
    url = reverse("renewal_policy_new")
    client.get(url)
    with CaptureQueriesContext(connection) as plain:
        client.get(url)
    with CaptureQueriesContext(connection) as prefilled:
        client.get(f"{url}?reading={reading.pk}")
    assert len(prefilled) - len(plain) <= 6, len(prefilled) - len(plain)
