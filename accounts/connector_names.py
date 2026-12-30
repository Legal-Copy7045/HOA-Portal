"""Owners' names and home addresses stay out of the Claude connector (D-CONNECTOR-NAMES).

Every answer goes through here, whatever tool made it: a home is its lot number, and a
name or street address the portal knows becomes the lot number or "an owner". It is always
on and has no setting.

* :class:`Names` knows the names (people on record now and before, their earlier names,
  contacts, neighbors asked about a project) and the homes' and mailing addresses.
* :func:`mask` cleans one text; :func:`mask_result` cleans a whole answer, so a field a
  tool forgot is cleaned too. What a tool marks with :func:`role_name` passes as it is: a
  board member acting in that role (a vote, attendance), or a vendor's own name.
* It can't know a misspelling, a nickname or somebody not on record, and leaves alone a
  first or last name on its own that is also an everyday word ("Rose", "Young"); the
  connect page and the manual say so.
"""

from __future__ import annotations

import contextlib
import html
import re
import unicodedata
from collections import defaultdict
from contextvars import ContextVar

A_BOARD_MEMBER = "a board member"
AN_OWNER = "an owner"
A_FORMER_OWNER = "a former owner"
SOMEONE = "someone on record"
A_NEIGHBOR = "a neighbor"
AN_ADDRESS = "an address"


def _words_of(text: str) -> frozenset[str]:
    return frozenset(text.split())


# Names that are also everyday words, or words the portal itself uses: on their own they
# are left alone, or "Bill for mowing" would read "an owner for mowing". Together with the
# other half of the name, or after Mr., Mrs. or "the ... family", they are masked.
EVERYDAY = _words_of("""
    a able account act active admin agent alone an and approved apr april arch art ash aug
    august autumn bank banks basin bay beach bean bear bell bench berry best bill birch bird
    black board bond book booth bowl box branch brick bridge bridges bright brook brooks brown
    burn bush cannon card carpenter case cash chair chambers chance chase chip church city clay
    clear cliff close closed coat coin committee common community contact contractor cook corner
    costs county court cove craft creek crew cross crystal current daisy dale dawn day days de
    deal dec december deck del demo der di do dollar door draft drew drive east elm eve fair
    faith fall farm feb february fee fence fern field fields fine fish flag flower flowers
    forest fountain free fri friday frost garden gardener gate gates gay glass gold good grace
    grant grass gray green grounds grove guard guest hall hand harvest hawk hazel head
    heath heather hedge high hill hills holiday holly home homes hook hope house hunt hunter in
    iris is it ivy jade jan january jasmine jewel jul july jun june just key kitchen lake land
    lane large last laurel law lawn lawyer leaf light lily little long lord lot love low luck
    major man manager maple mar march mark marsh may meadow meadows member miles mill mills
    minor mint mon monday money moon moss mother much nice no north nov november oak oct october
    office official old olive on open or owner owners page paint painter park pat patience pay
    peace pen person pike pine piper place plan plant plumber point pole pond pool porch post
    power powers price pride project rain read red rent reserve resident ridge ring rise river
    rivers road rock roof root rose round row rule rules sage sales sand sandy sat saturday
    savage scale school sea season sep sept sharp shed ship shore short silver skip sky small
    snow so south spa spring springs square staff star stark stone storm street strong sue
    summer summers sun sunday sunny swan temple tenant test thorn thu thur thurs thursday tile
    to tower town track trash tree trust tue tues tuesday turf unit us vale van vendor view
    violet von walk walks wall walls war ward warden warm water waters way wed wednesday weeks
    welcome well wells west white will winter winters wise wood woods worth yard young
    """) | {"grey"}  # us-english: keep
# Two letters are a last name too ("Li", "Ng"), unless they are a word or a state.
_TWO = _words_of("""
    ad ah al am as at be by co ct dc dr ed el et ex go ha he hi hm id if la lo ma md me my nj ny
    oh ok op pa pm re st to un up va vs we
    """)
# A company on the deed is never split into a first and a last name.
_COMPANY = _words_of("""
    association bank builders co company construction corp corporation development enterprises
    group holdings homes inc incorporated investments llc llp lp ltd partners partnership
    properties realty rentals
    """)
# These say "company" on their own; "Elm Lane homes" and "the Elm Lane association" don't.
_SURELY = _words_of("""
    co company corp corporation enterprises holdings inc incorporated investments llc llp lp ltd
    partners partnership trust
    """)
# What a deed says about people: a person's name ends or begins at these words.
_LEGAL = _words_of("""
    administrator administratrix agreement and as attorney beneficiary by c/o co-executor
    co-executors co-trustee co-trustees common custodian dated deceased dtd entireties entirety
    estate et executor executors executrix fact family for guardian heirs husband in irrevocable
    joint late life living married minor of or personal poa representative revocable right
    rights successor survivor survivorship tenant tenants the trust trustee trustees u/a u/d/t
    u/t/d under ux wife with
    """)
