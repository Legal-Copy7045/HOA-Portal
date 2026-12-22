"""Signature pictures (D-ESIGN-ART, owner 2026-12-21): a signer's name in a
bundled handwriting style or drawn on the pad, drawn again by the server,
saved on My signature (append-only), given with a signature, placed on the
original where the sender chose and shown on the certificate page. Fictional
data only; no network."""

from __future__ import annotations

import io
import json

import pytest
from django.core.exceptions import PermissionDenied
from django.urls import reverse
from pypdf import PdfReader

from audit.models import AuditEvent
from community.models import Role
from community.tests.factories import LotFactory, make_member
from core import pdf as portal_pdf
from core.append_only import AppendOnlyError
from documents import esign, esign_pdf, signature_art
from documents import services as documents
from documents.models import AdoptedSignature, SignatureEvent, SignerSlot
from documents.tests.test_esign import (
    fresh,
    name_of,
    person_of,
    real_pdf,
    send,
    sign_via_page,
    signed_bytes,
)

pytestmark = pytest.mark.django_db

STROKES = json.dumps(
    {
        "w": 600,
        "h": 200,
        "strokes": [[20, 150, 60, 40, 100, 160, 140, 50, 180, 150], [220, 100, 400, 90, 520, 120]],
    }
)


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


def images_on(data: bytes, page: int) -> int:
    """How many pictures a page of a PDF draws (its XObjects, nested ones too)."""
    reader = PdfReader(io.BytesIO(data))

    def count(resources) -> int:
        n = 0
        xobjects = (resources or {}).get("/XObject") or {}
        for ref in xobjects.values():
            obj = ref.get_object()
            if obj.get("/Subtype") == "/Image":
                n += 1
            elif obj.get("/Subtype") == "/Form":
                n += count(obj.get("/Resources"))
        return n

    return count(reader.pages[page].get("/Resources"))


# --- Drawing ------------------------------------------------------------------------------


@pytest.mark.parametrize("style", sorted(signature_art.STYLES))
def test_each_style_writes_the_name_as_a_bounded_png(style):
    art = signature_art.from_style(style, "Morgan  Lakeview")
    assert art.png.startswith(b"\x89PNG")
    assert 0 < art.width <= signature_art.MAX_W and 0 < art.height <= signature_art.MAX_H
    block = signature_art.logo_block(art.png)
    assert block.width_px == art.width and block.alpha is not None


def test_the_fonts_are_bundled_and_their_licence_is_kept():
    for _label, filename, _size in signature_art.STYLES.values():
        assert (signature_art.FONT_DIR / filename).is_file()
    licence = (signature_art.FONT_DIR / "LICENSES.md").read_text()
    assert "SIL Open Font License" in licence and licence.count(".ttf") >= 4


def test_drawn_strokes_are_drawn_again_from_numbers():
    art = signature_art.from_strokes(STROKES)
    assert art.png.startswith(b"\x89PNG") and art.width <= signature_art.MAX_W


@pytest.mark.parametrize(
    "raw",
    [
        "",
        "not json",
        json.dumps([1, 2]),
        json.dumps({"w": 600, "h": 200, "strokes": []}),
        json.dumps({"w": 600, "h": 200, "strokes": [[1, 2, 3]]}),
        json.dumps({"w": 600, "h": 200, "strokes": [["a", "b"]]}),
        json.dumps({"w": 1e9, "h": 200, "strokes": [[1, 2, 300, 100]]}),
        json.dumps({"w": 600, "h": 200, "strokes": [[300, 100, 302, 101]]}),  # a dot
        json.dumps({"w": 600, "h": 200, "strokes": [[1, 1, 500, 150]] * 61}),
        json.dumps({"w": 600, "h": 200, "strokes": [list(range(0, 9000))]}),
        "x" * 70_000,
    ],
    ids=lambda r: str(len(r)),
)
def test_hostile_or_empty_drawings_are_refused(raw):
    with pytest.raises(signature_art.ArtError):
        signature_art.from_strokes(raw)


def test_an_unknown_style_is_refused():
    with pytest.raises(signature_art.ArtError):
        signature_art.from_style("comic", "Morgan Lakeview")


