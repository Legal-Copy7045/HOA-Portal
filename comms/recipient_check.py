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
import functools
import io
import re
import unicodedata
from dataclasses import dataclass, field

NAME_SHOWN = 24  # a longer name or street may be cut on the page ("..."): its start is there
BETWEEN = 120  # letters between a street and its town: a second line

_ONES = ("one", "two", "three", "four", "five", "six", "seven", "eight", "nine", "ten")
_ORDINALS = (
    *("first", "second", "third", "fourth", "fifth", "sixth", "seventh", "eighth", "ninth"),
    *("tenth", "eleventh", "twelfth", "thirteenth", "fourteenth", "fifteenth", "sixteenth"),
    *("seventeenth", "eighteenth", "nineteenth", "twentieth"),
)
_END = {1: "st", 2: "nd", 3: "rd"}
# One form for each way USPS writes a word (Publication 28).
_DIRECTIONS = {
    **{"north": "n", "south": "s", "east": "e", "west": "w"},
    **{"northeast": "ne", "northwest": "nw", "southeast": "se", "southwest": "sw"},
}
_SUFFIXES = {
    word: short
    for short, words in {
        "anx": "annex anex annx", "arc": "arcade", "bch": "beach", "blf": "bluff bluf",
        "blfs": "bluffs", "btm": "bottom bot bottm", "brks": "brooks", "bg": "burg",
        "bgs": "burgs", "byu": "bayou bayoo", "cp": "camp cmp", "cyn": "canyon canyn cnyn",
        "cpe": "cape", "clfs": "cliffs", "clb": "club", "cmns": "commons", "cors": "corners",
        "crse": "course", "cts": "courts", "cvs": "coves", "crst": "crest", "curv": "curve",
        "dm": "dam", "dv": "divide div", "drs": "drives", "exts": "extensions", "fry": "ferry frry",
        "flt": "flat", "flts": "flats", "frd": "ford", "frds": "fords", "frg": "forge forg",
        "frgs": "forges", "frks": "forks", "ft": "fort frt", "glns": "glens", "grns": "greens",
        "grvs": "groves", "hbrs": "harbors", "inlt": "inlet", "is": "island islnd",
        "iss": "islands", "jcts": "junctions", "ky": "key", "kys": "keys", "lgt": "light",
        "lgts": "lights", "lf": "loaf", "lck": "lock", "lcks": "locks", "ldg": "lodge",
        "mnrs": "manors", "msn": "mission", "mtwy": "motorway", "mtns": "mountains",
        "nck": "neck", "opas": "overpass", "pne": "pine", "pnes": "pines", "prts": "ports",
        "psge": "passage", "radl": "radial", "rpd": "rapid", "rpds": "rapids", "rst": "rest",
        "rds": "roads", "rte": "route", "shl": "shoal", "shls": "shoals", "skwy": "skyway",
        "sqs": "squares", "stra": "stravenue", "sts": "streets", "trak": "track",
        "trfy": "trafficway", "trwy": "throughway", "tunl": "tunnel", "un": "union",
        "uns": "unions", "upas": "underpass", "vlys": "valleys", "via": "viaduct",
        "vws": "views", "vlgs": "villages", "vl": "ville", "wl": "well", "wls": "wells",
        "xrds": "crossroads",
        "aly": "alley ally", "ave": "avenue av aven avenu", "bnd": "bend",
        "blvd": "boulevard boul", "br": "branch", "brg": "bridge", "brk": "brook",
        "byp": "bypass", "cswy": "causeway", "cir": "circle circ",
        "ctr": "center centre",  # us-english: keep (an address may say so)
        "clf": "cliff", "cmn": "common", "cor": "corner", "ct": "court", "cv": "cove",
        "crk": "creek", "cres": "crescent", "xing": "crossing", "xrd": "crossroad",
        "dl": "dale", "dr": "drive drv", "est": "estate", "ests": "estates",
        "expy": "expressway", "ext": "extension", "fls": "falls", "fld": "field",
        "flds": "fields", "frst": "forest", "frk": "fork", "fwy": "freeway",
        "gdn": "garden", "gdns": "gardens", "gtwy": "gateway", "gln": "glen", "grn": "green",
        "grv": "grove", "hbr": "harbor", "hvn": "haven", "hts": "heights", "hwy": "highway",
        "hl": "hill", "hls": "hills", "holw": "hollow", "jct": "junction", "knl": "knoll",
        "knls": "knolls", "lk": "lake", "lks": "lakes", "lndg": "landing", "ln": "lane",
        "mnr": "manor", "mdw": "meadow", "mdws": "meadows", "ml": "mill", "mls": "mills",
        "mt": "mount", "mtn": "mountain", "orch": "orchard", "pkwy": "parkway pkway",
        "pl": "place", "pln": "plain", "plns": "plains", "plz": "plaza", "pt": "point",
        "pts": "points", "prt": "port", "pr": "prairie", "rnch": "ranch", "rdg": "ridge",
        "rdgs": "ridges", "riv": "river", "rd": "road", "shr": "shore", "shrs": "shores",
        "spg": "spring", "spgs": "springs", "sq": "square", "sta": "station", "strm": "stream",
        "st": "street saint str", "smt": "summit", "ter": "terrace terr", "trce": "trace",
        "trl": "trail", "tpke": "turnpike", "vly": "valley", "vw": "view", "vlg": "village",
        "vis": "vista", "way": "wy",
    }.items()
    for word in (short, *words.split())
}  # fmt: skip
_SUFFIXES |= {word: word for word in ("loop", "path", "pass", "pike", "row", "run", "walk")}
# What a street is usually called; any other word at its end may be its name ("White Pine").
COMMON_SUFFIXES = frozenset(
    [
        "aly",
        "ave",
        "blvd",
        "cir",
        "cres",
        "ct",
        "cv",
        "dr",
        "hwy",
        "ln",
        "loop",
        "path",
        "pike",
        "pkwy",
        "pl",
        "plz",
        "rd",
        "row",
        "run",
        "sq",
        "st",
        "ter",
        "tpke",
        "trl",
        "walk",
        "way",
        "xing",
    ]
)
# What a number is the number of. "Apt 4", "Unit 4" and "# 4" are one thing to the post
# office; building 2, apartment 3 is not building 3, apartment 2.
_UNITS = {
    **dict.fromkeys(("apt", "apartment", "unit", "ste", "suite", "rm", "room"), "unit"),
    **dict.fromkeys(("bldg", "building"), "bldg"),
    **dict.fromkeys(("fl", "floor"), "fl"),
    **dict.fromkeys(("lot", "spc", "space", "trlr", "trailer"), "lot"),
    "pmb": "pmb",
}
# Apartments without a number, at the end of the line.
_PLACES = {
    **{"basement": "bsmt", "bsmt": "bsmt", "front": "frnt", "frnt": "frnt", "rear": "rear"},
    **{"upper": "uppr", "uppr": "uppr", "lower": "lowr", "lowr": "lowr", "side": "side"},
    **{"penthouse": "ph", "ph": "ph"},
}
_UNIT_ON_PAGE = re.compile(
    rf"(?:\b(?:{'|'.join(sorted(_UNITS))})\b\.?|#)\s*#?\s*\w+"
    rf"|\b(?:{'|'.join(sorted(_PLACES))})\b"
)
_RURAL = re.compile(r"\b(?:rural\s+(?:route|rte|rt)|r\s?r|r\s?d)\s+(?=\d)")
_ROUTE = re.compile(
    r"\b(?:(?:(?:u\s?s|state|pa|pennsylvania|county)\s+)?(?:route|rte|rt|highway|hwy|road|rd)"
    r"|u\s?s|s\s?r|c\s?r|pa)\s+(?=\d{1,4}[a-z]?\b)"
)
_FRACTIONS = {"\u00bd": " 1/2", "\u00bc": " 1/4", "\u00be": " 3/4"}
_PO_BOX = re.compile(r"\b(?:post\s+office|p\s?o)\s*box\b")


