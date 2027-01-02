"""A text never answers about another property (D-SMS-HELPER, owner 2027-01-02: "make sure a
text can never give an answer about another property").

Whatever role the login has:

* ``names_another`` refuses a question that names a home that isn't the person's, by its form:
  nothing is looked up, so the refusal doesn't tell who or what is on the register.
* ``asks_elsewhere`` and ``asks_of_others`` refuse one of the portal's records where the question
  has a number left that could be a home, or asks about somebody else.
* ``community.assistant_mine`` (``by_text``) reads a person's records only for the homes on
  their own account today, and the community's only as every owner sees them.
* ``tells_of_another`` checks the words that go out, wherever they came from (a title someone
  typed, a document, the AI), against the register; when in doubt they stay in the portal.
* ``sole_holder`` keeps records off a phone that people of different homes confirmed.
"""

from __future__ import annotations

import re
import unicodedata

from core import policy
from core.scoping import system_access

REFUSAL = (
    "By text I answer only about your own home and the community, never about another home or "
    "person."
)
# What a number belongs to when it names a home.
_KIND = r"(?:lots?|units?|parcels?|propert(?:y|ies)|houses?|homes?|apartments?|apt)"
_NO = r"(?:is|are|number|numbers|nos?\.?|nr\.?|num\.?|#|:|=)"
# After a number: a size or a count, not a home ("my lot is 2 acres", "a lot 3 questions").
_UNIT = (
    r"(?:\.\d|%|\s*(?:st|nd|rd|th)\b|[\s-]*(?:acres?|feet|foot|ft|inch(?:es)?|yards?|miles?|sq\w*|square|"
    r"stor(?:y|ies)|levels?|floors?|bed\w*|bath\w*|colou?rs?|percent|days?|weeks?|months?|years?|"
    r"hours?|minutes?|times?|am|pm|a\.m|p\.m|people|persons?|dogs?|cats?|pets?|cars?|vehicles?|"
    r"trucks?|trees?|questions?|things?|payments?|meetings?|events?|votes?|news|announcements?|"
    r"requests?|violations?|charges?|dollars?|owners?|homes|houses|lots|of\s+(?:my|the)|and\s+up|"
    r"or\s+(?:more|less)|more)\b)"
)


def _named(words: str) -> str:
    """A home by its number: "lot 7", "lot number seven", "unit #7", "Lot A7", "lot (7)"."""
    return (
        rf"(?<!\ba )\b{_KIND}(?:\s*{_NO}){{0,3}}[\s\"'(-]*"
        rf"(?:(?:[a-z][\s-]?)?\d{{1,6}}(?!\d)(?!{_UNIT})|(?:{words})\b(?!{_UNIT}))"
    )


