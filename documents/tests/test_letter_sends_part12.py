"""Board letters before they are mailed live (#443, #457, #436, #437): a send
PostGrid may have taken is remembered and never repeated until someone looked
at its dashboard; what the pages say about who agreed, signed and how it goes;
the signature pad, the consent wording and the public Verify page. A fake
PostGrid: nothing reaches the network. Fictional data only."""

from __future__ import annotations

import http.client
import io
import json
from pathlib import Path

import pytest
from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import transaction
from django.test import Client
from django.urls import reverse
from pypdf import PdfReader, PdfWriter
from pypdf.generic import NameObject, NumberObject, RectangleObject

from audit.models import AuditEvent, AuditEventNetwork
from comms import click2mail, docupost, postgrid
from comms.tests.test_print_mail import LIVE_KEY, TEST_KEY
from community.models import Role
from community.tests.factories import LotFactory, make_member
from core import net, pdf
from core.my_items import items_for
from documents import board_letters as bl
from documents import esign, esign_pdf, public_verify, signature_art
from documents.models import BoardLetter, BoardLetterEvent, SignatureEvent, SignerSlot
from documents.tests.test_board_letters import (
    WORDING,
    _refuse_cancel,
    agreed_letter,
    board,  # noqa: F401  (fixture)
    board2,  # noqa: F401  (fixture)
    fake_postgrid,  # noqa: F401  (fixture)
    sign_all,
    signed,  # noqa: F401  (fixture)
    write,
)
from documents.tests.test_esign import fresh, name_of, person_of, real_pdf
from operations import services as ops

pytestmark = pytest.mark.django_db
# ruff: noqa: F811  (the fixtures above are arguments below)


@pytest.fixture(autouse=True)
def _at_high_security_level(high_security_level):
    """The High level: the writer never agrees their own wording alone."""


@pytest.fixture
def live(board, fake_postgrid, settings):
    settings.POSTGRID_API_KEY = LIVE_KEY
    fake_postgrid.live = True
    line = ops.save_category(code="5390", name="Legal notices", actor=board)

    def send(letter, mail_class=bl.CERTIFIED):
        return bl.mail_by_service(letter, actor=board, mail_class=mail_class, category=line)

    return send


def _answers(fake, monkeypatch, answer):
    """PostGrid takes every letter it is sent, and answers ``answer()``."""

    def transport(method, url, data, headers, timeout):
        out = fake(method, url, data, headers, timeout)
        if method == "POST" and url.endswith("/letters"):
            return answer()
        return out

    monkeypatch.setattr(postgrid, "transport", transport)


def _no_answer():
    raise http.client.IncompleteRead(b"")


# --- A send PostGrid may have taken ---------------------------------------------------------


@pytest.mark.parametrize("answer", [_no_answer, lambda: (503, b"{}"), lambda: (200, b"cut off")])
def test_a_lost_answer_stops_the_next_send_until_someone_looked(
    client, board, signed, fake_postgrid, live, monkeypatch, answer
):
    _answers(fake_postgrid, monkeypatch, answer)
    with pytest.raises(bl.LetterError, match="I checked PostGrid's dashboard"):
        live(signed)
    monkeypatch.setattr(postgrid, "transport", fake_postgrid)
    asked = len(fake_postgrid.letters())
    assert bl.state(signed).unanswered is not None
    with pytest.raises(bl.LetterError, match="Not sent"):
        live(signed)
    with pytest.raises(bl.LetterError, match="answer was lost"):
        bl.set_aside(signed, actor=board, reason="Changed our minds")
    assert len(fake_postgrid.letters()) == asked  # never asked again

    client.force_login(board)
    url = reverse("board_letter", args=[signed.pk])
    page = client.get(url).content.decode()
    assert 'data-testid="letter-unanswered"' in page and f"Board letter {signed.ref}" in page
    seen = bl.state(signed).to_check
    assert f'name="seen" value="{seen}"' in page
    action = reverse("board_letter_action", args=[signed.pk])
    client.post(action, {"action": "checked_dashboard"})  # an older page: nothing was named
    assert bl.state(signed).to_check
    client.post(action, {"action": "checked_dashboard", "seen": seen})
    assert not bl.state(signed).to_check
    assert 'data-testid="letter-checked"' not in client.get(url).content.decode()
    event = AuditEvent.objects.get(action="board_letter.dashboard_checked")
    assert event.metadata == {"letter_id": signed.pk, "count": 0, "lost": True}
    assert live(signed).live and bl.state(signed).status == bl.MAILED


