"""Click where each signature goes on a PDF (D-ESIGN-PLACE, owner
2026-12-22): the draft, the pages drawn by the worker, the places checked
against the PDF itself, sending once, whose draft it is, and the stamp at the
place clicked on cropped and turned pages. Fictional data only; no network."""

from __future__ import annotations

import datetime
import io
import json
import shutil

import pytest
from django.core.exceptions import PermissionDenied
from django.core.files.uploadedfile import SimpleUploadedFile
from django.urls import reverse
from django.utils import timezone
from PIL import Image
from pypdf import PdfReader, PdfWriter
from pypdf.generic import RectangleObject

from audit.models import AuditEvent
from community import scantext
from community.models import BoardSeat, Role
from community.tests.factories import LotFactory, make_member
from core.scoping import system_access
from documents import esign, esign_pdf, esign_place
from documents import services as documents
from documents.models import (
    Document,
    SignatureEnvelope,
    SignerSlot,
    SigningDraft,
    SigningDraftPage,
)
from documents.tests.test_esign import fresh, name_of, person_of, real_pdf, sign_via_page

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
def signer2():
    return make_member(board=True)


@pytest.fixture
def library_doc(board):
    return documents.create_document(
        title="Code of conduct",
        category="policies",
        visibility="board",
        file=real_pdf(pages=3),
        actor=board,
    )


@pytest.fixture
def asked(monkeypatch):
    """The page ids asked from the worker."""
    from documents.tasks import draw_signing_page

    out: list[int] = []
    monkeypatch.setattr(draw_signing_page, "defer", lambda page_id: out.append(page_id))
    return out


def form(doc, signers, **kw):
    out = {
        "title": "Code of conduct 2027",
        "kind": "conduct",
        "document": doc.pk if doc else "",
        "category": "other",
        "order": "any",
        "spot_preset": "place",
    }
    out |= {f"signer_{i}": f"person:{person_of(u).pk}" for i, u in enumerate(signers, start=1)}
    return out | kw


def start(board, doc, signers, **kw):
    return esign_place.start(
        actor=board,
        title=kw.pop("title", "Code of conduct 2027"),
        kind="conduct",
        lines=[f"person:{person_of(u).pk}" for u in signers],
        document=doc,
        **kw,
    )


def places(*rows) -> str:
    return json.dumps(
        [{"person": person_of(u).pk, "page": p, "x": x, "y": y} for u, p, x, y in rows]
    )


def seen(draft) -> str:
    return esign_place.signers_now(draft)[2]


def slot_of(envelope, user) -> SignerSlot:
    return SignerSlot.objects.unscoped("test").get(envelope=envelope, user=user)


def blank(data: bytes, number: int) -> bytes:
    """A white picture the size Ghostscript would draw."""
    width, height = esign_pdf.page_size(data, number)
    out = io.BytesIO()
    k = scantext.IMAGE_DPI / 72
    Image.new("L", (round(width * k), round(height * k)), 255).save(out, "PNG")
    return out.getvalue()


# --- From the send form to the envelope ----------------------------------------------------


