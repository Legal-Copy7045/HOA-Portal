"""Draft a motion or a full resolution for an agenda item (owner 2026-12-22, D-MOTION-DRAFT).

"Draft a motion" and "Draft a full resolution" beside an agenda item's motion box ask the AI
(Gemini, ``core.ai.draft_resolution``) to write it from the item's title and description and
what is in the box. The draft only fills the box: a person reads it, edits it, and sends the
item for approval as before. Nothing is saved, sent or decided here.

- **What goes to the AI**: the title, the description and the box, with the register's names and
  addresses, emails and phone numbers taken out and amounts and dates held back as placeholders
  (``governance.motion_words``). For a private item only the box is sent.
- **What the AI may not add** (:func:`_check`): the AI returns the clauses and the portal builds
  the text. A number, or an Act, code, Bylaws or Declaration, that the board did not give drops
  the reason it is in, and becomes a blank in the resolution itself.
- **Wording** (owner 2026-12-22: "we don't need WHEREAS and all the confusion surrounding
  that"): always plain English, "The Board approves ..." or "Background." and numbered actions.
- **Blanks** ("[fill in: ...]"): a motion that still has one can't be sent for approval or voted
  on (``agenda.refuse_blanks``).

Who: whoever prepares agenda items (``agenda.prepare``: board and manager), never on their own
matter. Audited by style and length only, never the text.
"""

from __future__ import annotations

import re

from audit.services import record_event
from core.policy import require
from governance.motion_words import MotionWordsError, _protect, _restore, available

__all__ = ["STYLES", "MotionWordsError", "available", "draft"]

MOTION, RESOLUTION = "motion", "resolution"
STYLES = (MOTION, RESOLUTION)
TITLE_LIMIT, TEXT_LIMIT = 200, 5000  # as the agenda item stores them
DRAFT_LIMIT = 4500  # under the motion box's 5,000