def test_a_send_the_portal_did_not_finish_is_remembered(board, signed, fake_postgrid, live):
    """The process stopping in the middle leaves only what was committed first."""

    def stops(*args, **kwargs):
        raise SystemExit

    real, postgrid.transport = postgrid.transport, stops
    try:
        with pytest.raises(SystemExit):
            live(signed)
    finally:
        postgrid.transport = real
    assert bl.state(signed).unanswered is not None
    with pytest.raises(bl.LetterError, match="Not sent"):
        live(signed)
    bl.mailed_by_hand(signed, actor=board, mailed_on=None, mail_class=bl.CERTIFIED)
    assert bl.state(signed).status == bl.MAILED  # it turned out to be mailed


def test_a_send_under_way_is_not_called_lost(client, board, signed, fake_postgrid, live):
    """SIR-3501: someone else's page during a slow send, or from an earlier
    failed one, never settles a send it did not show."""
    pages = []

    def slow(method, url, data, headers, timeout):
        if not pages:  # PostGrid is being asked: a colleague opens the letter
            pages.append(client.get(reverse("board_letter", args=[signed.pk])).content.decode())
            pages.append(bl.state(signed).to_check)
            with pytest.raises(bl.LetterError, match="being sent through PostGrid now"):
                bl.checked_dashboard(signed, actor=board, seen=pages[1])
        return 503, b"{}"

    client.force_login(board)
    real, postgrid.transport = postgrid.transport, slow
    try:
        with pytest.raises(bl.LetterError):
            live(signed)
    finally:
        postgrid.transport = real
    assert 'data-testid="letter-sending"' in pages[0]
    assert 'data-testid="letter-checked"' not in pages[0]


def test_what_was_checked_is_what_the_page_showed(board, signed, fake_postgrid, live, monkeypatch):
    """SIR-3501: the answer was lost only after the page was opened."""
    _answers(fake_postgrid, monkeypatch, _no_answer)
    with pytest.raises(bl.LetterError) as refused:
        live(signed)
    assert "try again" not in str(refused.value) and "Nothing was recorded" not in str(
        refused.value
    )
    started = BoardLetterEvent.objects.get(letter=signed, kind="sending")
    with pytest.raises(bl.LetterError, match="since you opened the page"):
        bl.checked_dashboard(signed, actor=board, seen=started.pk)
    assert bl.state(signed).to_check


def test_an_outage_never_says_the_piece_is_gone(board, signed, fake_postgrid, live, monkeypatch):
    """SIR-3504: PostGrid not answering is not PostGrid not having it."""
    _refuse_cancel(fake_postgrid, monkeypatch)
    fake_postgrid.fail_letter_after = 1
    with pytest.raises(bl.LetterError):
        live(signed)
    order = bl.state(signed).uncanceled[0]
    other_mode = json.dumps({"id": order, "live": False, "status": "ready"}).encode()
    for answer in ((503, b"{}"), (403, b"<html>"), (200, b"<html>"), (200, other_mode)):
        monkeypatch.setattr(postgrid, "transport", lambda *a, answer=answer: answer)
        with pytest.raises(bl.LetterError, match="could not be asked"):
            bl.checked_dashboard(signed, actor=board, seen=bl.state(signed).to_check)
    assert bl.state(signed).uncanceled


def test_a_plain_refusal_leaves_nothing_to_look_for(signed, fake_postgrid, live):
    fake_postgrid.fail_letter_after = 0
    with pytest.raises(bl.LetterError) as refused:
        live(signed)
    assert "dashboard" not in str(refused.value).replace("(see PostGrid's dashboard", "")
    assert not bl.state(signed).to_check
    fake_postgrid.fail_letter_after = None
    assert live(signed).live


def test_too_many_requests_is_not_a_lost_letter(signed, fake_postgrid, live, monkeypatch):
    monkeypatch.setattr(
        postgrid,
        "transport",
        lambda method, url, *a: (
            (429, b"{}") if url.endswith("/letters") else fake_postgrid(method, url, *a)
        ),
    )
    with pytest.raises(bl.LetterError, match="slow down"):
        live(signed)
    assert not bl.state(signed).to_check


