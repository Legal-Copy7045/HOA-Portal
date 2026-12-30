"""An uploaded PDF signed on its own pages gets no certificate page, and one can be
made from a signing completed before that (D-ONE-SHEET-UPLOADS, owner 2026-12-28:
"So it would only be one page"). Fictional data only."""

from __future__ import annotations

import datetime
import io
from types import SimpleNamespace
from unittest import mock

import pytest
from django.db.models import Value
from django.urls import reverse
from django.utils import timezone
from pypdf import PdfReader, PdfWriter

from audit.models import AuditEvent
from community.tests.factories import make_member
from core.append_only import AppendOnlyError
from documents import esign, esign_pdf, esign_seal, letter_sheet, public_verify, retention
from documents import services as documents
from documents.models import LegalHold, SignedCopy, SignedDocument, SignerSlot
from documents.tests.test_esign import (  # noqa: F401
    _at_high_security_level,
    _rules_before_0870,
    name_of,
    page_texts,
    person_of,
    real_pdf,
    seal_on,
    send,
    sign_via_page,
    signed_bytes,
)

pytestmark = pytest.mark.django_db


@pytest.fixture
def board():
    return make_member(board=True)


@pytest.fixture
def signer1():
    return make_member(board=True)


@pytest.fixture
def signer2():
    return make_member(board=True)


def library(board, pages=1, file=None):
    return documents.create_document(
        title="Letter to the owners",
        category="policies",
        visibility="board",
        file=file or real_pdf(pages=pages),
        actor=board,
    )


def finished(client, board, signers, pages=1, *, before=False, **kw):
    """A completed signing; ``before``: completed by the earlier rule, with a
    certificate page although every signature is on the document."""
    kw.setdefault("spot_preset", "last_left")
    envelope = send(board, library(board, pages), signers, **kw)
    with mock.patch.object(
        letter_sheet, "pages_only", (lambda *a: False) if before else letter_sheet.pages_only
    ):
        for user in signers:
            assert sign_via_page(client, user, envelope).status_code == 302
    client.logout()
    return envelope


def bytes_of(version) -> bytes:
    with version.file.open("rb") as fh:
        return fh.read()


def flat(text: str) -> str:
    return " ".join(text.split())


# --- New signings --------------------------------------------------------------------------


def test_one_page_in_one_page_out_with_the_address_and_code_at_its_foot(
    client, board, signer1, signer2
):
    envelope = finished(client, board, [signer1, signer2])
    pages = page_texts(signed_bytes(envelope))
    assert len(pages) == 1
    words = flat(pages[0])
    assert f"/verify and enter code {envelope.ref} · page 1 of 1" in words
    assert "Signing Details" not in words and "fingerprint" not in words
    # Signed with the typed name only: it is on the page, as no other page has it.
    for user in (signer1, signer2):
        assert f"/s/ {name_of(user)}" in words


def test_a_signature_picture_is_drawn_and_the_typed_name_is_not(client, board, signer1):
    esign.adopt(actor=signer1, style="dancing", saved=True)
    envelope = send(board, library(board), [signer1], spot_preset="last_left")
    slot = SignerSlot.objects.unscoped("test").get(envelope=envelope)
    adopted = esign.adopted_for(signer1)
    client.force_login(signer1)
    client.post(
        reverse("signature_sign", args=[slot.pk]),
        {
            "action": "sign",
            "consent": "on",
            "typed_name": name_of(signer1),
            "fingerprint": envelope.original_sha256,
            "picture": "saved",
        },
    )
    st = esign.state(envelope)
    assert st.slots[0].signature.adopted_id == adopted.pk
    page = PdfReader(io.BytesIO(signed_bytes(envelope))).pages[0]
    assert "/s/" not in page.extract_text() and len(page.images) >= 1