DETAIL_BLANK = "[fill in: name or detail left out]"
NUMBER_BLANK = "[fill in: number]"
AUTHORITY_BLANK = "[fill in: authority]"
DATE_BLANK = "[fill in: date]"
AMOUNT_BLANK = "[fill in: amount or date]"
# What is never checked: a blank in brackets, and a held-back amount or date.
KEPT_KEY = re.compile(r"KEPT\d+")
SET_ASIDE = re.compile(r"(\[[^\[\]]*\]|KEPT\d+)")
DIGITS = re.compile(r"\d+(?:[.,]\d+)*")
_UNITS = ["one", "two", "three", "four", "five", "six", "seven", "eight", "nine"]
_TEENS = [
    "ten",
    "eleven",
    "twelve",
    "thirteen",
    "fourteen",
    "fifteen",
    "sixteen",
    "seventeen",
    "eighteen",
    "nineteen",
]
_TENS = ["twenty", "thirty", "forty", "fifty", "sixty", "seventy", "eighty", "ninety"]
WORD_VALUES = {
    **{w: n for n, w in enumerate(_UNITS, 1)},
    **{w: n for n, w in enumerate(_TEENS, 10)},
    **{w: n * 10 for n, w in enumerate(_TENS, 2)},
}
BIG_VALUES = {"hundred": 100, "thousand": 1000, "million": 1000000}
_BIG = "|".join(BIG_VALUES)
_TWO_DIGITS = rf"(?:(?:{'|'.join(_TENS)})(?:[\s-]+(?:{'|'.join(_UNITS)}))?|{'|'.join(_TEENS)})"
_SMALL = rf"(?:{_TWO_DIGITS}|{'|'.join(_UNITS)})"
# A whole amount in words, "two hundred and fifty". "one" alone is an everyday word ("one of
# the lots"), so it is never checked.
NUMBER_WORDS = re.compile(
    rf"\b(?:{_SMALL}[\s-]+(?:{_BIG})(?:[\s-]+(?:and\s+)?(?:{_SMALL}[\s-]+)?(?:{_BIG}))*"
    rf"(?:[\s-]+(?:and\s+)?{_SMALL})?|{_TWO_DIGITS}|{'|'.join(_UNITS[1:])}|{_BIG})\b",
    re.I,
)
# Part of a whole, a dozen, and a deadline with no day in it: kept only when the board used
# the same words.
LOOSE_NUMBER = re.compile(
    r"\b(?:half|dozens?|thirds|quarters|(?<=one )(?:third|quarter)|(?<=one-)(?:third|quarter)"
    r"|(?:third|quarter)(?=\s+of\b)|twice|thrice"
    # "Double late fees" and "to double": the verb, never "double doors".
    r"|(?:doubl|tripl)(?:es|ed|ing)|(?:(?<=\bto )|^)(?:double|triple)(?!-)"
    r"|(?:double|triple)(?=\s+(?:the|its|their|each|every|all|any)\b))\b",
    re.I,
)
LOOSE_DATE = re.compile(
    r"\bend\s+of\s+(?:the|each|every|this|next)\s+(?:week|month|quarter|year)\b"
    r"|\byear[\s-]end\b|\bnext\s+(?:week|month|quarter|year)\b",
    re.I,
)
# "for a year": a term, known when the board gave one year, week or so in any of these words.
A_TERM = re.compile(
    r"\b((?:for|within|after|in|by)\s+)an?\s+(?:full\s+|calendar\s+)?"
    r"(day|week|month|quarter|year)(?:-long)?\b(?!-|\s+of\b)",
    re.I,
)
# "one year" is a term; "one" anywhere else is an everyday word, and in "twenty-one" or
# "hundred and one" it is part of a number.
ONE_OF_A_UNIT = re.compile(
    "".join(rf"(?<!\b{word}[\s-])" for word in [*_TENS, *BIG_VALUES])
    + "".join(rf"(?<!\b{word} and )" for word in BIG_VALUES)
    + r"\bone"
    r"(?=[\s-]+(?:calendar\s+|business\s+|full\s+)?"
    r"(year|month|week|day|hour|quarter|percent|dollar)s?\b)",
    re.I,
)
# A day or a month in words: a deadline nobody gave.
DAY_WORDS = re.compile(
    r"\b(?:(?:Mon|Tues|Wednes|Thurs|Fri|Satur|Sun)day|January|February|March|April|May|June|"
    r"July|August|September|October|November|December)s?\b"
    r"|\b(?:first|second|third|fourth|fifth|sixth|seventh|eighth|ninth|tenth|fifteenth|"
    r"twentieth|thirtieth|last)(?=\s+(?:day\s+)?of\s+(?:the|each|every)\s+"
    r"(?:month|quarter|year)\b)"
)
# An authority named in capitals with the words before it ("Uniform Planned Community Act").
NAMED_LAW = re.compile(
    r"\b(?:[A-Z][\w'\u2019]*\s+(?:(?:of|and|for)\s+)?)*(?:Act|Code|Statute|Ordinance|Regulation)s?\b"
    r"|\b(?:[A-Z]\w*\s+)*C\.\s?S\.(?:\s?A\.)?"
    r"|\bRobert(?:'|\u2019)s\s+Rules(?:\s+of\s+Order)?"
    r"|\bUPCA\b|\b(?:Article|Chapter|Title|Exhibit|Section)\s+(?:[IVXLC]+|[A-Z])\b"
)
# The community's own documents, and the law in general.
NAMED_DOCUMENT = re.compile(
    r"\bby-?laws?\b|\bdeclaration\b|\bcovenants\b|\barticles\s+of\s+incorporation\b"
    r"|\bgoverning\s+documents?\b"
    r"|\b(?:pennsylvania|state|federal|township|county|municipal|local|applicable)\s+laws?\b",
    re.I,
)
ARTICLE = re.compile(r"^(?:the|a|an)\s+", re.I)
# "Whereas," and "Be it resolved, that" are taken off if the AI writes them anyway. A "That"
# with its capital and no lead before it starts a sentence ("That contract ended"), and stays.
LEAD = re.compile(
    r"^\s*(?:whereas\b[\s,:]*(?:that\s+)?|(?:now\b[\s,]*)?(?:therefore\b[\s,]*)?(?:be\s+it\s+)?"
    r"(?:further\s+)?resolved\b[\s,:]*(?:that\s+)?|(?:now\b[\s,]*)?therefore\b[\s,]*)?(?-i:that\s+)?"
    r"(?:the\s+board(?:\s+of\s+directors)?\s+resolves\s+(?:to|that)\s+)?",
    re.I,
)
# What a board does, as "The Board approves" and as the action "Approve". Only these are ever
# reworded from the one to the other, or joined to "resolves to"; anything else stays as written.
VERBS = {
    **{
        f"{v}s": v
        for v in [
            "accept",
            "adopt",
            "agree",
            "allow",
            "amend",
            "appoint",
            "approve",
            "ask",
            "authorize",
            "award",
            "cancel",
            "change",
            "close",
            "confirm",
            "continue",
            "create",
            "decline",
            "delegate",
            "designate",
            "direct",
            "end",
            "enforce",
            "engage",
            "extend",
            "hire",
            "increase",
            "instruct",
            "limit",
            "pay",
            "postpone",
            "reduce",
            "reject",
            "release",
            "remove",
            "renew",
            "repair",
            "repeal",
            "replace",
            "require",
            "rescind",
            "retain",
            "schedule",
            "select",
            "set",
            "spend",
            "start",
            "terminate",
            "transfer",
            "update",
            "use",
            "waive",
        ]
    },
    "applies": "apply",
    "denies": "deny",
    "establishes": "establish",
    "passes": "pass",
    "publishes": "publish",
    "ratifies": "ratify",
}
ACTIONS = frozenset(VERBS.values())
THE_BOARD = re.compile(r"the\s+board(?:\s+of\s+directors)?\s+(\w+)", re.I)
# A second thing the board does in one sentence: words that are not also everyday nouns.
AND_DOES = re.compile(
    r"\b(and\s+)(approves|adopts|authorizes|directs|requires|instructs|appoints)\b"
)
# What follows a comma or "and": the board may be doing a second thing there.
LATER_WORD = re.compile(r"(?:[,;]|\band\b)\s+(?:(?:and|also|then|further|hereby)\s+)*(\w+)", re.I)
# Actions that are also things ("Repair costs are paid ..."): an action only when what it is
# done to follows, or the sentence has no verb of its own.
ALSO_NOUNS = frozenset(
    [
        "award",
        "change",
        "close",
        "end",
        "increase",
        "limit",
        "pay",
        "release",
        "repair",
        "schedule",
        "set",
        "start",
        "transfer",
        "update",
        "use",
    ]
)
ACTS_ON = re.compile(r"\w+\s+(?:the|a|an|all|any|each|every|its|this|that|these|those|up)\b", re.I)
STATES = re.compile(r"\b(?:is|are|was|were|will|shall|must|may|has|have)\b", re.I)
# A number the portal put before an action in an earlier draft.
LIST_NUMBER = re.compile(r"(?m)^[ \t]*\d{1,2}\.[ \t]+")
TAIL = re.compile(r"(?:[\s.;,]|[;,]\s*and\s*$)+$", re.I)


