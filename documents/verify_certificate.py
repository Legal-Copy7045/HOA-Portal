"""The certificate the public Verify page gives for a genuine signed document
(D-ONE-SHEET, owner 2026-12-23: "generate a full certificate document that is
produced when someone verifies the document online (and make it look like a
certificate)").

Made when asked for and never kept. The first page says what the Verify page says
(title, signers' names and offices, the date); the second, Signing Details
(D-VERIFY-REDESIGN), when each person signed, that they were shown this document
and agreed to sign electronically, and how to check a copy. It never shows a
signature picture (nobody lifts one from here), the recipient, who sent it for
signing, how a signer signed in, or a fingerprint. ``PER_PAGE`` signers fit on
each; more signers take more pages of both.
"""

from __future__ import annotations

import re

from django.utils import timezone

from core import pdf
from documents import drawn_page as dp

W, H = 792.0, 612.0
PER_PAGE = 8
LETTER_TITLE = re.compile(r"^Letter (L-[0-9-]{4,20}): (.+)$", re.S)
LAWS = (
    "Each signer signed in to their own portal account and agreed to sign electronically, under "
    "the federal E-SIGN Act (15 U.S.C. § 7001) and the Pennsylvania Uniform Electronic "
    "Transactions Act (73 P.S. § 2260.101)."
)


def make(
    *,
    title: str,
    ref: str,
    signers: list,
    completed,
    pages: int,
    first_pages: int = 0,
    made_on=None,
) -> bytes:
    """``signers``: (name, office or "", when signed, shown this document, agreed) in
    signing order; ``pages``: of the signed PDF people get; ``first_pages``: of an
    earlier copy with its Signing Details sheet, if any."""
    accent = dp.accent()
    ((_style, head),) = pdf.letterhead(footer=False)
    name = head.name or pdf.house_lines()[0]
    found = LETTER_TITLE.match(title)
    number, title = (f"Letter {found[1]}", found[2]) if found else ("", title)
    made_on = made_on or timezone.localdate()
    logo = pdf.Letterhead("", head.logo, 38) if head.logo is not None else None
    images, alphas = pdf._resources([logo] if logo else [])
    names = pdf._image_names(images, [logo] if logo else [])
    chunks = [signers[i : i + PER_PAGE] for i in range(0, len(signers), PER_PAGE)] or [[]]
    total = 2 * len(chunks)
    drawn = []
    for n, chunk in enumerate(chunks, start=1):
        page = dp.Page(W, H)
        page.frame(29, 3, accent)
        page.frame(36, 0.75, accent)
        mid = W / 2
        if logo is not None:
            w = logo.logo_size()[0]
            image = names.get(id(logo.logo), "/Im1")
            page.ops += pdf._letterhead_ops(logo, mid - w / 2, H - 92, w, image)
        page.text(mid, H - 112, dp.fit(name, dp.SERIF, 14, 600), dp.SERIF, 14, align="center")
        page.text(mid, H - 157, "Certificate of Authenticity", dp.SERIF, 36, accent, "center")
        said = "This certifies that the document named below was digitally signed through "
        page.text(
            mid, H - 180, said + "the association's portal", dp.SERIF_ITALIC, 12.5, align="center"
        )
        size = 22 if dp.width(title, dp.SERIF_BOLD, 22) <= 620 else 15
        lines = dp.wrap(title, dp.SERIF_BOLD, size, 620)
        if len(lines) > 2:
            lines = [lines[0], dp.fit(" ".join(lines[1:]), dp.SERIF_BOLD, size, 620)]
        y = H - 220
        for line in lines:
            page.text(mid, y, line, dp.SERIF_BOLD, size, align="center")
            y -= size + 3
        if number:
            page.text(mid, y + 7, number, dp.SANS, 9, dp.MUTED, "center")
            y -= 6
        left, right = 128, W - 128
        cols = (left + 10, left + 185, left + 345)
        rows_h = 20 if len(chunk) > 4 else 26
        y -= 14 if len(chunk) > 4 else 26
        for x, label in zip(cols, ("Signed by", "Office", "Signed"), strict=True):
            page.text(x, y, label, dp.SANS, 8, dp.MUTED)
        y -= 8
        page.line(left, right, y, accent, 1)
        for who, office, at, _shown, _agreed in chunk:
            base = y - rows_h * 0.66
            page.cell(cols[0], base, who, dp.SERIF_BOLD, 168)
            page.cell(cols[1], base, office, dp.SERIF, 153)
            page.text(cols[2], base, dp.day(at), dp.SERIF, 12)
            y -= rows_h
            page.line(left, right, y)
        page.text(79, 112, "Verification code", dp.SANS, 8, dp.MUTED)
        page.text(79, 95, ref, dp.MONO_BOLD, 14)
        page.text(79, 79, f"{pdf.portal_address()}/verify", dp.SANS, 9, dp.MUTED)
        page.seal(mid, 97, accent)
        page.text(W - 79, 125, "Certificate made", dp.SANS, 8, dp.MUTED, "right")
        page.text(W - 79, 109, pdf.long_date(made_on), dp.SERIF, 12, align="right")
        words = f"Page {n} of {total} · signing details on page {len(chunks) + 1}"
        page.text(W - 79, 93, words, dp.SANS, 9, dp.MUTED, "right")
        drawn.append(page.ops)
    for n, chunk in enumerate(chunks, start=len(chunks) + 1):
        page = dp.Page(W, H)
        w = logo.logo_size()[0] if logo is not None else 0
        shown = f"{number}: {title}" if number else title
        room = W - 162 - w
        if dp.width(shown, dp.SERIF_BOLD, 11) <= room:
            page.cell(75, H - 109, shown, dp.SERIF_BOLD, room, 14.0)
        else:
            first, *more = dp.wrap(shown, dp.SERIF_BOLD, 11, room)
            page.text(75, H - 106, first, dp.SERIF_BOLD, 11)
            rest = dp.fit(" ".join(more), dp.SERIF_BOLD, 11, room)
            page.text(75, H - 119, rest, dp.SERIF_BOLD, 11)
        _details(page, chunk, ref, completed, (pages, first_pages), len(signers), accent)
        if logo is not None:
            image = names.get(id(logo.logo), "/Im1")
            page.ops += pdf._letterhead_ops(logo, W - 75 - w, H - 103, w, image)
        page.text(W - 75, 52, f"Page {n} of {total}", dp.SANS, 9, dp.MUTED, "right")
        drawn.append(page.ops)
    return pdf._document(
        drawn, W, H, f"Certificate of authenticity {ref}", images=images, alphas=alphas, serif=True
    )