def test_pdf_signature_boxes_and_placed_pictures_are_checked():
    block = signature_art.logo_block(signature_art.from_style("vibes", "Casey Hill").png)
    with pytest.raises(TypeError):
        portal_pdf.SignatureBox(logo="not pixels")
    with pytest.raises(ValueError):
        portal_pdf.SignatureBox(width=5000)
    with pytest.raises(ValueError):
        portal_pdf.PlacedImage(10, 10, 1, 1, block)
    with pytest.raises(ValueError):
        portal_pdf.render_placed([[portal_pdf.PlacedImage(600, 10, 200, 40, block)]])
    data, spots = portal_pdf.render_with_spots(
        [("normal", "Sincerely,"), ("signature", portal_pdf.SignatureBox(key=3))]
    )
    assert [s.key for s in spots] == [3] and spots[0].page == 1
    assert 0 < spots[0].y < portal_pdf.PAGE_H and spots[0].w == 200
    assert images_on(data, 0) == 0
    pictured = portal_pdf.render([("signature", portal_pdf.SignatureBox(logo=block))])
    assert images_on(pictured, 0) == 1


# --- Adopting -----------------------------------------------------------------------------


def test_adopt_change_and_remove_keep_every_row(board):
    first = esign.adopt(actor=board, style="dancing")
    assert esign.adopted_for(board) == first and first.name_text == name_of(board)
    second = esign.adopt(actor=board, style="drawn", strokes=STROKES)
    assert esign.adopted_for(board) == second and second.name_text == ""
    once = esign.adopt(actor=board, style="caveat", saved=False)
    assert esign.adopted_for(board) == second  # "just this once" is not saved
    esign.remove_adopted(actor=board)
    assert esign.adopted_for(board) is None
    rows = AdoptedSignature.objects.unscoped("test").filter(user=board)
    assert rows.count() == 4 and once in rows
    with pytest.raises(AppendOnlyError):
        first.delete()
    with pytest.raises(AppendOnlyError):
        AdoptedSignature.objects.unscoped("test").filter(pk=first.pk).update(style="vibes")


def test_owners_and_the_manager_cannot_adopt_one():
    owner = make_member(lots=[LotFactory()])
    manager = make_member(roles=[Role.MANAGER])
    for who in (owner, manager):
        with pytest.raises(PermissionDenied):
            esign.adopt(actor=who, style="dancing")


def test_a_style_always_writes_the_name_on_file(client, board):
    fresh(client, board)
    client.post(reverse("my_signature"), {"picture": "vibes", "action": "adopt"})
    adopted = esign.adopted_for(board)
    assert adopted.style == "vibes" and adopted.name_text == name_of(board)


def test_my_signature_pages_are_for_signers_and_their_own_pictures(client, board, signer1):
    mine = esign.adopt(actor=board, style="allura")
    theirs = esign.adopt(actor=signer1, style="allura")
    owner = make_member(lots=[LotFactory()])
    client.force_login(owner)
    for url in (
        reverse("my_signature"),
        reverse("signature_style_preview", args=["dancing"]),
        reverse("signature_picture", args=[mine.pk]),
    ):
        assert client.get(url).status_code == 404
    client.force_login(board)
    page = client.get(reverse("my_signature"))
    assert page.status_code == 200 and b"signature-pad.js" in page.content
    preview = client.get(reverse("signature_style_preview", args=["dancing"]))
    assert (
        preview["Content-Type"] == "image/png" and preview["Cache-Control"] == "private, no-store"
    )
    assert client.get(reverse("signature_style_preview", args=["comic"])).status_code == 404
    assert client.get(reverse("signature_picture", args=[mine.pk])).status_code == 200
    assert client.get(reverse("signature_picture", args=[theirs.pk])).status_code == 404


def test_my_profile_links_my_signature_for_signers_only(client, board):
    client.force_login(board)
    assert b'data-testid="signature-card"' in client.get(reverse("my_profile")).content
    owner = make_member(lots=[LotFactory()])
    client.force_login(owner)
    assert b'data-testid="signature-card"' not in client.get(reverse("my_profile")).content