def default_text(title: str) -> str:
    """The words the portal puts in an empty motion box."""
    return f"Resolved, that the board approves: {title}."


_ORDINAL_WORDS = [
    "first",
    "second",
    "third",
    "fourth",
    "fifth",
    "sixth",
    "seventh",
    "eighth",
    "ninth",
    "tenth",
]
ORDINALS = {word: str(n) for n, word in enumerate(_ORDINAL_WORDS, 1)} | {
    "eleventh": "11",
    "twelfth": "12",
    "fifteenth": "15",
    "twentieth": "20",
    "thirtieth": "30",
}
# The word after it, never the label of the next box ("DESCRIPTION:").
_NEXT = r"(?:\s+(?!(?-i:[A-Z]{3,}:))([\w'-]+))?"
# "twenty-first" with its hyphen: "twenty first aid kits" are twenty.
ORDINAL_WORD = re.compile(rf"\b(?:({'|'.join(_TENS)})-)?({'|'.join(ORDINALS)})\b{_NEXT}", re.I)
ORDINAL_DIGITS = re.compile(rf"\b(\d+)(?:st|nd|rd|th)\b{_NEXT}", re.I)
ORDINAL_END = re.compile(r"(?:st|nd|rd|th)\b", re.I)
_EACH_PERIOD = r"\s+(?:day\s+)?of\s+(?:the|each|every)\s+(?:[\w-]+\s+)?(?:month|quarter|year)\b"
EACH_PERIOD = re.compile(rf"(?:st|nd|rd|th){_EACH_PERIOD}", re.I)
A_DOZEN = re.compile(r"\b(?:(half[\s-]+(?:an?\s+)?)|(?:an?|one)\s+)dozen\b", re.I)
PERCENT = re.compile(r"\s*(?:%|per\s?cent\b)", re.I)


