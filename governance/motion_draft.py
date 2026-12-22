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
  the "Whereas" clause it is in, and becomes a blank in the resolution itself.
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
AMOUNT_BLANK = "[fill in: amount or date]"
# What is never checked: a blank in brackets, and a held-back amount or date.
SET_ASIDE = re.compile(r"(\[[^\[\]]*\]|\bKEPT\d+\b)")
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
# An authority named in capitals with the words before it ("Uniform Planned Community Act").
NAMED_LAW = re.compile(
    r"\b(?:[A-Z][\w'\u2019]*\s+(?:(?:of|and|for)\s+)?)*(?:Act|Code|Statute|Ordinance|Regulation)s?\b"
    r"|\b(?:[A-Z]\w*\s+)*C\.\s?S\.(?:\s?A\.)?"
    r"|\bRobert(?:'|\u2019)s\s+Rules(?:\s+of\s+Order)?"
)
# The community's own documents, and the law in general.
NAMED_DOCUMENT = re.compile(
    r"\bby-?laws?\b|\bdeclaration\b|\bcovenants\b|\barticles\s+of\s+incorporation\b"
    r"|\b(?:pennsylvania|state|federal|township|county|municipal|local|applicable)\s+laws?\b",
    re.I,
)
ARTICLE = re.compile(r"^(?:the|a|an)\s+", re.I)
# "WHEREAS," and "BE IT FURTHER RESOLVED, that" are the portal's to write, not the AI's.
LEAD = re.compile(
    r"^\s*(?:whereas\b[\s,:]*|(?:now\b[\s,]*)?(?:therefore\b[\s,]*)?(?:be\s+it\s+)?(?:further\s+)?"
    r"resolved\b[\s,:]*)?(?:that\s+)?",
    re.I,
)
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


def _check(clause: str, given: str, kept: dict) -> tuple[str, bool]:
    """(the clause with a blank for everything the board did not give, whether there was any)."""
    plain = re.sub(r"\[removed\]|\bKEPT\d+\b", " ", given)
    numbers, words = _numbers(plain), " ".join(plain.split()).casefold()
    added = False

    def authority(m):
        nonlocal added
        name = m.group(0)
        article = ARTICLE.match(name)
        lead = article.group(0) if article else ""
        if " ".join(name[len(lead) :].split()).casefold() in words:
            return name
        added = True
        return lead + AUTHORITY_BLANK

    def number(value):
        def one(m):
            nonlocal added
            if value(m.group(0)) in numbers:
                return m.group(0)
            added = True
            return NUMBER_BLANK

        return one

    out = []
    for part in SET_ASIDE.split(clause):
        if part.startswith("KEPT") and SET_ASIDE.fullmatch(part):
            if part not in kept:
                added, part = True, AMOUNT_BLANK
        elif part.startswith("[") and SET_ASIDE.fullmatch(part):
            if part == "[removed]":
                part = DETAIL_BLANK
            elif part not in given and not part.lower().startswith("[fill in"):
                part = f"[fill in: {part[1:-1].strip() or 'detail'}]"
        else:
            # Numbers first: a blank put in for an authority holds none.
            part = DIGITS.sub(number(lambda v: v.replace(",", "")), part)
            part = NUMBER_WORDS.sub(number(_word_value), part)
            part = NAMED_LAW.sub(authority, part)
            part = NAMED_DOCUMENT.sub(authority, part)
        out.append(part)
    return "".join(out), added


def _clause(text) -> str:
    text = TAIL.sub("", LEAD.sub("", " ".join(str(text).split()), count=1))
    return re.sub(r"^(The|A|An|It|This)\b", lambda m: m.group(0).lower(), text)


def _build(style: str, whereas: list[str], resolved: list[str]) -> str:
    if style == MOTION:
        return f"Resolved, that {resolved[0]}."
    lines = [
        f"WHEREAS, {c}{'; and' if n < len(whereas) else ';'}" for n, c in enumerate(whereas, 1)
    ]
    for n, c in enumerate(resolved, 1):
        lead = "BE IT FURTHER RESOLVED" if n > 1 else "BE IT RESOLVED"
        if n == 1 and whereas:
            lead = "NOW, THEREFORE, BE IT RESOLVED"
        lines.append(f"{lead}, that {c}{'; and' if n < len(resolved) else '.'}")
    return "\n\n".join(lines)


def _source(title: str, description: str, notes: str, private: bool) -> str:
    """What the draft is written from, before anything is taken out."""
    title = " ".join((title or "").split())[:TITLE_LIMIT]
    description, notes = (description or "").strip(), (notes or "").strip()
    if len(description) > TEXT_LIMIT or len(notes) > TEXT_LIMIT:
        raise MotionWordsError(
            f"Keep the description and the motion under {TEXT_LIMIT} characters."
        )
    if notes == default_text(title):
        notes = ""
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
    source = _source(title, description, notes, private)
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
    whereas = []
    for clause in answer["whereas"] if style == RESOLUTION else ():
        checked, added = _check(_clause(clause), given, kept)
        if checked and not added:
            whereas.append(checked)
    resolved = [c for c in (_check(_clause(r), given, kept)[0] for r in answer["resolved"]) if c]
    if not resolved:
        raise MotionWordsError("The draft came back empty. Try again, or write it yourself.")
    text = _build(style, whereas, resolved)
    used = set(SET_ASIDE.findall(text))
    left_out = list(dict.fromkeys(v for k, v in kept.items() if k not in used))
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
        metadata={"style": style, "source_chars": len(source), "motion_chars": len(text)},
    )
    return {"motion": text, "blanks": len(agenda.UNFINISHED.findall(text)), "left_out": left_out}