_ORDINAL_LOT = (
    r"\b(?:\d+(?:st|nd|rd|th)|first|second|third|fourth|fifth|sixth|seventh|eighth|ninth)\s+lot\b"
)
# "#7", "number 7", "no. 7" without what it counts; only after ``_COUNTED`` is out.
_BARE = re.compile(r"(?:#|\bnumbers?\b|\bnos?\.)\s*[a-z]?\d", re.I)
# Numbers that name no home: rules, requests, years, dates, times, amounts.
_COUNTED = re.compile(
    r"(?:\b(?:rule|section|sec|article|art|resolution|item|invoice|check|exhibit|paragraph|page|"
    r"phase|step|request|question|violation|form|route|account|acct|ref|reference|chapter|"
    r"amendment|bylaw|version|year)s?\.?|\u00a7+)\s*(?:#|no\.?|number)?\s*\d+(?:[.-]\d+)*"
    r"|\b(?:jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*\.?\s+\d{1,2}(?:st|nd|rd|th)?\b"
    r"|\b(?:19|20)\d\d\b|\b\d{1,2}/\d{1,2}(?:/\d{2,4})?\b|\b\d{1,2}:\d\d\b"
    r"|\$\s?\d[\d,]*(?:\.\d+)?|\b(?:last|next|past|top|latest|first)\s+\d+\b",
    re.I,
)
_SIZED = re.compile(rf"\b\d+(?:{_UNIT})", re.I)
_NEXT_TO = (
    r"(?:ne(?:i|ie)gh?bou?rs?|nabou?rs?|next[- ]door|vecin[oa]s?|"
    r"(?:house|home|lot|people|famil(?:y|ies)|guy|person|owner|one)s?\s+(?:who\s+\w+\s+|that\s+\w+\s+)?"
    r"(?:behind|beside|across|opposite|next\s+to|to\s+(?:my|the)\s+(?:left|right)|near)|"
    r"across\s+the\s+(?:street|road)|"
    r"(?:previous|prior|former|last|old|other|another|new)\s+(?:homes?|houses?|owners?|lots?)|"
    r"my\s+(?:mother|father|mom|dad|parent|brother|sister|son|daughter|friend|tenant|renter|"
    r"landlord|boss|aunt|uncle|cousin|in-law)s?(?:'s|s')?|"
    r"(?:some|any|every)(?:one|body)(?:\s+else)?|(?:corner|end)\s+(?:house|home|lot)|"
    r"(?:who|which\s+(?:homes?|houses?|owners?|lots?))\s+(?:owes?|has|have|is|are|owns?|lives?|paid))"
)
# Somebody else: only where the answer would be a record of the person's own.
_NEIGHBOR = re.compile(rf"\b{_NEXT_TO}\b", re.I)
# A fact about a neighbor's home, not a rule that applies to it.
_OF_NEIGHBOR = re.compile(
    rf"\b(?:do|does|did|has|have|had|is|are|was|were|who\s+(?:owns|lives)|what\s+(?:does|did|is))\s+"
    rf"(?:\w+\s+){{0,3}}?(?!every|other\b){_NEXT_TO}\b(?!.*\b(?:allowed|permitted|supposed|need|needs|must|"
    r"have\s+to|has\s+to|required|responsible|can|may|should|come|invited|welcome|"
    r"dogs?|cats?|noise|party|parties)\b)",
    re.I,
)
_TITLED = r"\b(?:mr|mrs|ms|miss|dr)\b\.?\s+[a-z]"
# "does ... owe", "... 's balance", "balance of ...": whoever that is, known here or not.
_RECORD = (
    r"(?:owes?|owed|owing|pays?|paid|behind|late|past\s+due|overdue|delinquent|fined|balance|"
    r"payments?|violations?|fines?|dues|arc|account)"
)
_WHOSE = re.compile(
    rf"\b(?:do|does|did|has|have|is|are|was|were)\s+(?:the\s+)?([a-z][a-z'-]+)(?:\s+[a-z][a-z'-]+)?\s+"
    rf"(?:been\s+|ever\s+|still\s+)?{_RECORD}\b"
    rf"|\b([a-z][a-z-]+)(?:'s|s')\s+(?:\w+\s+)?{_RECORD}\b"
    rf"|\b{_RECORD}\s+(?:of|for|by|from)\s+(?:the\s+)?([a-z][a-z'-]+)\b"
    r"|\b(?:what|how)\s+about\s+([a-z][a-z'-]+)\b",
    re.I,
)
# Words in those places that are nobody.
_NOBODY = frozenset(
    """a all also am an any anything april assessment assessments august autopay balance bill bills
    board budget charge charges check checks closed common community credit december dues
    each everything february fee fees fine fines friday hoa home house i in insurance it january
    july june last late lot march may me mine monday money month monthly my myself next no not
    notice notices november october of on open our ours payment payments penalty pool portal
    property quarter quarterly reserve reserves saturday september something statement statements
    sunday that the there these this those thursday to today tomorrow trash tuesday us violation
    violations we wednesday week what when year yearly yesterday you your association ach card
    online mail request requests""".split()  # noqa: SIM905
)
# Names that are everyday words too: one of these alone names nobody.
_EVERYDAY = frozenset(
    """april august autumn baker bank banks barn bell bill bills black bloom blue board book brook
    brooks brown bush call can carol case chase church circle clay community cook court cross
    daisy dale dawn day days dean dell drew drive faith farmer field fields fish fisher flowers
    forest fox frank gardener garden gates gray green grace grant hall hill hills holiday home
    homes hope house ivy jack joy june king knight lake lane law light lily little long love major
    mark marsh may mill mills moon new noble north oak office owens page park parks path paul
    pool poole price rain ray reed rice rich rivers road robin rock rose ross rule sandy season
    shore short show snow south spring star stone street summer sun tanner temple trees violet
    wall walls ward warden water waters way wells west white will winter wood woods word works
    young art cat cats dog dogs deck fence fences shed tree lot lots owner owners rules
    association trust family estate living revocable trustee the and""".split()  # noqa: SIM905
)