_TITLES = frozenset(("mr", "mrs", "ms", "mx", "miss", "dr", "prof", "rev", "sir"))
_SUFFIXES = frozenset(("jr", "sr", "ii", "iii", "iv", "v", "esq", "md", "phd"))
_STREET_WORDS = {
    "alley": "aly",
    "avenue": "ave av",
    "boulevard": "blvd",
    "circle": "cir circ",
    "close": "",
    "court": "ct crt",
    "cove": "cv",
    "crescent": "cres",
    "crossing": "xing",
    "drive": "dr drv",
    "highway": "hwy",
    "lane": "ln",
    "loop": "lp",
    "parkway": "pkwy",
    "path": "",
    "pike": "pk",
    "place": "pl",
    "plaza": "plz",
    "point": "pt",
    "ridge": "rdg",
    "road": "rd",
    "row": "",
    "run": "",
    "square": "sq",
    "street": "st str",
    "terrace": "ter terr",
    "trace": "trce",
    "trail": "trl tr",
    "view": "vw",
    "walk": "",
    "way": "wy",
}
_TO_WORD = {s: w for w, short in _STREET_WORDS.items() for s in (w, *short.split())}
_SUFFIX = r"(?:" + "|".join(sorted(_TO_WORD, key=len, reverse=True)) + r")"
# Characters that show nothing and could sit inside a name.
_HIDDEN = re.compile(
    "[\u00ad\u034f\u061c\u115f\u1160\u17b4\u17b5\u180b-\u180e\u3164\ufe00-\ufe0f\uffa0\u200b-\u200f\u202a-\u202e\u2060-\u2064\ufeff]"
)
# Letters written as one, and letters with a stroke, which no normal form takes apart.
_JOINED = {"\ufb00": "ff", "\ufb01": "fi", "\ufb02": "fl", "\ufb03": "ffi", "\ufb04": "ffl"}
_JOINED |= {"\ufb05": "st", "\ufb06": "st", "\u00df": "ss", "\u00e6": "ae", "\u00c6": "Ae"}
_JOINED |= {"\u0153": "oe", "\u0152": "Oe"}
_LIGATURES = str.maketrans(_JOINED)
_STROKES = {"\u0142": "l", "\u00f8": "o", "\u0111": "d", "\u00f0": "d", "\u0131": "i"}
_START, _END = r"(?<![^\W_])", r"(?![^\W_])"  # around an address
_FROM, _TO = r"(?<![^\W\d_])", r"(?![^\W\d_])"  # around a name: "Reyes2024.pdf" has one
_BETWEEN = r"[\s_.,-]+"  # the words of an address
_PARTICLES = re.compile(
    r"\b(?:(?:de|del|della|di|da|du|van|von|la|le|mac|mc|st|den|der|el|al|ter|ten|vander)\s+)+(?=\w{2})"
)
_FILE = re.compile(
    r"(?<![^\s/])[^\s/]{1,250}\.(?:pdf|jpe?g|png|heic|docx?|xlsx?|csv|txt)\b", re.IGNORECASE
)
_CAMEL = re.compile(r"(?<=[^\W\d_A-Z])(?=[A-Z])")
_GAP = r"[\s_.,]+"
_HONORIFIC = (
    r"(?:(?:mr|mrs|ms|mx|miss|dr|prof|rev)\.?[\s_]+"
    r"(?:(?:and|&)[\s_]+(?:mr|mrs|ms|mx|miss|dr|prof|rev)\.?[\s_]+)?)"
)
_LABELS = r"(?:Lot \d+|" + "|".join((A_BOARD_MEMBER, AN_OWNER, A_FORMER_OWNER, SOMEONE)) + ")"
_TWICE = re.compile(rf"({_LABELS})(?:(?:\s*,\s*|\s+(?:and|&)\s+|\s+)\1(?!\w)|\s*\(\1\))+")


class Shown(str):
    """Text already cleaned, or a name shown on purpose: ``mask_result`` leaves it."""


def role_name(value) -> Shown:
    """A board member acting in that role (who voted, who was present), or a vendor."""
    return Shown("" if value is None else str(value))


def home(lot) -> Shown:
    """The one way a tool names a home."""
    return Shown(lot.lot_ref) if lot is not None else Shown("")


def _plain(text: str) -> str:
    if "&#" in text:
        text = html.unescape(text)
    return unicodedata.normalize("NFC", _HIDDEN.sub("", text)).translate(_LIGATURES)


def _fold(text: str) -> str:
    """Lower case without accents, each character still in its place."""
    out = []
    for ch in text:
        base = unicodedata.normalize("NFKD", ch)[:1] or ch
        low = base.lower()
        low = _STROKES.get(low, low)
        if ch in "\u2018\u2019\u02bc\u0060\u00b4":
            low = "'"
        elif ch in "\u2010\u2011\u2012\u2013\u2014\u2015\u2212":
            low = "-"
        out.append(low if len(low) == 1 else ch)
    return "".join(out)