def _percent(m) -> str:
    """The rate itself, "2.5" for 2.50 percent, 2.5% and so on (#495); "" for any other number,
    since Section 5.10 is not Section 5.1."""
    if not PERCENT.match(m.string, m.end()):
        return ""
    value = m.group(0).replace(",", "")
    if not value[0].isdigit():
        return _word_value(value)
    return value.rstrip("0").rstrip(".") if value.count(".") == 1 else value


def _percents(text: str) -> set[str]:
    return {_percent(m) for p in (DIGITS, NUMBER_WORDS) for m in p.finditer(text)} - {""}


def _numbers(text: str) -> set[str]:
    """The numbers said. "3rd" is a place in a row, not a 3 (``_ordinal_given``)."""
    found = {
        m.group(0).replace(",", "")
        for m in DIGITS.finditer(text)
        if not ORDINAL_END.match(text, m.end())
    }
    for m in NUMBER_WORDS.finditer(text):
        if not _begins_ordinal(m):
            found.add(_word_value(m.group(0)))
    for m in A_DOZEN.finditer(text):
        found.add("6" if m.group(1) else "12")
    return found


def _begins_ordinal(m):
    """The "twenty" of "twenty-first": the match of the whole place in a row."""
    whole = ORDINAL_WORD.match(m.string, m.start())
    return whole if whole and whole[1] and whole.end(2) > m.end() else None


def _place(m) -> str:
    """ "twenty-first": 21."""
    n = ORDINALS[m[2].lower()]
    return str(WORD_VALUES[m[1].lower()] + int(n)) if m[1] and len(n) == 1 else n


def _monthly_day(place: str, given: str) -> bool:
    """The board said this day of each month (or of the month), or "on the 15th" alone."""
    said = [rf"{place}(?:st|nd|rd|th)"]
    for word, n in ORDINALS.items():
        if n == place:
            said.append(rf"(?<!ty-){word}")
        elif len(place) == 2 and len(n) == 1 and place[1] == n and place[0] != "1":
            said.append(rf"{_TENS[int(place[0]) - 2]}-{word}")
    if re.search(rf"\b(?:{'|'.join(said)}){_EACH_PERIOD}", given, re.I):
        return True
    return any(
        m[1] == place
        and re.search(r"\b(?:on|by|before|after|until|from)\s+the\s+$", given[: m.start()], re.I)
        and (m[2] or "").lower() in ("", "and", "or")  # never "by the 3rd party"
        for m in ORDINAL_DIGITS.finditer(given)
    )


def _ordinal_given(place: str, after: str, given: str) -> bool:
    """The board said this place in a row: in digits, or in words before the same word ("the
    third bid" is the 3rd bid; "first" and "second" alone are everyday words)."""
    return any(m[1] == place for m in ORDINAL_DIGITS.finditer(given)) or any(
        _place(m) == place and after and (m[3] or "").lower() == after.lower()
        for m in ORDINAL_WORD.finditer(given)
    )


