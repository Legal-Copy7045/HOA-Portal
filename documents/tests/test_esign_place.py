"""Click where each signature goes on a PDF (D-ESIGN-PLACE, owner
2026-12-22): the draft, the pages drawn by the worker, the places checked
against the PDF itself, sending once, whose draft it is, and the stamp at the
place clicked on cropped and turned pages. Fictional data only; no network."""

from __future__ import annotations

import datetime
import io
import json
import shutil
from pathlib import Path
from types import SimpleNamespace

import pytest
from django.core.exceptions import PermissionDenied
from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import IntegrityError
from django.urls import reverse
from django.utils import timezone
from PIL import Image
from pypdf import PdfReader, PdfWriter
from pypdf.generic import ArrayObject, NameObject, NumberObject, RectangleObject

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
    assert "signature goes on page 3" in detail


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


def test_two_pictures_of_the_largest_size_never_touch(library_doc, signer1, signer2):
    from documents import signature_art

    script = Path("static/js/signature-place.js").read_text()  # the page warns at the same distance
    near = f"NEAR_X = {esign_place.NEAR_X:.0f}, NEAR_Y = {esign_place.NEAR_Y:.0f};"
    assert near in script
    data, pages = esign._sendable(library_doc.current_version)
    signers, _ = esign.resolve([("person", person_of(u).pk) for u in (signer1, signer2)])
    one, two = (person_of(u).pk for u in (signer1, signer2))
    assert esign_place.NEAR_X >= signature_art.MAX_W * signature_art.PT_PER_PX
    assert esign_place.NEAR_Y >= signature_art.PEN_HEIGHT
    for x, y, fine in ((102, 0, False), (0, 18, False), (105, 0, True), (0, 21, True)):
        where = {one: (1, 0.1, 0.5), two: (1, 0.1 + x / 612, 0.5 + y / 792)}
        if fine:
            assert all(esign_place.spots(data, pages, signers, where))
        else:
            with pytest.raises(esign.EsignError, match="on top of each other"):
                esign_place.spots(data, pages, signers, where)


def test_the_signing_page_links_to_the_page_the_signature_goes_on(
    client, board, library_doc, signer1, asked
):
    draft = start(board, library_doc, [signer1])
    envelope = esign_place.send(
        draft, actor=board, places=places((signer1, 2, 0.1, 0.5)), seen=seen(draft)
    )
    fresh(client, signer1)
    page = client.get(reverse("signature_sign", args=[slot_of(envelope, signer1).pk]))
    link = reverse("signature_original", args=[envelope.pk]) + "#page=2"
    assert f'href="{link}"' in page.content.decode()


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
            ended_on=timezone.localdate() - datetime.timedelta(days=1),
            end_reason="resigned",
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
            ended_on=timezone.localdate() - datetime.timedelta(days=1),
            end_reason="resigned",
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
        # As for one already sent: nothing is said about whose it is.
        answer = client.post(reverse("signature_place", args=[draft.pk]), where)
        assert answer.status_code == (404 if user in (owner, manager) else 302)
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

    def wrong_shape(data, number):
        out = io.BytesIO()
        Image.new("L", (400, 400), 255).save(out, "PNG")
        return out.getvalue()

    fresh(client, board)
    url = reverse("signature_place_page", args=[draft.pk, 3])
    for image in (wrong_shape, lambda data, number: None):
        SigningDraftPage.objects.update(problem="", png=b"")
        assert esign_place.draw(row.pk, image=image) == "unreadable"
        assert client.post(url).json()["state"] == "problem"
    assert client.get(reverse("signature_place_picture", args=[draft.pk, 3])).status_code == 404


def test_a_drawing_that_failed_in_passing_is_tried_again(
    client, board, signer1, library_doc, asked, django_capture_on_commit_callbacks
):
    """The file store or a busy worker: not kept against the page."""
    draft = start(board, library_doc, [signer1])
    row = SigningDraftPage.objects.get()

    def broken(data, number):
        raise OSError("no")

    asked.clear()
    assert esign_place.draw(row.pk, image=broken) == "try later"
    fresh(client, board)
    url = reverse("signature_place_page", args=[draft.pk, 3])
    with django_capture_on_commit_callbacks(execute=True):
        assert client.post(url).json() == {"state": "waiting"}
    assert asked == []  # not at once
    SigningDraftPage.objects.update(
        asked_at=timezone.now() - esign_place.ASK_AGAIN - datetime.timedelta(seconds=1)
    )
    with django_capture_on_commit_callbacks(execute=True):
        client.post(url)
    assert asked == [row.pk]
    assert esign_place.draw(row.pk, image=blank) == "drawn"
    assert client.post(url).json()["state"] == "ready"