def test_an_upload_is_placed_page_by_page_and_sent_with_the_places(
    client, board, signer1, signer2, asked, django_capture_on_commit_callbacks
):
    fresh(client, board)
    data = form(None, [signer1, signer2], message="Please sign by Friday.")
    with django_capture_on_commit_callbacks(execute=True):
        response = client.post(
            reverse("signature_new"), data | {"file": real_pdf("agreement.pdf", pages=3)}
        )
    draft = SigningDraft.objects.get()
    assert response["Location"] == reverse("signature_place", args=[draft.pk])
    assert not SignatureEnvelope.objects.exists(), "nobody is asked to sign yet"
    assert draft.document.visibility == "board" and draft.pages == 3
    # The last page is asked from the worker, never drawn in the request.
    page = SigningDraftPage.objects.get()
    assert (page.number, asked) == (3, [page.pk])

    html = client.get(response["Location"]).content.decode()
    assert name_of(signer1) in html and name_of(signer2) in html and 'data-pages="3"' in html
    ask = reverse("signature_place_page", args=[draft.pk, 3])
    assert client.post(ask).json() == {"state": "waiting"}
    assert esign_place.draw(page.pk, image=blank) == "drawn"
    answer = client.post(ask).json()
    assert answer["state"] == "ready" and (answer["width"], answer["height"]) == (612, 792)
    picture = client.get(answer["src"])
    assert picture["Content-Type"] == "image/png" and picture["Cache-Control"] == (
        "private, no-store"
    )

    where = places((signer1, 3, 0.5, 0.75), (signer2, 1, 0.1, 0.5))
    response = client.post(
        reverse("signature_place", args=[draft.pk]),
        {"action": "send", "places": where, "seen": seen(draft)},
    )
    envelope = SignatureEnvelope.objects.get()
    assert response["Location"] == reverse("signature_detail", args=[envelope.pk])
    assert slot_of(envelope, signer1).spot == (3, 306.0, 198.0, esign.SPOT_W, esign.SPOT_H)
    assert slot_of(envelope, signer2).spot == (1, 61.2, 396.0, esign.SPOT_W, esign.SPOT_H)
    assert envelope.message == "Please sign by Friday."
    assert not SigningDraft.objects.exists() and not SigningDraftPage.objects.exists()
    detail = client.get(response["Location"]).content.decode()
    assert "signature on page 3" in detail


def test_the_library_document_is_used_as_it_is(client, board, signer1, library_doc, asked):
    fresh(client, board)
    with system_access("test"):
        before = Document.objects.count()
    client.post(reverse("signature_new"), form(library_doc, [signer1]))
    draft = SigningDraft.objects.get()
    assert draft.version_id == library_doc.current_version_id
    with system_access("test"):
        assert Document.objects.count() == before


def test_a_refused_form_or_file_files_nothing(client, board, signer1, asked):
    fresh(client, board)
    with system_access("test"):
        before = Document.objects.count()
    yesterday = timezone.localdate() - datetime.timedelta(days=1)
    broken = SimpleUploadedFile("x.pdf", b"%PDF-1.7\nnot a pdf", content_type="application/pdf")
    for extra in (
        {"file": broken},
        {"file": SimpleUploadedFile("x.pdf", b"<html>", content_type="application/pdf")},
        {"file": real_pdf(), "due_on": yesterday.isoformat()},
        {},
        {"file": real_pdf(), "signer_1": ""},
    ):
        response = client.post(reverse("signature_new"), form(None, [signer1]) | extra)
        assert response.status_code == 200, extra
    assert not SigningDraft.objects.exists()
    with system_access("test"):
        assert Document.objects.count() == before


def test_one_signer_without_a_place_signs_on_the_certificate_only(
    board, signer1, signer2, library_doc, asked
):
    draft = start(board, library_doc, [signer1, signer2])
    envelope = esign_place.send(
        draft, actor=board, places=places((signer2, 2, 0.2, 0.4)), seen=seen(draft)
    )
    assert slot_of(envelope, signer1).spot is None
    assert slot_of(envelope, signer2).spot[0] == 2


def test_no_place_at_all_is_refused_and_the_page_keeps_what_was_placed(
    client, board, signer1, signer2, library_doc, asked
):
    draft = start(board, library_doc, [signer1, signer2])
    fresh(client, board)
    url = reverse("signature_place", args=[draft.pk])
    data = {"action": "send", "places": "[]", "seen": seen(draft)}
    assert "place at least one signature" in client.post(url, data).content.decode()
    # On top of each other: refused, and both are still where they were put.
    where = places((signer1, 3, 0.5, 0.75), (signer2, 3, 0.52, 0.751))
    response = client.post(url, data | {"places": where})
    assert "on top of each other" in response.content.decode()
    assert response.context["places"] == where
    assert not SignatureEnvelope.objects.exists() and SigningDraft.objects.exists()


# --- The places ----------------------------------------------------------------------------