def squeezed(text) -> str:
    """Letters and digits only, without accents: how a text compares."""
    from core import pdf

    plain = unicodedata.normalize("NFKD", pdf.safe_text(str(text or "")))
    return "".join(c for c in plain if c.isalnum()).casefold()


def first_page_text(data: bytes) -> str:
    """The words of the first page ("" for a scan)."""
    from pypdf import PdfReader

    return PdfReader(io.BytesIO(data)).pages[0].extract_text() or ""


def _spaced(wanted: str) -> str:
    return r"[\W_]*".join(wanted)


def _as_printed(part) -> str:
    """A pattern for ``part`` however it is spaced and punctuated on a page, and never
    inside a longer word or number: "2 Beta Way" is not in "12 Beta Way". A long one may
    also be cut, when the page shows that it is ("...")."""
    full = squeezed(part)
    pattern = _spaced(full) + r"(?![^\W_])"
    if len(full) > NAME_SHOWN:
        cut = _spaced(full[:NAME_SHOWN]) + r"[^\n]{0,80}?(?:\.\.\.|\u2026)"
        pattern = f"(?:{pattern}|{cut})"
    return r"(?<![^\W_])" + pattern


def _page_words(text: str) -> str:
    from core import pdf

    # Line by line: a cut line ends in "...".
    lines = (pdf.safe_text(line) for line in str(text or "").splitlines())
    plain = unicodedata.normalize("NFKD", "\n".join(lines))
    return "".join(c for c in plain if not unicodedata.combining(c)).casefold()