def test_a_failure_never_replaces_a_picture_another_job_drew(board, signer1, library_doc, asked):
    start(board, library_doc, [signer1])
    row = SigningDraftPage.objects.get()

    def beaten(data, number):  # the same page, drawn by a second job meanwhile
        assert esign_place.draw(row.pk, image=blank) == "drawn"
        return None

    esign_place.draw(row.pk, image=beaten)
    row.refresh_from_db()
    assert row.png and not row.problem


def test_an_upload_waiting_for_its_scan_is_filed_once_and_sent_after_it(
    client, board, signer1, asked, monkeypatch
):
    monkeypatch.setattr(documents, "downloadable", lambda version: False)
    fresh(client, board)
    data = form(None, [signer1]) | {"file": real_pdf("agreement.pdf", pages=3)}
    response = client.post(reverse("signature_new"), data)
    draft = SigningDraft.objects.get()
    assert response.url == reverse("signature_place", args=[draft.pk])
    assert draft.pages == 3
    answer = client.post(reverse("signature_place_page", args=[draft.pk, 3])).json()
    assert answer["state"] == "waiting" and "malware scan" in answer["words"]
    assert esign_place.draw(SigningDraftPage.objects.get().pk, image=blank) == "try later"
    where = places((signer1, 3, 0.5, 0.75))
    with pytest.raises(esign.EsignError, match="malware scan"):
        esign_place.send(draft, actor=board, places=where, seen=seen(draft))
    monkeypatch.undo()
    assert esign_place.draw(SigningDraftPage.objects.get().pk, image=blank) == "drawn"
    assert esign_place.send(draft, actor=board, places=where, seen=seen(draft)).pk
    with system_access("test"):
        assert Document.objects.count() == 1


def test_opening_the_pages_is_on_the_documents_access_history(
    client, board, signer1, library_doc, asked
):
    draft = start(board, library_doc, [signer1])
    fresh(client, board)
    before = AuditEvent.objects.filter(action="document.viewed").count()
    client.get(reverse("signature_place", args=[draft.pk]))
    assert AuditEvent.objects.filter(action="document.viewed").count() == before + 1


def test_pictures_go_with_a_disposed_file(client, board, signer1, library_doc, asked, monkeypatch):
    from documents import retention

    draft = start(board, library_doc, [signer1])
    esign_place.draw(SigningDraftPage.objects.get().pk, image=blank)
    fresh(client, board)
    url = reverse("signature_place_picture", args=[draft.pk, 3])
    assert client.get(url).status_code == 200
    with monkeypatch.context() as m:
        m.setattr(documents, "downloadable", lambda version: False)
        assert client.get(url).status_code == 404
    due = SimpleNamespace(
        version=draft.version, document=library_doc, basis="", years=7, kept_until=None
    )
    monkeypatch.setattr(retention.DocumentDisposal.objects, "create", lambda **kw: None)
    retention._dispose(due, SimpleNamespace(reason="", proposed_by=board), board)
    assert not SigningDraft.objects.exists()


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
    """Send the new version: a clicked spot stays on its own page, also when
    that was the last one and pages were added after it."""
    draft = start(board, library_doc, [signer1, board])
    envelope = esign_place.send(
        draft,
        actor=board,
        places=places((signer1, 3, 0.5, 0.75), (board, 2, 0.1, 0.5)),
        seen=seen(draft),
    )
    new = esign.new_version(envelope, actor=board, file=real_pdf(pages=5, text="Longer"))
    assert slot_of(new, signer1).spot == (3, 306.0, 198.0, esign.SPOT_W, esign.SPOT_H)
    assert slot_of(new, board).spot[0] == 2
    # Shorter: the page is gone, so that signature is on the certificate only.
    short = esign.new_version(new, actor=board, file=real_pdf(pages=2, text="Shorter"))
    assert slot_of(short, signer1).spot is None
    assert slot_of(short, board).spot[0] == 2


