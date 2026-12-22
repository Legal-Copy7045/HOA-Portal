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
  the reason ("Whereas") it is in, and becomes a blank in the resolution itself.
- **Wording** (owner 2026-12-22, "Is that way too formal?"): plain English unless the person
  picks the traditional "WHEREAS" and "RESOLVED" form for that draft.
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

__all__ = ["STYLES", "WORDINGS", "MotionWordsError", "available", "draft"]

MOTION, RESOLUTION = "motion", "resolution"
STYLES = (MOTION, RESOLUTION)
PLAIN, TRADITIONAL = "plain", "traditional"
WORDINGS = (PLAIN, TRADITIONAL)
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
# "one" alone is an everyday word ("one of the lots"), so it is never checked.
NUMBER_WORDS = re.compile(
    rf"\b(?:(?:{'|'.join(_TENS)})(?:[\s-]+(?:{'|'.join(_UNITS)}))?"
    rf"|{'|'.join(_TEENS)}|{'|'.join(_UNITS[1:])}|hundred|thousand|million)\b",
    re.I,
)
# "one year" is a term; "one" anywhere else is an everyday word.
ONE_OF_A_UNIT = re.compile(
    r"\bone(?=[\s-]+(?:calendar\s+|business\s+|full\s+)?"
    r"(?:years?|months?|weeks?|days?|hours?|quarters?|percent)\b)",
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
    r"|\bUPCA\b|\b(?:Article|Chapter|Title|Exhibit)\s+[IVXLC]+\b"
)
# The community's own documents, and the law in general.
NAMED_DOCUMENT = re.compile(
    r"\bby-?laws?\b|\bdeclaration\b|\bcovenants\b|\barticles\s+of\s+incorporation\b"
    r"|\bgoverning\s+documents?\b"
    r"|\b(?:pennsylvania|state|federal|township|county|municipal|local|applicable)\s+laws?\b",
    re.I,
)
ARTICLE = re.compile(r"^(?:the|a|an)\s+", re.I)
# "WHEREAS," and "BE IT FURTHER RESOLVED, that" are the portal's to write, not the AI's. A "That"
# with its capital and no lead before it starts a sentence ("That contract ended"), and stays.
LEAD = re.compile(
    r"^\s*(?:whereas\b[\s,:]*(?:that\s+)?|(?:now\b[\s,]*)?(?:therefore\b[\s,]*)?(?:be\s+it\s+)?"
    r"(?:further\s+)?resolved\b[\s,:]*(?:that\s+)?)?(?-i:that\s+)?",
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
# A number the portal put before an action in an earlier draft.
LIST_NUMBER = re.compile(r"(?m)^[ \t]*\d{1,2}\.[ \t]+")
TAIL = re.compile(r"(?:[\s.;,]|[;,]\s*and\s*$)+$", re.I)


def default_text(title: str) -> str:
    """The words the portal puts in an empty motion box."""
    return f"Resolved, that the board approves: {title}."


def _numbers(text: str) -> set[str]:
    found = {m.group(0).replace(",", "") for m in DIGITS.finditer(text)}
    for m in NUMBER_WORDS.finditer(text):
        found.add(_word_value(m.group(0)))
    return found


def _word_value(words: str) -> str:
    parts = re.split(r"[\s-]+", words.lower())
    if all(p in WORD_VALUES for p in parts):
        return str(sum(WORD_VALUES[p] for p in parts))
    return parts[0]  # hundred, thousand, million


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
    numbers = _numbers(plain)
    # A day or month held back is one the board gave ("March 15, 2027" and "in March").
    days = f"{plain} {' '.join(kept.values())}".casefold()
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
        return m.group(0) if m.group(0).replace(",", "") in numbers else blank(NUMBER_BLANK)

    def number_words(m):
        return m.group(0) if _word_value(m.group(0)) in numbers else blank(NUMBER_BLANK)

    def one(m):
        known = "1" in numbers or ONE_OF_A_UNIT.search(plain)
        return m.group(0) if known else blank(NUMBER_BLANK)

    def day(m):
        known = re.search(rf"\b{re.escape(m.group(0).rstrip('s').casefold())}", days)
        return m.group(0) if known else blank(DATE_BLANK)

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
    if decision.split(" ", 1)[0].lower() in ACTIONS:
        return decision
    m = THE_BOARD.match(decision)
    verb = VERBS.get(m.group(1).lower()) if m else None
    if not verb:
        return ""
    return verb + AND_DOES.sub(lambda a: a.group(1) + VERBS[a.group(2)], decision[m.end() :])


def _build_plain(style: str, reasons: list[str], decisions: list[str]) -> str:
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


def _build(style: str, whereas: list[str], resolved: list[str]) -> str:
    """The traditional form."""
    if style == MOTION:
        return f"Resolved, that {resolved[0].removesuffix('.')}."
    lines = [
        f"WHEREAS, {c}{'; and' if n < len(whereas) else ';'}" for n, c in enumerate(whereas, 1)
    ]
    for n, c in enumerate(resolved, 1):
        lead = "BE IT FURTHER RESOLVED" if n > 1 else "BE IT RESOLVED"
        if n == 1 and whereas:
            lead = "NOW, THEREFORE, BE IT RESOLVED"
        end = "; and" if n < len(resolved) else "."
        lines.append(f"{lead}, that {c.removesuffix('.') if end == '.' else c}{end}")
    return "\n\n".join(lines)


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
    wording: str = PLAIN,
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
    if wording not in WORDINGS:
        raise MotionWordsError("Choose plain English or the traditional style.")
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
        answer = ai.draft_resolution(
            given, full=style == RESOLUTION, traditional=wording == TRADITIONAL
        )
    except ai.AIError as exc:
        raise MotionWordsError(str(exc)) from exc
    whereas = []
    for clause in answer["whereas"] if style == RESOLUTION else ():
        checked, added = _check(_clause(clause), given, kept)
        if checked and not added:
            whereas.append(checked)
    resolved = [c for c in (_check(_clause(r), given, kept)[0] for r in answer["resolved"]) if c]
    if not resolved:
        raise MotionWordsError("The draft came back empty. Try again, or write it yourself.")
    build = _build if wording == TRADITIONAL else _build_plain
    text = build(style, whereas, resolved)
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
            "wording": wording,
            "source_chars": len(source),
            "motion_chars": len(text),
        },
    )
    return {"motion": text, "blanks": len(agenda.UNFINISHED.findall(text)), "left_out": left_out}
