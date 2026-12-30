"""The Verify page's answers, the certificate's second page, the Signing Details
sheet and how often a document was checked (D-VERIFY-REDESIGN, owner 2026-12-29).
Fictional data only."""

from __future__ import annotations

import datetime
import io

import pytest
from django.core.files.uploadedfile import SimpleUploadedFile
from django.urls import reverse
from pypdf import PdfReader

from audit.models import AuditEvent
from documents import esign, signing_sheet
from documents import public_verify as pv
from documents.models import SignedDocument
from documents.tests.test_esign import _check, name_of, real_pdf, signed_bytes
from documents.tests.test_public_verify import (  # noqa: F401
    _at_high_security_level,
    board,
    completed,
    library_doc,
    signer1,
)

pytestmark = pytest.mark.django_db


def _post(client, data: bytes | None = None, code: str = "") -> str:
    fields = {"code": code}
    if data is not None:
        fields["copy"] = SimpleUploadedFile("copy.pdf", data, content_type="application/pdf")
    return client.post(reverse("public_verify"), fields).content.decode()


def _text(data: bytes) -> list[str]:
    return [" ".join(p.extract_text().split()) for p in PdfReader(io.BytesIO(data)).pages]


def test_a_code_alone_never_says_the_copy_is_genuine(client, completed):  # noqa: F811
    page = _post(client, code=completed.ref)
    assert "We found this document" in page and "Your copy is genuine" not in page
    assert "Check your copy" in page
    # The code goes along with the file, in the form and never in an address.
    assert f'<input type="hidden" name="code" value="{completed.ref}">' in page
    assert f"?code={completed.ref}" not in page and f"/{completed.ref}" not in page


def test_the_right_file_is_genuine_and_needs_no_other_step(client, completed):  # noqa: F811
    page = _post(client, signed_bytes(completed), completed.ref)
    assert "Your copy is genuine" in page and "Check your copy" not in page
    signed = SignedDocument.objects.get(envelope=completed)
    assert f"{signed.pages} pages" in page and "Signed by" in page
    assert 'data-testid="verify-certificate"' in page


def test_a_changed_copy_still_shows_what_the_code_shows(client, completed, signer1):  # noqa: F811
    page = _post(client, signed_bytes(completed) + b"\n%changed", completed.ref)
    assert 'data-testid="verify-mismatch"' in page and "Your copy does not match" in page
    assert completed.title in page and name_of(signer1) in page
    assert "Your copy is genuine" not in page and 'data-testid="verify-genuine"' not in page
    assert 'data-testid="verify-certificate"' not in page
    event = AuditEvent.objects.filter(action="esign.verified").latest("pk")
    assert event.metadata["outcome"] == pv.MISMATCH and event.actor_id is None


def test_another_genuine_file_answers_for_itself(client, completed):  # noqa: F811
    page = _post(client, signed_bytes(completed), "S-2222222222")
    assert "Your copy is genuine" in page and completed.ref in page
    assert "not the one with the code S-2222222222" in page
    assert "not the one with" not in _post(client, signed_bytes(completed), completed.ref.lower())


def test_an_executive_sessions_code_adds_nothing_to_a_wrong_file(
    client,
    completed,  # noqa: F811
    library_doc,  # noqa: F811
    monkeypatch,
):
    monkeypatch.setattr("documents.models.executive_session_document_ids", lambda: [library_doc.pk])
    wrong = real_pdf(pages=1).read()
    coded, unknown = _post(client, wrong, completed.ref), _post(client, wrong, "S-2222222222")
    for page in (coded, unknown):
        assert 'data-testid="verify-no-match"' in page and "verify-mismatch" not in page
        assert completed.title not in page
    assert coded.replace(completed.ref, "S-2222222222").count("answer-") == unknown.count("answer-")


def test_an_unknown_code_stays_in_the_box(client):
    page = _post(client, code="s-2222222222")
    assert "No document has that code" in page and 'value="S-2222222222"' in page
    assert "Check again" in page