def test_places_that_do_not_fit_a_changed_page_go_to_the_certificate(
    board, signer1, library_doc, asked
):
    draft = start(board, library_doc, [signer1, board])
    envelope = esign_place.send(
        draft,
        actor=board,
        places=places((signer1, 1, 0.3, 0.75), (board, 1, 0.7, 0.75)),
        seen=seen(draft),
    )
    narrow = esign.new_version(envelope, actor=board, file=sized_pdf(200, 792))
    assert slot_of(narrow, signer1).spot[:2] == (1, 50.0)
    assert slot_of(narrow, board).spot is None  # would print over the first


def test_a_place_like_a_presets_keeps_its_page_too(board, signer1, library_doc, asked):
    """Put on this page starts at the same point as the bottom-left choice."""
    draft = start(board, library_doc, [signer1])
    where = places((signer1, 3, 54 / 612, 1 - 96 / 792))
    envelope = esign_place.send(draft, actor=board, places=where, seen=seen(draft))
    assert slot_of(envelope, signer1).spot[1:3] == pytest.approx((54.0, 96.0))
    new = esign.new_version(envelope, actor=board, file=real_pdf(pages=5, text="Longer"))
    assert slot_of(new, signer1).spot[0] == 3


@pytest.mark.parametrize("preset", ["last_left", "last_right"])
def test_a_preset_stays_at_the_foot_of_the_last_page(board, signer1, library_doc, preset):
    envelope = esign.send(
        actor=board,
        title="Code",
        kind="conduct",
        lines=esign.parse_lines([f"person:{person_of(signer1).pk}"]),
        document=library_doc,
        spot_preset=preset,
    )
    assert slot_of(envelope, signer1).spot[0] == 3
    # A wider page first: still the preset at the next change.
    wide = esign.new_version(envelope, actor=board, file=sized_pdf(792, 612))
    x = 54.0 if preset == "last_left" else 792 - 54.0 - esign.SPOT_W
    assert slot_of(wide, signer1).spot[:2] == (1, x)
    new = esign.new_version(wide, actor=board, file=real_pdf(pages=5, text="Longer"))
    assert slot_of(new, signer1).spot[0] == 5


def test_a_file_refused_by_a_later_scan_or_archived_is_said(client, board, signer1, asked):
    from documents.models import VersionScan

    draft = start(board, None, [signer1], file=real_pdf(pages=3))
    where = places((signer1, 3, 0.5, 0.75))
    Document.objects.unscoped("test").update(archived=True)
    with pytest.raises(esign.EsignError, match="archived"):
        esign_place.send(draft, actor=board, places=where, seen=seen(draft))
    VersionScan.objects.create(version=draft.version, result="infected")
    assert esign_place.draw(SigningDraftPage.objects.get().pk, image=blank) == "infected"
    with pytest.raises(esign.EsignError, match="malware scan refused"):
        esign_place.send(draft, actor=board, places=where, seen=seen(draft))
    fresh(client, board)
    answer = client.post(reverse("signature_place_page", args=[draft.pk, 3])).json()
    assert "malware scan refused" in answer["words"]


def test_a_replacement_by_name_signs_on_the_certificate(
    board, signer1, signer2, library_doc, asked
):
    draft = start(board, library_doc, [signer1])
    where = places((signer1, 3, 0.5, 0.75))
    envelope = esign_place.send(draft, actor=board, places=where, seen=seen(draft))
    new = esign.replace_signer(
        slot_of(envelope, signer1), actor=board, person=person_of(signer2), reason="Moved away"
    )
    assert new.spot is None


def test_a_signer_replaced_during_the_upload_is_the_one_asked(
    board, signer1, signer2, library_doc, asked, monkeypatch
):
    draft = start(board, library_doc, [signer1])
    where = places((signer1, 3, 0.5, 0.75))
    envelope = esign_place.send(draft, actor=board, places=where, seen=seen(draft))
    store = documents.add_version

    def slow(*args, **kw):
        esign.replace_signer(
            slot_of(envelope, signer1), actor=board, person=person_of(signer2), reason="Moved"
        )
        return store(*args, **kw)

    monkeypatch.setattr(documents, "add_version", slow)
    new = esign.new_version(envelope, actor=board, file=real_pdf(pages=3, text="Changed"))
    assert [s.slot.user for s in esign.state(new).slots] == [signer2]


