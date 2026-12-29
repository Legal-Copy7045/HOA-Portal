"""The right letter in the right envelope (D-RIGHT-HOME, owner 2026-12-28: "we have to be
absolutely sure that the right letter goes to the right house").

Two comparisons, both made for every letter a print-and-mail service gets:

* ``printed_for``: before it goes, the finished PDF is read back and its first page must
  name the very person and address the service is told to mail it to;
* ``recorded_for``: after PostGrid took it, the recipient PostGrid recorded must be the
  one asked for. PostGrid writes an address the way USPS does ("Street" as "ST", all in
  capitals, a ZIP code corrected), which is no difference.

Nothing here logs a name or an address.
"""

from __future__ import annotations

import difflib
import io
import re
import unicodedata

NAME_SHOWN = 24  # a longer name or street may be cut on the page: its start is there
BETWEEN = 80  # letters between a street and its town: the rest of a long street, an apartment

_ORDINALS = {
    word: f"{n}{end}"
    for n, (word, end) in enumerate(
        (
            ("first", "st"),
            ("second", "nd"),
            ("third", "rd"),
            ("fourth", "th"),
            ("fifth", "th"),
            ("sixth", "th"),
            ("seventh", "th"),
            ("eighth", "th"),
            ("ninth", "th"),
            ("tenth", "th"),
        ),
        start=1,
    )
}
# Words USPS shortens, adds or drops: they never tell two homes apart by themselves.
_MINOR = {
    *("n", "s", "e", "w", "ne", "nw", "se", "sw", "north", "south", "east", "west"),
    *("st", "street", "ave", "av", "avenue", "rd", "road", "dr", "drive", "ln", "lane"),
    *("ct", "court", "cir", "circle", "way", "wy", "pl", "place", "blvd", "boulevard"),
    *("ter", "terrace", "trl", "trail", "pkwy", "parkway", "hwy", "highway", "sq", "square"),
    *("apt", "apartment", "unit", "ste", "suite", "fl", "floor", "bldg", "building"),
    *("po", "p", "o", "box", "pmb", "rm", "room", "lot"),
}


def squeezed(text) -> str:
    """Letters and digits only, without accents: how a text compares."""
    from core import pdf

    plain = unicodedata.normalize("NFKD", pdf.safe_text(str(text or "")))
    return "".join(c for c in plain if c.isalnum()).casefold()


def first_page_text(data: bytes) -> str:
    """The words of the first page ("" for a scan)."""
    from pypdf import PdfReader

    return PdfReader(io.BytesIO(data)).pages[0].extract_text() or ""


def _as_printed(part) -> str:
    """A pattern for ``part`` however it is spaced and punctuated on a page, and never
    inside a longer word or number: "2 Beta Way" is not in "12 Beta Way"."""
    full = squeezed(part)
    wanted = full[:NAME_SHOWN]
    whole = "" if len(full) > NAME_SHOWN else r"(?![^\W_])"
    return r"(?<![^\W_])" + r"[\W_]*".join(wanted) + whole


def _page_words(text: str) -> str:
    from core import pdf

    plain = unicodedata.normalize("NFKD", pdf.safe_text(str(text or "")))
    return "".join(c for c in plain if not unicodedata.combining(c)).casefold()


def text_names_place(text: str, to) -> bool:
    """Whether ``text`` gives the whole address of ``to`` (``postgrid.Address``): its
    street with its own town right after it, and its second line (an apartment)."""
    town = squeezed(f"{to.city}{to.state}{to.zip}")
    if not squeezed(to.line1) or not town:
        return False
    page = _page_words(text)
    town_seen = r"(?<![^\W_])" + r"[\W_]*".join(town)
    if not re.search(f"{_as_printed(to.line1)}.{{0,{BETWEEN}}}?{town_seen}", page, re.S):
        return False
    return not squeezed(to.line2) or bool(re.search(_as_printed(to.line2), page))


def text_names(text: str, to) -> bool:
    """Whether ``text`` names the person and the whole address of ``to``."""
    if not squeezed(to.name) or not re.search(_as_printed(to.name), _page_words(text)):
        return False
    return text_names_place(text, to)


def printed_for(data: bytes, to) -> bool:
    """Whether the letter's first page is made out to ``to``. One that can't be read
    back is not."""
    try:
        return text_names(first_page_text(data), to)
    except Exception:
        return False


def _words(text: str) -> list[str]:
    plain = unicodedata.normalize("NFKD", str(text or "")).casefold()
    found = re.findall(r"[a-z0-9]+", re.sub(r"[.'\u2019]", "", plain))
    return [_ORDINALS.get(w, w) for w in found]


def _alike(one: str, other: str) -> bool:
    return one == other or difflib.SequenceMatcher(None, one, other).ratio() >= 0.8


def _street(*lines) -> tuple[list[str], str]:
    """(the numbers in it, its name without "Street", "North", "Apt")."""
    words = _words(" ".join(str(x or "") for x in lines))
    numbers = sorted(w for w in words if any(c.isdigit() for c in w))
    names = [w for w in words if not any(c.isdigit() for c in w) and w not in _MINOR]
    return numbers, "".join(names)


def recorded_for(contact: dict, to) -> bool:
    """Whether the recipient a service recorded (``contact``, as PostGrid's answers write
    one) is ``to``: the same name, the same numbers in the street lines, the same street
    name but for a corrected spelling, and the same town or ZIP code."""

    def said(key) -> str:
        value = contact.get(key)
        return value if isinstance(value, str) else ""

    who = squeezed(" ".join(said(k) for k in ("firstName", "lastName", "companyName")))
    if squeezed(to.name) not in who:
        return False
    # "C/O a name" is sent as a name, so it may be in either place.
    lines = [said("addressLine1"), said("addressLine2")]
    numbers, street = _street(*lines)
    asked_numbers, asked_street = _street(to.line1, to.line2)
    if numbers != asked_numbers:
        return False
    if not _alike(street, asked_street):
        only = _street(to.line2)[1]
        if not (only and _alike(street, only)):
            return False
    same_zip = said("postalOrZip")[:5] == to.zip[:5]
    same_town = _alike(squeezed(said("city")), squeezed(to.city)) and (
        squeezed(said("provinceOrState")) in (squeezed(to.state), "")
    )
    return same_zip or same_town