def test_the_page_has_no_sign_in_button(client):
    page = client.get(reverse("public_verify")).content.decode()
    main = page.split('id="main"', 1)[1]
    assert f'href="{reverse("account_login")}"' not in main


def test_the_certificate_has_a_page_of_signing_details(client, completed, signer1):  # noqa: F811
    response = client.post(reverse("public_certificate"), {"code": completed.ref})
    first, second = _text(response.content)
    event = esign.state(completed).slots[0].signature
    clock = signing_sheet.dp.clock(event.at)
    assert "Certificate of Authenticity" in first and "signing details on page 2" in first
    assert clock not in first and clock in second
    for words in ("Signing Details", name_of(signer1), "This document", "Agreed", "1 of 1"):
        assert words in second
    assert "15 U.S.C. § 7001" in second and "73 P.S. § 2260.101" in second
    # What only the board and the signers see stays out.
    for private in (
        signer1.email,
        completed.original_sha256[:12],
        "Sent for signing",
        "Passkey",
        "Signed-in session",
    ):
        assert private not in first + second


def _sheet(rows, **over) -> list[str]:
    from django.utils import timezone

    now = timezone.now()
    facts = signing_sheet.Facts(
        ref="S-2222222222",
        title="Letter about snow removal",
        completed=now,
        pages=1,
        asked=len(rows),
        sent="Morgan Lane on Dec 28, 2026",
        order="any order",
        file="Library version 1 (letter.pdf)",
        fingerprint="4f" * 32,
        consent=[("1", "I agree to sign electronically.")],
        rows=[
            signing_sheet.Row(n, "Director", now, "Passkey", same, shown="abcdef123456")
            for n, same in rows
        ],
    )
    for row, wording in zip(facts.rows, over.pop("wordings", []), strict=False):
        row.wording = wording
    for key, value in over.items():
        setattr(facts, key, value)
    return _text(signing_sheet.make(facts))


@pytest.mark.django_db
def test_the_sheet_prints_long_names_and_titles_whole():
    name = "Bartholomew Montgomery-Featherstonehaugh the Third of Hillcrest"
    title = "Resolution about the upkeep of the basins and street lights " * 3 + "END"
    text = " ".join(_sheet([(name, True)], title=title))
    assert text.count(name) == 2  # under Signer, and as the typed signature
    assert "END" in text and "..." not in text


def test_the_sheet_cuts_no_name_of_one_long_word():
    name = "Montgomery-Featherstonehaugh-Worthington-Cholmondeley-Bartholomew"
    text = " ".join(_sheet([(name, True)])).replace(" ", "")
    assert text.count(name) == 2 and "..." not in text


def test_the_sheet_goes_on_over_pages_and_names_everyone():
    pages = _sheet([(f"Casey Brooks {n}", True) for n in range(25)])
    assert len(pages) >= 2 and "continued" in pages[1]
    assert all(f"Casey Brooks {n} " in " ".join(pages) for n in range(25))


def test_the_sheet_says_so_when_somebody_was_shown_another_file():
    text = " ".join(_sheet([("Casey Brooks", True), ("Riley Chen", False)]))
    assert "DIFFERS" in text and "were shown the same document" not in text


def test_the_sheet_keeps_each_wording_and_what_a_signer_was_shown():
    text = " ".join(
        _sheet(
            [("Casey Brooks", True), ("Riley Chen", False)],
            consent=[("2026-11-29", "First words."), ("2026-12-21", "Later words.")],
            wordings=["2026-11-29", "2026-12-21"],
        )
    )
    assert "Wording 2026-11-29 (Casey Brooks): “First words.”" in text
    assert "Wording 2026-12-21 (Riley Chen): “Later words.”" in text
    assert "(abcdef123456...)" in text