def test_every_page_of_a_longer_document_is_checked(client, board, signer1):
    envelope = finished(client, board, [signer1], pages=3)
    data = signed_bytes(envelope)
    seen = esign_pdf.inspect(data)
    print12 = envelope.original_sha256[:12]
    assert seen.footers == [(envelope.ref, n, 3, print12) for n in (1, 2, 3)]
    writer = PdfWriter()
    for page in PdfReader(io.BytesIO(data)).pages[:2]:
        writer.add_page(page)
    out = io.BytesIO()
    writer.write(out)
    found = esign.verify_copy(out.getvalue(), actor=board)
    assert found.outcome == "tampered"
    assert any("1 page(s) were removed (page 3" in d for d in found.differences)


def test_a_signer_without_a_place_keeps_the_certificate_page(client, board, signer1, signer2):
    spots = [(1, 60, 100, 150, 24), None]
    envelope = finished(client, board, [signer1, signer2], spots=spots, spot_preset="")
    pages = page_texts(signed_bytes(envelope))
    assert len(pages) == 2 and name_of(signer2) in pages[1]
    signed = SignedDocument.objects.get(envelope=envelope)
    assert "without a place" in esign.why_sheet(signed)
    with pytest.raises(esign.EsignError, match="has to stay"):
        esign.make_short_copy(envelope)


def test_an_executive_sessions_document_keeps_the_certificate_page(
    client, board, signer1, monkeypatch
):
    """Its code alone tells the public Verify page nothing."""
    monkeypatch.setattr(public_verify, "_executive", lambda envelope: True)
    envelope = finished(client, board, [signer1])
    assert len(page_texts(signed_bytes(envelope))) == 2
    signed = SignedDocument.objects.get(envelope=envelope)
    assert "executive session" in esign.why_sheet(signed)
    assert esign.leave_out_sheets() == 0 and not SignedCopy.objects.exists()


def test_a_page_too_narrow_for_the_line_keeps_the_certificate_page():
    foot = letter_sheet.page_foot("S-ABCDEFGH23", 999, 999)
    for width, fits in ((612, True), (200, False)):
        writer = PdfWriter()
        writer.add_blank_page(612, 792)
        writer.add_blank_page(width, 792)
        out = io.BytesIO()
        writer.write(out)
        assert esign_pdf.foot_fits(out.getvalue(), foot) is fits


def test_a_signed_copy_signed_again_keeps_the_certificate_page(client, board, signer1):
    """A second line at the foot would print over the first signing's."""
    from django.core.files.uploadedfile import SimpleUploadedFile

    for before in (True, False):
        first = finished(client, board, [signer1], before=before)
        file = SimpleUploadedFile("a.pdf", signed_bytes(first), content_type="application/pdf")
        second = send(board, library(board, file=file), [signer1], spot_preset="last_right")
        sign_via_page(client, signer1, second)
        data = signed_bytes(second)
        assert SignedDocument.objects.get(envelope=second).pages > second.original_pages
        assert "Signing Details" in page_texts(data)[-1]
        assert esign_pdf.inspect(data).refs == {second.ref}


@pytest.mark.parametrize("before", [True, False])
def test_the_foot_is_clear_of_what_a_print_service_cuts_off(client, board, signer1, before):
    """PostGrid cut the lowest quarter inch off a signed letter (owner 2026-12-28); the
    portal's own page footer above it must not be printed over either."""
    from core import pdf, pdf_check

    data = signed_bytes(finished(client, board, [signer1], before=before))
    for page in PdfReader(io.BytesIO(data)).pages:
        foot = [r for r in pdf_check._read_page(page).runs if r.y < pdf.FOOTER_Y - 1]
        assert foot, "no line at the foot"
        for run in foot:
            assert run.y - 0.22 * run.size >= 18, run
            assert run.y + 0.75 * run.size <= pdf.FOOTER_Y - 2, run