def text_names_place(text: str, to) -> bool:
    """Whether ``text`` gives the whole address of ``to`` (``postgrid.Address``): its
    street, its second line and its own town right after each other, and no apartment that
    ``to`` doesn't have."""
    town = squeezed(f"{to.city}{to.state}{to.zip[:5]}")
    if not squeezed(to.line1) or not town:
        return False
    found = re.finditer(
        f"{_as_printed(to.line1)}(?P<between>.{{0,{BETWEEN}}}?)(?<![^\\W_]){_spaced(town)}",
        _page_words(text),
        re.S,
    )
    second = squeezed(to.line2)
    for match in found:
        between = match["between"]
        if second:
            seen = re.search(_as_printed(to.line2), between)
            if not seen:
                continue
            between = between[: seen.start()] + " " + between[seen.end() :]
        if not _UNIT_ON_PAGE.search(between):
            return True
    return False


def text_names(text: str, to) -> bool:
    """Whether ``text`` names the person and the whole address of ``to``. A name in an
    alphabet the PDF fonts lack prints as "The Owner" (``pdf.readable_name``): there the
    address has to do."""
    from comms import postgrid
    from core import pdf

    name = to.name
    if len(name) >= postgrid.MAX_NAME:  # cut for the service, maybe inside a word
        name = name.rsplit(" ", 1)[0]
    if pdf.readable_name(name) == name and not (
        squeezed(name) and re.search(_as_printed(name), _page_words(text))
    ):
        return False
    return text_names_place(text, to)


def printed_for(data: bytes, to) -> bool:
    """Whether the letter's first page is made out to ``to``. One that can't be read
    back is not."""
    try:
        return text_names(first_page_text(data), to)
    except Exception:
        return False


def _ordinal(n: int) -> str:
    return f"{n}{'th' if n > 3 else _END[n]}"


_NUMBER_WORDS = {word: str(n) for n, word in enumerate(_ONES, start=1)} | {
    word: _ordinal(n) for n, word in enumerate(_ORDINALS, start=1)
}
_TENS = {
    word: n * 10
    for n, word in enumerate(
        ("twenty", "thirty", "forty", "fifty", "sixty", "seventy", "eighty", "ninety"), start=2
    )
}


@dataclass(frozen=True)
class Street:
    """A street line taken apart, each word in one form."""

    house: str  # the first number: "12", or a box ("box12")
    numbers: tuple[tuple[str, tuple[str, ...]], ...]  # by what each is the number of
    directions: frozenset[str]
    suffix: str
    name: str
    # Its words as they are typed, together: with "Lane", and without.
    typed: str = field(compare=False)
    bare: str = field(compare=False)
    whole: str = field(compare=False)  # ``name`` with the suffix where it stands


def _street_words(lines) -> list[str]:
    text = " ".join(str(x or "") for x in lines).replace("#", " unit ")
    for sign, words in _FRACTIONS.items():
        text = text.replace(sign, words)
    plain = unicodedata.normalize("NFKD", text).casefold()
    plain = "".join(c for c in plain if not unicodedata.combining(c))
    plain = re.sub(r"[.'\u2019]", "", plain)
    plain = re.sub(r"\b(\d+)-([a-z])\b", r"\1\2", plain)  # "12-B", "Apt 2-E"
    plain = " ".join(re.findall(r"[a-z0-9]+", plain))
    plain = _ROUTE.sub("hwy ", _RURAL.sub("rural ", _PO_BOX.sub("pobox", plain)))
    # "123 A Main St" is "123a"; "12 N Main St" has a direction, "12 O Hara St" a name.
    plain = re.sub(r"\b(\d+) ([a-df-mp-rt-vx-z])\b", r"\1\2", plain)
    out: list[str] = []
    for word in plain.split():
        if out and out[-1] in _TENS and word in (*_ONES[:9], *_ORDINALS[:9]):  # "Twenty-First"
            n = _TENS[out.pop()]
            if word in _ONES:
                out.append(str(n + _ONES.index(word) + 1))
            else:
                last = _ORDINALS.index(word) + 1
                out.append(f"{n + last}{_END.get(last, 'th')}")
        else:
            out.append(word)
    return [_NUMBER_WORDS.get(w, w) for w in out]


