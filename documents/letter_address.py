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
import re
import unicodedata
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


# Lines above "City, ST 12345" that can belong to the address: a name, "C/O" or "Attn",
# a company, the street, an apartment.
ABOVE = 5
_STREET = re.compile(r"\d|\bbox\b", re.IGNORECASE)


@dataclass(frozen=True)
class _Block:
    place: tuple[str, ...]  # the street's lines, then the town's
    above: tuple[str, ...]  # the lines over it, the nearest last
    at: int  # the page's line its street is on

    @property
    def words(self) -> str:
        return ", ".join((*self.above[-1:], *self.place))


def _lines(text: str) -> list[str]:
    return [" ".join(x.split()) for x in text.splitlines() if x.strip()]


def _only_unit(line: str) -> bool:
    """ "Apt 4" on a line of its own."""
    read = recipient_check.street(line)
    return bool(read.numbers) and not read.house and not read.typed


def _blocks(text: str) -> list[_Block]:
    """The addresses standing in a text, in its order."""
    from community.services import US_STATES

    lines = _lines(text)
    out = []
    for n, line in enumerate(lines):
        if not postgrid.is_city_line(line) or postgrid.state_of(line) not in US_STATES:
            continue
        above = lines[max(0, n - ABOVE) : n]  # up to the address that stands over it
        towns = [up for up, before in enumerate(above) if postgrid.is_city_line(before)]
        above = above[towns[-1] + 1 :] if towns else above
        whole = postgrid.split_one_line(line)
        if whole and _STREET.search(whole[0]):  # "Pat Example, 1 Alpha Way, Anytown, PA 19380"
            *names, road = (x.strip() for x in whole[0].split(","))
            if names and not _STREET.search(road) and _STREET.search(names[-1]):
                *names, first = names  # "1 Alpha Way, Apt B"
                road = f"{first}, {road}"
            out.append(_Block((road, whole[1]), (*above, *names), n))
        elif len(above) > 1 and _only_unit(above[-1]) and _STREET.search(above[-2]):
            out.append(_Block((*above[-2:], line), tuple(above[:-2]), n - 2))
        elif above and _STREET.search(above[-1]):
            out.append(_Block((above[-1], line), tuple(above[:-1]), n - 1))
        elif len(above) > 1 and _STREET.search(above[-2]):  # its second line has no number
            out.append(_Block((*above[-2:], line), tuple(above[:-2]), n - 2))
    return out


# A line that may start an address the portal can't read whole ("9 Court St" over
# "Westtown, Pennsylvania"), and one that tells that the letter's text has begun.
_ROAD = re.compile(r"\d+[a-z]?\s+[a-z]|\d+-\d+\s+[a-z]|p\.?\s?o\.?\s?box\b", re.IGNORECASE)
_TEXT = re.compile(r"(?:dear|cc|copy|copies)\b|re\s*:?$", re.IGNORECASE)
_ABOUT = re.compile(r"re\b|subject\b", re.IGNORECASE)


def _town(line: str) -> tuple[str, str, str]:
    read = postgrid.parse_address("x", ["1 A St", line])
    if read is None:
        return ("", "", "")
    return (recipient_check.squeezed(read.city), read.state, read.zip[:5])


def _roads(block: _Block) -> list[recipient_check.Street]:
    roads = [block.place[:-1]]
    if block.above:
        roads.append((block.above[-1], *block.place[:-1]))  # the street over its second line
    return [recipient_check.street(*road) for road in roads]


def _compared(block: _Block, to: postgrid.Address) -> str:
    """Whether the address is the recipient's: SAME however it is typed ("Rd", a longer
    ZIP code), UNREAD when only a spelling differs, else OTHER."""
    care_of = postgrid.care_of_line(to)
    asked = recipient_check.street(*(x for x in (to.line1, to.line2) if x != care_of))
    town, theirs = _town(block.place[-1]), (recipient_check.squeezed(to.city), to.state, to.zip[:5])
    roads = _roads(block)
    if town == theirs and asked in roads:
        above = [recipient_check.squeezed(x) for x in block.above]
        return UNREAD if care_of and recipient_check.squeezed(care_of) not in above else SAME
    near = town[2] == theirs[2] or town[:2] == theirs[:2]
    if near and any(recipient_check.same_street(road, asked, alike=True) for road in roads):
        return UNREAD
    return OTHER


def read(data: bytes, to: postgrid.Address) -> Found:
    """The first address on the page that is not the association's own is who the letter
    is to. The recipient's in its text ("Re: ...", "cc: ...") says nothing."""
    try:
        text = recipient_check.first_page_text(data)
    except Exception as exc:
        logger.warning("letter.address_unreadable", extra={"exc_type": type(exc).__name__})
        return Found(UNREAD)
    ours = _blocks("\n".join(_ours()))
    own = [(road, _town(b.place[-1])) for b in ours for road in _roads(b)]

    def is_ours(block: _Block) -> bool:
        town = _town(block.place[-1])
        return any((road, town) in own for road in _roads(block))

    blocks = _blocks(text)
    shared = any(_compared(b, to) == SAME for b in ours)  # they get their mail where we do
    blocks = [b for b in blocks if not is_ours(b) or (shared and _names(b, to))]
    if not blocks:
        return Found(UNREAD)
    first = blocks[0]
    known = _runs(_ours()) | {recipient_check.squeezed(line) for b in ours for line in b.place}
    lines = _lines(text)
    if _ABOUT.match(lines[first.at]) or any(
        _TEXT.match(line) or (_ROAD.match(line) and recipient_check.squeezed(line) not in known)
        for line in lines[: first.at]
    ):
        return Found(UNREAD, f"something above this address: {first.words}")
    kind = _compared(first, to)
    if kind == SAME:
        if _names(first, to):
            return Found(SAME)
        return Found(UNREAD, "the same address, with another name")
    if kind == UNREAD:
        return Found(UNREAD, f"the address written another way: {first.words}")
    if any(_compared(b, to) != OTHER for b in blocks[1:]):
        return Found(UNREAD, f"another address first: {first.words}")
    return Found(OTHER, first.words)


def _names(block: _Block, to: postgrid.Address) -> bool:
    name = recipient_check.squeezed(to.name)
    return bool(name) and any(recipient_check.squeezed(x) == name for x in block.above)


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
    theirs = _runs([to.name, to.line1, to.line2, to.city, f"{to.state} {to.zip}"])
    theirs |= _runs([to.name, to.line1, to.line2, to.city, f"{to.state} {to.zip[:5]}"])
    known = theirs | _runs(_ours())
    # A mark ("$", "%", an empty check box) is no address either; an address's own
    # punctuation may go, and what stands between its parts on a letterhead.
    marks = any(
        c not in ",.;:'#&/|\u00b7\u2022"
        and (unicodedata.category(c)[0] == "S" or unicodedata.category(c) == "Po")
        for line in lines
        for c in line
    )
    # A line of punctuation alone is empty here, so it keeps the page too.
    said = [recipient_check.squeezed(line) for line in lines if line.strip()]
    if not said or marks or any(line not in known for line in said):
        return None
    return lines


def _runs(lines: list[str]) -> set[str]:
    """Every way whole parts of an address can stand on one line, never a piece of one:
    "$20" is no part of "20 Example Road"."""
    parts = [
        recipient_check.squeezed(x) for line in lines for x in re.split(r"[,|\u00b7\u2022]", line)
    ]
    parts = [part for part in parts if part]
    return {"".join(parts[a:b]) for a in range(len(parts)) for b in range(a + 1, len(parts) + 1)}