def test_a_piece_whose_key_is_gone_can_be_settled_by_hand(
    board, signed, fake_postgrid, live, settings, monkeypatch
):
    """SIR-543, SIR-562: PostGrid can no longer be asked about the piece."""
    _refuse_cancel(fake_postgrid, monkeypatch)
    fake_postgrid.fail_letter_after = 1
    with pytest.raises(bl.LetterError):
        live(signed)
    # While PostGrid says it still has the piece, a click is not enough.
    with pytest.raises(bl.LetterError, match="still has"):
        bl.checked_dashboard(signed, actor=board, seen=bl.state(signed).to_check)
    settings.POSTGRID_API_KEY = TEST_KEY  # another key: PostGrid does not know the piece
    monkeypatch.setattr(postgrid, "transport", lambda *a: (404, b"{}"))
    left = bl.state(signed).uncanceled
    event = bl.checked_dashboard(signed, actor=board, seen=bl.state(signed).to_check)
    assert event.provider_orders.split() == left and not bl.state(signed).to_check
    bl.set_aside(signed, actor=board, reason="Changed our minds")
    assert bl.state(signed).status == bl.SET_ASIDE


def test_there_must_be_something_to_check_and_the_right_to_mail(board, signed):
    with pytest.raises(bl.LetterError, match="nothing to check"):
        bl.checked_dashboard(signed, actor=board, seen=bl.state(signed).to_check)
    from django.core.exceptions import PermissionDenied

    with pytest.raises(PermissionDenied):
        bl.checked_dashboard(signed, actor=make_member(lots=[LotFactory()]), seen=0)
    with pytest.raises(PermissionDenied):
        bl.checked_dashboard(signed, actor=make_member(roles=[Role.ARC_REVIEWER]), seen=0)
    assert not BoardLetterEvent.objects.filter(letter=signed, kind="checked").exists()


def test_a_test_key_answered_as_live_is_remembered(signed, board, fake_postgrid):
    fake_postgrid.live = True  # the key says test, PostGrid says live: it would be mailed
    with pytest.raises(bl.LetterError, match="may have taken"):
        bl.mail_by_service(signed, actor=board, mail_class=bl.CERTIFIED)
    assert bl.state(signed).unanswered is not None


def test_a_test_send_leaves_nothing_to_look_for(signed, board, fake_postgrid, monkeypatch):
    _answers(fake_postgrid, monkeypatch, _no_answer)
    with pytest.raises(bl.LetterError) as refused:
        bl.mail_by_service(signed, actor=board, mail_class=bl.CERTIFIED)
    assert "I checked" not in str(refused.value) and not bl.state(signed).to_check


@pytest.mark.parametrize(
    ("module", "ask", "error"),
    [
        (postgrid, lambda: postgrid.get_letter("letter_abcd1234"), postgrid.PostGridError),
        (docupost, lambda: docupost.request("GET", "x", what="t"), docupost.DocuPostError),
        (click2mail, lambda: click2mail.request("GET", "x", what="t"), click2mail.Click2MailError),
    ],
    ids=["postgrid", "docupost", "click2mail"],
)
@pytest.mark.parametrize("cut", [http.client.IncompleteRead(b""), http.client.BadStatusLine("")])
def test_a_cut_off_answer_is_a_network_failure(settings, monkeypatch, module, ask, error, cut):
    settings.POSTGRID_API_KEY = LIVE_KEY
    monkeypatch.setattr(
        module, "config", lambda: type("C", (), dict.fromkeys(_CONFIG, "x") | {"live": True})()
    )

    def transport(*args, **kwargs):
        raise cut

    monkeypatch.setattr(module, "transport", transport)
    monkeypatch.setattr(module, "_allowed", lambda *a: True)
    with pytest.raises(error) as failed:
        ask()
    assert failed.value.code == "network"


_CONFIG = ("configured", "key", "token", "username", "password", "host", "problem", "code")


# --- The letter's page and list ---------------------------------------------------------------