def test_the_audit_names_the_style_never_the_picture(board):
    adopted = esign.adopt(actor=board, style="drawn", strokes=STROKES)
    event = AuditEvent.objects.get(action="esign.signature_adopted")
    assert event.metadata == {"adopted_id": adopted.pk, "style": "drawn", "saved": True}


# --- Signing with a picture ---------------------------------------------------------------


def test_signing_with_a_style_records_it_and_the_certificate_shows_it(
    client, board, signer1, library_doc
):
    envelope = send(board, library_doc, [signer1], spot_preset="last_left")
    slot = SignerSlot.objects.unscoped("test").get(envelope=envelope)
    assert slot.spot is not None and slot.spot[0] == 2
    fresh(client, signer1)
    page = client.get(reverse("signature_sign", args=[slot.pk]))
    assert b'data-testid="signature-pick"' in page.content
    response = client.post(
        reverse("signature_sign", args=[slot.pk]),
        {
            "action": "sign",
            "consent": "on",
            "typed_name": name_of(signer1),
            "fingerprint": envelope.original_sha256,
            "picture": "vibes",
            "save_picture": "on",
        },
    )
    assert response.status_code == 302
    event = SignatureEvent.objects.get(envelope=envelope, kind="signed")
    assert event.adopted is not None and event.adopted.style == "vibes"
    assert esign.adopted_for(signer1) == event.adopted
    data = signed_bytes(envelope)
    original = PdfReader(io.BytesIO(data))
    assert len(original.pages) == 3  # two pages and the certificate
    assert images_on(data, 0) == 0 and images_on(data, 1) == 1  # stamped on page 2
    assert images_on(data, 2) == 1  # and on the certificate page
    assert AuditEvent.objects.get(action="esign.signed").metadata["picture"] == "vibes"


def test_a_saved_signature_is_reused_and_a_drawn_one_used_once(client, board, signer1, library_doc):
    saved = esign.adopt(actor=signer1, style="caveat")
    envelope = send(board, library_doc, [signer1])
    slot = SignerSlot.objects.unscoped("test").get(envelope=envelope)
    fresh(client, signer1)
    page = client.get(reverse("signature_sign", args=[slot.pk]))
    assert reverse("signature_picture", args=[saved.pk]).encode() in page.content
    client.post(
        reverse("signature_sign", args=[slot.pk]),
        {
            "action": "sign",
            "consent": "on",
            "typed_name": name_of(signer1),
            "fingerprint": envelope.original_sha256,
            "picture": "drawn",
            "strokes": STROKES,
        },
    )
    event = SignatureEvent.objects.get(envelope=envelope, kind="signed")
    assert event.adopted.style == "drawn" and not event.adopted.saved
    assert esign.adopted_for(signer1) == saved  # unticked: the saved one stays
    data = signed_bytes(envelope)
    assert images_on(data, 0) == images_on(data, 1) == 0  # no place on the original
    assert images_on(data, 2) == 1


def test_a_typed_name_only_signature_still_works(client, board, signer1, library_doc):
    envelope = send(board, library_doc, [signer1])
    sign_via_page(client, signer1, envelope)
    event = SignatureEvent.objects.get(envelope=envelope, kind="signed")
    assert event.adopted is None
    assert images_on(signed_bytes(envelope), 2) == 0


def test_nobody_signs_with_someone_elses_picture(board, signer1, library_doc):
    theirs = esign.adopt(actor=board, style="dancing")
    envelope = send(board, library_doc, [signer1])
    slot = SignerSlot.objects.unscoped("test").get(envelope=envelope)
    with pytest.raises(esign.EsignError):
        esign.sign(
            slot,
            actor=signer1,
            typed_name=name_of(signer1),
            consent=True,
            factor="totp",
            fingerprint=envelope.original_sha256,
            adopted=theirs,
        )
    assert not SignatureEvent.objects.filter(envelope=envelope, kind="signed").exists()


def test_a_replacement_signer_keeps_a_preset_place(board, signer1, library_doc):
    other = make_member(board=True)
    envelope = send(board, library_doc, [signer1], spot_preset="last_right")
    slot = SignerSlot.objects.unscoped("test").get(envelope=envelope)
    new = esign.replace_signer(slot, actor=board, person=person_of(other), reason="Away")
    assert new.spot == slot.spot
    width = esign_pdf.last_page_size(real_pdf().read())[1]
    assert slot.spot_x + slot.spot_w <= width


