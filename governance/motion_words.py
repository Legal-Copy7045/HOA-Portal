"""Word a topic as a motion (owner 2026-12-20).

The board types a topic or rough notes in a motion box ("to change the date of the annual
meeting") and "Word it as a motion" asks the AI (Gemini, ``core.ai.word_motion``) to phrase it
as a formal motion ("Resolved, that the Board of Directors ..."). The result only fills the
box: the board reads and edits it, and nothing is saved or decided until they submit the form
as before.

What goes to the AI: the typed text alone, with the register's names, addresses, emails and
phone numbers taken out first (``community.assistant.scrub``); amounts and dates are kept by
standing in placeholders through the scrub and are put back in the answer. Who: board members
who write motions (``agenda.send``). Audited by length only, never the text.
"""

from __future__ import annotations

import re

from audit.services import record_event
from community.assistant import STREET_WORDS
from core.policy import require

TOPIC_LIMIT = 1000
# What is kept through the scrub (it removes amounts): money, percentages and dates.
KEEP = re.compile(
    r"\$\s?(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d{1,2})?(?:\s?(?:k|m|thousand|million)\b)?"
    r"|\b(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d{1,2})?\s?(?:dollars?|usd)\b"
    r"|(?<![\w.,])\d{1,3}(?:,\d{3})+(?:\.\d{2})?\b"
    r"|\b\d{1,3}(?:\.\d+)?\s?%"
    r"|\b(?:January|February|March|April|May|June|July|August|September|October|November|"
    r"December|Jan|Feb|Mar|Apr|Jun|Jul|Aug|Sep|Sept|Oct|Nov|Dec)\.?\s+"
    r"(?:\d{4}\b|\d{1,2}(?!\d)(?:st|nd|rd|th)?(?:,?\s+\d{4})?)"
    r"|\b\d{1,2}/\d{1,2}/\d{2,4}\b"
    r"|\b(?:19|20)\d{2}\b",
    re.I,
)
# A bare year followed by a named street ("1984 Hillcrest Road") is a house number: left for
# the scrub to take out with the address (review SIR-508). It is kept as a year only when a word
# before it can only mean a year ("in 2027", "fiscal 2027"), or when the "street" is the
# community's own name ("the 2027 Oak Creek Farms budget"; reviews SIR-511, SIR-516, SIR-520).
# Everyday words such as "the", "to", "for" or "of" come before addresses too, so they never
# make it a year.
BARE_YEAR = re.compile(r"(?:19|20)\d{2}")
STREET_AFTER = re.compile(rf"\s+((?:[A-Za-z]+\s+){{1,2}}(?:{STREET_WORDS}))\b", re.I)
YEAR_WORDS = re.compile(
    r"\b(?:in|fiscal|fy|during|since|until|through|year|years)\s*$",
    re.I,
)
_ASSOCIATION_WORDS = re.compile(
    r"\s+(?:hoa|homeowners'?|home\s+owners'?|owners'?|association|community|inc\.?)\b.*$", re.I
)


def _community_names() -> set[str]:
    from django.conf import settings

    from core.site_name import short_name

    names = set()
    for name in (settings.SITE_NAME, short_name()):
        name = _ASSOCIATION_WORDS.sub("", " ".join((name or "").split())).strip().lower()
        if name:
            names.add(name)
    return names


def _house_number(text: str, m: re.Match) -> bool:
    if not BARE_YEAR.fullmatch(m.group(0)):
        return False
    street = STREET_AFTER.match(text, m.end())
    if not street:
        return False
    if YEAR_WORDS.search(text, 0, m.start()):
        return False
    return " ".join(street.group(1).split()).lower() not in _community_names()


class MotionWordsError(ValueError):
    pass


def _protect(text: str) -> tuple[str, dict[str, str]]:
    kept: dict[str, str] = {}

    def one(m):
        if _house_number(text, m):
            return m.group(0)
        key = f"KEPT{len(kept) + 1}"
        kept[key] = m.group(0)
        return key

    return KEEP.sub(one, text), kept


def _restore(text: str, kept: dict[str, str]) -> str:
    # Longest key first, so KEPT1 never eats the start of KEPT12.
    for key in sorted(kept, key=len, reverse=True):
        text = text.replace(key, kept[key])
    return text


def available() -> bool:
    from core import ai_usage

    return ai_usage.usable()


def word(text: str, *, actor, request=None) -> str:
    """The motion, worded by the AI from the topic the board typed. Raises MotionWordsError
    with words to show."""
    from community import assistant
    from core import ai, ai_usage

    require(actor, "agenda.send", request=request)
    if len(text or "") > 10 * TOPIC_LIMIT:  # before anything reads it
        raise MotionWordsError(f"Keep it under {TOPIC_LIMIT} characters.")
    # Phone numbers and emails go first, while the line breaks still tell numbers apart: one
    # ending in 19xx/20xx must never be kept as a year (release review BUG-001).
    # Spaces in a row are made one before that too: "610  555  2034" (#535).
    single = re.sub(r"[^\S\r\n]+", " ", text or "")
    single = re.sub(r" ?(\r?\n) ?", r"\1", single)
    single = re.sub(r"(?<=\d)-[ \r\n]+(?=\d)", "-", single)  # "610-555-" and "2034" below it
    topic = assistant.without_contacts(" ".join(assistant.without_contacts(single).split()))
    if not topic:
        raise MotionWordsError("Type the topic or details first.")
    if len(topic) > TOPIC_LIMIT:
        raise MotionWordsError(f"Keep it under {TOPIC_LIMIT} characters.")
    if not ai_usage.usable():
        raise MotionWordsError("The AI isn't available right now. Write the motion yourself.")
    protected, kept = _protect(topic)
    clean = assistant.scrub(protected)
    try:
        motion = ai.word_motion(clean)
    except ai.AIError as exc:
        raise MotionWordsError(str(exc)) from exc
    motion = _restore(motion, kept)
    record_event(
        "meeting.motion_worded",
        actor=actor,
        request=request,
        metadata={"topic_chars": len(topic), "motion_chars": len(motion)},
    )
    return motion