def test_a_place_at_the_edge_is_kept_inside_the_page_and_above_the_footer(
    board, signer1, library_doc
):
    data, pages = esign._sendable(library_doc.current_version)
    signers, _ = esign.resolve([("person", person_of(signer1).pk)])
    key = person_of(signer1).pk
    [low] = esign_place.spots(data, pages, signers, {key: (1, 1.0, 1.0)})
    assert low == (1, 612 - esign.SPOT_W, esign_place.FOOT, esign.SPOT_W, esign.SPOT_H)
    [top] = esign_place.spots(data, pages, signers, {key: (1, 0.0, 0.0)})
    assert top == (1, 0.0, 792 - esign.SPOT_H, esign.SPOT_W, esign.SPOT_H)
    for page in (0, 4, -1):
        with pytest.raises(esign.EsignError):
            esign_place.spots(data, pages, signers, {key: (page, 0.5, 0.5)})


@pytest.mark.parametrize(
    "raw",
    [
        "{",
        "{}",
        "[1]",
        "[" * 5000,
        '[{"person": "1", "page": 1, "x": 0.1, "y": 0.1}]',
        '[{"person": 1, "page": 1.5, "x": 0.1, "y": 0.1}]',
        '[{"person": 1, "page": true, "x": 0.1, "y": 0.1}]',
        '[{"person": 1, "page": 1, "x": NaN, "y": 0.1}]',
        '[{"person": 1, "page": 1, "x": 1e999, "y": 0.1}]',
        '[{"person": 1, "page": 1, "x": -0.1, "y": 0.1}]',
        '[{"person": 1, "page": 1, "x": 0.1}]',
        '[{"person": 1, "page": 1, "x": 0, "y": 0}, {"person": 1, "page": 2, "x": 0, "y": 0}]',
        json.dumps([{"person": n, "page": 1, "x": 0, "y": 0} for n in range(41)]),
        " " * 20_001,
    ],
    ids=[
        "not JSON",
        "not a list",
        "not places",
        "nested too deep",
        "person as text",
        "half a page",
        "page true",
        "not a number",
        "infinite",
        "off the page",
        "no y",
        "one person twice",
        "too many",
        "too long",
    ],
)
def test_places_that_are_not_plain_numbers_are_refused(raw):
    with pytest.raises(esign.EsignError):
        esign_place.read_places(raw)


# --- What may change while a draft is open --------------------------------------------------


def test_signers_who_changed_are_shown_before_anyone_is_asked(
    client, board, signer1, signer2, library_doc, asked
):
    """The page showed two signers; one leaves the board before Send."""
    draft = esign_place.start(
        actor=board, title="", kind="conduct", lines=["board"], document=library_doc
    )
    code = seen(draft)
    with system_access("test"):
        BoardSeat.objects.filter(person=person_of(signer2)).update(
            ended_on=timezone.localdate() - datetime.timedelta(days=1)
        )
    fresh(client, board)
    url = reverse("signature_place", args=[draft.pk])
    where = places((signer1, 3, 0.5, 0.75), (signer2, 3, 0.1, 0.75))
    response = client.post(url, {"action": "send", "places": where, "seen": code})
    assert "The signers changed" in response.content.decode()
    assert not SignatureEnvelope.objects.exists()
    assert person_of(signer2) not in [s.person for s in response.context["signers"]]
    response = client.post(
        url, {"action": "send", "places": where, "seen": response.context["seen"]}
    )
    envelope = SignatureEnvelope.objects.get()
    assert slot_of(envelope, signer1).spot[0] == 3
    assert not SignerSlot.objects.unscoped("test").filter(envelope=envelope, user=signer2).exists()