def test_a_letter_marked_certified_is_not_sent_first_class_only(signed, board, fake_postgrid):
    with pytest.raises(bl.LetterError, match="choose a certified mailing"):
        bl.mail_by_service(signed, actor=board, mail_class=bl.FIRST_CLASS)
    assert fake_postgrid.letters() == []
    # Marked by hand it is what happened, whatever the letter says.
    bl.mailed_by_hand(signed, actor=board, mailed_on=None, mail_class=bl.FIRST_CLASS)
    assert bl.state(signed).status == bl.MAILED


def test_an_unknown_expense_line_is_asked_for_again(client, signed, board, fake_postgrid, live):
    client.force_login(board)
    response = client.post(
        reverse("board_letter_action", args=[signed.pk]),
        {"action": "mail_service", "mail_class": bl.CERTIFIED, "category": "postage"},
        follow=True,
    )
    assert response.status_code == 200 and b"Choose the expense line" in response.content
    assert fake_postgrid.letters() == []


def test_older_open_letters_never_drop_out(client, board, board2, monkeypatch):
    old = write(board, [board])
    ended = [write(board, [board]) for _ in range(3)]
    for letter in ended:
        bl.set_aside(letter, actor=board, reason="Not needed")
    assert [x.pk for x in bl.open_letters(board2)] == [old.pk]
    assert list(bl.open_letters(make_member(lots=[LotFactory()]))) == []
    assert any(old.ref in i.title for i in items_for(board2))
    client.force_login(board)
    context = client.get(reverse("board_letters")).context
    row = {x.pk: reverse("board_letter", args=[x.pk]) for x in (old, *ended)}
    assert [r["url"] for r in context["open"]] == [row[old.pk]]
    assert {r["url"] for r in context["done"]} == {row[x.pk] for x in ended}
    assert BoardLetter.objects.count() == 4


def test_a_signed_letter_names_the_people_who_signed(client, signed, board, board2):
    names = [e.typed_name for e in SignatureEvent.objects.filter(kind="signed")]
    person = person_of(board2)
    before = person.display_name
    person.first_name = "Renamed"
    person.save()
    client.force_login(board)
    page = client.get(reverse("board_letter", args=[signed.pk])).content.decode()
    row = page.split('data-testid="letter-signers">')[1].split("</p>")[0]
    assert all(name in row for name in names) and before in row and "Renamed" not in row


def test_the_page_says_how_it_was_mailed_in_words(client, signed, board, fake_postgrid):
    bl.mail_by_service(signed, actor=board, mail_class=bl.CERTIFIED_RECEIPT)
    client.force_login(board)
    page = client.get(reverse("board_letter", args=[signed.pk])).content.decode()
    tried = page.split('data-testid="letter-test-send">')[1].split("</p>")[0]
    assert "Certified with return receipt + First-Class" in tried
    assert "certified_receipt" not in tried


def test_the_same_words_can_go_again_after_a_canceled_signing(board, board2):
    letter = agreed_letter(board, board2)
    lines = [f"person:{person_of(u).pk}" for u in (board, board2)]
    with pytest.raises(bl.LetterError, match="Nothing changed"):
        bl.revise(letter, actor=board, **WORDING, signers=lines)
    envelope = bl.send_for_signing(letter, actor=board)
    esign.cancel(envelope, actor=board, reason="Wrong order")
    version = bl.revise(letter, actor=board, **WORDING, signers=lines)
    assert version.number == 2 and bl.state(letter).status == bl.DRAFT
    bl.agree(letter, actor=board2, version_number=2)
    assert bl.send_for_signing(letter, actor=board).pk != envelope.pk


def test_the_closing_stays_with_the_first_signatures(board, board2):
    """Whatever the letter's length, "Sincerely," is never alone at a page's foot."""
    for lines in range(20, 50):
        letter = write(board, [board, board2], body="\n".join(["A line of the letter."] * lines))
        version = bl.state(letter).version
        signers, _warnings = bl.resolve_signers(version)
        import datetime

        data, spots = bl.render(version, signers, on=datetime.date(2026, 12, 21))
        pages = [p.extract_text() for p in PdfReader(io.BytesIO(data)).pages]
        assert "Sincerely," in pages[spots[0].page - 1]


# --- Signing --------------------------------------------------------------------------------


@pytest.fixture
def waiting(board, board2):
    envelope = bl.send_for_signing(agreed_letter(board, board2, signers=[board2]), actor=board)
    return envelope, SignerSlot.objects.unscoped("test").get(envelope=envelope)