def test_an_earlier_signed_copy_far_into_a_packet_is_found(client, board, signer1, monkeypatch):
    signed = PdfReader(io.BytesIO(signed_bytes(finished(client, board, [signer1])))).pages[0]
    writer = PdfWriter()
    for _ in range(25):
        writer.add_blank_page(612, 792)
    plain = io.BytesIO()
    writer.write(plain)
    writer.add_page(signed)
    packet = io.BytesIO()
    writer.write(packet)
    assert esign_pdf.signed_before(packet.getvalue())
    assert not esign_pdf.signed_before(plain.getvalue())
    # Pages that can't all be read in time: the certificate page stays.
    monkeypatch.setattr(esign_pdf, "INSPECT_SECONDS", 0)
    assert esign_pdf.signed_before(plain.getvalue())


def test_a_sheet_that_stays_is_no_failure_and_its_page_never_reads_the_file(
    client, board, signer1, monkeypatch
):
    envelope = finished(client, board, [signer1], before=True)
    monkeypatch.setattr(esign_pdf, "signed_before", lambda data: True)
    assert esign.leave_out_sheets() == 0
    assert not SignedCopy.objects.exists()
    monkeypatch.setattr(esign_pdf, "signed_before", lambda data: pytest.fail("read on a view"))
    client.force_login(board)
    page = client.get(reverse("signature_detail", args=[envelope.pk])).content.decode()
    assert 'data-testid="why-sheet"' in page and "signed here before" in page
    assert "Signing Details sheet (PDF)" in page and "Make a copy" not in page


def test_a_typed_name_that_does_not_print_whole_keeps_the_certificate_page(
    client, board, signer1, monkeypatch
):
    assert letter_sheet._name_fits(_signer("Robin Example"))
    assert not letter_sheet._name_fits(
        _signer("Alexandria Catherine Montgomery-Featherstonehaugh III")
    )
    assert not letter_sheet._name_fits(_signer("\u5c71\u7530"))
    # A signature picture that can't be read prints as the typed name too.
    blank = SimpleNamespace(png=b"")
    long_name = "Alexandria Catherine Montgomery-Featherstonehaugh III"
    assert not letter_sheet._name_fits(_signer(long_name, adopted=blank))
    monkeypatch.setattr(letter_sheet, "_name_fits", lambda s: False)
    envelope = finished(client, board, [signer1])
    assert len(page_texts(signed_bytes(envelope))) == 2
    assert "too long" in esign.why_sheet(SignedDocument.objects.get(envelope=envelope))


def _signer(name, adopted=None):
    return SimpleNamespace(
        signature=SimpleNamespace(typed_name=name, adopted=adopted, adopted_id=adopted and 1),
        slot=SimpleNamespace(spot=(1, 54.0, 96.0, esign.SPOT_W, esign.SPOT_H)),
    )


# --- A signing completed before ------------------------------------------------------------


def test_a_completed_signing_gets_a_copy_without_its_certificate_page(
    client,
    board,
    signer1,
    signer2,
    seal_on,  # noqa: F811
):
    envelope = finished(client, board, [signer1, signer2], before=True)
    signed = SignedDocument.objects.get(envelope=envelope)
    first = signed_bytes(envelope)
    assert signed.pages == 2
    events = esign.state(envelope).events
    # The daily job does it: nobody presses anything (owner 2026-12-29), and once is enough.
    assert esign.leave_out_sheets() == 1 and esign.leave_out_sheets() == 0
    client.force_login(board)
    page = client.get(reverse("signature_detail", args=[envelope.pk])).content.decode()
    assert 'data-testid="short-copy"' in page and 'data-testid="why-sheet"' not in page
    copy = SignedCopy.objects.get(signed=signed)
    data = bytes_of(copy.version)
    words = flat(" ".join(page_texts(data)))
    assert copy.pages == len(page_texts(data)) == 1
    assert envelope.ref in words and f"/s/ {name_of(signer2)}" in words
    # Nobody signed again, and the first signed file is as it was.
    assert [e.pk for e in esign.state(envelope).events] == [e.pk for e in events]
    signed.refresh_from_db()
    assert signed_bytes(envelope) == first and signed.version_id != copy.version_id
    # The library and the download give the new one; the first is still there.
    signed.document.refresh_from_db()
    assert signed.document.current_version_id == copy.version_id
    download = reverse("signature_signed", args=[envelope.pk])
    assert b"".join(client.get(download).streaming_content) == data
    assert b"".join(client.get(download + "?certificate=1").streaming_content) == first
    # Sealed as the first one is, and both are genuine, signed in and not.
    assert copy.sealed and esign_seal.validate(data).intact
    for file, pages in ((first, 2), (data, 1)):
        found = esign.verify_copy(file, actor=signer1)
        assert (found.outcome, found.pages, found.envelope) == ("genuine", pages, envelope)
        assert found.seal.intact
        assert public_verify.check_file(file).genuine
    assert AuditEvent.objects.filter(action="esign.short_copy_made").count() == 1