def test_a_signer_named_who_left_the_board_leaves_the_page_open_to_put_away(
    client, board, signer1, library_doc, asked
):
    draft = start(board, library_doc, [signer1])
    with system_access("test"):
        BoardSeat.objects.filter(person=person_of(signer1)).update(
            ended_on=timezone.localdate() - datetime.timedelta(days=1)
        )
    fresh(client, board)
    url = reverse("signature_place", args=[draft.pk])
    html = client.get(url).content.decode()
    assert "Nobody would be asked to sign this now" in html
    assert client.post(url, {"action": "discard"})["Location"] == reverse("signatures")
    assert not SigningDraft.objects.exists()


def test_a_newer_version_of_the_document_needs_new_places(board, signer1, library_doc, asked):
    draft = start(board, library_doc, [signer1])
    documents.add_version(library_doc, file=real_pdf(pages=3, text="Changed"), actor=board)
    with pytest.raises(esign.EsignError, match="newer version"):
        esign_place.send(
            draft, actor=board, places=places((signer1, 3, 0.5, 0.75)), seen=seen(draft)
        )
    assert not SignatureEnvelope.objects.exists() and SigningDraft.objects.exists()


def test_a_due_date_that_passed_is_said_plainly(board, signer1, library_doc, asked):
    draft = start(board, library_doc, [signer1], due_on=timezone.localdate())
    SigningDraft.objects.update(due_on=timezone.localdate() - datetime.timedelta(days=1))
    with pytest.raises(esign.EsignError, match="due date passed"):
        esign_place.send(
            draft, actor=board, places=places((signer1, 3, 0.5, 0.75)), seen=seen(draft)
        )


def test_send_pressed_twice_sends_once(board, signer1, library_doc, asked):
    draft = start(board, library_doc, [signer1])
    args = {"actor": board, "places": places((signer1, 3, 0.5, 0.75)), "seen": seen(draft)}
    again = SigningDraft.objects.get(pk=draft.pk)
    esign_place.send(draft, **args)
    with pytest.raises(esign.EsignError, match="already sent"):
        esign_place.send(again, **args)
    assert SignatureEnvelope.objects.count() == 1


# --- Whose draft it is ---------------------------------------------------------------------


def test_a_draft_is_its_senders_alone(client, board, signer1, library_doc, asked):
    draft = start(board, library_doc, [signer1])
    esign_place.draw(SigningDraftPage.objects.get().pk, image=blank)
    owner = make_member(lots=[LotFactory()])
    manager = make_member(roles=[Role.MANAGER])
    where = {"action": "send", "places": places((signer1, 3, 0.5, 0.75)), "seen": seen(draft)}
    for user in (signer1, owner, manager):
        fresh(client, user)
        assert client.get(reverse("signature_place", args=[draft.pk])).status_code == 404
        assert client.post(reverse("signature_place", args=[draft.pk]), where).status_code == 404
        for name, how in (("page", client.post), ("picture", client.get)):
            url = reverse(f"signature_place_{name}", args=[draft.pk, 3])
            assert how(url).status_code == 404, (user, name)
        if user is not signer1:
            with pytest.raises(PermissionDenied):
                start(user, library_doc, [signer1])
            with pytest.raises(PermissionDenied):
                esign_place.send(draft, actor=user, places="[]", seen="")
    with pytest.raises(esign.EsignError):  # another board member, past the page
        esign_place.send(draft, actor=signer1, places=where["places"], seen=where["seen"])
    fresh(client, signer1)
    assert "Not sent yet" not in client.get(reverse("signatures")).content.decode()
    assert not SignatureEnvelope.objects.exists()


def test_the_sender_finds_the_draft_again_and_puts_it_away(
    client, board, signer1, library_doc, asked
):
    draft = start(board, library_doc, [signer1])
    fresh(client, board)
    html = client.get(reverse("signatures")).content.decode()
    assert "Not sent yet" in html and reverse("signature_place", args=[draft.pk]) in html
    client.post(reverse("signature_place", args=[draft.pk]), {"action": "discard"})
    assert not SigningDraft.objects.exists()
    with system_access("test"):
        assert Document.objects.filter(pk=library_doc.pk).exists()
    kinds = AuditEvent.objects.filter(action__startswith="esign.placing").order_by("id")
    assert [(e.action, set(e.metadata)) for e in kinds] == [
        ("esign.placing_started", {"draft_id", "document_id"}),
        ("esign.placing_dropped", {"draft_id"}),
    ]