def _word_value(words: str) -> str:
    total = part = 0
    for word in re.split(r"[\s-]+", words.lower()):
        if word == "hundred":
            part = (part or 1) * 100
        elif word in BIG_VALUES:
            total += (part or 1) * BIG_VALUES[word]
            part = 0
        elif word != "and":
            part += WORD_VALUES[word]
    return str(total + part)


def _same(text: str) -> str:
    """Spaces and the two spellings of Bylaws made one, to compare names."""
    return re.sub(r"\bby-?laws?\b", "bylaws", " ".join(text.split()), flags=re.I)


def _named(name: str, given: str) -> bool:
    """Whether ``given`` names this authority: whole words only, and a single word such as
    "Act" with its capital ("the board should act" names no law)."""
    pattern = rf"(?<!\w){re.escape(name)}(?!\w)"
    if " " in name or name.lower() == name or not NAMED_LAW.fullmatch(name):
        return re.search(pattern, given, re.I) is not None
    return re.search(pattern, given) is not None or re.search(pattern.upper(), given) is not None


def _check(clause: str, given: str, kept: dict) -> tuple[str, bool]:
    """(the clause with a blank for everything the board did not give, whether there was any)."""
    plain = _same(re.sub(r"\[removed\]|KEPT\d+", " ", given))
    numbers, percents = _numbers(plain), _percents(plain)
    # A day or month held back is one the board gave ("March 15, 2027" and "in March").
    days = f"{plain} {' '.join(kept.values())}"
    added = False

    def blank(words):
        nonlocal added
        added = True
        return words

    def authority(m):
        name = m.group(0)
        lead = ""
        first = name.split(None, 1)
        if not out and m.start() == 0 and len(first) == 2 and first[0].lower() in ACTIONS:
            lead = name[: -len(first[1])]  # "Adopt Parking Regulations": the verb is no name
        article = ARTICLE.match(name[len(lead) :])
        lead += article.group(0) if article else ""
        if _named(_same(name[len(lead) :]), plain):
            return name
        return blank(lead + AUTHORITY_BLANK)

    def digits(m):
        if not ORDINAL_END.match(m.string, m.end()):
            known = m.group(0).replace(",", "") in numbers or _percent(m) in percents
        elif EACH_PERIOD.match(m.string, m.end()):
            known = _monthly_day(m.group(0), days)
        else:
            place = ORDINAL_DIGITS.match(m.string, m.start())
            known = place and _ordinal_given(place[1], place[2] or "", plain)
        return m.group(0) if known else blank(NUMBER_BLANK)

    def number_words(m):
        whole = _begins_ordinal(m)
        if whole:
            known = _ordinal_given(_place(whole), whole[3] or "", plain)
        else:
            known = _word_value(m.group(0)) in numbers or _percent(m) in percents
        return m.group(0) if known else blank(NUMBER_BLANK)

    def unit_given(unit):
        """The board said one of it: "one year", "a year" or "1-year"."""
        return unit.lower() in {u.lower() for u in ONE_OF_A_UNIT.findall(plain)} or re.search(
            rf"\b(?:an?|1)[\s-]+(?:full\s+|calendar\s+|business\s+)?{unit}(?:-long)?(?![\w-])",
            plain,
            re.I,
        )

    def one(m):
        known = "1" in numbers or unit_given(m.group(1))
        return m.group(0) if known else blank(NUMBER_BLANK)

    def day(m):
        word = m.group(0)
        if word in ("May", "March"):  # also everyday words: the month has its capital
            known = re.search(rf"\b(?:{word}|{word.upper()})\b", days)
        elif word[0].islower():  # "the first of each month", never "first aid"
            whole = [w for w in ORDINAL_WORD.finditer(m.string) if w.start(2) == m.start()]
            if whole:
                known = _monthly_day(_place(whole[0]), days)
            else:  # "the last day of each month"
                known = re.search(rf"\b{word}{_EACH_PERIOD}", days, re.I)
        else:
            known = re.search(rf"\b{word.rstrip('s')}", days, re.I)
        return word if known else blank(DATE_BLANK)

    def term(m):
        return m.group(0) if unit_given(m.group(2)) else m.group(1) + blank(DATE_BLANK)

    def same_words(words):
        def check(m):
            said = re.escape(" ".join(m.group(0).split()))
            # "Double the fee" and "doubles the fee" say the same.
            said = re.sub(r"^(doubl|tripl)\w+$", r"\1(?:es?|ed|ing)", said, flags=re.I)
            known = re.search(rf"(?<!\w){said}(?!\w)", plain, re.I)
            dozen = [d for d in A_DOZEN.finditer(m.string) if d.end() == m.end()]
            if dozen and said.lower() == "dozen":
                known = ("6" if dozen[0].group(1) else "12") in numbers
            return m.group(0) if known else blank(words)

        return check

    out = []
    for part in SET_ASIDE.split(clause):
        if KEPT_KEY.fullmatch(part):
            if part not in kept:
                part = blank(AMOUNT_BLANK)
        elif part.startswith("[") and SET_ASIDE.fullmatch(part):
            part = KEPT_KEY.sub(lambda m: m[0] if m[0] in kept else "amount or date", part)
            if part == "[removed]":
                part = DETAIL_BLANK
            elif part not in given and not part.lower().startswith("[fill in"):
                part = f"[fill in: {part[1:-1].strip() or 'detail'}]"
        else:
            # Authorities last: the blanks put in before hold none.
            for pattern, check in (
                (DIGITS, digits),
                (NUMBER_WORDS, number_words),
                (ONE_OF_A_UNIT, one),
                (A_TERM, term),
                (LOOSE_NUMBER, same_words(NUMBER_BLANK)),
                (LOOSE_DATE, same_words(DATE_BLANK)),
                (DAY_WORDS, day),
                (NAMED_LAW, authority),
                (NAMED_DOCUMENT, authority),
            ):
                part = pattern.sub(check, part)
        out.append(part)
    return "".join(out), added


