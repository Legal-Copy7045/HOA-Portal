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
_KIND = (
    r"(?:lots?|lts?|lotes?|units?|parcels?|plots?|home ?sites?|sites?|propert(?:y|ies)|houses?|"
    r"homes?|apartments?|apt)"
)
_NO = r"(?:is|are|number|numbers|nos?\.?|nr\.?|num\.?|#|:|=)"
# After a number: a measure, not a home ("my lot is 2 acres"). A thing that can also follow a
# home's number ("lot 7 tree removal", "lot 7 owner") isn't here.
_MEASURE = (
    r"(?:\.\d|%|\s*(?:st|nd|rd|th)\b|[\s-]*(?:acres?|feet|ft|inches|yards|miles|sq\.?\s*ft|"
    r"square\s+(?:feet|foot|yards)|stor(?:y|ies)|levels|floors|colou?rs|percent)\b)"
)
# "late fee per Lot, 30 days after", "one vote for each home: 44 votes": a count after a mark.
_AFTER_A_MARK = (
    r"\s*[,:]\s*\d+\s+(?:days?|months?|monthly|years?|votes?|payments?|hours?|installments?)\b"
)
# The same after any other number: a count too.
_UNIT = (
    r"(?:\.\d|%|\s*(?:st|nd|rd|th)\b|[\s-]*(?:acres?|feet|foot|ft|inch(?:es)?|yards?|miles?|mph|sq\w*|"
    r"square|stor(?:y|ies)|levels?|floors?|bed\w*|bath\w*|colou?rs?|percent|days?|weeks?|months?|monthly|"
    r"years?|hours?|minutes?|times?|am|pm|a\.m|p\.m|people|persons?|dogs?|cats?|pets?|chickens?|"
    r"cars?|vehicles?|trucks?|trees?|sheds?|windows?|doors?|signs?|questions?|things?|payments?|"
    r"meetings?|events?|votes?|news|announcements?|requests?|violations?|charges?|dollars?|owners?|"
    r"homes|houses|lots|seats?|members?|by\s+\d+|of\s+(?:my|the|\d)|and\s+up|or\s+(?:more|less)|"
    r"more)\b)"
)


def _named(words: str) -> str:
    """A home by its number: "lot 7", "lot number seven", "unit #7", "Lot A7", "lot (7)"."""
    return (
        rf"(?<!\ba )(?<!parking )\b{_KIND}(?!{_AFTER_A_MARK})(?:\s*{_NO}){{0,3}}[\s\"'(,/-]*"
        rf"(?:(?:[a-z][\s-]?)?\d{{1,6}}(?!\d)(?!{_MEASURE})|(?!one\b)(?:{words})\b(?!{_MEASURE}|\s+(?:of|vote|each|more|per)\b))"
    )