def test_a_changed_copy_is_compared_with_the_file_it_was_made_from(client, board, signer1):
    envelope = finished(client, board, [signer1], before=True)
    copy = esign.make_short_copy(envelope)
    first, short = signed_bytes(envelope), bytes_of(copy.version)
    for file in (first, short):
        found = esign.verify_copy(file + b"\n%changed", actor=board)
        assert found.outcome == "tampered"
        assert len(found.differences) == 1 and "added to the end" in found.differences[0]
        assert not public_verify.check_file(file + b"\n%changed").genuine
    writer = PdfWriter()
    writer.add_page(PdfReader(io.BytesIO(first)).pages[0])
    out = io.BytesIO()
    writer.write(out)
    found = esign.verify_copy(out.getvalue(), actor=board)
    assert any("1 page(s) were removed" in d for d in found.differences)


def test_asked_twice_it_is_made_once_and_never_changed(client, board, signer1):
    envelope = finished(client, board, [signer1], before=True)
    copy = esign.make_short_copy(envelope)
    assert esign.make_short_copy(envelope) == copy
    assert SignedCopy.objects.count() == 1
    with pytest.raises(AppendOnlyError):
        copy.save()
    with pytest.raises(AppendOnlyError):
        copy.delete()


def test_a_sealed_signing_never_gets_an_unsealed_copy(
    client,
    board,
    signer1,
    seal_on,  # noqa: F811
    monkeypatch,
):
    envelope = finished(client, board, [signer1], before=True)
    monkeypatch.setattr(esign_seal, "configured", lambda: None)
    with pytest.raises(esign.EsignError, match="seal certificate"):
        esign.make_short_copy(envelope)
    assert not SignedCopy.objects.exists()


def test_a_stored_original_that_changed_makes_no_copy(client, board, signer1, monkeypatch):
    envelope = finished(client, board, [signer1], before=True)
    other = real_pdf(text="Other").read()
    monkeypatch.setattr(esign, "_read", lambda version: other)
    with pytest.raises(esign.EsignError, match="fingerprint"):
        esign.make_short_copy(envelope)


def test_an_unfinished_signing_has_no_copy(board, signer1):
    envelope = send(board, library(board), [signer1], spot_preset="last_left")
    with pytest.raises(esign.EsignError, match="not been signed"):
        esign.make_short_copy(envelope)


def test_nobody_asks_for_a_copy_on_the_page(client, board, signer1):
    envelope = finished(client, board, [signer1], before=True)
    client.force_login(board)
    url = reverse("signature_action", args=[envelope.pk])
    assert client.post(url, {"action": "short_copy"}).status_code == 404
    assert not SignedCopy.objects.exists()