def _details(page, chunk, ref, completed, pages, signatures, accent) -> None:
    """The Signing Details page of the certificate."""
    page.frame(29, 3, accent)
    page.frame(36, 0.75, accent)
    left, right = 75.0, W - 75
    page.text(left, H - 90, "Signing Details", dp.SERIF, 27, accent)
    page.tint(left, H - 170, right - left, 44)
    y = H - 142
    page.fact(left + 12, y, "Verification code", ref, 150, dp.MONO_BOLD)
    page.fact(left + 185, y, "Completed", f"{dp.day(completed)}, {dp.clock(completed)}", 250)
    page.fact(left + 455, y, "Pages", str(pages[0]), 60)
    page.fact(left + 535, y, "Signatures", f"{signatures} of {signatures}", 90)
    cols = (left + 8, left + 190, left + 395, left + 520)
    y = H - 196
    heads = ("Signer", "Signed", "Document shown", "Electronic signing")
    for x, label in zip(cols, heads, strict=True):
        page.text(x, y, label, dp.SANS, 8, dp.MUTED)
    y -= 7
    page.line(left, right, y, accent, 1)
    row = 33 if len(chunk) <= 6 else 28
    for who, office, at, same, agreed in chunk:
        base = y - row / 2
        page.cell(cols[0], base + (2 if office else -3), who, dp.SANS_BOLD, 174, 11.0)
        if office:
            page.cell(cols[0], base - 9, office, dp.SANS, 174, 8.5, dp.MUTED)
        page.text(cols[1], base - 3, f"{dp.day(at)}, {dp.clock(at)}", dp.SANS, 10)
        if same:
            page.yes(cols[2], base - 3, "This document", accent)
        if agreed:
            page.yes(cols[3], base - 3, "Agreed", accent)
        y -= row
        page.line(left, right, y)
    half = (right - left - 24) / 2
    page.paragraph(left, 128, "Electronic signatures", LAWS, half, accent)
    check = (
        f"Add the signed PDF, not this certificate, at {pdf.portal_address()}/verify with "
        "the code above. The page says whether it is exactly the document that was signed."
    )
    if pages[1]:
        check += f" An earlier copy, with a Signing Details sheet at its end, has {pages[1]} pages."
    page.paragraph(left + half + 24, 128, "Check your copy", check, half, accent)