def test_spots_are_checked_against_the_document(board, signer1, library_doc):
    with pytest.raises(esign.EsignError):
        send(board, library_doc, [signer1], spots=[(9, 10.0, 10.0, 100.0, 40.0)])
    with pytest.raises(esign.EsignError):
        send(board, library_doc, [signer1], spots=[None, None])
    with pytest.raises(esign.EsignError):
        send(board, library_doc, [signer1], spots=[(1, -5.0, 10.0, 100.0, 40.0)])


def test_a_refused_signature_leaves_the_saved_picture_alone(client, board, signer1, library_doc):
    envelope = send(board, library_doc, [signer1])
    slot = SignerSlot.objects.unscoped("test").get(envelope=envelope)
    fresh(client, signer1)
    client.post(
        reverse("signature_sign", args=[slot.pk]),
        {
            "action": "sign",
            "consent": "on",
            "typed_name": "Not My Name",
            "fingerprint": envelope.original_sha256,
            "picture": "vibes",
            "save_picture": "on",
        },
    )
    assert not SignatureEvent.objects.filter(envelope=envelope, kind="signed").exists()
    assert esign.adopted_for(signer1) is None
    assert not AuditEvent.objects.filter(action="esign.signature_adopted").exists()


def test_a_styled_picture_with_an_old_name_is_not_offered(signer1):
    esign.adopt(actor=signer1, style="dancing")
    assert esign.adopted_for(signer1) is not None
    person = person_of(signer1)
    type(person).objects.unscoped("test").filter(pk=person.pk).update(
        display_name="Renamed Example"
    )
    signer1.refresh_from_db()
    assert esign.adopted_for(signer1) is None


def test_too_many_strokes_says_so():
    many = json.dumps({"w": 600, "h": 200, "strokes": [[10, 10, 20, 20]] * 61})
    with pytest.raises(signature_art.ArtError, match="too many strokes"):
        signature_art.parse_strokes(many)


def test_a_page_too_large_to_stamp_is_refused_for_a_place(board, signer1, library_doc):
    from pypdf import PdfWriter

    writer = PdfWriter()
    writer.add_blank_page(width=1728, height=2592)  # a 24 x 36 inch plan
    big = io.BytesIO()
    writer.write(big)
    with pytest.raises(esign.EsignError, match="11 x 17"):
        esign.spots_for_preset(big.getvalue(), "last_right", 1)
    with pytest.raises(esign.EsignError):
        send(board, library_doc, [signer1], spots=[(1, 1500.0, 10.0, 100.0, 40.0)])


FLAT = json.dumps({"w": 600, "h": 200, "strokes": [[20, 100, 580, 100]]})


@pytest.mark.parametrize(
    "spots", [{"spot_preset": "last_left"}, {"spots": [(2, 72.0, 72.0, 20.0, 24.0)]}]
)
def test_a_flat_drawing_or_a_narrow_place_still_files_the_signed_copy(
    client, board, signer1, library_doc, spots
):
    """SIR-535: a picture printed under 4 points a side (a one-stroke
    drawing, a 20-point place) still stamps, so the signing completes."""
    envelope = send(board, library_doc, [signer1], **spots)
    slot = SignerSlot.objects.unscoped("test").get(envelope=envelope)
    fresh(client, signer1)
    client.post(
        reverse("signature_sign", args=[slot.pk]),
        {
            "action": "sign",
            "consent": "on",
            "typed_name": name_of(signer1),
            "fingerprint": envelope.original_sha256,
            "picture": "drawn",
            "strokes": FLAT,
        },
    )
    data = signed_bytes(envelope)
    assert images_on(data, 1) == 1


def test_a_very_long_bold_name_stays_inside_its_block():
    """SIR-536: an over-long word is cut by its bold width."""
    word = "Wolfeschlegelsteinhausenbergerdorff"
    lines = portal_pdf.wrap_text(word, portal_pdf.SIZE, 150, bold=True)
    assert all(portal_pdf.text_width(t, portal_pdf.SIZE, bold=True) <= 150 for t in lines)