def _sign(client, user, slot, **changes):
    fresh(client, user)
    url = reverse("signature_sign", args=[slot.pk])
    data = {
        "action": "sign",
        "consent": "on",
        "typed_name": name_of(user),
        "fingerprint": slot.envelope.original_sha256,
        "picture": "dancing",
        "consent_version": esign.CONSENT_VERSION,
    }
    return client.post(url, {**data, **changes}, follow=True)


def test_the_consent_wording_shown_is_the_one_agreed_to(client, board2, waiting):
    envelope, slot = waiting
    page = _sign(client, board2, slot, consent_version="2020-01-01").content.decode()
    assert "wording you agree to changed" in page
    assert f'name="consent_version" value="{esign.CONSENT_VERSION}"' in page
    assert not SignatureEvent.objects.filter(envelope=envelope, kind="signed").exists()
    _sign(client, board2, slot)
    event = SignatureEvent.objects.get(envelope=envelope, kind="signed")
    assert event.consent_version == esign.CONSENT_VERSION


def test_making_the_pdf_never_undoes_the_signature(client, board2, waiting, monkeypatch):
    """SIR-503: the signed PDF is made after the signature is kept."""
    envelope, slot = waiting
    depth = []
    real = esign.complete

    def complete(e):
        depth.append(len(transaction.get_connection().savepoint_ids))
        return real(e)

    monkeypatch.setattr(esign, "complete", complete)
    outside = len(transaction.get_connection().savepoint_ids)
    _sign(client, board2, slot)
    assert depth == [outside]
    assert esign.state(envelope).status == esign.COMPLETED


def test_no_address_is_kept_for_a_signature_picture(client, board2, waiting):
    _envelope, slot = waiting
    _sign(client, board2, slot, save_picture="on")
    row = AuditEvent.objects.get(action="esign.signature_adopted")
    assert row.channel == "web"
    assert not AuditEventNetwork.objects.filter(event=row).exists()


def test_a_changed_document_keeps_the_place_of_the_signature(board, board2):
    envelope = esign.send(
        actor=board,
        title="Landscaping agreement",
        kind="general",
        signers=esign.resolve(esign.parse_lines([f"person:{person_of(board2).pk}"]))[0],
        file=real_pdf(),
        spot_preset="last_left",
    )
    before = SignerSlot.objects.unscoped("t").get(envelope=envelope).spot
    new = esign.new_version(envelope, actor=board, file=real_pdf())
    assert SignerSlot.objects.unscoped("t").get(envelope=new).spot == before
    assert esign._carried((2, 1, 2, 3, 4), 2, 5) == (5, 1, 2, 3, 4)  # still the last page
    assert esign._carried((3, 1, 2, 3, 4), 4, 2) is None  # its page is gone


def test_a_refused_place_files_nothing(board, board2, monkeypatch):
    from documents.models import Document

    def refused(*args):
        raise esign.EsignError("The last page is larger than 11 x 17 inches.")

    monkeypatch.setattr(esign, "spots_for_preset", refused)
    with pytest.raises(esign.EsignError, match="11 x 17"):
        esign.send(
            actor=board,
            title="A big plan",
            kind="general",
            signers=esign.resolve(esign.parse_lines([f"person:{person_of(board2).pk}"]))[0],
            file=real_pdf(),
            spot_preset="last_left",
        )
    assert not Document.objects.unscoped("t").filter(title="A big plan").exists()


def _locked_pdf() -> bytes:
    writer = PdfWriter()
    writer.add_blank_page(width=612, height=792)
    writer.encrypt("fictional", algorithm="RC4-128")
    out = io.BytesIO()
    writer.write(out)
    return out.getvalue()


@pytest.mark.parametrize(
    ("data", "words"),
    [
        (_locked_pdf(), "password-protected"),
        (b"%PDF-1.4 cut off", "could not be read"),
        (b"not a PDF at all", "do not match its type"),
    ],
    ids=["protected", "damaged", "not_a_pdf"],
)
def test_an_upload_that_cannot_be_read_is_refused_in_words(board, board2, data, words):
    """SIR-3001, SIR-3503: with a place for the signatures chosen."""
    from documents.models import Document

    with pytest.raises(esign.EsignError, match=words):
        esign.send(
            actor=board,
            title="A locked file",
            kind="general",
            signers=esign.resolve(esign.parse_lines([f"person:{person_of(board2).pk}"]))[0],
            file=SimpleUploadedFile("plan.pdf", data, content_type="application/pdf"),
            spot_preset="last_left",
        )
    assert not Document.objects.unscoped("t").filter(title="A locked file").exists()


