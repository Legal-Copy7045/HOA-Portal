"""The address on a letter that came as a finished PDF (D-ONE-PATH, D-RIGHT-HOME).

PostGrid prints both addresses itself on whatever it is sent, and cancels a letter with
anything in that place. A letter written here knows what stands there; an uploaded one is
read back:

* ``read``: does its first page name the recipient chosen in the portal, somebody else,
  or can't it be told (a scan)?
* ``mail_copy``: what PostGrid is sent. The words in its place for the addresses are left
  out only when every one of them belongs to the recipient's or the association's own
  address; they are listed (``removed``) for the person who sends it. Otherwise the letter
  goes as it is and PostGrid adds a page for the addresses.

The signed file itself is never changed: the mailing copy is made from it each time.
"""

from __future__ import annotations

import difflib
import logging
from dataclasses import dataclass

from comms import postgrid, recipient_check

logger = logging.getLogger(__name__)

SAME, OTHER, UNREAD = "same", "other", "unread"


@dataclass(frozen=True)
class Found:
    """What the letter's first page says about who it is to."""

    kind: str
    printed: str = ""  # the other address it shows, one line


@dataclass(frozen=True)
class MailCopy:
    pdf: bytes  # still with the addresses: ``postgrid.create_letter`` takes them out
    address_page: bool  # PostGrid adds a page for the addresses
    removed: tuple[str, ...] = ()  # the lines left out of the mailed copy


def _ours() -> list[str]:
    """The association's own name and address lines, as any letterhead may show them."""
    from community.models import CommunityProfile
    from core import pdf

    profile = CommunityProfile.get()
    lines = [profile.legal_name, *(profile.letterhead or "").splitlines()]
    return [x for x in (*lines, *pdf.stamped_return_lines()) if (x or "").strip()]


def _blocks(text: str) -> list[list[str]]:
    """The addresses standing in a text: each "City, ST 12345" line and the two above."""
    lines = [" ".join(x.split()) for x in text.splitlines() if x.strip()]
    out = []
    for n, line in enumerate(lines):
        if postgrid.is_city_line(line):
            out.append(postgrid.split_one_line(line) or lines[max(0, n - 2) : n + 1])
    return out


def read(data: bytes, to: postgrid.Address) -> Found:
    try:
        text = recipient_check.first_page_text(data)
    except Exception as exc:
        logger.warning("letter.address_unreadable", extra={"exc_type": type(exc).__name__})
        return Found(UNREAD)
    if recipient_check.text_names(text, to):
        return Found(SAME)
    page = recipient_check.squeezed(text)
    where = (f"{to.line1}{to.line2}", f"{to.city}{to.state}{to.zip}")
    if all(recipient_check.squeezed(part) in page for part in where):
        # The right home under another name ("Pat and Chris" or "Chris"): a person looks.
        return Found(UNREAD, "the same address, with another name")
    ours = recipient_check.squeezed("".join(_ours()))
    for block in _blocks(text):
        if all(recipient_check.squeezed(line) in ours for line in block[-2:]):
            continue  # the association's own address
        return Found(OTHER, ", ".join(block))
    return Found(UNREAD)


def mail_copy(data: bytes, to: postgrid.Address) -> MailCopy:
    from core import pdf_check, pdf_pages

    data = pdf_pages.letter_portrait(data)
    try:
        if pdf_check.address_zone_empty(data):
            pdf_pages.clear_address_zone(data)  # also nothing hidden, no note or link there
            return MailCopy(data, address_page=False)
        removed = _removed(data, pdf_pages.clear_address_zone(data), to)
    except Exception as exc:  # what can't be taken out cleanly stays, under an address page
        logger.info("letter.keeps_address_page", extra={"exc_type": type(exc).__name__})
        return MailCopy(data, address_page=True)
    if removed is None:
        return MailCopy(data, address_page=True)
    return MailCopy(data, address_page=False, removed=removed)


def _removed(before: bytes, after: bytes, to: postgrid.Address) -> tuple[str, ...] | None:
    """The lines that are gone, or None when anything else than an address went, or a word
    that stays was changed or moved."""
    words = [
        (n, word)
        for n, line in enumerate(recipient_check.first_page_text(before).splitlines())
        for word in line.split()
    ]
    left = recipient_check.first_page_text(after).split()
    match = difflib.SequenceMatcher(None, [w for _n, w in words], left, autojunk=False)
    gone: dict[int, list[str]] = {}
    for op, start, end, _start, _end in match.get_opcodes():
        if op == "equal":
            continue
        if op != "delete":
            return None
        for n, word in words[start:end]:
            gone.setdefault(n, []).append(word)
    lines = tuple(" ".join(found) for _n, found in sorted(gone.items()))
    theirs = f"{to.name}{to.line1}{to.line2}{to.city}{to.state}{to.zip}"
    known = [recipient_check.squeezed(x) for x in (theirs, "".join(_ours()))]
    said = [recipient_check.squeezed(line) for line in lines]
    if not lines or any(line and not any(line in k for k in known) for line in said):
        return None
    return lines
