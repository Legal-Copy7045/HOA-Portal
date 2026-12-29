"""A signed board letter on its own page and the certificate from Verify
(D-ONE-SHEET, owner 2026-12-23: "get away from a whole second page getting
potentially mailed out"). Fictional data only."""

from __future__ import annotations

import io

import pytest
from django.urls import reverse
from pypdf import PdfReader

from audit.models import AuditEvent
from comms import postgrid, print_mail
from comms.models import ProviderPiece
from community.models import Role
from community.tests.factories import LotFactory, make_member
from core import features
from core.policy import SYSTEM
from documents import board_letters as bl
from documents import esign, esign_pdf, letter_sheet, verify_certificate
from documents.models import SignerSlot
from documents.tests.test_board_letters import (  # noqa: F401
    _at_high_security_level,
    agreed_letter,
    board,
    board2,
    fake_postgrid,
    sign_all,
    signed,
    write,
)
from documents.tests.test_esign import name_of, person_of, signed_bytes
from operations import services as ops

pytestmark = pytest.mark.django_db


def _text(data: bytes) -> list[str]:
    return [p.extract_text() for p in PdfReader(io.BytesIO(data)).pages]


@pytest.fixture
def envelope(client, board, board2):  # noqa: F811
    letter = agreed_letter(board, board2)
    env = bl.send_for_signing(letter, actor=board)
    sign_all(client, env, [board, board2])
    client.logout()
    return env


def test_the_signed_letter_is_one_page_that_says_who_signed_and_how_to_check(
    envelope,
    board,  # noqa: F811
):
    pages = _text(signed_bytes(envelope))
    assert len(pages) == 1
    at = letter_sheet.signed_at(esign.state(envelope).slots[0].signature.at)
    assert pages[0].count("Digitally signed") == 2 and at in pages[0]
    flat = " ".join(pages[0].split())
    assert "To check this letter is genuine, visit" in flat and envelope.ref in flat
    assert "fingerprint" not in flat and envelope.original_sha256[:12] not in flat


def test_a_copy_of_the_letter_is_still_checked_page_by_page(envelope):
    seen = esign_pdf.inspect(signed_bytes(envelope))
    assert seen.refs == {envelope.ref}
    assert seen.footers == [(envelope.ref, 1, 1, envelope.original_sha256[:12])]


def test_page_numbers_in_the_letters_own_words_are_not_its_page(client, board, board2):  # noqa: F811
    words = "As shown on Page 7 of 9 of the plan."
    letter = write(board, [board2], body=words)
    bl.agree(letter, actor=board2, version_number=1)
    env = bl.send_for_signing(letter, actor=board)
    sign_all(client, env, [board2])
    assert [f[1:3] for f in esign_pdf.inspect(signed_bytes(env)).footers] == [(1, 1)]


def test_a_letter_of_two_pages_is_checked_page_by_page(client, board, board2):  # noqa: F811
    letter = write(board, [board2], body="\n\n".join(["The board writes again. " * 20] * 9))
    bl.agree(letter, actor=board2, version_number=1)
    env = bl.send_for_signing(letter, actor=board)
    sign_all(client, env, [board2])
    assert [f[1:3] for f in esign_pdf.inspect(signed_bytes(env)).footers] == [(1, 2), (2, 2)]


def test_a_letter_saved_again_is_not_said_to_be_another_document(envelope, board):  # noqa: F811
    from pypdf import PdfWriter

    writer = PdfWriter()
    for page in PdfReader(io.BytesIO(signed_bytes(envelope))).pages:
        writer.add_page(page)
    out = io.BytesIO()
    writer.write(out)
    found = esign.verify_copy(out.getvalue(), actor=board)
    assert found.outcome == "tampered"
    assert any("printed or saved again" in x for x in found.differences)
    assert not any("not the fingerprint" in x for x in found.differences)