def test_a_crop_box_bigger_than_the_page_counts_as_the_page():
    writer = PdfWriter()
    writer.add_blank_page(width=612, height=792).cropbox = RectangleObject((-100, -100, 712, 892))
    writer.add_blank_page(width=612, height=792).cropbox = RectangleObject((900, 900, 950, 950))
    for page in writer.pages:
        assert esign_pdf._seen(page) == (0.0, 0.0, 612.0, 792.0)
    # Corners the other way round, and a rotation kept as its own object.
    page = writer.pages[0]
    page.mediabox = page.cropbox = RectangleObject((612, 792, 0, 0))
    page[NameObject("/Rotate")] = writer._add_object(NumberObject(90))
    assert esign_pdf._seen(page) == (0.0, 0.0, 612.0, 792.0)
    while len(writer.pages) > 1:
        writer.remove_page(1)
    out = io.BytesIO()
    writer.write(out)
    assert esign_pdf.last_page_size(out.getvalue()) == (1, 792.0, 612.0)


def _cropped() -> bytes:
    writer = PdfWriter()
    page = writer.add_blank_page(width=612, height=792)
    page.cropbox = RectangleObject((100, 200, 500, 700))
    out = io.BytesIO()
    writer.write(out)
    return out.getvalue()


def test_a_place_on_a_cropped_page_is_on_what_is_seen():
    data = _cropped()
    assert esign_pdf.last_page_size(data) == (1, 400.0, 500.0)
    art = signature_art.from_style("dancing", "Morgan Fictional")
    logo = signature_art.logo_block(art.png)
    built = esign_pdf.build(
        data,
        pdf.render([("normal", "Certificate")]),
        ref="S-ABCDEFGH23",
        fingerprint="0" * 64,
        title="t",
        stamps=[(1, 10.0, 20.0, 150.0, 24.0, logo)],
    )
    content = PdfReader(io.BytesIO(built)).pages[0].get_contents().get_data()
    moves = [
        [float(x) for x in line.split()[:6]]
        for line in content.split(b"\n")
        if line.endswith(b" cm")
    ]
    assert [1, 0, 0, 1, 100, 200] in moves


def test_a_signature_block_never_loses_its_picture():
    logo = signature_art.logo_block(signature_art.from_style("dancing", "Casey Madeup").png)
    box = pdf.SignatureBox(key=1, logo=logo, width=150, height=24)
    with pytest.raises(ValueError, match="stamped later"):
        pdf.SignatureCell(box=box, name="Casey Madeup")
    with pytest.raises(ValueError, match="no signature picture"):
        pdf.flow_pages([("signature", box)])
    placed = ("placed", [[pdf.PlacedImage(72, 72, 150, 24, logo)]])
    page = PdfReader(io.BytesIO(pdf.render_parts([placed]))).pages[0]
    assert len(page.images) == 1


def test_a_second_finger_never_joins_the_strokes():
    source = Path("static/js/signature-pad.js").read_text()
    down = source.split('"pointerdown"')[1].split('"pointermove"')[0]
    move = source.split('"pointermove"')[1].split("function end")[0]
    end = source.split("function end")[1].split("save();")[0]
    assert "if (current) return;" in down
    assert "event.pointerId !== pointer" in move and "event.pointerId !== pointer" in end


# --- The public Verify page -----------------------------------------------------------------


def test_verify_names_the_name_signed_under(signed, board2):
    envelope = bl.state(signed).envelope
    person = person_of(board2)
    before = person.display_name
    person.first_name = "Renamed"
    person.save()
    answer = public_verify.check_code(envelope.ref)
    assert before in [name for name, _office in answer.signers]