def _words(name: str) -> list[str]:
    return [w for w in re.split(r"[\s_,.()\"]+", _fold(_plain(name))) if w]


def _spaced(words) -> str:
    return _GAP.join(re.escape(w) for w in words)


def _street(words: list[str]) -> tuple[tuple[str, ...], str]:
    """(the street's own words, its Way, Lane or Drive written out or "")."""
    if len(words) > 1 and words[-1] in _TO_WORD:
        return tuple(words[:-1]), _TO_WORD[words[-1]]
    return tuple(words), ""


def _llc(words) -> tuple[str, ...]:
    """The words with "L.L.C.", "L.L.P." and "L.P." as one word each."""
    text = re.sub(r"\bl l ([cp])\b", r"ll\1", " ".join(words))
    return tuple(re.sub(r"\bl p\b", "lp", text).split())


class Names:
    """What the portal knows about names and addresses, read once for one answer."""

    def __init__(self) -> None:
        self.full: dict[tuple[str, ...], set[str]] = defaultdict(set)
        self.turned: dict[tuple[str, ...], set[str]] = defaultdict(set)  # "Reyes, Morgan"
        self.single: dict[str, set[str]] = defaultdict(set)
        self.guarded: dict[str, set[str]] = defaultdict(set)  # everyday words that are last names
        self.dotted: dict[tuple[str, str], set[str]] = defaultdict(set)  # "A. Pool", not "a pool"
        self.companies: dict[tuple[str, ...], set[str]] = defaultdict(set)  # without the LLC
        # By number and street, then by Way or Lane: two streets can share a name.
        self.homes: dict[tuple[str, tuple[str, ...]], dict[str, int]] = defaultdict(dict)
        self.streets: dict[tuple[str, ...], set[str]] = defaultdict(set)
        self.addresses: dict[tuple[str, ...], str] = {}
        self.keep: set[tuple[str, ...]] = set()
        self._read()
        self._pattern = self._build()
        self._known = self._strings()

    # --- Reading --------------------------------------------------------------------------

    def _read(self) -> None:
        from core.scoping import system_access

        with system_access("connector: names and addresses to leave out"):
            self._read_homes()
            self._read_people()
            self._read_kept()
            self._read_others()

    def _read_homes(self) -> None:
        from community.lot_map import street_names
        from community.models import ContactProfile, Lot

        for lot in Lot.objects.only("number", "street_address"):
            if not lot.has_address:
                continue
            words = _words(lot.label)
            if len(words) > 1 and words[0][0].isdigit():
                base, kind = _street(words[1:])
                self.homes[words[0], base][kind] = lot.number
                self.streets[base].add(kind)
            else:
                self.addresses[tuple(words)] = f"Lot {lot.number}"
        for name in street_names().values():
            if words := _words(name or ""):
                base, kind = _street(words)
                self.streets[base].add(kind)
        for street, typed in ContactProfile.objects.exclude(
            mail_street="", mailing_address=""
        ).values_list("mail_street", "mailing_address"):
            for line in (street, *typed.splitlines()):
                words = _words(line)
                # A line with a number is a street or a box; a town alone says little.
                if len(words) > 1 and any(w[0].isdigit() for w in words[:3]):
                    self.addresses.setdefault(tuple(words), AN_ADDRESS)

    def _read_people(self) -> None:
        from arc.models import SignoffRequest
        from community.models import (
            AccountChangeRequest,
            AccountContact,
            BoardSeat,
            Ownership,
            Person,
            PersonNameChange,
        )

        homes: dict[int, set[int]] = defaultdict(set)
        for person, number in Ownership.objects.active().values_list("person_id", "lot__number"):
            homes[person].add(number)
        for person, number in AccountContact.objects.active().values_list(
            "person_id", "account__lot__number"
        ):
            homes[person].add(number)
        owned = set(Ownership.objects.values_list("person_id", flat=True))
        board = set(BoardSeat.objects.active().values_list("person_id", flat=True))
        label = {}
        people = list(Person.objects.values_list("pk", "display_name", "legal_name"))
        for pk, _shown, _legal in people:
            if pk in board:
                label[pk] = A_BOARD_MEMBER
            elif len(homes[pk]) == 1:
                label[pk] = f"Lot {next(iter(homes[pk]))}"
            elif homes[pk]:
                label[pk] = AN_OWNER
            else:
                label[pk] = A_FORMER_OWNER if pk in owned else SOMEONE
        for pk, shown, legal in people:
            self.add_person(shown, label[pk])
            self.add_person(legal, label[pk])
        for pk, shown, legal in PersonNameChange.objects.values_list(
            "person_id", "old_display_name", "old_legal_name"
        ):
            self.add_person(shown, label.get(pk, SOMEONE))
            self.add_person(legal, label.get(pk, SOMEONE))
        for shown, legal in AccountChangeRequest.objects.exclude(
            name="", legal_name=""
        ).values_list("name", "legal_name"):
            self.add_person(shown, SOMEONE)
            self.add_person(legal, SOMEONE)
        for name, address in SignoffRequest.objects.exclude(name="", address="").values_list(
            "name", "address"
        ):
            self.add_person(name, A_NEIGHBOR)
            words = _words(address.splitlines()[0] if address else "")
            if len(words) > 1:
                self.addresses.setdefault(tuple(words), AN_ADDRESS)

    def _read_others(self) -> None:
        """People outside the register whose names the portal's own titles or texts can hold.
        Only their whole name counts: a sender can be called "Support Team"."""
        from django.apps import apps

        for (model, field), _why in OTHER_NAMES.items():
            manager = apps.get_model(model).objects
            rows = manager.unscoped(_why) if hasattr(manager, "unscoped") else manager.all()
            for name in rows.exclude(**{field: ""}).values_list(field, flat=True).distinct():
                self.add_person(name or "", SOMEONE, alone=False)

    def _read_kept(self) -> None:
        """Vendors, companies and places keep their names, a street without a number too."""
        from community.models import CommonArea, CommunityProfile
        from operations.models import Vendor

        profile = CommunityProfile.get()
        names = [profile.legal_name, profile.short_name, profile.management_company_name]
        names += Vendor.objects.values_list("name", flat=True)
        names += CommonArea.objects.values_list("name", flat=True)
        for name in names:
            words = tuple(_words(name or ""))
            # Someone who is both an owner and a vendor stays an owner, and one word that is
            # also an owner's name keeps nobody's.
            one = words[0] if len(words) == 1 else ""
            taken = one in EVERYDAY or one in self.single or one in self.guarded
            if words and not (words in self.full or self._an_owners(words) or (one and taken)):
                self.keep.add(words)

    def _an_owners(self, words: tuple[str, ...]) -> bool:
        """Is this an owner's company without its last words: "Quill Holdings" for Quill
        Holdings LLC?"""
        return words in self.companies or self._on_record(words)

    def _on_record(self, words: tuple[str, ...]) -> bool:
        """An owner's whole name, or a company's that leaves out only its last words."""
        words = _llc(words)
        return any(
            full[: len(words)] == words and all(w in _COMPANY for w in full[len(words) :])
            for full in map(_llc, self.full)
        )

    def add_person(self, name: str, label: str, *, alone: bool = True) -> None:
        """One name as it is written on record, with the ways people write it. ``alone``: a
        first or last name on its own counts too."""
        text = _fold(_plain(name or ""))
        self._add(text, label, alone)
        # "O'Brannigan" also as "OBrannigan" and "O Brannigan", "De Lucca" as "DeLucca".
        others = {re.sub(r"(?<=\w)'(?=\w)", to, text) for to in ("", " ")}
        others.add(re.sub(_PARTICLES, lambda m: re.sub(r"\s", "", m[0]), text))
        for other in others - {text}:
            self._add(other, label, alone)
        # The server's own output drops letters with an accent: "José Núñez" is "Jos Nez" there.
        bare = _fold((name or "").encode("ascii", "ignore").decode())
        if not (name or "").isascii() and len(_words(bare)) > 1:
            self._add(bare, label, False)  # "Peña" alone would hide every "pea"
            self.guarded[_words(bare)[-1]].add(label)  # so on its own only as a name is written

    def _add(self, text: str, label: str, alone: bool) -> None:
        words = _words(text)
        if any(w in _COMPANY for w in words) or re.search(r"\bl\.\s?l\.\s?[cp]\b", text):
            self._full(words, label)
            ends = _COMPANY | _LEGAL | {"l", "c", "p"}
            while words and words[-1] in ends:
                words.pop()
            while words and words[0] == "the":
                words.pop(0)
            if len(words) > 1 or (words and self._stands_alone(words[0])):
                self.companies[tuple(words)].add(label)
            return
        if any(w in _LEGAL for w in words):
            self._full(words, label)
        people = self._people(text)
        for i, person in enumerate(people):
            if len(person) == 1 and len(people) > 1:
                family = next((p[-1] for p in people[i + 1 :] if len(p) > 1), "")
                if family:  # "Morgan & Casey Reyes": Morgan Reyes too
                    self._person([person[0], family], label, alone=alone)
                    continue
            self._person(person, label, alone=alone)

    @staticmethod
    def _people(text: str) -> list[list[str]]:
        """The people a line names: "Morgan & Casey Reyes, Trustees of the Reyes Trust dated
        January 5, 2020" is Morgan, Casey Reyes, Reyes and January."""
        parts = [_words(p) for p in text.split(",")]
        parts = [[w for w in p if w not in _TITLES and w not in _SUFFIXES] for p in parts]
        parts = [p for p in parts if p]
        plain = not re.search(r"[&/;()\d]", text) and not any(w in _LEGAL for w in _words(text))
        if plain and len(parts) == 2 and len(parts[0]) <= 2 and len(parts[1]) <= 3:
            return [[*parts[1], *parts[0]]]  # "Reyes, Morgan A."
        out: list[list[str]] = [[]]
        for found in re.finditer(r"[^\s_,.()\"&;]+|[,()&;]", text):
            for word in found[0].split("/") if found[0] not in _LEGAL else (found[0],):
                if word in _TITLES or word in _SUFFIXES:
                    continue
                if word in _LEGAL or not word or not word[0].isalpha():
                    out.append([])
                else:
                    out[-1].append(word)
                    if "/" in found[0]:
                        out.append([])
        return [p for p in out if p]

    def _person(self, words: list[str], label: str, *, alone: bool) -> None:
        self._full(words, label) if alone or len(words) > 1 else None
        first, last = words[0], words[-1]
        if len(words) > 1:
            self._full([first, last], label)
            self.turned[last, first].add(label)
            if first[0].isalpha() and alone:
                if self._stands_alone(last):
                    self._full([first[0], last], label)
                else:
                    self.dotted[first[0], last].add(label)
        for word in words if alone else ():
            self._alone(word, label, last=word == last)

    @staticmethod
    def _stands_alone(word: str) -> bool:
        """Is this word on its own clearly a name?"""
        return word.replace("-", "").replace("'", "").isalpha() and not (
            len(word) < 2 or word in EVERYDAY or word in _TWO
        )

    def _full(self, words, label: str) -> None:
        words = tuple(words)
        if len(words) > 1 or (words and self._stands_alone(words[0])):
            self.full[words].add(label)

    def _alone(self, word: str, label: str, *, last: bool) -> None:
        if self._stands_alone(word):
            self.single[word].add(label)
            for part in word.split("-") if "-" in word else ():
                if len(part) > 2 and self._stands_alone(part):
                    self.single[part].add(label)
        elif last and len(word) > 1 and word.isalpha():
            self.guarded[word].add(label)

    # --- Matching --------------------------------------------------------------------------

    def _build(self) -> re.Pattern | None:
        def longest(rows):
            return sorted(rows, key=lambda w: (-len(w), -sum(map(len, w)), w))

        def together(words) -> bool:
            """May the two halves stand without a gap, as in "MorganReyes.pdf"?"""
            return all(len(w) > 2 for w in words) and any(w not in EVERYDAY for w in words)

        address, name = [], []
        if self.addresses:
            rows = "|".join(_spaced(w) for w in longest(self.addresses))
            address.append(rf"(?P<line>{rows})")
        if self.streets:
            rows = "|".join(_BETWEEN.join(map(re.escape, w)) for w in longest(self.streets))
            address.append(
                r"(?P<lot>lot\s+)?"
                r"(?P<before>(?:\d+[a-z]?\s?(?:,|&|-|/|\band\b|\bor\b|\bto\b|\bthrough\b)\s?(?:and\s)?){0,3})"
                r"(?P<number>\d+(?:-?[a-z])?)[\s_,.:#-]+"
                r"(?:(?:on|[nsew]|north|south|east|west)\.?[\s_]+)?"
                rf"(?P<street>{rows})(?:{_BETWEEN}(?P<kind>{_SUFFIX}))?"
            )
            address.append(
                rf"(?P<after>{rows})(?:{_BETWEEN}(?P<sort>{_SUFFIX}))?(?P<gap>[\s_,.:#-]+(?:no\.?\s?|number\s)?)"
                r"(?P<post>\d+[a-z]?)"
                r"(?:(?=(?P<then>[\s_,.:#-]+)(?:(?:on|[nsew]|north|south|east|west)\.?[\s_]+)?"
                rf"(?P<next>{rows})(?![^\W_]))|)"
                r"(?P<count>(?=\s[a-z]))?"
            )
        if self.keep or self.streets:
            rows = [_spaced(w) for w in longest(self.keep)]
            rows += [_spaced(w) + _GAP + _SUFFIX for w in longest(self.streets)]
            address.append(rf"(?P<keep>{'|'.join(rows)})")
        if self.companies:
            rows = "|".join(_spaced(w) for w in longest(self.companies))
            tail = "|".join(sorted(_COMPANY | {"family"}, key=lambda w: (-len(w), w)))
            name.append(
                rf"(?:the[\s_]+)?(?P<company>{rows})(?:{_GAP}(?!co-)(?:{tail}|l\.?\s?l\.?\s?[cp])(?![^\W_]))*"
            )
        if self.full:
            rows = []
            for words in longest(self.full):
                if len(words) == 2:
                    # "Morgan A. Reyes" is Morgan Reyes; "Reyes, Morgan" is a row of its own.
                    middle = rf"{_GAP}(?:[a-z]\.?{_GAP})?"
                    middle = rf"(?:{middle})?" if together(words) else middle
                    rows.append(middle.join(re.escape(w) for w in words))
                else:
                    rows.append(_spaced(words))
            name.append(rf"{_HONORIFIC}?(?P<full>{'|'.join(rows)})")
        if self.turned:
            rows = "|".join(
                (r"(?:\s?[,_]\s?)?" if together(w) else r"\s?[,_]\s?").join(map(re.escape, w))
                for w in longest(self.turned)
            )
            name.append(rf"(?P<turned>{rows})(?:\s[a-z]\b\.?)?")
        if self.dotted:
            pairs = [(a, re.escape(b)) for a, b in longest(self.dotted)]
            rows = "|".join(rf"{a}(?:\.\s?|_){b}" for a, b in pairs)
            name.append(rf"(?P<dotted>{rows})")
            rows = "|".join(rf"{a}[\s_]{b}" for a, b in pairs)
            name.append(rf"{_HONORIFIC}(?P<mister>{rows})")
        last = sorted({*self.guarded, *self.single}, key=lambda w: (-len(w), w))
        if last:
            rows = "|".join(re.escape(w) for w in last)
            name.append(rf"{_HONORIFIC}(?P<titled>{rows})(?:e?s(?![^\W_]))?")
            name.append(rf"(?:the[\s_]+)?(?P<family>{rows})[\s_]+(?:family|household|residence)")
        if self.single:
            rows = "|".join(re.escape(w) for w in sorted(self.single, key=lambda w: (-len(w), w)))
            name.append(rf"(?P<single>{rows})(?:e?s(?![^\W_]))?")
        self._joined = defaultdict(set)
        for words, labels in (*self.full.items(), *self.turned.items()):
            self._joined["".join(words)] |= labels
        # A vendor's or a street's name can also begin an owner's: "Elm Lane Holdings LLC".
        self._names = re.compile(_FROM + f"(?:{'|'.join(name)})" + _TO) if name else None
        either = [_START + f"(?:{'|'.join(address)})" + _END] if address else []
        either += [_FROM + f"(?:{'|'.join(name)})" + _TO] if name else []
        return re.compile("|".join(either)) if either else None

    @staticmethod
    def _one(labels: set[str]) -> str:
        return next(iter(labels)) if len(labels) == 1 else AN_OWNER

    def _base(self, street: str) -> tuple[str, ...]:
        words = tuple(_words(street))
        return words if words in self.streets else tuple(_words(street.replace("-", " ")))

    def _at(self, number: str, base: tuple[str, ...], kind: str | None = None) -> str | None:
        """The home at a house number, "14A" and "14-A" as 14: its lot, or "an address" when
        two streets share the name and the text doesn't say which. None without a home."""
        plain = number.rstrip("abcdefghijklmnopqrstuvwxyz-")
        sort = _TO_WORD.get(kind or "", "")
        rows = [self.homes[n, base] for n in (number, plain) if (n, base) in self.homes]
        if not rows:
            return None
        lots = next((r for r in rows if sort in r), rows[0])
        lot = lots.get(sort)
        # The Lane has no such number, only the Way: an address, but nobody's home.
        elsewhere = bool(sort) and sort in self.streets[base]
        if lot is None and len(lots) == 1 and not elsewhere:
            lot = next(iter(lots.values()))
        return AN_ADDRESS if lot is None else f"Lot {lot}"

    def _label(self, found: re.Match) -> str | None:
        """What goes in the text for one match, or None to leave it."""
        part = found.groupdict()
        if part.get("keep"):
            return None
        if part.get("line"):
            return self.addresses.get(tuple(_words(part["line"])), AN_ADDRESS)
        if part.get("street"):
            base = self._base(part["street"])
            lot = self._at(part["number"], base, part["kind"])
            lots = part["lot"]
            if lot is None and not lots and not part["before"]:
                # "In 2026 Imaginary Orchard Way was paved", "Phase 2: Imaginary Orchard Way"
                gap = found[0][
                    found.end("number") - found.start() : found.start("street") - found.start()
                ]
                if re.fullmatch(r"(?:19|20)\d\d", part["number"]) or re.search("[:,]", gap):
                    return None
            if lots and not part["before"]:  # "Lot 14 Maple Way": house 14, or lot 14
                return lot
            if (
                lot is None
                and not part.get("kind")
                and len(base) < 2
                and "" not in self.streets[base]
            ):
                # "3 elm trees": a one-word street needs its Way or Lane, or a home's number.
                return None
            others = re.findall(r"\d+[a-z]?", part["before"] or "")
            labels = [f"Lot {n}" for n in others] if lots else []
            for number in [*([] if lots else others), part["number"]]:
                labels.append(self._at(number, base, part["kind"]) or AN_ADDRESS)
            return " and ".join(dict.fromkeys(labels))
        if part.get("after"):  # "Maple Way 14", but not "Maple Way 2026"
            lot = self._at(part["post"], self._base(part["after"]), part["sort"])
            if part["next"]:
                return self._between(part, lot)
            if lot and part["count"] is not None and part["gap"].strip() == ",":
                return AN_ADDRESS  # "Maple Way, 3 potholes": a count or a house, so no lot is named
            return lot
        if part.get("company"):
            if self._kept_too(found):
                return None
            return self._one(self.companies.get(tuple(_words(part["company"])), set()))
        for key in ("full", "turned"):
            if part.get(key):
                words = _words(part[key])
                # The second look: without the middle initial.
                labels = self._joined.get("".join(words)) or self._joined.get(words[0] + words[-1])
                return self._one(labels or set())
        if initial := part.get("dotted") or part.get("mister"):
            first, last = _words(initial)
            return self._one(self.dotted.get((first, last), set()))
        for key in ("titled", "family", "single"):
            if part.get(key):
                word = part[key]
                return self._one(self.single.get(word) or self.guarded.get(word) or set())
        return AN_OWNER

    def _between(self, part: dict, lot: str | None) -> str | None:
        """A number between two streets: "Elm Lane, 165 Maple Way" is the second street's,
        "Elm Lane 3, Maple Way 165" the first's. When the text doesn't say, the one with a home
        at that number has it, and no lot is named when both have."""
        before, behind = (re.search(r"[,.:#\n-]", part[gap]) for gap in ("gap", "then"))
        if before and not behind and not (lot and re.search(r"#|n(?:o|umber)\b", part["gap"])):
            return None  # but "Elm Lane #3 oak trees" is the first street's
        if behind and not before:
            return lot
        if lot is None:
            return None
        other = self._at(part["post"], self._base(part["next"]))
        return lot if other in (None, lot) else AN_ADDRESS

    def _says_company(self, found: re.Match) -> bool:
        """Does the text name an owner's company by more than its short name: with an LLC or
        Holdings, or as the name stands on record?"""
        rest = _llc(_words(found.string[found.end("company") : found.end()]))
        if not rest:
            return False
        return bool(_SURELY & set(rest)) or self._on_record((*_words(found["company"]), *rest))

    def _kept_too(self, found: re.Match) -> bool:
        """An owner's company whose short name is also a street or a vendor, where nothing says
        that the company is meant: "the Elm Lane gate", "Elm Lane homes"."""
        words = tuple(_words(found["company"]))
        base, kind = _street(list(words))
        street = bool(kind) and kind in self.streets.get(base, ())
        return (street or words in self.keep) and not self._says_company(found)

    def _longer(self, found: re.Match, folded: str, text: str) -> re.Match:
        """An owner's name that begins with a vendor's or a street's: "Elm Lane 14 Trust",
        "3 Elm Lane Holdings LLC". "Elm Lane homes" stays the street, and at a home's address
        only a whole name on record counts: "3 Elm Lane, partners in crime"."""
        if self._names is None:
            return found
        first = found
        if found.groupdict().get("company") and found.start("company") > found.start():
            # "The Elm Lane 3 fence": is it the street's behind "the"?
            found = self._pattern.match(folded, found.start("company")) or found
        part = found.groupdict()
        group = next((g for g in ("keep", "street", "after") if part.get(g)), None)
        if group is None:
            return first
        at_home = group != "keep" and self._label(found) is not None
        for start in dict.fromkeys((found.start(), found.start(group))):
            whole = self._names.match(folded, start)
            if whole is None or whole.end() <= found.end() or self._a_sentence(whole, text):
                continue
            names = whole.groupdict()
            if names.get("company") and at_home:
                longer = _llc(_words(whole[0])) in {_llc(w) for w in self.full}
            elif names.get("company"):  # "Elm Lane Gardens" LLC is a longer short name
                longer = whole.end("company") > found.end() or self._says_company(whole)
            else:
                longer = group == "keep" or bool(names.get("full") or names.get("turned"))
            if longer:
                return first if first.end() == whole.end() else whole
        return found

    def _a_sentence(self, found: re.Match, text: str) -> bool:
        """Will Price is a name, "the vendor will price the job" is not: when each half is an
        everyday word, it takes capitals, a Mr. or Mrs., or a file name's "_"."""
        part = found.groupdict()
        if part.get("mister"):  # "Miss A Day", not "can't miss a day"
            verb = found[0].startswith("miss") and "_" not in found[0]
            return verb and not text[found.start("mister")].isupper()
        whole = part.get("full") or part.get("turned")
        if not whole or "_" in whole or re.match(_HONORIFIC, found[0]):
            return False
        if any(self._stands_alone(w) for w in _words(whole)):
            return False
        group = "full" if part.get("full") else "turned"
        typed = re.findall(r"[^\W\d_]+", text[found.start(group) : found.end(group)])
        return not all(w[0].isupper() for w in typed)

    def _file(self, found: re.Match) -> str:
        """ "FenceReyes.pdf" as "Fence_Reyes.pdf", when that shows a name."""
        apart = _CAMEL.sub("_", found[0])
        words = re.split(r"[\W\d_]+", _fold(apart))
        return apart if any(w in self.single or w in self.guarded for w in words) else found[0]

    def mask(self, text: str, instead: str | None = None) -> str:
        """``text`` with every known name and address replaced by its label (or ``instead``)."""
        text = _plain(text)
        if self._pattern is None or not text:
            return text
        text = _FILE.sub(self._file, text)
        folded, out, at, start = _fold(text), [], 0, 0
        while found := self._pattern.search(folded, start):
            found = self._longer(found, folded, text)
            start = found.end()
            label = self._label(found)
            if label is None or self._a_sentence(found, text):
                part = found.groupdict()
                if part.get("street"):
                    start = found.end("number")  # "In 2026 Maple Way 165": look again after 2026
                elif part.get("after"):
                    start = found.end("after")
                continue
            at_digit = folded[found.end() : found.end() + 1].isdigit()  # "Reyes2024.pdf"
            out += [text[at : found.start()], label if instead is None else instead]
            out += ["_"] if at_digit else []
            at = found.end()
        if not at:
            return text
        return _TWICE.sub(r"\1", "".join([*out, text[at:]]))

    # --- Texts somebody else cut, and searches ------------------------------------------------

    def _strings(self) -> list[str]:
        rows = {" ".join(w) for w in (*self.full, *self.turned, *self.companies, *self.addresses)}
        rows |= {*self.single, *self.guarded}
        for (number, base), _lot in self.homes.items():
            for kind in self.streets[base]:
                shorts = [s for s, w in _TO_WORD.items() if w == kind] if kind else [""]
                rows |= {" ".join((number, *base, s)).strip() for s in shorts}
        return sorted(rows)

    def trim_cut_end(self, text: str) -> str:
        """``text`` without a tail that could be the start of a name or an address."""
        plain = _plain(text)
        tail = _fold(plain)
        worst = len(tail)
        for known in self._known:
            for size in range(min(len(known), len(tail)), 0, -1):
                start = len(tail) - size
                if known.startswith(tail[start:]) and (start == 0 or not tail[start - 1].isalnum()):
                    worst = min(worst, start)
                    break
        return plain[:worst].rstrip()

    def trim_cut_start(self, text: str) -> str:
        """``text`` without a beginning that could be the rest of a name or an address."""
        plain = _plain(text)
        head = _fold(plain)
        best = 0
        for known in self._known:
            for size in range(min(len(known), len(head)), 0, -1):
                if known.endswith(head[:size]) and (size == len(head) or not head[size].isalnum()):
                    best = max(best, size)
                    break
        return plain[best:].lstrip()