def _clause(text) -> str:
    text = TAIL.sub("", LEAD.sub("", " ".join(str(text).split()), count=1))
    if re.search(r"\b(?:Inc|Co|Corp|Ltd)$", text):
        text += "."  # the abbreviation's own period
    return re.sub(r"^(The|A|An|It|This)\b", lambda m: m.group(0).lower(), text)


def _sentence(text: str) -> str:
    return f"{text[:1].upper()}{text[1:].removesuffix('.')}."


def _action(decision: str) -> str:
    """The decision as an action, "Approve ..." (also when written "The Board approves ..."), or
    "" when it is a statement."""
    first = decision.split(" ", 1)[0].lower()
    if first in ACTIONS:
        thing = first in ALSO_NOUNS and not ACTS_ON.match(decision) and STATES.search(decision)
        return "" if thing else decision
    m = THE_BOARD.match(decision)
    verb = VERBS.get(m.group(1).lower()) if m else None
    if not verb:
        return ""
    rest = AND_DOES.sub(lambda a: a.group(1) + VERBS[a.group(2)], decision[m.end() :])
    # "and pays ...", ", directs ...": it may be a noun ("and repairs"), so the sentence stays
    # as written.
    if any(w.lower() in VERBS for w in LATER_WORD.findall(rest)):
        return ""
    return verb + rest


def _build(reasons: list[str], decisions: list[str]) -> str:
    parts = [f"Background. {' '.join(map(_sentence, reasons))}"] if reasons else []
    if len(decisions) == 1:
        only = decisions[0]
        if THE_BOARD.match(only):
            parts.append(_sentence(only))
        elif _action(only):
            parts.append(_sentence(f"The Board resolves to {only[:1].lower()}{only[1:]}"))
        else:
            parts.append(f"The Board resolves: {_sentence(only)}")
    else:
        actions = [_action(d) for d in decisions]
        lead = "The Board resolves to:" if all(actions) else "The Board resolves:"
        rows = actions if all(actions) else decisions
        parts.append("\n".join([lead, *(f"{n}. {_sentence(r)}" for n, r in enumerate(rows, 1))]))
    return "\n\n".join(parts)