def test_verify_needs_the_form_token_and_its_own_size_limit(settings):
    strict = Client(enforce_csrf_checks=True)
    url = reverse("public_verify")
    assert strict.post(url, {"code": "S-ABCDEFGH23"}).status_code == 403
    strict.get(url)
    token = strict.cookies["csrftoken"].value
    ok = strict.post(url, {"code": "S-ABCDEFGH23", "csrfmiddlewaretoken": token})
    assert ok.status_code == 200
    settings.DOCUMENT_MAX_BYTES = 10 * esign.VERIFY_MAX_BYTES
    big = Client().post(
        url,
        data=b"",
        content_type="multipart/form-data; boundary=x",
        CONTENT_LENGTH=str(esign.VERIFY_MAX_BYTES * 2),
    )
    assert b"too large" in big.content


def test_wrong_guesses_never_fill_the_log(client, monkeypatch):
    monkeypatch.setattr(public_verify, "NO_MATCH_RECORDS", 3)
    for _ in range(6):
        public_verify.check_code("S-ABCDEFGH23")
    assert AuditEvent.objects.filter(action="esign.verified").count() == 3


@pytest.mark.parametrize(
    ("address", "counted"),
    [
        ("203.0.113.9", "203.0.113.9"),
        ("::ffff:203.0.113.9", "203.0.113.9"),
        ("2001:db8:1:2:aaaa::1", "2001:db8:1:2::/64"),
        ("2001:db8:1:2:bbbb::9", "2001:db8:1:2::/64"),
        ("-", "-"),
    ],
)
def test_a_limit_counts_an_ipv6_network_once(address, counted):
    assert net.network_of(address) == counted


def test_a_whole_ipv6_network_shares_one_limit(client):
    url = reverse("public_verify")
    codes = [
        client.post(url, {"code": "S-ABCDEFGH23"}, REMOTE_ADDR=f"2001:db8:1:2::{n:x}").status_code
        for n in range(1, 23)
    ]
    assert codes[:20] == [200] * 20 and codes[20:] == [429, 429]
    other = client.post(url, {"code": "S-ABCDEFGH23"}, REMOTE_ADDR="2001:db8:1:3::1")
    assert other.status_code == 200


def test_the_test_copy_hides_a_letters_closing_words():
    from core import maskcopy_fields as fields

    assert fields.FIELDS["documents.BoardLetterVersion"]["closing"] == fields.TEXT


def test_the_signing_flow_still_reaches_a_mailed_letter(client, board, board2, live):
    letter = agreed_letter(board, board2)
    envelope = bl.send_for_signing(letter, actor=board)
    sign_all(client, envelope, [board, board2])
    event = live(letter)
    kinds = [e.kind for e in bl.state(letter).events]
    assert kinds[-2:] == ["sending", "mailed_service"] and event.live


@pytest.mark.parametrize("page", ["vendor_onboarding_start", "amendment_photo_start"])
def test_the_other_public_links_count_an_ipv6_connection_once(client, monkeypatch, page):
    """SIR-3511: a new address from the same /64 is the same visitor."""
    from core.models import FeatureSetting
    from governance import amendment_paper_views
    from operations import onboarding_views

    FeatureSetting.objects.update_or_create(key="vendor_onboarding", defaults={"enabled": True})

    counted = []

    def note(kind, key):
        counted.append((kind, key))
        return True  # over the limit: the page stops there

    monkeypatch.setattr(onboarding_views, "limited", note)
    monkeypatch.setattr(amendment_paper_views, "_limited", note)
    for address in ("2001:db8:1:2::1", "2001:db8:1:2:ffff::9"):
        response = client.get(reverse(page, args=["1-" + "x" * 43]), REMOTE_ADDR=address)
        assert response.status_code == 429, response.status_code
    assert counted == [("open_ip", "2001:db8:1:2::/64")] * 2


def test_sign_in_counts_an_ipv6_connection_once(rf):
    """SIR-3105: the sign-in limits and the phone code limits too."""
    from accounts import phone_signin
    from accounts.adapter import AccountAdapter

    seen = [rf.get("/", REMOTE_ADDR=a) for a in ("2001:db8:1:2::1", "2001:db8:1:2:ffff::9")]
    adapter = AccountAdapter()
    assert {adapter.get_client_ip(r) for r in seen} == {"2001:db8:1:2::/64"}
    assert len({phone_signin._ip_hash(r) for r in seen}) == 1
