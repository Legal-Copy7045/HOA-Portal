"""A signed board letter on its own page (D-ONE-SHEET, owner 2026-12-23: "get
away from a whole second page getting potentially mailed out").

The letter carries what a reader needs: "Digitally signed" with the date and
time under each signature, and one line in the footer on how to check it. No
certificate page follows it: the full signing record is made from the signing's
own append-only rows when the board or a signer asks (``esign.record_pdf``), and
the public Verify page gives a short certificate (``documents.verify_certificate``).

A letter whose PDF was made before this has no room for the line under the
signature, and a replacement signer's name is not printed on the letter: those
keep the certificate page. The signature place itself says which it is: a
letter laid out this way has places taller than ``esign``'s other ones.
"""

from __future__ import annotations

import contextlib

from core import pdf
from core.scoping import system_access

SIGN_H = 24.0  # the signature's own height; the place is this and the line under it
PLACE_H = SIGN_H + pdf.SIG_STAMP_H
STAMP_SIZE, CHECK_SIZE = 7.5, 7.5


def _tall(spot) -> bool:
    return spot is not None and spot[4] >= PLACE_H


def written_here(envelope) -> bool:
    """Whether this signing is of a board letter written in the portal. One that came as
    a PDF (D-ONE-PATH) is signed like any other uploaded document."""
    from documents.models import BoardLetterEvent

    return BoardLetterEvent.objects.filter(
        kind="sent", envelope=envelope, version__uploaded__isnull=True
    ).exists()


def laid_out(envelope) -> bool:
    """Whether this signing is a board letter laid out for the line under each
    signature and for a print-and-mail service's addresses."""
    from documents.models import SignerSlot

    if not written_here(envelope):
        return False
    with system_access("board letter: how its page is laid out"):
        return SignerSlot.objects.filter(envelope=envelope, spot_h__gte=PLACE_H).exists()


def stands_alone(envelope, st) -> bool:
    """Every signature is on the letter itself, so no certificate page follows."""
    return laid_out(envelope) and all(_tall(s.slot.spot) for s in st.slots)


def pages_only(envelope, st, original: bytes) -> bool:
    """D-ONE-SHEET-UPLOADS: every signer signs on the pages of an uploaded or
    library PDF, so its signed copy needs no certificate page: each page's foot
    says where to check it. Not for what ``signs_on_pages`` leaves out, nor for a
    page too narrow for that line or already carrying the foot of an earlier
    signing."""
    from documents import esign_pdf

    return (
        signs_on_pages(envelope, st)
        and esign_pdf.foot_fits(original, page_foot(envelope.ref, 999, 999))
        and not esign_pdf.signed_before(original)
    )


def signs_on_pages(envelope, st) -> bool:
    """The part of ``pages_only`` that is known without reading the file. Not for a
    board letter written here (``stands_alone``), a typed name that does not print whole in its
    place, or an executive session's document, whose signers the public Verify
    page never tells to someone with only the code."""
    from documents.public_verify import _executive

    return (
        bool(st.slots)
        and all(s.slot.spot is not None for s in st.slots)
        and not written_here(envelope)
        and not _executive(envelope)
        and all(_name_fits(s) for s in st.slots)
        and not _names_overlap(st)
    )


def _picture(event) -> bool:
    """The signature's picture prints; one that can't be read leaves the typed name
    (``esign._stamps``)."""
    from documents import signature_art

    if event.adopted_id is not None:
        with contextlib.suppress(Exception):
            signature_art.logo_block(bytes(event.adopted.png))
            return True
    return False


def _name_fits(s) -> bool:
    """A signature without a picture prints as the typed name: whole, or not here."""
    event = getattr(s, "signature", None)
    if event is None or _picture(event):
        return True
    printed = pdf.safe_text(event.typed_name)
    width = pdf.text_width(f"/s/ {printed}", 6)
    return printed.count("?") == event.typed_name.count("?") and width <= s.slot.spot[3]


def _names_overlap(st) -> bool:
    """Whether a typed name runs into the signature next to it on the page."""
    for s in st.slots:
        event = getattr(s, "signature", None)
        if event is None or _picture(event):
            continue
        page, x, y, w, _h = s.slot.spot
        end = x + min(pdf.text_width(f"/s/ {pdf.safe_text(event.typed_name)}", 11), w)
        for other in st.slots:
            p, left, low, *_size = other.slot.spot
            if other is not s and p == page and x <= left < end and abs(low - y) < 14:
                return True
    return False


def page_foot(ref: str, page: int, pages: int) -> list[tuple[str, bool]]:
    """The foot of each page of an uploaded PDF signed on its pages."""
    return [
        ("Digitally signed. To check this document, visit ", False),
        (f"{pdf.portal_address()}/verify", True),
        (" and enter code ", False),
        (ref, True),
        (f" · page {page} of {pages}", False),
    ]


def typed_marks(st, stamps: list) -> list:
    """ "/s/ Name" at the place of each signer whose signature has no picture on
    the page (``stamps``, ``esign._stamps``), as ``esign_pdf.build`` takes notes."""
    from documents.esign import above_foot

    drawn = {tuple(stamp[:3]) for stamp in stamps}
    out = []
    for s in st.slots:
        page, x, y, w, _h = s.slot.spot
        y = above_foot(y)
        if (page, x, y) not in drawn:
            out.append((page, x, y + 5, f"/s/ {s.signature.typed_name}", 11, w))
    return out


def marks(st) -> tuple[list, list]:
    """What each signer's place gets: (pictures as ``esign_pdf.build`` takes
    them, texts as (page, x, y, words, size, width))."""
    from documents import esign, signature_art

    pictures, texts = [], []
    for s in st.slots:
        event = getattr(s, "signature", None)
        if s.status != esign.SIGNED or event is None or not _tall(s.slot.spot):
            continue
        page, x, y, w, _h = s.slot.spot
        line = y + pdf.SIG_STAMP_H
        texts.append((page, x, y + 1.5, f"Digitally signed {signed_at(event.at)}", STAMP_SIZE, w))
        logo = None
        if event.adopted_id is not None:
            try:
                logo = signature_art.logo_block(bytes(event.adopted.png))
            except Exception:
                esign.logger.exception("esign.picture_unreadable", extra={"event_id": event.pk})
        if logo is None:  # signed with the typed name only
            texts.append((page, x, line + 5, f"/s/ {event.typed_name}", 11, w))
            continue
        pw, ph = signature_art.printed_size(logo, w, SIGN_H)
        pictures.append((page, x, line, min(max(pw, 4.0), w), min(max(ph, 4.0), SIGN_H), logo))
    return pictures, texts


def signed_at(at) -> str:
    """'Dec 22, 2026, 11:47 PM EST', in the association's time zone."""
    from django.utils import timezone

    local = timezone.localtime(at)
    return f"{local:%b} {local.day}, {local.year}, {local:%I:%M %p %Z}".replace(", 0", ", ")


def check_line(ref: str) -> list[tuple[str, bool]]:
    """The footer's one line, as (words, bold) pieces."""
    return [
        ("To check this letter is genuine, visit ", False),
        (f"{pdf.portal_address()}/verify", True),
        (" and enter code ", False),
        (ref, True),
    ]