# "lot 3", "lot no. 3", "lots 3, 4 and 5"; not the start of "lots 3 through 5".
_LOTS = re.compile(
    r"\blots?\s*(?:is\s*)?(?:#|no\.?|numbers?)?\s*"
    r"(\d{1,6}(?:\s*(?:,\s*(?:and|or)?|and|or|&)\s*#?\d{1,6})*)"
    r"(?![a-z\d]|\s*(?:-|\u2013|to|through|thru|,|and|or|&)\s*#?\d)",
    re.I,
)


def _a_lot() -> re.Pattern:
    from community import assistant

    return re.compile(_named(rf"{assistant._HOUSE_NUMBER}|[ivx]{{2,}}"), re.I)


def _the_house() -> re.Pattern:
    """A home by its street: "the house on Orchard", "the Orchard Way house"."""
    from community import assistant

    return re.compile(
        rf"\bthe\s+(?:house|home|lot)s?\s+(?:on|at|by|in)\b|"
        rf"\b[a-z'-]+\s+(?:{assistant.STREET_WORDS})\s+(?:house|home|lot)s?\b",
        re.I,
    )


def _line(address: str) -> str:
    """The street line: an address on record may name the town too."""
    return re.split(r"[,\n]", (address or "").strip())[0]


def own_lots(user, *, rented: bool = False) -> dict[int, tuple]:
    """{lot id: (lot number, street line)} of the homes on this login's account today.
    ``rented``: a tenant's home too, only to know it when it is named."""
    from community.models import Lot

    roles = policy.roles_for(user)
    ids = roles.account_lot_ids | (roles.tenant_lot_ids if rented else frozenset())
    with system_access("text: the person's own homes"):
        rows = Lot.objects.filter(pk__in=ids).values_list("pk", "number", "street_address")
        return {pk: (number, _line(address)) for pk, number, address in rows}


def _others(mine) -> list[tuple]:
    from community.models import Lot

    with system_access("text: the other homes"):
        rows = Lot.objects.exclude(pk__in=mine).values_list("number", "street_address")
        return [(number, _line(address)) for number, address in rows]


def _people(user, mine, *, board: bool) -> tuple[list[str], set[str]]:
    """(names of the people outside this person's own homes, the words of the names in them).
    ``board``: without the board's members, whose names every owner reads."""
    from community.models import AccountContact, BoardSeat, Ownership, Person

    with system_access("text: the other people"):
        known = {policy.roles_for(user).person_id}
        known |= set(
            Ownership.objects.active().filter(lot_id__in=mine).values_list("person_id", flat=True)
        )
        known |= set(
            AccountContact.objects.active()
            .filter(account__lot_id__in=mine)
            .values_list("person_id", flat=True)
        )
        if board:
            known |= set(BoardSeat.objects.active().values_list("person_id", flat=True))
        known.discard(None)
        rows = Person.objects.exclude(pk__in=known).values_list("display_name", "legal_name")
        names = {" ".join((name or "").split()) for row in rows for name in row}
        own = Person.objects.filter(pk__in=known).values_list("display_name", "legal_name")
        ours = {w.lower() for row in own for name in row for w in _NAME.findall(name or "")}
    return sorted(n for n in names if n), ours


_NAME = re.compile(r"[^\W\d_](?:[^\W\d_]|['\u2019-])+")


def _fold(text: str) -> str:
    """One way of writing: plain apostrophes, no accents, "Saint" for "St."."""
    text = unicodedata.normalize("NFKD", (text or "").replace("\u2019", "'"))
    text = "".join(c for c in text if not unicodedata.combining(c))
    return " ".join(re.sub(r"\bst\.?(?=\s+[a-z])", "Saint", text, flags=re.I).split())