# --- For the tools ------------------------------------------------------------------------------

# Names kept outside the register of people that a title or a text can repeat, with why each is
# read. Every other column of names is in NOT_READ (accounts/tests/test_connector_names.py).
OTHER_NAMES = {
    ("ledger.ResaleRequest", "requester_name"): "connector: a buyer or agent, in My items",
    ("comms.ThreadOutsideCode", "name"): "connector: who writes for an owner",
    ("arc.SignoffResponse", "signer_name"): "connector: who answered about a project",
    ("arc.SignoffProposal", "signer_name"): "connector: who answered about a project",
}
# Words the portal writes itself, so an owner called "Active" or "January" changes none.
_OWN_WORDS = frozenset(
    ("status", "kind", "category", "area", "office", "outcome", "how", "insurance", "needs", "from")
)

_open: ContextVar[Names | None] = ContextVar("connector_names", default=None)


@contextlib.contextmanager
def reading():
    """Read the names once for everything inside (``connector_tools.call``)."""
    if _open.get() is not None:
        yield _open.get()
        return
    token = _open.set(Names())
    try:
        yield _open.get()
    finally:
        _open.reset(token)


def current() -> Names:
    return _open.get() or Names()


def mask(value) -> str:
    text = "" if value is None else str(value)
    return str(value) if isinstance(value, Shown) else current().mask(text)


def _address_only(url: str) -> str:
    """A link keeps its path; what was searched for never goes along."""
    path, mark, query = url.partition("?")
    if not mark:
        return url
    from urllib.parse import unquote_plus

    query, hash_, place = query.partition("#")
    words = unquote_plus(query)
    if current().mask(words) != _plain(words):
        return path + hash_ + place
    return url


def mask_result(value, key: str = ""):
    """The whole answer cleaned: every text in it, whichever tool wrote it."""
    if isinstance(value, Shown):
        return str(value)
    if isinstance(value, str) and key in _OWN_WORDS:
        return value
    if isinstance(value, str):
        return _address_only(value) if key in ("link", "page", "url") else current().mask(value)
    if isinstance(value, dict):
        return {k: mask_result(v, k) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [mask_result(v, key) for v in value]
    return value