_ORDINAL_LOT = (
    r"\b(?:\d+(?:st|nd|rd|th)|first|second|third|(?:\w+(?:ty|y)[\s-])?(?:four|fif|six|seven|eigh|nin|"
    r"ten|eleven|twelf|\w+teen|\w+tie)th)\s+lot\b"
)
# A sentence about lots: a number left in it that nothing explains is one of them ("lots with an
# easement: 7, 9 and 15", "owners of 7 and 9", a table of lots).
_OF_LOTS = re.compile(
    r"\b(?:lots?|units?|parcels?|homes?|houses|properties|driveways?|easements?|variances?|"
    r"owners?)\b",
    re.I,
)
# Statutes and ranges of a measure.
_CITED = re.compile(
    r"\$\s?\d{1,3}(?:,\d{3})+(?:\.\d+)?\b|"
    rf"(?<![\d,])\d{{1,3}}(?:,\d{{3}})+(?={_UNIT})|"
    r"\b(?:board|committee|majority|quorum|total|minimum|maximum)\s+of\s+\d+\b|"
    r"\b\d+(?=\s+(?:calendar|business|consecutive|off-street|full)\s+\w+|"
    r"\s+(?:parking\s+(?:spaces?|spots?)|guest\s+(?:passes|pass|cars?|spaces?)))|"
    r"\b\d+\s+pa\.?\s*c\.?\s*s\.?(?:\s*a\.?)?\s*(?:\u00a7+|sections?|sec\.)?\s*\d+(?:\.\d+)?(?:\([a-z0-9]+\))*"
    rf"|(?<![:,]\s)\b\d+(?:\.\d+)?(?:\s*(?:to|or|x|by)\s*|[-\u2013])(?=\d+(?:\.\d+)?{_UNIT})"
    r"|\b\d+\.\d+(?:\.\d+)*(?:\([a-z0-9]+\))*|\b\w+\s*\(\d+\)\s*(?=(?:" + _UNIT[3:-1] + r"))",
    re.I,
)
# A table under a heading about lots: two rows that begin with a number.
_TABLE = re.compile(
    rf"\b(?:lots?|units?|homes?|owners?)\b[^\n]*\n(?:[^\n]*\n){{0,2}}?"
    rf"\s*\d{{1,4}}[a-z]?\b(?!{_UNIT})[^\n]*\n\s*\d{{1,4}}[a-z]?\b(?!{_UNIT})",
    re.I,
)
# What a sentence about somebody's home is about.
_MATTER = (
    r"(?:fences?|sheds?|decks?|pools?|patios?|roofs?|driveways?|additions?|variances?|requests?|"
    r"violations?|fine[sd]?|owe[sd]?|balance|approved|granted|denied|liens?|hearings?|appeals?|"
    r"easements?|foreclosure|delinquent|complaints?|dues|late|behind|overdue|unpaid|waivers?)"
)
# "#7", "number 7", "no. 7" without what it counts; only after ``_COUNTED`` is out.
_BARE = re.compile(r"(?:#|\bnumbers?\b|\bnos?\.)\s*[a-z]?\d", re.I)
# Numbers that name no home: rules, requests, years, dates, times, amounts.
_COUNTED = re.compile(
    r"(?:\b(?:rule|section|sec|article|art|resolution|item|invoice|check|exhibit|paragraph|page|"
    r"phase|step|request|question|violation|form|route|account|acct|ref|reference|chapter|"
    r"amendment|bylaw|version|year|plan|document|instrument|deed\s+book|book|colou?r|permit|ticket|"
    r"policy|project|parcel\s+id)s?\.?|\u00a7+)\s*(?:#|no\.?|number)?\s*\d+(?:[.-]\d+)*"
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
    online mail request requests it's what's that's let's who's where's when's how's here's
    there's today's tonight's year's month's week's association's community's portal's fence
    shed dog dogs cat tree pool's driver declaration bylaws document section state county
    township children kids everyone's owner's owners homeowner homeowners resident residents
    member members""".split()  # noqa: SIM905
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


def _people(user, mine, *, board: bool) -> tuple[list[tuple[str, bool]], set[str]]:
    """([(name, whether every owner may read it)] of the people outside this person's own homes,
    the words of the names in them). ``board``: a board member's name is one owners read."""
    from community.models import AccountContact, BoardSeat, Ownership, Person

    with system_access("text: the other people"):
        home = {policy.roles_for(user).person_id}
        home |= set(
            Ownership.objects.active().filter(lot_id__in=mine).values_list("person_id", flat=True)
        )
        home |= set(
            AccountContact.objects.active()
            .filter(account__lot_id__in=mine)
            .values_list("person_id", flat=True)
        )
        home.discard(None)
        seats = set(BoardSeat.objects.active().values_list("person_id", flat=True)) if board else ()
        people, ours = set(), set()
        for pk, *names in Person.objects.values_list("pk", "display_name", "legal_name"):
            for name in names:
                name = " ".join((name or "").split())
                if name and pk in home:
                    ours |= {w.lower() for w in _NAME.findall(_fold(name))}
                elif name:
                    people.add((name, pk in seats))
    return sorted(people), ours


_NAME = re.compile(r"[^\W\d_](?:[^\W\d_]|['\u2019-])+")


def _fold(text: str) -> str:
    """One way of writing: plain apostrophes, no accents, "Saint" for "St."."""
    text = unicodedata.normalize("NFKD", (text or "").replace("\u2019", "'"))
    text = "".join(
        c for c in text if not unicodedata.combining(c) and unicodedata.category(c) != "Cf"
    )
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
    lines = {_fold(address).lower() for _number, address in _others(mine)}
    for _number, address in mine.values():
        words = assistant_board._words(_fold(address))
        if len(words) < 2 or _fold(address).lower() in lines:  # two homes at one address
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


# The person's own home and then one more: "my home and 7", "my home/7", "my home vs. seven".
def _and_more() -> re.Pattern:
    from community import assistant

    return re.compile(
        rf"\bmy home\s*(?:[/&(;\u2013\u2014-]|and\b|or\b|vs\b\.?|to\b|through\b|plus\b)[\s(#]*"
        rf"(?:and\s+)?(?:\d+[a-z]?|{assistant._HOUSE_NUMBER}|[a-z](?!['\s]*\w))\b(?!{_UNIT})",
        re.I,
    )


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
    if _a_lot().search(text) or _and_more().search(text):
        return True
    if re.search(_ORDINAL_LOT, text, re.I) or _OF_NEIGHBOR.search(text):
        return True
    text = _numbers_out(assistant.without_contacts(text).replace(assistant.REMOVED, " "))
    text = re.sub(rf"\b\d+[\s-]*(?:{assistant._COUNTED_WORD})\b", " ", text, flags=re.I)
    # "Can I add a second house?": a count, no home.
    text = re.sub(
        r"\ba(?:dd)?\s+(?:second|third)\s+(?:house|home)\b",
        " ",
        text,
        flags=re.I,
    )
    return assistant.REMOVED in assistant.scrub(text, ([], [], []))


def asks_elsewhere(user, question: str) -> bool:
    """Whether a question has anything left that could be a home, where one of the portal's own
    records would be the answer: a number nothing explains."""
    return bool(re.search(r"\d", _numbers_out(_without_own(user, question))))


_RULE = re.compile(
    r"\b(?:can|may|could|should|shall|must|need|needs|have\s+to|allowed|permitted|required|supposed|"
    r"rules?|report|complain|who\s+(?:do|should)\s+i|how\s+(?:do|high|tall|many|much|far|big|long)|"
    r"what\s+(?:if|happens)|is\s+there\s+(?:an?|any)\s+(?:fine|fee|rule|limit|charge|penalty)|when\s+(?:is|are|do|does)|responsible)\b",
    re.I,
)
_SOMEONES = re.compile(r"\b([a-z][a-z-]+)(?:'s|s')\s+[a-z]", re.I)


def asks_a_fact_elsewhere(user, question: str) -> bool:
    """Whether a question the documents answered asks a fact about another home or person, not
    what the rules say: "was my neighbor's shed approved?", "is 212 exempt?"."""
    text = _without_own(user, question)
    if _RULE.search(text):
        return False
    return (
        asks_elsewhere(user, question)
        or asks_of_others(question)
        or any(w.lower() not in _NOBODY for w in _SOMEONES.findall(text))
        or bool(re.search(r"\bwhich\s+(?:homes?|houses?|lots?|owners?|neighbou?rs?)\b", text, re.I))
    )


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


def _without_item_numbers(text: str) -> str:
    """Numbered items ("1. ... 2. ...", "(1) ... (2) ...") without their numbers: only a run that
    counts up from 1, so a lot's number after a colon stays."""
    marks = (
        r"(?:^|(?<=[:\n;.,]))\s*(\d{1,2})\.\s",
        r"(?<!\bLot )(?<!\blot )(?<!\bLots )(?<!\blots )(?<!\bUnit )\((\d{1,2})\)\s",
    )
    for mark in marks:
        run = []
        for found in re.finditer(mark, text):
            if int(found.group(1)) == len(run) + 1:
                run.append(found)
        if len(run) >= 2:
            for found in reversed(run):
                text = f"{text[: found.start()]} {text[found.end() :]}"
    return text


def _lists_lots(said: str) -> bool:
    """Whether a sentence about lots holds a number that nothing explains."""
    from community import assistant

    word = rf"(?:{assistant._DIGITS}|{assistant._TEENS}|{assistant.NUMBER_WORD})"
    several = re.compile(rf"\b{word}\s*(?:,\s*(?:and\s+)?|\band\s+){word}\b(?!{_UNIT})", re.I)
    for sentence in re.split(r"(?<=[.;])(?<!\d\.)\s", _CITED.sub(" ", said)):
        if not _OF_LOTS.search(sentence):
            continue
        if re.search(r"\b(?:lots|units|parcels)\b[^:]*:\s*\d{1,4}/\d{1,4}\b", sentence, re.I):
            return True
        if re.search(r"\d", _numbers_out(sentence)) or several.search(sentence):
            return True
    return False


def tells_of_another(
    user, text: str, *, names: bool = True, board: bool = True, strict: bool = False
) -> bool:
    """Whether ``text`` names another home or someone there: what goes out, so when in doubt it
    does. ``names`` off for what lists only people or firms everyone may see; ``board``: a board
    member's name alone is no one's home. ``strict``, for a title someone typed: a number that
    nothing explains, or a name that is an everyday word too, is a home."""
    from community import assistant

    text = _without_item_numbers(text)
    said = _without_own(user, text)
    if assistant.REMOVED in said or _a_lot().search(said) or _and_more().search(said):
        return True
    if re.search(_ORDINAL_LOT, said, re.I) or _lists_lots(said) or _TABLE.search(text):
        return True
    plain = _numbers_out(said)
    if _BARE.search(plain) or (strict and re.search(r"\d", plain)):
        return True
    mine = own_lots(user)
    number = rf"(?:\d+[a-z]?|{assistant._HOUSE_NUMBER})"
    way = r"(?:(?:the|n|s|e|w|north|south|east|west|on|at|and|no|number)\b\.?)"
    between = rf"(?:[\W_]+(?:{way}[\W_]+){{0,2}})"
    low = said.lower()
    for _number, address in [*_others(mine), *mine.values()]:
        house, name = _street(address)
        bare = re.escape(house)
        if len(house) >= 3 and re.search(
            rf"\b(?:at|for|of|by)\s+{bare}\b(?!{_UNIT})|\b{bare}(?:'s\b|\s+(?:may|was|is|has|owes?)\b)",
            plain,
            re.I,
        ):
            return True
        if len(name) < 2 or name.split()[0] not in low:
            continue
        street = re.escape(name)
        kind = rf"(?:\s+(?:{assistant.STREET_WORDS})\b\.?)?"
        if re.search(
            rf"\b{number}{between}{street}\b|\b{street}{kind}{between}{number}\b(?!{_UNIT})"
            rf"|\b{street}{kind}\s+(?:corner\s+)?(?:house|home|residence|lot)s?\b"
            rf"|\b(?:house|home|lot|foreclosures?|variances?|hearings?)\b[^.;:]{{0,20}}\bon\s+{street}\b"
            rf"|\b{re.escape(house)}{between}{re.escape(name.split()[0])}\b"
            rf"|\b{re.escape(house[:-1])}[\s-]*{re.escape(house[-1:])}{between}{street}\b",
            said,
            re.I,
        ):
            return True
    return names and _names_someone(user, mine, said, board=board, strict=strict)


def _names_someone(user, mine, said: str, *, board: bool, strict: bool) -> bool:
    from community import assistant

    people, ours = _people(user, mine, board=board)
    streets = {w for _n, a in [*_others(mine), *mine.values()] for w in _street(a)[1].split()}
    low = said.lower().replace("'", "")
    seen: set[str] = set()
    for name, known in people:
        parts = [w for w in _NAME.findall(_fold(name)) if len(w) >= 2]
        parts = [w for w in parts if w.lower().replace("'", "") in low]
        if len(parts) >= 2 and not known:
            first, last = _spelled(parts[0]), _spelled(parts[-1])
            if re.search(
                rf"\b(?:{first}\s+(?:\w+\.?\s+){{0,2}}?{last}|{last},\s*{first})\b", said, re.I
            ):
                return True
        for word in parts:
            key = word.lower()
            if (key, known) in seen:
                continue
            seen.add((key, known))
            w = _spelled(word)
            # At somebody's home, or by their title: also a board member's, also a namesake's.
            if re.search(
                rf"\b(?:mr|mrs|ms|miss|dr)\.?\s+(?:and\s+mrs\.?\s+)?{w}\b|"
                rf"\b{w}(?:s'|'s|s)?\s+(?:residence|family|household|home|house|property)\b",
                said,
                re.I,
            ):
                return True
            if known:  # a board member's name, unless it is about their own home
                general = rf"\bcontact\s+(?:\w+\s+)?{w}(?:\s+[\w'-]+)?\s+(?:about|with|for|on)\s+"
                general += r"(?!(?:the|her|his|their|a|an)\b)"
                if re.search(rf"(?:^|[.;:]\s){general}", said, re.I):
                    continue
                if re.search(
                    rf"\b{w}(?:'s|s')?\b[^.;\n]{{0,60}}\b{_MATTER}\b|"
                    rf"\b(?:fined|granted|denied|sued|warned)\s+(?:\w+\s+)?{w}\b|"
                    rf"\b{_MATTER}\b[^.;\n]{{0,30}}\b(?:of|for|by|from|at)\s+(?:\w+\s+)?{w}\b",
                    said,
                    re.I if key not in _EVERYDAY else 0,
                ):
                    return True
                continue
            if key in ours:
                continue
            if key in _EVERYDAY or key in streets or key in assistant.COMMON:
                if strict and re.search(
                    rf"\b(?:{_ABOUT_SOMEONE})\b[^.]{{0,12}}?\b{w}\b(?!\s+[a-z])|\b{w}'s\b|"
                    rf"\b[A-Z]\.\s*{w}\b",
                    said,
                ):
                    return True
                continue
            if re.search(rf"\b{w}(?:s'|'s|s)?(?!\w)", said, re.I if len(word) >= 4 else 0):
                return True
            if len(word) < 4 and re.search(rf"\b{re.escape(word.upper())}\b", said):
                return True
    return False


# What a title about one home begins with.
_ABOUT_SOMEONE = (
    "[Hh]earings?|[Oo]wners?|[Vv]ariances?|[Ff]ines?|[Ll]iens?|[Aa]ppeals?|[Vv]iolations?|"
    "[Ww]aivers?|[Cc]omplaints?|[Rr]equests?|[Ee]xempt(?:ion)?"
)


def _spelled(word: str) -> str:
    """A name as people type it: "O'Malley", "OMalley"."""
    return re.escape(word).replace("'", "'?")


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