def test_drafts_nobody_came_back_to_are_deleted_after_a_week(board, signer1, library_doc, asked):
    old, new = (start(board, library_doc, [signer1]) for _ in range(2))
    SigningDraft.objects.filter(pk=old.pk).update(
        created_at=timezone.now() - datetime.timedelta(days=esign_place.KEEP_DAYS, hours=1)
    )
    assert esign_place.purge() == 1
    assert [d.pk for d in SigningDraft.objects.all()] == [new.pk]
    assert SigningDraftPage.objects.count() == 1


# --- The pages' pictures -------------------------------------------------------------------


def test_a_page_is_asked_once_and_again_only_when_it_never_came(
    board, signer1, library_doc, asked, django_capture_on_commit_callbacks
):
    with django_capture_on_commit_callbacks(execute=True):
        draft = start(board, library_doc, [signer1])
        esign_place.ask_page(draft, 3)
        esign_place.ask_page(draft, 1)
    assert len(asked) == 2
    SigningDraftPage.objects.filter(number=3).update(
        asked_at=timezone.now() - esign_place.ASK_AGAIN - datetime.timedelta(seconds=1)
    )
    with django_capture_on_commit_callbacks(execute=True):
        esign_place.ask_page(draft, 3)
        esign_place.ask_page(draft, 3)
    assert len(asked) == 3
    for number in (0, 4):
        with pytest.raises(esign.EsignError):
            esign_place.ask_page(draft, number)


def test_a_page_that_cannot_be_drawn_says_so(client, board, signer1, library_doc, asked):
    draft = start(board, library_doc, [signer1])
    row = SigningDraftPage.objects.get()

    def broken(data, number):
        raise OSError("no")

    def wrong_shape(data, number):
        out = io.BytesIO()
        Image.new("L", (400, 400), 255).save(out, "PNG")
        return out.getvalue()

    fresh(client, board)
    url = reverse("signature_place_page", args=[draft.pk, 3])
    for image in (broken, wrong_shape, lambda data, number: None):
        SigningDraftPage.objects.update(problem="", png=b"")
        assert esign_place.draw(row.pk, image=image) == "unreadable"
        assert client.post(url).json()["state"] == "problem"
    assert client.get(reverse("signature_place_picture", args=[draft.pk, 3])).status_code == 404


def sized_pdf(width, height):
    writer = PdfWriter()
    writer.add_blank_page(width, height)
    out = io.BytesIO()
    writer.write(out)
    return SimpleUploadedFile("sized.pdf", out.getvalue(), content_type="application/pdf")


@pytest.mark.parametrize("size", [(3000, 2000), (120, 792), (612, 50)])
def test_a_page_too_small_or_too_large_takes_no_signature(board, signer1, asked, size):
    doc = documents.create_document(
        title="Plan", category="other", visibility="board", file=sized_pdf(*size), actor=board
    )
    draft = start(board, doc, [signer1])
    assert esign_place.draw(SigningDraftPage.objects.get().pk, image=blank) == "size"
    with pytest.raises(esign.EsignError, match="too small or too large"):
        esign_place.send(
            draft, actor=board, places=places((signer1, 1, 0.5, 0.75)), seen=seen(draft)
        )


# --- What is clicked is where it prints -----------------------------------------------------


def turned_and_cropped(rotate: int, crop) -> bytes:
    """One page with a black square whose left foot corner is the target."""
    from core import pdf as portal_pdf

    page = PdfReader(
        io.BytesIO(
            portal_pdf.render_placed(
                [[portal_pdf.Text(320, 420, "TARGET", size=10)]], width=612, height=792, title="t"
            )
        )
    ).pages[0]
    writer = PdfWriter()
    page = writer.add_page(page)
    if crop:
        page.cropbox = RectangleObject(crop)
    if rotate:
        page.rotate(rotate)
    out = io.BytesIO()
    writer.write(out)
    return out.getvalue()