def test_the_daily_signature_job_leaves_out_the_sheets(client, board, signer1, monkeypatch):
    from core import environment, features
    from documents import tasks

    finished(client, board, [signer1], before=True)
    monkeypatch.setattr(features, "enabled", lambda key: True)
    monkeypatch.setattr(environment, "paused", lambda name: True)  # no emails; this still runs
    tasks.esign_daily(timestamp=0)
    assert SignedCopy.objects.count() == 1


def test_a_copy_that_cannot_be_opened_yet_is_not_kept(client, board, signer1, monkeypatch):
    """The first signed file stays the one people get."""
    envelope = finished(client, board, [signer1], before=True)
    signed = SignedDocument.objects.get(envelope=envelope)
    whole = documents.downloadable
    monkeypatch.setattr(documents, "downloadable", lambda v: v.pk <= signed.version_id and whole(v))
    with pytest.raises(esign.EsignError, match="Try again later"):
        esign.make_short_copy(envelope)
    signed.document.refresh_from_db()
    assert signed.document.current_version_id == signed.version_id
    assert not SignedCopy.objects.exists()


def test_a_copy_a_later_scan_refuses_gives_way_to_the_first_file(
    client, board, signer1, monkeypatch
):
    envelope = finished(client, board, [signer1], before=True)
    copy = esign.make_short_copy(envelope)
    whole = documents.downloadable
    monkeypatch.setattr(documents, "downloadable", lambda v: v.pk != copy.version_id and whole(v))
    client.force_login(signer1)
    answer = client.get(reverse("signature_signed", args=[envelope.pk]))
    assert b"".join(answer.streaming_content) == signed_bytes(envelope)
    # The page says so too: the file people get has its certificate page.
    assert esign.on_certificate(envelope, esign.state(envelope), copy.signed)


def test_making_the_copy_waits_for_a_disposal_under_way(client, board, signer1, monkeypatch):
    """A disposal that already chose its files finishes first (documents.retention)."""
    envelope = finished(client, board, [signer1], before=True)
    order = []
    lock, keeps = esign.lock, esign._keeps_certificate
    monkeypatch.setattr(esign, "lock", lambda *a: (order.append(a), lock(*a))[1])
    monkeypatch.setattr(
        esign, "_keeps_certificate", lambda signed: (order.append("looked"), keeps(signed))[1]
    )
    esign.make_short_copy(envelope)
    assert order[0] == (LegalHold, 0) and "looked" in order[1:]


def test_a_changed_copy_of_a_file_disposed_of_still_gets_an_answer(
    client, board, signer1, monkeypatch
):
    envelope = finished(client, board, [signer1], before=True)
    copy = esign.make_short_copy(envelope)
    changed = bytes_of(copy.version) + b"\n%changed"
    monkeypatch.setattr(documents, "disposed", lambda v: v.pk == copy.version_id)
    monkeypatch.setattr(esign, "_read", lambda v: pytest.fail("the file is gone"))
    found = esign.verify_copy(changed, actor=board)
    assert found.outcome == "tampered" and found.differences
    assert "pages are all there" not in " ".join(found.differences)  # it can't tell


def test_a_fault_while_making_it_is_said_and_leaves_nothing(client, board, signer1, monkeypatch):
    """One that fails doesn't hold up the others, and the board hears of it (D-FAILED-WORK)."""
    bad = finished(client, board, [signer1], before=True)
    good = finished(client, board, [signer1], before=True)
    read = esign._read

    def broken(version):
        if version.pk == bad.version_id:
            raise OSError("store away")
        return read(version)

    with monkeypatch.context() as m:
        m.setattr(esign, "_read", broken)
        with pytest.raises(RuntimeError, match="1 signed document"):
            esign.leave_out_sheets()
    assert [c.signed.envelope_id for c in SignedCopy.objects.all()] == [good.pk]
    assert esign.leave_out_sheets() == 1  # the next run makes it