def _street(address: str) -> tuple[str, str]:
    """(house number, street name without its kind): "5B Birch Court" is ("5b", "birch")."""
    from community import assistant

    words = _fold(address).lower().replace(".", "").split()
    if len(words) < 2:
        return "", ""
    name = words[1:]
    if len(name) > 1 and re.fullmatch(assistant.STREET_WORDS, name[-1]):
        name = name[:-1]
    return words[0], " ".join(name)


def _without_own(user, text: str) -> str:
    """The person's own lots and addresses out (the home they rent too), so what is left names
    another home. The short form ("1 alpha") only when no other home could be meant by it."""
    from community import assistant, assistant_board

    mine = own_lots(user, rented=True)
    others = {_street(address) for _number, address in _others(mine)}
    kinds: dict[str, set] = {}
    for short, full in assistant_board._KINDS.items():
        kinds.setdefault(full, {full}).add(short)
    text = _fold(text)
    for _number, address in mine.values():
        words = assistant_board._words(_fold(address))
        if len(words) < 2:
            continue
        parts = ["(?:" + "|".join(sorted(kinds.get(w, {w}))) + r")\.?" for w in words]
        forms = [r"\s+".join(parts)]
        house, name = _street(address)
        if (house, name) not in others:
            forms.append(
                rf"{re.escape(house)}\s+{re.escape(name)}(?!\s+(?:{assistant.STREET_WORDS})\b)"
            )
        text = re.sub(rf"(?<![\w-])(?:{'|'.join(forms)})(?![\w-])", "my home", text, flags=re.I)
    numbers = {number for number, _address in mine.values()}

    def own(found: re.Match) -> str:
        """Their lots, one or a list; a list that holds one more stays as it is."""
        said = {int(n) for n in re.findall(r"\d+", found.group(1))}
        return "my home" if said <= numbers else found.group(0)

    text = _LOTS.sub(own, text)
    houses = {_street(address)[0] for _number, address in mine.values()}
    for house in filter(None, houses):
        text = re.sub(
            rf"\b(?:my\s+)?(?:house|home)\s*(?:number|no\.?|#)?\s*(?:is\s+)?{re.escape(house)}\b"
            r"(?!\s*(?:,|and|&|or|-|to|through)\s*\d)",
            "my home",
            text,
            flags=re.I,
        )
    return re.sub(r"\b(?:my\s+)+home(?:,? my home)*\b", "my home", text, flags=re.I)


def own_question(user, question: str) -> str:
    """The question with the person's own lot or address as "my home", so "what does lot 12
    owe?" from lot 12 gets their own figure."""
    said = _without_own(user, question)
    if said == _fold(question):
        return question
    asked = re.sub(r"^(?:on|for|at)\s+", "", said)
    if re.fullmatch(
        r"(?:what|how much)\s+(?:does|do|is|did)\s+my home\s+ow(?:e|es|ing)\W*|my home\s+balance\W*"
        r"|(?:what(?:'s| is)\s+)?(?:the\s+)?balance\s+(?:of|on|for)\s+my home\W*|"
        r"what do i owe\s+(?:on|for)\s+my home\W*|is my home\s+(?:past due|behind|late)\W*",
        asked,
        re.I,
    ):
        return "What do I owe?"
    return said


def _numbers_out(text: str) -> str:
    """Without the numbers that name no home."""
    return _SIZED.sub(" ", _COUNTED.sub(" ", text))


def names_another(user, question: str) -> bool:
    """Whether a question names a home that isn't the texter's. It goes by the form of the words
    only, never by who or what is on the register, so the refusal tells nothing about it."""
    from community import assistant

    text = _without_own(user, question)
    if _a_lot().search(text) or re.search(_ORDINAL_LOT, text, re.I) or _OF_NEIGHBOR.search(text):
        return True
    text = _numbers_out(assistant.without_contacts(text).replace(assistant.REMOVED, " "))
    text = re.sub(rf"\b\d+[\s-]*(?:{assistant._COUNTED_WORD})\b", " ", text, flags=re.I)
    return assistant.REMOVED in assistant.scrub(text, ([], [], []))


def asks_elsewhere(user, question: str) -> bool:
    """Whether a question has anything left that could be a home, where one of the portal's own
    records would be the answer: a number nothing explains."""
    return bool(re.search(r"\d", _numbers_out(_without_own(user, question))))