def ink(png: bytes, dark: int = 128) -> tuple[int, int, int, int]:
    """The box around the dark pixels of a page's picture."""
    with Image.open(io.BytesIO(png)) as image:
        return image.convert("L").point(lambda v: 255 if v < dark else 0).getbbox()


@pytest.mark.skipif(shutil.which("gs") is None, reason="Ghostscript is in the portal's image")
@pytest.mark.parametrize("crop", [None, (100, 150, 560, 700)])
@pytest.mark.parametrize("rotate", [0, 90, 180, 270])
def test_the_signature_prints_where_it_was_clicked(
    client, board, signer1, asked, rotate, crop, monkeypatch
):
    """Ghostscript's picture of the page and the signed PDF agree, also for a
    page that is turned or cropped."""
    original = turned_and_cropped(rotate, crop)
    doc = documents.create_document(
        title="Turned",
        category="other",
        visibility="board",
        file=SimpleUploadedFile("t.pdf", original, content_type="application/pdf"),
        actor=board,
    )
    draft = start(board, doc, [signer1])
    row = SigningDraftPage.objects.get()
    assert esign_place.draw(row.pk) == "drawn"
    row.refresh_from_db()
    with Image.open(io.BytesIO(bytes(row.png))) as image:
        w_px, h_px = image.size
    left, _top, _right, bottom = ink(bytes(row.png))
    # Click two signature heights under the word, at its left end.
    x, y = left / w_px, (bottom + 60) / h_px
    envelope = esign_place.send(
        draft, actor=board, places=places((signer1, 1, x, y)), seen=seen(draft)
    )
    esign.adopt(actor=signer1, style="dancing")
    response = client  # signed on the signer's own page, with the saved picture
    fresh(response, signer1)
    slot = slot_of(envelope, signer1)
    response.post(
        reverse("signature_sign", args=[slot.pk]),
        {
            "action": "sign",
            "consent": "on",
            "typed_name": name_of(signer1),
            "fingerprint": envelope.original_sha256,
            "picture": "saved",
        },
    )
    from documents.tests.test_esign import signed_bytes

    signed = scantext.page_image(signed_bytes(envelope), 1, as_seen=True)
    with Image.open(io.BytesIO(signed)) as image:
        assert image.size == (w_px, h_px)
        k = scantext.IMAGE_DPI / 72
        # The strip under the word, down to a little below the click.
        strip = image.convert("L").crop((0, bottom + 4, w_px, bottom + 70))
    found = strip.point(lambda v: 255 if v < 128 else 0).getbbox()
    assert found is not None, "the signature is on the page"
    assert abs(found[0] - left) <= 4 * k, "it starts where it was clicked"
    assert abs((found[3] + 4) - 60) <= 4 * k, "it rests on the click"


def test_a_changed_document_keeps_the_places(board, signer1, library_doc, asked):
    """Send the new version: the same spot on the same page, or on the new
    last page when it was on the last one."""
    draft = start(board, library_doc, [signer1, board])
    envelope = esign_place.send(
        draft,
        actor=board,
        places=places((signer1, 3, 0.5, 0.75), (board, 2, 0.1, 0.5)),
        seen=seen(draft),
    )
    new = esign.new_version(envelope, actor=board, file=real_pdf(pages=5, text="Longer"))
    assert slot_of(new, signer1).spot == (5, 306.0, 198.0, esign.SPOT_W, esign.SPOT_H)
    assert slot_of(new, board).spot[0] == 2


def test_signing_works_with_a_place_and_no_picture(client, board, signer1, library_doc, asked):
    draft = start(board, library_doc, [signer1])
    envelope = esign_place.send(
        draft, actor=board, places=places((signer1, 3, 0.5, 0.75)), seen=seen(draft)
    )
    assert sign_via_page(client, signer1, envelope).status_code == 302
    assert esign.state(envelope).status == esign.COMPLETED