@functools.lru_cache(maxsize=4096)
def street(*lines: str) -> Street:
    words = _street_words(lines)
    house, numbers, directions, names, typed = "", [], set(), [], []
    n = 0
    while n < len(words):
        word = words[n]
        if word == "pobox" and n + 1 < len(words):
            n += 1
            numbers.append(("box", words[n]))
            house = house or f"box{words[n]}"
        elif word in _UNITS:
            kind = _UNITS[word]
            last = numbers[-1][1] if numbers and words[n - 1] == numbers[-1][1] else ""
            if kind == "fl" and (floor := re.fullmatch(r"(\d+)(?:st|nd|rd|th)", last)):
                numbers[-1] = ("fl", floor[1])  # "2nd Floor"
                n += 1
                continue
            while n + 1 < len(words) and words[n + 1] in _UNITS:  # "Apt #4"
                n += 1
            if n + 1 < len(words):
                n += 1
                numbers.append((kind, words[n]))
        elif n and n == len(words) - 1 and word in _PLACES:
            numbers.append(("unit", _PLACES[word]))
        elif word in ("hwy", "rural") and n + 1 < len(words) and words[n + 1][0].isdigit():
            n += 1
            numbers.append((word, words[n]))
            typed.append(word)
            names.append(word)
        elif any(c.isdigit() for c in word):
            if not house:
                kind = "house"
            elif re.fullmatch(r"\d+(?:st|nd|rd|th)", word):
                kind = "street"
            else:
                kind = "unit"
            numbers.append((kind, word))
            house = house or word
        elif (way := _DIRECTIONS.get(word, word)) in _DIRECTIONS.values():
            directions.add(way)
        else:
            names.append(_SUFFIXES.get(word, word))
            typed.append(word)
        n += 1
    kinds = {kind for kind, _value in numbers}
    # Only at the end: the "Fort" of "Fort Washington" is its name.
    suffix = names[-1] if names and names[-1] in _SUFFIXES else ""
    whole, bare = "".join(names), typed
    if suffix:
        names, bare = names[:-1], typed[:-1]
    return Street(
        house,
        tuple(sorted((kind, tuple(v for k, v in numbers if k == kind)) for kind in kinds)),
        frozenset(directions),
        suffix,
        "".join(names),
        "".join(typed),
        "".join(bare),
        whole,
    )


def same_street(one: Street, other: Street, *, alike: bool = False) -> bool:
    """The same numbers and apartment, and the same name however the post office writes it.
    A direction or "Street" may be missing on one side, never differ. ``alike``: also a name
    that differs by a letter or two ("Main" and "Maine"), for a person to compare."""
    if (one.house, one.numbers) != (other.house, other.numbers):
        return False
    if one.directions and other.directions and one.directions != other.directions:
        return False
    if one.typed == other.typed:  # "Lakeview" and "Lake View"
        return True
    # "Fox Hill" and "Fox Hill Rd": what ends the one is part of the other's name.
    for a, b in ((one, other), (other, one)):
        if b.name and a.whole == b.name and b.suffix in COMMON_SUFFIXES:
            return True
    if (
        one.name == other.name
        or (one.bare and one.bare == other.bare)
        or (alike and (_alike(one.name, other.name) or _alike(one.bare, other.bare)))
    ):
        if one.suffix and other.suffix:
            return one.suffix == other.suffix
        return alike or (one.suffix or other.suffix) in (*COMMON_SUFFIXES, "")
    return False


def _alike(one: str, other: str) -> bool:
    return one == other or difflib.SequenceMatcher(None, one, other).ratio() >= 0.8


def recorded_for(contact: dict, to) -> bool | None:
    """Whether the recipient a service recorded (``contact``, as PostGrid's answers write
    one) is ``to``: the same names, the same street but for USPS's spelling, and the same
    town or ZIP code. None when only the street's name is a letter or two off: a typing
    mistake put right, or another street."""
    from comms import postgrid

    def said(of: dict, key: str) -> str:
        value = of.get(key)
        return value if isinstance(value, str) else ""

    asked = postgrid._contact_body(to)  # "C/O a name" is asked for as a name
    who = _page_words(" ".join(said(contact, k) for k in ("firstName", "lastName", "companyName")))
    for key in ("firstName", "companyName"):
        name = squeezed(asked.get(key))
        if name and not re.search(rf"(?<![^\W_]){_spaced(name)}(?![^\W_])", who):
            return False
    lines = [street(*(said(of, f"addressLine{n}") for n in (1, 2))) for of in (contact, asked)]
    if not same_street(*lines, alike=True):
        return False
    same_zip = said(contact, "postalOrZip")[:5] == to.zip[:5]
    same_town = _alike(squeezed(said(contact, "city")), squeezed(to.city)) and (
        squeezed(said(contact, "provinceOrState")) in (squeezed(to.state), "")
    )
    if not (same_zip or same_town):
        return False
    return True if same_street(*lines) else None