def test_a_newer_version_somebody_filed_stays_the_current_one(client, board, signer1):
    envelope = finished(client, board, [signer1], before=True)
    signed = SignedDocument.objects.get(envelope=envelope)
    newer = documents.add_version(signed.document, file=real_pdf(text="Corrected"), actor=board)
    assert esign.leave_out_sheets() == 0 and not SignedCopy.objects.exists()
    with pytest.raises(esign.KeepsSheet):
        esign.make_short_copy(envelope)
    signed.document.refresh_from_db()
    assert signed.document.current_version_id == newer.pk
    assert "newer version" in esign.why_sheet(signed)


def test_a_letter_already_sent_keeps_the_file_that_went_out(client, board, signer1, monkeypatch):
    from documents.models import BoardLetter, BoardLetterEvent

    envelope = finished(client, board, [signer1], before=True)
    letter = BoardLetter.objects.create(created_by=board)
    BoardLetterEvent.objects.create(letter=letter, kind="sent", envelope=envelope, actor=board)
    assert not esign._letter_sent(envelope)
    BoardLetterEvent.objects.create(letter=letter, kind="mailed_hand", actor=board)
    assert esign._letter_sent(envelope)
    assert esign.leave_out_sheets() == 0 and not SignedCopy.objects.exists()


def test_a_send_that_failed_or_was_a_test_is_no_letter_sent(client, board, signer1):
    from documents.models import BoardLetter, BoardLetterEvent

    envelope = finished(client, board, [signer1], before=True)
    letter = BoardLetter.objects.create(created_by=board)
    BoardLetterEvent.objects.create(letter=letter, kind="sent", envelope=envelope, actor=board)

    def happened(kind, **more) -> bool:
        BoardLetterEvent.objects.create(letter=letter, kind=kind, actor=board, **more)
        return esign._letter_sent(envelope)

    assert not happened("mailed_service", live=False)  # test mode mails nothing
    assert happened("sending")  # no answer yet: PostGrid may have it
    assert not happened("not_sent")
    assert happened("cancel_failed", provider_orders="letter_1")  # may still be mailed
    assert not happened("canceled", provider_orders="letter_1")
    assert happened("mailed_service", live=True)


def test_the_copy_waits_for_a_letter_being_sent(client, board, signer1, monkeypatch):
    """The letter's lock comes first, and whether it was sent is read once it is held."""
    from documents.models import BoardLetter, BoardLetterEvent

    envelope = finished(client, board, [signer1], before=True)
    letter = BoardLetter.objects.create(created_by=board)
    BoardLetterEvent.objects.create(letter=letter, kind="sent", envelope=envelope, actor=board)
    order, lock = [], esign.lock

    def emailed_meanwhile(*args):
        order.append(args)
        if args == (BoardLetter, letter.pk):
            BoardLetterEvent.objects.create(letter=letter, kind="emailed", actor=board)
        lock(*args)

    monkeypatch.setattr(esign, "lock", emailed_meanwhile)
    with pytest.raises(esign.KeepsSheet):
        esign.make_short_copy(envelope)
    assert order[0] == (BoardLetter, letter.pk) and not SignedCopy.objects.exists()


def test_a_letter_made_from_the_signing_meanwhile_stops_the_copy(
    client, board, signer1, monkeypatch
):
    from documents.models import BoardLetter, BoardLetterEvent

    envelope = finished(client, board, [signer1], before=True)
    locked = esign._locked

    def made_meanwhile(which):
        letter = BoardLetter.objects.create(created_by=board)
        BoardLetterEvent.objects.create(letter=letter, kind="sent", envelope=which, actor=board)
        return locked(which)

    with monkeypatch.context() as m:
        m.setattr(esign, "_locked", made_meanwhile)
        with pytest.raises(esign.EsignError, match="Try again later"):
            esign.make_short_copy(envelope)
    assert not SignedCopy.objects.exists()
    assert esign.leave_out_sheets() == 1  # the next run makes it