def _source(title: str, description: str, notes: str, private: bool, saved: str = "") -> str:
    """What the draft is written from, before anything is taken out. ``saved``: the item's
    title as saved, which the box's ready-made words carry when the form's title was changed."""
    title = " ".join((title or "").split())[:TITLE_LIMIT]
    description, notes = (description or "").strip(), (notes or "").strip()
    if len(description) > TEXT_LIMIT or len(notes) > TEXT_LIMIT:
        raise MotionWordsError(
            f"Keep the description and the motion under {TEXT_LIMIT} characters."
        )
    # The numbers of an earlier draft's list are no facts of the board's.
    notes = LIST_NUMBER.sub("- ", notes)
    # The portal's own words are nobody's notes, and carry a private item's title.
    for known in (title, saved):
        if known:
            notes = notes.replace(default_text(known), "").strip()
    if private:
        if not notes:
            raise MotionWordsError(
                "This item is private, so its title and description are not sent to the AI. "
                "Type in the box what the board is to decide, then try again."
            )
        return f"NOTES: {notes}"
    if not (title or description or notes):
        raise MotionWordsError("Give the item a title, or type what the board is to decide.")
    parts = (("TITLE", title), ("DESCRIPTION", description), ("NOTES", notes))
    return "\n".join(f"{label}: {text}" for label, text in parts if text)


def draft(
    style: str,
    *,
    title: str = "",
    description: str = "",
    notes: str = "",
    private: bool = False,
    item=None,
    actor,
    request=None,
) -> dict:
    """``{"motion": text, "blanks": how many, "left_out": [amounts and dates not used]}``.
    ``item``: the saved item, when there is one: refused on the actor's own matter, and
    private when it is. Raises MotionWordsError with words to show."""
    from community import assistant
    from core import ai
    from governance import agenda

    require(actor, "agenda.prepare", request=request)
    if style not in STYLES:
        raise MotionWordsError("Choose a motion or a full resolution.")
    if item is not None:
        try:
            agenda._refuse_own(actor, item, "draft_motion", request)
        except agenda.AgendaError as exc:
            raise MotionWordsError(str(exc)) from exc
        private = private or item.private
    source = _source(title, description, notes, private, item.title if item is not None else "")
    if not available():
        raise MotionWordsError("The AI isn't available right now. Write the motion yourself.")
    # Phone numbers and emails go first, as in motion_words.word (release review BUG-001).
    for pattern in (assistant.EMAIL, assistant.PHONE, assistant.SHORT_PHONE):
        source = pattern.sub("[removed]", source)
    protected, kept = _protect(source)
    given = assistant.scrub(protected)
    try:
        answer = ai.draft_resolution(given, full=style == RESOLUTION)
    except ai.AIError as exc:
        raise MotionWordsError(str(exc)) from exc
    reasons = []
    for clause in answer["background"] if style == RESOLUTION else ():
        checked, added = _check(_clause(clause), given, kept)
        if checked and not added:
            reasons.append(checked)
    decisions = [c for c in (_check(_clause(r), given, kept)[0] for r in answer["decisions"]) if c]
    if not decisions:
        raise MotionWordsError("The draft came back empty. Try again, or write it yourself.")
    text = _build(reasons, decisions)
    used = set(KEPT_KEY.findall(text))
    # An amount in both the description and the box is used once and still in the draft.
    said = {v for k, v in kept.items() if k in used}
    left_out = list(dict.fromkeys(v for v in kept.values() if v not in said))
    text = _restore(text, kept)
    if len(text) > DRAFT_LIMIT:
        raise MotionWordsError(
            "The draft came back too long. Shorten the description and try again."
        )
    record_event(
        "agenda.motion_drafted",
        actor=actor,
        request=request,
        target=item,
        metadata={
            "style": style,
            "source_chars": len(source),
            "motion_chars": len(text),
        },
    )
    return {"motion": text, "blanks": len(agenda.UNFINISHED.findall(text)), "left_out": left_out}