def test_the_sheet_cuts_no_long_word_and_no_association_name(monkeypatch):
    file = "minutes_" * 30 + "end.pdf"
    house = "The Hillcrest and Lakeview Planned Community Homeowners Association " * 2 + "Inc."
    monkeypatch.setattr("core.pdf.house_lines", lambda: (house, []))
    text = " ".join(_sheet([("Casey Brooks", True)], file=file))
    assert file in text.replace(" ", "") and "Inc." in text and "..." not in text


def test_a_private_documents_sheet_asks_for_the_file_not_the_code():
    text = " ".join(_sheet([("Casey Brooks", True)], by_code=False))
    assert "type the code" not in text and "add this PDF" in text


def test_both_page_counts_show_when_a_shorter_copy_was_made(
    client,
    completed,  # noqa: F811
    monkeypatch,
):
    monkeypatch.setattr(pv, "_pages", lambda signed: 2)
    page = _post(client, code=completed.ref)
    assert "2 pages (3 with its Signing Details sheet)" in page
    response = client.post(reverse("public_certificate"), {"code": completed.ref})
    assert (
        "An earlier copy, with a Signing Details sheet at its end, has 3 pages."
        in _text(response.content)[1]
    )


def test_a_shorter_copy_nobody_can_download_is_not_counted_on(completed, monkeypatch):  # noqa: F811
    from types import SimpleNamespace

    signed = SignedDocument.objects.get(envelope=completed)
    short = SimpleNamespace(pages=2, version=signed.version)
    monkeypatch.setattr(esign, "short_copy", lambda s: short)
    assert pv._pages(signed) == 2
    monkeypatch.setattr("documents.services.downloadable", lambda version: False)
    assert pv._pages(signed) == signed.pages == 3


def test_checks_before_everyone_signed_are_not_counted(client, completed, board):  # noqa: F811
    from audit.services import record_event

    signed = SignedDocument.objects.get(envelope=completed)
    record_event(
        "esign.verified",
        actor=board,
        target=completed,
        metadata={"outcome": "by_id", "envelope_id": completed.pk},
        occurred_at=signed.created_at - datetime.timedelta(minutes=1),
    )
    assert pv.checks_of(signed).total == 0


def test_the_signing_says_how_often_it_was_checked(client, completed, board, signer1):  # noqa: F811
    client.force_login(board)
    url = reverse("signature_detail", args=[completed.pk])
    assert "Not checked on Verify yet." in client.get(url).content.decode()
    client.logout()
    _post(client, code=completed.ref)
    _post(client, signed_bytes(completed), completed.ref)
    _post(client, signed_bytes(completed) + b"\n%changed", completed.ref)
    client.post(reverse("public_certificate"), {"code": completed.ref})
    _check(client, signer1, signed_bytes(completed))
    with completed.version.file.open("rb") as fh:
        _check(client, signer1, fh.read())  # the unsigned file is of no one signing
    signed = SignedDocument.objects.get(envelope=completed)
    checks = pv.checks_of(signed)
    assert (checks.outside, checks.inside, checks.mismatches) == (2, 1, 1)
    assert checks.total == 4 and checks.certificates == 1
    client.force_login(board)
    page = " ".join(client.get(url).content.decode().split())
    assert "Checked on Verify <strong>4 times</strong>" in page
    assert "2 without signing in, 1 signed in, 1 copy that did not match" in page
    assert "Certificate downloaded 1 time." in page


def test_a_certificate_added_as_the_document_is_told_apart(client, completed):  # noqa: F811
    certificate = client.post(reverse("public_certificate"), {"code": completed.ref}).content
    assert "not this certificate" in " ".join(_text(certificate))
    assert "not its certificate" in _post(client, certificate, completed.ref)
    assert "add the signed PDF it is about" in _post(client, certificate)


def test_the_public_page_never_says_how_often_a_document_was_checked(client, completed):  # noqa: F811
    _post(client, code=completed.ref)
    page = _post(client, code=completed.ref)
    assert "Checked on Verify" not in page and "times" not in page