def test_an_unreadable_page_is_tried_once_more_later(
    client, board, signer1, library_doc, asked, django_capture_on_commit_callbacks
):
    draft = start(board, library_doc, [signer1])
    row = SigningDraftPage.objects.get()
    esign_place.draw(row.pk, image=lambda data, number: None)
    asked.clear()
    fresh(client, board)
    url = reverse("signature_place_page", args=[draft.pk, 3])
    assert client.post(url).json()["state"] == "problem"
    SigningDraftPage.objects.update(
        asked_at=timezone.now() - esign_place.ASK_AGAIN - datetime.timedelta(seconds=1)
    )
    with django_capture_on_commit_callbacks(execute=True):
        assert client.post(url).json()["state"] == "waiting"
    assert asked == [row.pk]


def test_a_page_asked_while_the_draft_is_sent_is_not_found(
    client, board, signer1, library_doc, asked, monkeypatch
):
    draft = start(board, library_doc, [signer1])

    def gone(**kw):
        raise IntegrityError("the draft is gone")

    fresh(client, board)
    monkeypatch.setattr(SigningDraftPage.objects, "get_or_create", gone)
    url = reverse("signature_place_page", args=[draft.pk, 1])
    assert client.post(url).status_code == 404


@pytest.mark.parametrize(
    ("key", "value"),
    [
        ("/MediaBox", ArrayObject([NumberObject(n) for n in (0, 0, 612)])),
        ("/Rotate", NameObject("/Sideways")),
    ],
    ids=["size", "turn"],
)
def test_a_file_the_portal_cannot_sign_is_refused_before_it_is_filed(
    client, board, signer1, library_doc, asked, key, value
):
    """A page with no readable size or turn: with a preset, and as a changed
    version."""
    writer = PdfWriter()
    page = writer.add_blank_page(612, 792)
    page[NameObject(key)] = value
    out = io.BytesIO()
    writer.write(out)

    def broken():
        return SimpleUploadedFile("bad.pdf", out.getvalue(), content_type="application/pdf")

    fresh(client, board)
    for preset in ("last_left", "place"):
        data = form(None, [signer1], spot_preset=preset) | {"file": broken()}
        response = client.post(reverse("signature_new"), data)
        assert response.status_code == 200
        assert "could not be read as a PDF" in response.content.decode()
    envelope = esign.send(
        actor=board,
        title="Code",
        kind="conduct",
        lines=esign.parse_lines([f"person:{person_of(signer1).pk}"]),
        document=library_doc,
    )
    with pytest.raises(esign.EsignError):
        esign.new_version(envelope, actor=board, file=broken())
    library_doc.refresh_from_db()
    assert library_doc.versions.count() == 1
    assert esign.state(envelope).is_open
    with system_access("test"):
        assert Document.objects.count() == 1


def test_put_away_after_it_was_sent_says_so(client, board, signer1, library_doc, asked):
    draft = start(board, library_doc, [signer1])
    SigningDraft.objects.all().delete()  # sent in another tab
    fresh(client, board)
    url = reverse("signature_place", args=[draft.pk])
    for action in ("discard", "send"):
        html = client.post(url, {"action": action}, follow=True).content.decode()
        assert "already sent or put away" in html
    assert client.get(url).status_code == 404
    assert esign_place.discard(draft, actor=board) is False
    assert not AuditEvent.objects.filter(action="esign.placing_dropped").exists()


def test_signing_works_with_a_place_and_no_picture(client, board, signer1, library_doc, asked):
    draft = start(board, library_doc, [signer1])
    envelope = esign_place.send(
        draft, actor=board, places=places((signer1, 3, 0.5, 0.75)), seen=seen(draft)
    )
    assert sign_via_page(client, signer1, envelope).status_code == 302
    assert esign.state(envelope).status == esign.COMPLETED
    detail = client.get(reverse("signature_detail", args=[envelope.pk])).content.decode()
    assert "typed name on page 3" in detail and "on the Signing Details sheet" not in detail