def test_no_copy_is_made_while_the_portal_holds_after_a_restore(
    client, board, signer1, monkeypatch
):
    """The backup may miss a letter that was sent since."""
    from core import restored
    from documents import tasks

    finished(client, board, [signer1], before=True)
    monkeypatch.setattr(restored, "holding", lambda: True)
    tasks.esign_daily(timestamp=0)
    assert not SignedCopy.objects.exists()


def _held_with_minutes(board, document, kind="board"):
    from governance import services as gov

    held = gov.create_meeting(
        title="October meeting",
        kind=kind,
        location="Library",
        starts_at=timezone.now() - datetime.timedelta(days=30),
        actor=board,
    )
    gov.set_meeting_status(held, "held", actor=board)
    gov.attach_minutes(held, document, actor=board)
    return held


def test_approved_minutes_stay_approved_when_the_portal_makes_the_copy(client, board, signer1):
    from governance import certified_minutes
    from governance import services as gov

    envelope = finished(client, board, [signer1], before=True)
    signed = SignedDocument.objects.get(envelope=envelope)
    signed.document.visibility = "owners"
    signed.document.save(update_fields=["visibility"])
    held = _held_with_minutes(board, signed.document)
    approval = gov.approve_minutes(held, actor=board)
    assert esign.leave_out_sheets() == 1
    held.refresh_from_db()
    assert gov._minutes_approval(held) == approval
    assert "approves the minutes first" not in certified_minutes.refusal(held)
    # A version somebody filed is another matter: the board approves that one.
    documents.add_version(signed.document, file=real_pdf(text="Corrected"), actor=board)
    assert gov._minutes_approval(held) is None


def test_a_packet_made_before_the_copy_still_holds_the_document(client, board, signer1):
    envelope = finished(client, board, [signer1], before=True)
    first = SignedDocument.objects.get(envelope=envelope).version_id
    copy = esign.make_short_copy(envelope).version_id
    assert esign.is_copy_of(copy, first)
    assert not esign.is_copy_of(first, copy) and not esign.is_copy_of(None, first)


def test_signed_minutes_of_an_executive_session_tell_nothing_and_keep_the_sheet(
    client, board, signer1
):
    """The meeting holds the signed file, not the draft that was sent for signature."""
    envelope = finished(client, board, [signer1], before=True)
    signed = SignedDocument.objects.get(envelope=envelope)
    _held_with_minutes(board, signed.document, kind="executive")
    assert public_verify._executive(envelope)
    assert esign.leave_out_sheets() == 0 and not SignedCopy.objects.exists()
    assert "executive session" in esign.why_sheet(signed)


def test_the_page_promises_no_copy_that_is_not_coming(
    client,
    board,
    signer1,
    seal_on,  # noqa: F811
    monkeypatch,
):
    envelope = finished(client, board, [signer1], before=True)
    signed = SignedDocument.objects.get(envelope=envelope)
    assert "within a day" in esign.why_sheet(signed)
    with monkeypatch.context() as m:
        m.setattr(esign_seal, "configured", lambda: None)
        assert esign.leave_out_sheets() == 0
        assert "no document seal certificate" in esign.why_sheet(signed)
    # An original that changed is a fault the board hears of, not something that waits.
    with monkeypatch.context() as m:
        m.setattr(esign, "_read", lambda version: b"other")
        with pytest.raises(RuntimeError):
            esign.leave_out_sheets()
    copy = esign.make_short_copy(envelope)
    assert copy.version.uploaded_by_id is None  # the portal made it
    whole = documents.downloadable
    monkeypatch.setattr(documents, "downloadable", lambda v: v.pk != copy.version_id and whole(v))
    assert "malware scan" in esign.why_sheet(signed)