def test_a_signer_the_letter_does_not_name_keeps_the_certificate_page(
    client,
    board,  # noqa: F811
    board2,  # noqa: F811
):
    other = make_member(board=True)
    letter = agreed_letter(board, board2, signers=[board2])
    env = bl.send_for_signing(letter, actor=board)
    slot = SignerSlot.objects.unscoped("test").get(envelope=env)
    esign.replace_signer(slot, actor=board, person=person_of(other), reason="Away")
    sign_all(client, env, [other])
    pages = _text(signed_bytes(env))
    assert len(pages) == 2 and name_of(other) in pages[1]
    assert "Digitally signed" not in pages[0]


def _sent(fake) -> list[str]:
    return [c["data"].decode("latin-1") for c in fake.letters()]


def _field(body: str, name: str) -> str:
    return body.split(f'name="{name}"', 1)[1].split("\r\n\r\n", 1)[1].split("\r\n", 1)[0]


def test_postgrid_prints_the_addresses_on_the_letter_itself(
    board,  # noqa: F811
    signed,  # noqa: F811
    fake_postgrid,  # noqa: F811
):
    ops.save_category(code="5350", name="Postage and printing", actor=board)
    bl.mail_by_service(signed, actor=board, mail_class=bl.CERTIFIED)
    bodies = _sent(fake_postgrid)
    assert [_field(b, "addressPlacement") for b in bodies] == ["top_first_page"] * 2


def test_a_letter_signed_in_the_earlier_layout_keeps_postgrids_address_page(
    board,  # noqa: F811
    signed,  # noqa: F811
    fake_postgrid,  # noqa: F811
    monkeypatch,
):
    monkeypatch.setattr(letter_sheet, "laid_out", lambda envelope: False)
    bl.mail_by_service(signed, actor=board, mail_class=bl.CERTIFIED)
    assert _field(_sent(fake_postgrid)[0], "addressPlacement") == "insert_blank_page"


def test_a_letter_that_cannot_be_prepared_was_never_with_postgrid(
    board,  # noqa: F811
    signed,  # noqa: F811
    fake_postgrid,  # noqa: F811
    monkeypatch,
):
    def broken(data):
        raise ValueError("unreadable")

    monkeypatch.setattr("core.pdf_pages.clear_address_zone", broken)
    with pytest.raises(bl.LetterError, match="could not be prepared"):
        bl.mail_by_service(signed, actor=board, mail_class=bl.CERTIFIED)
    assert not fake_postgrid.calls and bl.state(signed).unanswered is None


def test_a_letter_on_its_own_page_costs_no_address_page():
    regular = ProviderPiece.REGULAR
    with_page = print_mail.price(2, regular, receipt=False)
    own = print_mail.price(2, regular, receipt=False, address_page=False)
    assert own == print_mail.price(1, regular, receipt=False) < with_page


def test_the_letters_page_says_how_long_it_is(client, board, board2):  # noqa: F811
    letter = agreed_letter(board, board2)
    client.force_login(board)
    page = client.get(reverse("board_letter", args=[letter.pk])).content.decode()
    assert 'data-testid="letter-pages">1 page<' in page
    env = bl.send_for_signing(letter, actor=board)
    sign_all(client, env, [board, board2])
    client.force_login(board)
    page = client.get(reverse("board_letter", args=[letter.pk])).content.decode()
    assert "The signed copy is 1 page." in " ".join(page.split())


def test_the_signing_record_is_for_the_board_and_the_signers(client, envelope, board):  # noqa: F811
    url = reverse("signature_record", args=[envelope.pk])
    client.force_login(board)
    response = client.get(url)
    assert response["Content-Type"] == "application/pdf"
    text = " ".join(" ".join(_text(response.content)).split())
    assert envelope.original_sha256[:12] in text.replace(" ", "")
    assert "Signing Details" in text and "the signed PDF (not this sheet)" in text
    assert "This file is" not in text  # the record itself is not sealed
    event = AuditEvent.objects.filter(action="esign.document_opened").order_by("pk").last()
    assert event.metadata["which"] == "record"
    for who in (make_member(lots=[LotFactory()]), make_member(roles=[Role.MANAGER])):
        client.force_login(who)
        assert client.get(url).status_code == 404


def _certificate(client, code):
    return client.post(reverse("public_certificate"), {"code": code})