def asks_of_others(question: str) -> bool:
    """Whether a question about a person's own records is about somebody else: a neighbor, a
    relative, or any name, known here or not."""
    text = _fold(question)
    if _NEIGHBOR.search(text) or re.search(_TITLED, text, re.I) or _the_house().search(text):
        return True
    return any(
        word and word.lower().removesuffix("'s") not in _NOBODY
        for found in _WHOSE.finditer(text)
        for word in found.groups()
    )


def tells_of_another(user, text: str, *, names: bool = True, board: bool = True) -> bool:
    """Whether ``text`` names another home or someone there: what goes out, so when in doubt it
    does. ``names`` off for what lists only people or firms everyone may see; ``board``: the
    board members' names are no one's home."""
    from community import assistant

    said = _without_own(user, re.sub(r"https?://\S+", " ", text))
    if assistant.REMOVED in said or _a_lot().search(said):
        return True
    plain = _numbers_out(said)
    if _BARE.search(plain) or re.search(_ORDINAL_LOT, plain, re.I):
        return True
    mine = own_lots(user)
    number = rf"(?:\d+[a-z]?|{assistant._HOUSE_NUMBER})"
    between = r"(?:[\s,.#-]+(?:(?:the|n|s|e|w|north|south|east|west)\.?\s+)?)"
    for _number, address in [*_others(mine), *mine.values()]:
        house, name = _street(address)
        if len(name) < 2:
            continue
        street = re.escape(name)
        kind = rf"(?:\s+(?:{assistant.STREET_WORDS})\b\.?)?"
        if re.search(
            rf"\b{number}{between}{street}\b|\b{street}{kind}[\s,#(]+(?:no\.?\s*|number\s*)?{number}\b"
            rf"|\b{street}{kind}\s+(?:house|home|residence|lot)s?\b"
            rf"|\b{re.escape(house)}{between}{re.escape(name.split()[0])}\b",
            plain,
            re.I,
        ):
            return True
        if len(house) >= 3 and re.search(rf"\bat\s+{re.escape(house)}\b", plain, re.I):
            return True
    return names and _names_someone(user, mine, said, board=board)


def _names_someone(user, mine, said: str, *, board: bool) -> bool:
    from community import assistant

    people, ours = _people(user, mine, board=board)
    streets = {w for _n, a in [*_others(mine), *mine.values()] for w in _street(a)[1].split()}
    for name in people:
        parts = [w for w in _NAME.findall(_fold(name)) if len(w) >= 2]
        if len(parts) >= 2:
            first, last = re.escape(parts[0]), re.escape(parts[-1])
            if re.search(
                rf"\b(?:{first}\s+(?:\w+\.?\s+){{0,2}}?{last}|{last},\s*{first})\b", said, re.I
            ):
                return True
        for word in parts:
            low = word.lower()
            if low in ours:
                continue
            w = re.escape(word)
            about = (
                rf"\b(?:mr|mrs|ms|miss|dr)\.?\s+(?:and\s+mrs\.?\s+)?{w}\b|"
                rf"\b{w}(?:s'|'s|s)?\s+(?:residence|family|household|home|house|property)\b"
            )
            if re.search(about, said, re.I):
                return True
            if low in _EVERYDAY or low in streets or low in assistant.COMMON:
                continue
            if re.search(rf"\b{w}(?:s'|'s|s)?(?!\w)", said, re.I if len(word) >= 4 else 0):
                return True
    return False


def sole_holder(user, number: str) -> bool:
    """Whether what goes to ``number`` reaches only people of this login's own homes, as far as
    the portal knows: the login that proved the number last, and nobody else there with another
    home. Otherwise no one's records are texted to it."""
    from community.models import ContactProfile

    with system_access("text: whose phone"):
        rows = (
            ContactProfile.objects.filter(sms_number=number, sms_verified_at__isnull=False)
            .select_related("person__user")
            .order_by("-sms_verified_at")
        )
        people = [row.person.user for row in rows if row.person.user_id]
    if not people or people[0].pk != user.pk:
        return False
    return all(_homes(other) == _homes(user) for other in people[1:])


def _homes(user) -> frozenset:
    roles = policy.roles_for(user)
    return roles.account_lot_ids | roles.tenant_lot_ids