def test_the_first_signed_file_is_never_due_as_an_old_version(client, board, signer1, monkeypatch):
    envelope = finished(client, board, [signer1], before=True)
    copy = esign.make_short_copy(envelope)
    first = copy.signed.version
    document = copy.signed.document
    document.refresh_from_db()
    # Filed under a kind of record whose replaced versions are thrown away in time.
    category = next(c for c, _l, basis, _d in retention.RECORDS_SCHEDULE if basis == "superseded")
    monkeypatch.setattr(retention, "keep_years", lambda c: 7 if c == category else 0)
    type(document).objects.unscoped("test").filter(pk=document.pk).update(category=category)
    later = timezone.localdate() + datetime.timedelta(days=366 * 8)
    assert first.pk not in [d.version.pk for d in retention.due(later)]
    # An ordinary replaced version of the same document is due.
    monkeypatch.setattr(retention, "Exists", lambda _q: Value(False))
    assert first.pk in [d.version.pk for d in retention.due(later)]


def test_the_signings_page_says_where_a_typed_name_is(client, board, signer1, signer2, monkeypatch):
    envelope = send(board, library(board), [signer1, signer2], spot_preset="last_left")
    sign_via_page(client, signer1, envelope)
    client.force_login(board)
    url = reverse("signature_detail", args=[envelope.pk])
    page = client.get(url).content.decode()
    assert "typed name on page 1" in page and "signature on the Signing Details sheet" not in page
    # A name too long for its place goes on the sheet, and it says so already.
    monkeypatch.setattr(letter_sheet, "_name_fits", lambda s: False)
    assert "signature on the Signing Details sheet" in client.get(url).content.decode()


def test_a_file_that_rules_the_copy_out_is_read_once(client, board, signer1, monkeypatch):
    """#838: what the file said is remembered, and its page says it."""
    envelope = finished(client, board, [signer1], before=True)
    signed = SignedDocument.objects.get(envelope=envelope)
    monkeypatch.setattr(esign_pdf, "signed_before", lambda original: True)
    assert "within a day" in esign.why_sheet(signed)
    assert esign.leave_out_sheets() == 0
    assert "within a day" not in esign.why_sheet(signed)
    assert "signed here before" in esign.why_sheet(signed)
    monkeypatch.setattr(esign, "_read", lambda version: pytest.fail("read again"))
    assert esign.leave_out_sheets() == 0


def test_a_disposed_file_is_why_the_sheet_stays(client, board, signer1, monkeypatch):
    envelope = finished(client, board, [signer1], before=True)
    monkeypatch.setattr(documents, "disposed", lambda version: True)
    with pytest.raises(esign.KeepsSheet):
        esign.make_short_copy(envelope)
    assert "disposed of" in esign.why_sheet(SignedDocument.objects.get(envelope=envelope))


def test_a_copy_disposed_of_is_not_called_refused_by_the_scan(client, board, signer1, monkeypatch):
    copy = esign.make_short_copy(finished(client, board, [signer1], before=True))
    monkeypatch.setattr(documents, "disposed", lambda version: version.pk == copy.version_id)
    assert "disposed of" in esign.why_sheet(copy.signed)


def test_a_signature_placed_very_low_stays_above_the_foot(client, board, signer1):
    """One placed before 0.225.0 at 24 points; the lowest place is 28 now."""
    envelope = finished(client, board, [signer1])
    st = esign.state(envelope)
    slot = st.slots[0].slot
    slot.spot_y = 24.0
    [mark] = letter_sheet.typed_marks(st, esign._stamps(st))
    assert mark[2] == 28.0 + 5
    slot.spot_y = 300.0
    [mark] = letter_sheet.typed_marks(st, [])
    assert mark[2] == 305.0


def test_both_send_pages_name_every_exception():
    from pathlib import Path

    place = Path("templates/documents/esign/place.html").read_text(encoding="utf-8")
    form = Path("documents/esign_views.py").read_text(encoding="utf-8").replace('"\n        "', "")
    for text in (place, form):
        for words in (
            "typed name too long for its place",
            "very narrow page",
            "signed here before",
            "executive session",
        ):
            assert words in text, words