def test_verify_offers_a_certificate_without_the_recipient(client, envelope, board):  # noqa: F811
    page = client.post(reverse("public_verify"), {"code": envelope.ref})
    assert b'data-testid="verify-certificate"' in page.content
    response = _certificate(client, envelope.ref.lower())
    assert response["Content-Type"] == "application/pdf"
    assert "attachment" in response["Content-Disposition"]
    text = " ".join(" ".join(_text(response.content)).split())
    for words in ("Certificate of Authenticity", name_of(board), envelope.ref):
        assert words in text
    assert "Lakeview Property Services" not in text  # who it was sent to is not public
    assert envelope.original_sha256[:12] not in text
    event = AuditEvent.objects.filter(action="esign.verified").order_by("pk").last()
    assert event.actor_id is None and event.metadata["outcome"] == "public_certificate"


def test_no_certificate_for_an_unknown_or_unfinished_or_private_signing(
    client,
    board,  # noqa: F811
    board2,  # noqa: F811
    envelope,
    monkeypatch,
):
    unfinished = bl.send_for_signing(agreed_letter(board, board2), actor=board)
    client.logout()
    monkeypatch.setattr(
        "documents.models.executive_session_document_ids", lambda: [envelope.document_id]
    )
    for code in ("S-2222222222", "", "x" * 500, unfinished.ref, envelope.ref):
        response = _certificate(client, code)
        assert b'data-testid="verify-no-match"' in response.content, code
        assert envelope.title.encode() not in response.content


def test_the_certificate_is_a_limited_post_behind_the_feature_switch(client, envelope):
    assert client.get(reverse("public_certificate")).status_code == 405
    statuses = [_certificate(client, "S-2222222222").status_code for _ in range(25)]
    assert statuses[-1] == 429
    features.set_feature("esign", False, actor=SYSTEM)
    assert _certificate(client, envelope.ref).status_code == 404


def test_the_certificate_address_never_reads_a_file(client, envelope):
    from django.core.files.uploadedfile import SimpleUploadedFile

    big = SimpleUploadedFile("copy.pdf", b"%PDF" + b"0" * (2 * 1024 * 1024))
    response = client.post(
        reverse("public_certificate"), {"code": envelope.ref, "copy": big}, follow=False
    )
    assert response["Content-Type"].startswith("text/html")
    # Whatever it answers, the form for another check goes to the Verify page.
    assert f'action="{reverse("public_verify")}"' in response.content.decode()
    client.handler.enforce_csrf_checks = True
    assert _certificate(client, envelope.ref).status_code == 403


def test_a_copy_full_of_blank_lines_is_read_at_once():
    import time

    text = "\n" * 200_000 + "x enter code S-2222222222"
    began = time.monotonic()
    assert esign_pdf.PAGE_RE.findall(text) == []
    assert time.monotonic() - began < 2
    assert esign_pdf.PAGE_RE.findall("a\n  Page 2 of 3 \nTo check this letter") == [("2", "3")]


def test_a_certificate_with_many_long_names_stays_readable():
    from django.utils import timezone

    now = timezone.now()
    signers = [
        (f"Alexandria Montgomery-Hillcrest {n}", "President", now, True, True) for n in range(19)
    ]
    data = verify_certificate.make(
        title="A long title " * 30, ref="S-2222222222", signers=signers, completed=now, pages=2
    )
    pages = _text(data)
    assert len(pages) == 6  # three certificate pages, then their signing details
    for half in (pages[:3], pages[3:]):
        assert all(f"Hillcrest {n}" in " ".join(half) for n in range(19))


def test_the_sent_copy_is_the_signed_letter_with_the_addresses_covered(
    board,  # noqa: F811
    signed,  # noqa: F811
    fake_postgrid,  # noqa: F811
    monkeypatch,
):
    sent = []
    real = postgrid._multipart
    monkeypatch.setattr(postgrid, "_multipart", lambda f, d: sent.append(d) or real(f, d))
    ops.save_category(code="5350", name="Postage and printing", actor=board)
    bl.mail_by_service(signed, actor=board, mail_class=bl.CERTIFIED)
    assert sent[0] != bl.signed_bytes(bl.state(signed))
    assert "Digitally signed" in _text(sent[0])[0]
