"""The public Verify page (D-VERIFY-PUBLIC, owner card 2026-12-21): no
sign-in; a signed PDF or the code from its certificate page; only genuine or
no match with the title, signers and date; nothing stored; rate limited.
Fictional data only."""

from __future__ import annotations

import io

import pytest
from django.core.files.uploadedfile import SimpleUploadedFile
from django.urls import reverse
from pypdf import PdfReader

from audit.models import AuditEvent
from community.tests.factories import make_member
from core import features
from core.policy import SYSTEM
from documents import services as documents
from documents.models import SignedDocument
from documents.tests.test_esign import name_of, real_pdf, send, sign_via_page, signed_bytes

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def _at_high_security_level(high_security_level):
    """As test_esign.py: the High level's rules."""


@pytest.fixture
def board():
    return make_member(board=True)


@pytest.fixture
def signer1():
    return make_member(board=True)


@pytest.fixture
def library_doc(board):
    return documents.create_document(
        title="Code of conduct",
        category="policies",
        visibility="board",
        file=real_pdf(pages=2),
        actor=board,
    )


@pytest.fixture
def completed(client, board, signer1, library_doc):
    envelope = send(board, library_doc, [signer1])
    sign_via_page(client, signer1, envelope)
    client.logout()
    assert SignedDocument.objects.filter(envelope=envelope).exists()
    return envelope


def _upload(client, data: bytes):
    return client.post(
        reverse("public_verify"),
        {"copy": SimpleUploadedFile("copy.pdf", data, content_type="application/pdf")},
    )


def test_the_page_opens_without_signing_in(client):
    page = client.get(reverse("public_verify"))
    assert page.status_code == 200
    assert b'data-testid="verify-button"' in page.content
    assert b"Board Mode" not in page.content


def test_a_genuine_file_names_the_title_signers_and_date(client, completed, signer1):
    page = _upload(client, signed_bytes(completed))
    body = page.content.decode()
    assert 'data-testid="verify-genuine"' in body
    assert completed.title in body and name_of(signer1) in body
    event = AuditEvent.objects.filter(action="esign.verified").last()
    assert event.actor_id is None and event.metadata["outcome"] == "public_genuine"


def test_a_changed_file_or_the_unsigned_original_is_no_match(client, completed):
    changed = signed_bytes(completed) + b"\n%changed"
    page = _upload(client, changed)
    assert b'data-testid="verify-no-match"' in page.content
    assert completed.title.encode() not in page.content
    original = completed.version.file.open("rb").read()
    page = _upload(client, original)  # the original is not a signed document
    assert b'data-testid="verify-no-match"' in page.content
    assert completed.title.encode() not in page.content


def test_the_code_answers_for_a_completed_signing_only(
    client, completed, board, signer1, library_doc
):
    page = client.post(reverse("public_verify"), {"code": completed.ref.lower()})
    assert b'data-testid="verify-genuine"' in page.content
    assert completed.title.encode() in page.content
    bare = completed.ref.removeprefix("S-")
    page = client.post(reverse("public_verify"), {"code": bare})
    assert b'data-testid="verify-genuine"' in page.content
    open_one = send(board, library_doc, [signer1])  # not signed yet
    client.logout()
    page = client.post(reverse("public_verify"), {"code": open_one.ref})
    assert b'data-testid="verify-no-match"' in page.content
    assert open_one.title.encode() not in page.content
    page = client.post(reverse("public_verify"), {"code": "S-2222222222"})
    assert b'data-testid="verify-no-match"' in page.content


def test_the_code_of_an_executive_sessions_document_is_no_match(
    client, completed, library_doc, monkeypatch
):
    """Catch-up #466 (SEC-003): a code alone never tells its title and signers; the file does."""
    monkeypatch.setattr("documents.models.executive_session_document_ids", lambda: [library_doc.pk])
    page = client.post(reverse("public_verify"), {"code": completed.ref})
    assert b'data-testid="verify-no-match"' in page.content
    assert completed.title.encode() not in page.content
    data = signed_bytes(completed)
    assert b'data-testid="verify-genuine"' in _upload(client, data).content


def test_nothing_is_stored_and_no_file_is_returned(client, completed):
    before = SignedDocument.objects.count()
    page = _upload(client, signed_bytes(completed))
    assert SignedDocument.objects.count() == before
    assert page["Content-Type"].startswith("text/html")
    assert completed.original_sha256.encode() not in page.content


def test_checks_are_rate_limited_per_client(client):
    statuses = {
        client.post(reverse("public_verify"), {"code": "S-2222222222"}).status_code
        for _ in range(25)
    }
    assert 429 in statuses


def test_the_certificate_page_prints_the_address_and_code(completed, settings):
    data = signed_bytes(completed)
    reader = PdfReader(io.BytesIO(data))
    text = reader.pages[-1].extract_text() + reader.pages[-2].extract_text()
    assert "/verify and type the code" in " ".join(text.split()) and completed.ref in text


def test_the_switch_hides_it(client):
    features.set_feature("esign", False, actor=SYSTEM)
    assert client.get(reverse("public_verify")).status_code == 404


def test_an_oversized_upload_is_refused_before_it_is_read(client):
    # The declared size alone is refused (the site's size limit answers
    # first), so no body is read or stored.
    page = client.post(
        reverse("public_verify"),
        data=b"x",
        content_type="multipart/form-data; boundary=zz",
        CONTENT_LENGTH=str(200 * 1024 * 1024),
    )
    assert page.status_code == 413


def test_the_audit_keeps_no_address(client, completed):
    from audit.models import AuditEventNetwork

    _upload(client, signed_bytes(completed))
    event = AuditEvent.objects.filter(action="esign.verified").last()
    assert not AuditEventNetwork.objects.filter(event=event).exists()
