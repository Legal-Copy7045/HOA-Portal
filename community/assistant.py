"""The help assistant (D-ASSISTANT, owner 2026-12-17; optional feature
"help_assistant", off by default; ``community/models_assistant.py``).

People ask in plain words ("can I put in a fence?") and get a short answer
with the exact words of the Help guide or governing document it rests on,
a link to the next step, or "Ask the board". The owner's rules:

* Grounded only in the portal's own text, never the internet: the AI gets
  the question and a few passages found here, no tools and no search
  grounding (``core.ai.answer_question``), and must say which passages it
  used. A summary the cited passages don't support (a number or most of its
  words not in them) is dropped and the person is sent to the board.
* Quotes are copied by the portal from the stored text, never written by the
  AI; links come only from :data:`NEXT_STEPS`, never from the answer.
* The library: the owners' Help guide (every ``###`` task) and the adopted
  governing documents: the Declaration, Bylaws, Rules and amendments listed
  on the setup wizard's Governing documents step (``community.docread``)
  that owners can see. A document whose title says Draft or Proposed is left
  out (owner: drafts are ignored until adopted).
* How-tos (D-ASSISTANT-HOWTO, owner 2026-12-23): "how do I send a written consent?" gets the
  steps from ``community/howtos.py``, word for word, with a button to the page. The AI picks
  which one fits and writes the short line above it, never a step.
* The board's manuals (D-ASSISTANT-MANUALS, owner 2026-12-23): a board member's "why" or "what
  if" that no how-to or document answers is looked up in ``community/manuals.py``, and the
  manual's own words are quoted with its name and section.
* A question that names one document ("what do the bylaws say about
  fences") is searched across ALL of them (owner 2026-12-17), and the answer
  says when the named document is silent.
* Nothing identifiable is sent (owner 2026-12-17: the free key is fine "as
  long as we don't pass identifiable info"): email addresses, phone numbers,
  the community's street addresses and lot numbers and the register's names
  are replaced by "[removed]" before anything leaves the portal.
* Limits: ``assistant.per_day`` and ``assistant.per_month`` per person (0: none) and
  the portal-wide monthly AI limit (``core.ai_usage``). The button is hidden
  when the AI can't be used (no key, the limit reached, the daily provider
  test failing, a call failed in the last minutes).
* Questions are kept without names for ``assistant.keep_days`` days
  (:func:`purge`, daily).
"""

from __future__ import annotations

import datetime
import hashlib
import logging
import re
from dataclasses import dataclass, field
from types import SimpleNamespace

from django.db import transaction
from django.db.models import F, Q, Sum
from django.http import Http404
from django.urls import NoReverseMatch, reverse
from django.utils import timezone

from community import acorn_lines, assistant_mine, figures, howtos, manuals
from core import contact_numbers, policy, rate_limit

log = logging.getLogger(__name__)

FEATURE = "help_assistant"
PERMISSION = "assistant.ask"
GUIDE_SLUG = "owners"
MAX_QUESTION = 300
MAX_PASSAGES = 8  # sent to the AI
PASSAGE_CHARS = 1500  # a section longer than this is split
QUOTE_CHARS = 700  # shown under an answer
USE_KEEP_DAYS = 40
REMOVED = "[removed]"

KIND_NAMES = {
    "declaration": "Declaration",
    "bylaws": "Bylaws",
    "rules": "Rules and Regulations",
    "amendment": "Amendment",
}
# Words in a question that name a document: they say where the person
# looked, never limit where the portal looks.
NAMED = {
    "declaration": re.compile(r"\b(declaration|covenants?|cc&?rs?)\b", re.I),
    "bylaws": re.compile(r"\bby-?laws?\b", re.I),
    "rules": re.compile(r"\brules?\b(?:\s+and\s+regulations)?", re.I),
}
DRAFT = re.compile(r"\b(draft|proposed)\b", re.I)

# The only links an answer may carry: key -> (label, URL name, permission[, what follows the
# address]). "Start an ARC" opens the new-request form (owner 2026-12-19).
NEXT_STEPS = {
    "arc": ("Start an ARC", "arc_list", "arc.submit", "?mine=1&new=1#new-request"),
    "pay": ("Open My account", "my_account", "payments.pay"),
    "requests": ("Open Requests", "requests", "request.submit"),
    "documents": ("Open Documents", "documents", "document.view_owner"),
    "meetings": ("Open Meetings", "meetings", "meeting.view"),
    "votes": ("Open Votes", "votes", "vote.view"),
    "help": ("Open Help", "help", "help.view"),
    "vendors": ("Open Vendor reviews", "vendor_reviews", "vendor_review.view"),
    # Board and manager pages (release B), offered only in the board view.
    "my_items": ("Open My items", "my_items", "assistant.ask"),
    "arc_queue": ("Open Architectural requests", "arc_list", "arc.view_all"),
    "invoices": ("Open Invoices", "invoices", "invoice.enter"),
    "approval_rules": ("Open Approval rules", "approval_rules", "approval_rules.view"),
    "inbox": ("Open the Inbox", "inbox", "inbox.view"),
}
BOARD_STEPS = frozenset({"arc_queue", "invoices", "approval_rules", "inbox"})

STOP = frozenset(
    """a about above after again all am an and any are as at be been before being below
    between both but by can could did do does doing down during each few for from further
    had has have having he her here hers him his how i if in into is it its itself just
    me more most my myself no nor not now of off on once only or other our out over own
    same she should so some such than that the their them then there these they this
    those through to too under until up very was we were what when where which while who
    whom why will with would you your yours yes sure long allowed allow okay ok please tell say says
    said hoa association portal anything something need want know question""".split()  # noqa: SIM905
)
WORD = re.compile(r"[a-z0-9]+")


class AssistantError(Exception):
    """Refused; the message is safe to show."""

    kept_id: int | None = None  # as ``Answer.kept_id``


# --- Availability ----------------------------------------------------------------------------


def _periods(now=None):
    from comms import usage

    return usage.periods(now)


# Questions of one person kept in a day while the AI can't be used.
FAILED_KEPT = 10


def uses(user, now=None) -> dict:
    from community.models import AssistantUse

    p = _periods(now)
    rows = AssistantUse.objects.filter(user=user)

    def total(start, end) -> int:
        return rows.filter(at__gte=start, at__lt=end).aggregate(n=Sum("count"))["n"] or 0

    return {
        "today": total(p["day"][1], p["day"][2]),
        "month": total(p["month"][1], p["month"][2]),
    }


def _limit(key: str, default: int) -> int:
    from community.rules import rule

    value = rule(key)
    try:
        return max(0, int(value)) if value not in (None, "") else default
    except (TypeError, ValueError):
        return default


def limits() -> dict:
    """Each person's question limits; 0 means no limit for each person (owner 2026-12-19:
    "does 0 mean unlimited?"), the portal-wide monthly AI limit still applies."""
    return {
        "day": _limit("assistant.per_day", 10),
        "month": _limit("assistant.per_month", 60),
    }


def over(used: dict, lim: dict) -> bool:
    """Whether a person has reached a limit that is set (a 0 limit is none)."""
    return bool(lim["day"] and used["today"] >= lim["day"]) or bool(
        lim["month"] and used["month"] >= lim["month"]
    )


def state(user, request=None) -> str:
    """What the button shows: "" (hidden), "ready", "used_up" (Back
    tomorrow / next month) or "portal_only": the AI can't be used just now
    (no key, the month's allowance used, the provider down), so only the
    answers the portal gives alone are offered (balance, statement, payment
    method, my home; catch-up #248, Aikido on PR 235)."""
    from core import ai_usage, features

    if not features.enabled(FEATURE, request) or not policy.can(user, PERMISSION):
        return ""
    if not ai_usage.usable():
        return "portal_only"
    if over(uses(user), limits()):
        return "used_up"
    return "ready"


def used_up_words(user) -> str:
    from community import helpers

    used, lim = uses(user), limits()
    helper = helpers.chosen(user)
    if lim["month"] and used["month"] >= lim["month"]:
        line = acorn_lines.line("limit_month", helper)
        return f"You've asked {lim['month']} questions this month. {line}"
    return f"You've asked {lim['day']} questions today. {acorn_lines.line('limit_day', helper)}"


# --- Personal details out -------------------------------------------------------------------

EMAIL = re.compile(r"[\w.+-]+@[\w-]+(\.[\w-]+)+")
# Between the groups: one space, dot or dash, or a dash with spaces or a line break around it
# ("(610) 555 - 0134"; 0.171.5 review).
_PHONE_GAP = r"(?:[ \t]{0,3}[\u2010-\u2015-](?:[ \t]{0,3}\r?\n)?[ \t]{0,3}|[\s.])?"
PHONE = re.compile(
    rf"(?<!\w)(\+?1{_PHONE_GAP})?\(?\d{{3}}\)?{_PHONE_GAP}\d{{3}}{_PHONE_GAP}\d{{4}}(?!\w)"
)
# "lot 12", "lots 12 and 13", "my lot is 12", "unit no. 4" (whole-codebase review
# 2026-12-18 M-2: "my lot is 12" and "lots 12 and 13" went to the AI).
# Also "lot-12", "Lot12", "unit 7b", "lots 12-14", "the house numbered 22" (release 0.132.0
# review SEC-004).
LOT = re.compile(
    r"\b(lots?|plots?|homes?|houses?|units?)(?![a-z])(?:\s*(?:is|was|=|:|-|no\.?|numbered|number|#))*"
    r"\s*\d{1,4}[a-z]?(?:\s*(?:,|and|&|or|-|\u2013|to|through)\s*\d{1,4}[a-z]?)*\b",
    re.I,
)
# A number after "number", "no.", "account", "acct" or "ref" ("I live at number 22").
LABELLED_NUMBER = re.compile(
    r"\b(number|no\.|account|acct\.?|ref\.?|reference)(\s*(?:is|#|:|no\.?))*\s*\d+\b", re.I
)
LONG_NUMBER = re.compile(r"\b\d{5,}\b")
# The same lot, house and labelled numbers written as words ("lot twelve", "number
# twenty-two", "lots forty one and forty two"; 0.132.0 handover, catch-up #292).
_DIGITS = "one|two|three|four|five|six|seven|eight|nine"
_TEENS = "ten|eleven|twelve|thirteen|fourteen|fifteen|sixteen|seventeen|eighteen|nineteen"
_TENS = "twenty|thirty|forty|fifty|sixty|seventy|eighty|ninety"
_ORDINALS = (
    "first|second|third|fourth|fifth|sixth|seventh|eighth|ninth|tenth|eleventh|twelfth|"
    "thirteenth|fourteenth|fifteenth|sixteenth|seventeenth|eighteenth|nineteenth|twentieth|"
    "thirtieth|fortieth"
)
# "twenty two", "twenty-two" and "twentytwo" (review SIR-008).
NUMBER_WORD = rf"(?:(?:{_TENS})(?:[\s-]*(?:{_DIGITS}))?|{_TEENS}|{_DIGITS})"
# A house number in words, hundreds included ("one hundred twelve", "twelve hundred and
# five", "one twelve"; stand-in SIR-962; "one oh five", "a thousand and five": SIR-992).
# At most six parts, so it never backtracks far.
_HOUSE_NUMBER = (
    rf"(?:(?:a\s+(?:hundred|thousand)|{NUMBER_WORD})"
    rf"(?:[\s-]+(?:and\s+)?(?:hundred|thousand|oh|zero|{NUMBER_WORD})){{0,5}})"
)
# A digit or a word, so a mixed list ("lot 12 and thirteen") goes whole (review SIR-008).
_ANY_NUMBER = rf"(?:\d{{1,4}}[a-z]?|{_HOUSE_NUMBER})"
# Words after a number that make it a count, not a lot ("my home one of the lots",
# "my house two doors down"; catch-up #308).
# "of" counts only before "the lots", "us" and the like, never "of Hillcrest" or "of the plat"
# (release 0.145 review SIR-503).
_NOT_A_LOT_AFTER = (
    r"of\s+(?:the|my|our|those|these|all)\s+(?:lots?|plots?|homes?|houses?|units?|ones?)|"
    r"of\s+(?:us|them)|doors?|more|other|times?|ways?|years?|months?|weeks?|days?|bedrooms?|baths?|"
    r"cars?|stor(?:y|ies)|floors?|kids?|dogs?|cats?|people"
)
_LIST_SEP = r"\s*(?:,|and|&|or|-|\u2013|to|through)\s*"
LOT_WORDS = re.compile(
    r"\b(lots?|plots?|homes?|houses?|units?)(?![a-z])(?:\s*(?:is|was|=|:|-|no\.?|numbered|number|#))*"
    rf"\s*{_ANY_NUMBER}(?:{_LIST_SEP}{_ANY_NUMBER})*\b",
    re.I,
)
# A distance: a plural measure and where from. "the house twenty two yard light" and "lot
# twelve yard" name a home (release 0.166 review SEC-001).
_LENGTH_AFTER = re.compile(
    r"\s+(?:feet|yards|miles|inches)\s+(?:from|away|off|behind|apart|back)\b", re.I
)
_A_HOUSE = re.compile(r"(?:homes?|houses?)\b", re.I)
# "lot twelve and a hundred feet from the road" still names the lot.
_LISTED = re.compile(r"\b(?:and|or|to|through)\b|[,&]", re.I)
_COUNT_AFTER = re.compile(rf"\s+(?:{_NOT_A_LOT_AFTER})\b", re.I)
# A count is one plain number word ("two doors down"); a compound ("forty one"), a digit or
# the end of a range never is (release 0.145 review SIR-010, SIR-510, SIR-511).
_COUNT_WORD = rf"(?:{_DIGITS}|{_TEENS}|{_TENS})"
_ONE_COUNT = re.compile(rf"\s*{_COUNT_WORD}$", re.I)
_LAST_COUNT = re.compile(rf"\s*(?:,|and|&|or)\s*{_COUNT_WORD}$", re.I)


def _lot_words(m: re.Match) -> str:
    """A lot or house number list goes. When a count word follows ("two doors down"), a
    single plain number word before it is the count ("my home one of the lots"; catch-up
    #308), and in a list only a last plain number word joined by "and", a comma, "&" or "or"
    is spared ("lot twelve and two other homes"). Anything else goes whole: a lot number
    never reaches the AI to keep a count readable (release 0.145 reviews SIR-001, SIR-505,
    SIR-010, SIR-510). A distance is no house number ("my house a hundred feet from
    the road"; stand-in SIR-5956)."""
    if (
        _A_HOUSE.match(m.group(0))
        and _LENGTH_AFTER.match(m.string, m.end())
        and not _LISTED.search(m.group(0))
    ):
        return m.group(0)
    if not _COUNT_AFTER.match(m.string, m.end()):
        return f"{m.group(1)} {REMOVED}"
    numbers = m.group(0)[len(m.group(1)) :]
    if _ONE_COUNT.fullmatch(numbers.strip()) or re.fullmatch(
        rf"(?:\s*(?:is|was|=|:|-|no\.?|numbered|number|#))*\s*{_COUNT_WORD}", numbers, re.I
    ):
        return m.group(0)
    last = _LAST_COUNT.search(m.group(0))
    if last is None:
        return f"{m.group(1)} {REMOVED}"
    return f"{m.group(1)} {REMOVED}{last.group(0)}"


# "the twelfth lot", "the second house on the left" (review SIR-008).
ORDINAL_LOT = re.compile(
    rf"\b(?:(?:{_TENS})[\s-]*)?(?:{_ORDINALS})(\s+(?:lots?|plots?|homes?|houses?|units?))\b",
    re.I,
)
LABELLED_NUMBER_WORDS = re.compile(
    rf"\b(number|no\.|account|acct\.?|ref\.?|reference)(\s*(?:is|#|:|no\.?))*\s*{_HOUSE_NUMBER}\b",
    re.I,
)


STREET_WORDS = (
    r"street|st|avenue|ave|road|rd|drive|dr|lane|ln|court|ct|way|place|pl|circle|cir|"
    r"boulevard|blvd|terrace|ter|trail|trl|run|pike|hollow|ridge|view|farms?"
)
_NOT_A_STREET_NAME = (
    r"of|the|a|an|more|other|another|way|ways|or|and|to|in|on|at|by|for|my|our|your|"
    r"takes?|took|taken|taking"  # "did the two hearings take place?" (stand-in SIR-4507)
)
# Street kinds that are also everyday words ("one parking place", "one dog run"): after a
# number written as words they make an address only with a capitalized name (catch-up #325).
_PLAIN_STREET_WORDS = (
    r"street|st|avenue|ave|road|rd|drive|dr|lane|ln|boulevard|blvd|terrace|ter|trail|trl|"
    r"pike|circle|cir"
)
_EVERYDAY_STREET_WORDS = r"court|ct|way|place|pl|run|hollow|ridge|view|farms?"
# Words that follow a count of ten or more, not a house number ("a twelve foot run of
# fence", "twenty may run"): no address in lower case without a lead-in.
_COUNT_UNIT = (
    r"feet|foot|inch(?:es)?|yards?|miles?|acres?|"
    r"parking|years?|months?|weeks?|days?|hours?|minutes?|times?|percent|"
    r"per|each|every|use|share|reserve|book|visit|change|play|hold|need|want|have|get|"
    r"that|who|which|may|can|will|could|should|must|would|still|also|board"
)
_COUNTED_WORD = _COUNT_UNIT + (
    r"|people|men|women|children|kids|dogs|cats|cars?|members|owners|residents|homes|houses|lots|units|families|households|neighbou?rs|volunteers|candidates|"
    r"directors|homeowners|tenants|renters|guests|visitors|votes|signatures|pets|trees|steps"
)
# A number is never a street's name here ("can one hundred twenty run"; SIR-1041).
_NUMBER_PART = rf"hundred|thousand|{_TENS}|{_TEENS}|{_DIGITS}"
# A house number in words that is ten or more, so a small count ("two pickleball court
# lights") is left alone (stand-in SIR-1011, SIR-1022).
_BIG_HOUSE_NUMBER = (
    rf"(?=(?:(?:a|{_DIGITS})[\s-]+)?(?:{_TEENS}|{_TENS}|hundred|thousand|oh|zero)){_HOUSE_NUMBER}"
)
# A street name word, punctuated too ("O'Malley", "St.", "Smith-Jones"; catch-up #325).
# A period only in a known abbreviation, so a sentence end is never crossed ("3 cars. Drive";
# stand-in SIR-513, SIR-519).
_NAME_WORD = r"(?:(?:St|Mt|Ft)\.|[A-Za-z][A-Za-z'\u2019-]*)"
# "What does property 12 owe?", "properties 12 and 13", but not "on my property 6 feet tall",
# "the Property 10 days" or "my property 3 dogs".
PROPERTY_NUMBER = re.compile(
    r"\b(propert(?:y|ies))\s*(?:(?:number|no\.?|#|:)\s*)?"
    r"\d{1,4}[a-z]?(?:\s*(?:,\s*(?:and|or)|,|and|&|or|-|\u2013|to|through)\s*\d{1,4}[a-z]?)*\b"
    r"(?![\s-]*(?:\(\w+\)\s*)?(?:feet|foot|ft|inch(?:es)?|yards?|miles?|acres?|square|years?|months?|"
    r"weeks?|(?:business |calendar )?days?|hours?|minutes?|times?|percent|stor(?:y|ies)|dogs?|"
    r"cats?|pets?|cars?|trees?|people|kids|sheds?|homes?|houses?|lots?|units?|bedrooms?)\b|"
    r"\s*%|\.\d)",
    re.I,
)
HASH_NUMBER = re.compile(r"#\s*\d+")
SHORT_PHONE = re.compile(r"(?<!\w)\d{3}[\s.-]\d{4}(?!\w)")
MONEY = re.compile(r"\$\s?\d[\d,]*(?:\.\d{1,2})?")
# Amounts written without "$": "250 dollars", "USD 400", "1,250.00" (review M-2).
MONEY_WORDS = re.compile(
    r"\b\d[\d,]*(?:\.\d{1,2})?\s*(?:dollars?|usd|bucks)\b|\busd\s*\d[\d,]*(?:\.\d{1,2})?", re.I
)
DECIMAL_AMOUNT = re.compile(r"(?<![\w.§])\d{1,3}(?:,\d{3})+(?:\.\d{2})?\b|(?<![\w.§])\d+\.\d{2}\b")
# A section number ("§ 8.10", "Sections 8.10 and 8.11", "Article 5.12", "Rule 4.12") is never
# an amount (release 0.132.0 review BUG-003: plurals, lists and ranges too).
SECTION_BEFORE = re.compile(
    r"(?:§§?|sec(?:tion)?s?\.?|art(?:icle)?s?\.?|¶|rules?|paragraphs?|para\.?|exhibits?)\s*"
    r"(?:\d+(?:\.\d+)*\s*(?:,|and|or|-|\u2013|to|through)\s*)*$",
    re.I,
)


def _amounts_out(text: str) -> str:
    text = MONEY_WORDS.sub(REMOVED, text)

    def one(m):
        before = text[max(0, m.start() - 40) : m.start()]
        return m.group(0) if SECTION_BEFORE.search(before) else REMOVED

    return DECIMAL_AMOUNT.sub(one, text)


def _register_words() -> tuple[list[str], list[str], list[str]]:
    """(street names, full names, single name words) of the community,
    longest first: read only to remove them from text before it goes to the AI."""
    from community.models import Lot, Person

    streets, names, words = set(), set(), set()
    for address in Lot.objects.unscoped("assistant: remove addresses").values_list(
        "street_address", flat=True
    ):
        line = (address or "").strip().splitlines()
        m = re.match(r"\s*\d+[a-z]?\s+(.+)", line[0] if line else "", re.I)
        if m and len(m.group(1)) >= 3:
            street = m.group(1).strip()
            streets.add(street)
            # The street's own name without its kind ("Hillcrest" of "Hillcrest Lane").
            first = street.split()[0]
            if len(first) >= 3:
                streets.add(first)
    for display, legal in Person.objects.unscoped("assistant: remove names").values_list(
        "display_name", "legal_name"
    ):
        for name in (display, legal):
            name = " ".join((name or "").split())
            if len(name.split()) >= 2:
                names.add(name)
            for word in re.findall(r"[A-Za-z][A-Za-z'-]+", name):
                if len(word) >= 3 and word.lower() not in STOP and word.lower() not in COMMON:
                    words.add(word)
    order = lambda xs: sorted(xs, key=len, reverse=True)  # noqa: E731
    return order(streets), order(names), order(words)


def _common_names(names: list[str]) -> list[str]:
    """The register's name words that are also everyday words (:data:`COMMON`)."""
    return sorted(
        {w for n in names for w in re.findall(r"[A-Za-z]+", n) if w.lower() in COMMON},
        key=len,
        reverse=True,
    )


# Name words that are also everyday words in questions: never removed alone
# in lower case (``_common_names`` removes them written with a capital).
COMMON = frozenset(
    """fence fences pool shed deck dog dogs cat cats tree trees lane court way park
    hill dale wood woods rose lake brook stone street road drive board lot lots house
    home homes owner owners rule rules may will june april grant bill art""".split()  # noqa: SIM905
)


def without_contacts(text: str) -> str:
    """Emails, phone numbers and grouped account or card numbers out, before anything else
    reads the digits (also in the drafts of motions)."""
    text = contact_numbers.without(EMAIL.sub(REMOVED, text), REMOVED)
    return _phones_out(TAX_NUMBER.sub(REMOVED, text))


# A Social Security number or an employer's tax number, as people write them (#711).
TAX_NUMBER = re.compile(r"(?<![\d-])(?:\d{3}[- ]\d{2}[- ]\d{4}|\d{2}-\d{7})(?![\d-])")


def _phones_out(text: str) -> str:
    return SHORT_PHONE.sub(REMOVED, PHONE.sub(REMOVED, text))


def scrub(text: str, register=None) -> str:
    """Text with personal details replaced by "[removed]": emails, phone
    numbers, house numbers with a street, "#12", lot numbers, amounts, long
    numbers, and every name and street on the register (whole names, then
    single first or last names)."""
    # Phone numbers again once the spaces are single: "610  555  0134" (0.171.1 review).
    text = _phones_out(" ".join(without_contacts(text or "").split()))
    text = MONEY.sub(REMOVED, text)
    text = _amounts_out(text)
    streets, names, words = register if register is not None else _register_words()
    common = _common_names(names)
    for street in streets:
        # The number in digits or in words, in any case ("twelve oak court"; SIR-955).
        text = re.sub(
            rf"\b(?:\d+[a-z]?|{_HOUSE_NUMBER})[\s,.:/()\u2013\u2014-]+{re.escape(street)}\b(?:\s+(?:{STREET_WORDS})\b)?",
            REMOVED,
            text,
            flags=re.I,
        )
    # Any house number followed by a street-like word ("14 Elm Dr").
    text = re.sub(
        rf"\b\d{{1,5}}[a-z]?\s+(?:{_NAME_WORD}\s+){{0,2}}(?:{STREET_WORDS})\b\.?",
        REMOVED,
        text,
        flags=re.I,
    )
    # The same, with the house number written as words ("twenty two Oak Lane", review SIR-008).
    # A street name comes between them: "one way" or "one more run" is no address
    # (catch-up #308).
    # A street kind that is also an everyday word needs a capitalized name ("one parking
    # place" stays; "twelve Oak Court" goes; catch-up #325).
    text = re.sub(
        rf"\b(?i:{_HOUSE_NUMBER})\s+(?:(?!(?i:{_NOT_A_STREET_NAME})\b)(?:{_NAME_WORD})\s+){{1,2}}"
        rf"(?i:{_PLAIN_STREET_WORDS})\b\.?",
        REMOVED,
        text,
        flags=re.I,
    )
    text = re.sub(
        rf"\b(?i:{_HOUSE_NUMBER})\s+(?:(?!(?i:{_NOT_A_STREET_NAME})\b)"
        rf"(?:(?:St|Mt|Ft)\.|[A-Z][A-Za-z'\u2019-]*)\s+){{1,2}}(?i:{_EVERYDAY_STREET_WORDS})\b\.?",
        REMOVED,
        text,
    )
    # Typed in lower case, an everyday street kind is an address after "at", "on",
    # "address is" or "lives" ("my mother lives at fourteen maple hollow"; stand-in SIR-512).
    text = re.sub(
        rf"\b(at|on|off|near|lives?|living|address(?:\s+is|:)?)\s+{_HOUSE_NUMBER}\s+"
        rf"(?:(?!(?:{_NOT_A_STREET_NAME})\b){_NAME_WORD}\s+){{1,2}}(?:{_EVERYDAY_STREET_WORDS})\b\.?",
        lambda m: f"{m.group(1)} {REMOVED}",
        text,
        flags=re.I,
    )
    # Without one, a number of ten or more is a house number when the word after it is
    # not a counted thing ("a fence like twelve birch court"; CodeRabbit, PR 463).
    text = re.sub(
        rf"\b{_BIG_HOUSE_NUMBER}\s+"
        rf"(?:(?!(?:{_NOT_A_STREET_NAME}|{_COUNTED_WORD}|{_NUMBER_PART})\b){_NAME_WORD}\s+)"
        rf"{{1,2}}(?:{_EVERYDAY_STREET_WORDS})\b\.?",
        REMOVED,
        text,
        flags=re.I,
    )
    # A counted thing may also be a street's name ("twelve tall trees court"): with a street
    # kind that is never a verb, it is an address (catch-up #511).
    text = re.sub(
        rf"\b{_BIG_HOUSE_NUMBER}\s+"
        rf"(?:(?!(?:{_NOT_A_STREET_NAME}|{_COUNT_UNIT}|{_NUMBER_PART})\b){_NAME_WORD}\s+)"
        r"{1,2}(?:(?:court|ct|hollow|ridge)\b\.?|(?:place|pl)(?=\s*(?:[.,;:!?)]|$)))",
        REMOVED,
        text,
        flags=re.I,
    )
    # A verb right after the number is a street's name when the street kind ends the phrase
    # ("like twelve reserve court?"); "two families book court?" is a count (0.171.1 CodeRabbit).
    text = re.sub(
        rf"\b(?!one\b){_HOUSE_NUMBER}\s+(?:use|share|reserve|book|visit|change|play|hold)\s+"
        r"(?:court|ct|place|pl|hollow|ridge)(?=\s*(?:[.,;:!?)]|$))",
        REMOVED,
        text,
        flags=re.I,
    )
    # Two to nine before a singular street kind that ends the phrase ("a fence like two birch
    # court"): a count would say "courts" (SIR-1033). "two pickleball court lights" stays,
    # and so does "when did the two hearings take place?" (stand-in SIR-4507).
    text = re.sub(
        rf"\b(?!one\b)(?:{_DIGITS})\s+"
        rf"(?:(?!(?:{_NOT_A_STREET_NAME}|{_COUNT_UNIT}|{_NUMBER_PART})\b){_NAME_WORD}\s+)"
        r"{1,2}(?:court|ct|place|pl|hollow|ridge)(?=\s*(?:[.,;:!?)]|$))",
        REMOVED,
        text,
        flags=re.I,
    )
    for name in names:
        text = re.sub(rf"\b{re.escape(name)}\b", REMOVED, text, flags=re.I)
    for word in words + [s for s in streets if " " not in s]:
        text = re.sub(rf"\b{re.escape(word)}(?:'s)?\b", REMOVED, text, flags=re.I)
    # A name that is also an everyday word ("Grant", "Bill") goes when it is
    # written as a name, with a capital (Aikido 2026-12-17, PR 211).
    for word in common:
        text = re.sub(rf"\b{re.escape(word.capitalize())}(?:'s)?\b", REMOVED, text)
    text = PROPERTY_NUMBER.sub(lambda m: f"{m.group(1)} {REMOVED}", text)
    text = HASH_NUMBER.sub(REMOVED, text)
    text = LOT_WORDS.sub(_lot_words, text)
    text = LOT.sub(lambda m: f"{m.group(1)} {REMOVED}", text)
    text = LABELLED_NUMBER.sub(lambda m: f"{m.group(1)} {REMOVED}", text)
    text = LABELLED_NUMBER_WORDS.sub(lambda m: f"{m.group(1)} {REMOVED}", text)
    text = ORDINAL_LOT.sub(lambda m: f"{REMOVED}{m.group(1)}", text)
    return LONG_NUMBER.sub(REMOVED, text)


# --- The library ----------------------------------------------------------------------------


def _guide_passages() -> list[dict]:
    """One passage per task of every Help guide; who may read each guide is
    decided when searching (``allowed_kinds``)."""
    from community import guides

    out: list[dict] = []
    for slug in guides.SLUGS:
        out.extend(_one_guide(guides.get(slug), slug))
    return out


def _one_guide(guide, slug: str) -> list[dict]:
    if guide is None:
        return []
    url = reverse("guide", args=[slug])
    prefix = "Help guide" if slug == GUIDE_SLUG else guide.title
    out, chapter, task, lines = [], "", None, []

    def close():
        if task is not None and any(x.strip() for x in lines):
            text = _plain_guide("\n".join(lines))
            if text:
                out.append(
                    {
                        "source": "guide",
                        "kind": slug,
                        "title": guide.title,
                        "label": f"{prefix}: {task[0]}",
                        "url": f"{url}#{task[1]}" if task[1] else url,
                        "text": f"{chapter}: {task[0]}\n{text}" if chapter else text,
                    }
                )

    anchors = {t.title: t.anchor for c in guide.chapters for t in c.tasks if t.title}
    for raw in guide.body.splitlines():
        line = raw.strip()
        if line.startswith("## ") and not line.startswith("### "):
            close()
            chapter, task, lines = line[3:].strip(), None, []
        elif line.startswith("### "):
            close()
            title = line[4:].strip()
            task, lines = (title, anchors.get(title, "")), []
        elif task is not None:
            lines.append(raw)
    close()
    return out


def _help_passages() -> list[dict]:
    """The Help "How it works" pages (D-ASSISTANT-COMMON, owner 2026-12-18: "ensure that Acorn
    is able to answer" owners' standard questions): one passage per section, read from today's
    rules with their citations, plus the board's own words on each page. Who may read each page
    is decided when searching (``allowed``), as on Help."""
    from community import help as helpdocs

    out: list[dict] = []
    for topic in helpdocs.TOPICS:
        try:
            url = reverse("help_topic", args=[topic.slug])
            parts = helpdocs.sections(topic)
            extra = helpdocs.current_text(topic.slug)
        except Exception:  # a page that can't be drawn is left out, never the whole library
            log.warning("assistant help page unreadable", extra={"topic": topic.slug})
            continue
        for section in parts:
            text = "\n".join([*section.paras, *(f"- {i}" for i in section.items)]).strip()
            if text:
                out.append(_help_passage(topic, url, section.heading, text))
        if extra is not None and (extra.body or "").strip():
            out.append(_help_passage(topic, url, "From the board", extra.body.strip()))
    return out


def _community_passages() -> list[dict]:
    """The Community guide's filled topics and board answers (D-COMMUNITY-GUIDE): everyday
    facts (trash day, utilities, the township) with the month each was last checked; read by
    everyone who may ask."""
    from community import community_guide

    try:
        return [*community_guide.passages(), *_faq_passages()]
    except Exception:  # a guide that can't be read is left out, never the whole library
        log.warning("assistant community guide unreadable")
        return []


FAQ_LABEL = "FAQ: "


def _faq_passages() -> list[dict]:
    """The published questions and answers of the FAQ page (D-ASSISTANT-LOOKUPS), while that
    page is on; each links to the page with its own answer open."""
    from urllib.parse import urlencode

    from comms.models import FaqEntry
    from core import features

    if not features.enabled("faq"):
        return []
    page = reverse("faq")
    return [
        {
            "source": "community",
            "kind": "faq",
            "title": "Frequently asked questions",
            "label": f"{FAQ_LABEL}{e.question}"[:200],
            "url": f"{page}?{urlencode({'q': ' '.join(e.question.split())[:60].strip()})}",
            "text": f"{e.question}\n{e.answer}",
        }
        for e in FaqEntry.objects.filter(published=True).order_by("category", "sort_order", "pk")
    ]


def _help_passage(topic, url: str, heading: str, text: str) -> dict:
    return {
        "source": "help",
        "kind": topic.slug,
        "title": topic.title,
        "label": f"{topic.title}: {heading}",
        "url": url,
        "text": f"{heading}\n{text}",
    }


def _setting_passages() -> list[dict]:
    """Release B: the portal's current settings as passages, for the board
    and the manager only: each governing or operational rule's value, and
    each approval rule (who approves, from what amount, any wait)."""
    from community import rules
    from core import approval_rules

    out: list[dict] = []
    try:
        rules_url = reverse("community_settings")
    except NoReverseMatch:
        rules_url = ""
    for spec in rules.REGISTRY.values():
        try:
            shown = rules.value_display(spec, rules.rule(spec.key))
        except Exception:  # a rule that can't be read is left out
            log.warning("assistant setting unreadable", extra={"rule": spec.key})
            continue
        text = f"{spec.shown_label}: {shown or 'not set'}."
        if spec.help:
            text += f" {spec.shown_help}"
        out.append(
            {
                "source": "setting",
                "kind": "rule",
                "title": rules.group_title(spec.group) if spec.group else "Settings",
                "label": f"Setting: {spec.shown_label}",
                "url": rules_url,
                "text": text,
            }
        )
    try:
        approvals_url = reverse("approval_rules")
    except NoReverseMatch:
        approvals_url = ""
    for row in approval_rules.rows():
        parts = [f"{s.words}: {s.shown}" for s in row.settings if s.shown not in ("", None)]
        out.append(
            {
                "source": "setting",
                "kind": "approval",
                "title": "Approval rules",
                "label": f"Approval rule: {row.entry.name}",
                "url": approvals_url,
                "text": f"{row.entry.name}. " + "; ".join(parts) + ".",
            }
        )
    return out


def _plain_guide(text: str) -> str:
    text = re.sub(r"(?m)^!\[[^\]]*\]\([^)]*\)\s*$", "", text)
    text = re.sub(r"\[\[([^\]]+)\]\]", r"\1", text)
    text = re.sub(r"\[([^\]]+)\]\([^)]*\)", r"\1", text)
    text = text.replace("**", "")
    text = re.sub(r"(?m)^>\s*", "", text)
    return "\n".join(x.rstrip() for x in text.splitlines() if x.strip()).strip()


def documents() -> list[tuple[str, object]]:
    """(kind, Document): the adopted governing documents owners can see."""
    from community import docread
    from documents.models import Visibility
    from governance import services as governance

    out = []
    # A recorded amendment's stamped copy: its text comes from the amendment
    # itself (amended_passages), never from the scan (D-AMEND-RECORD).
    recorded = governance.recorded_amendment_copy_ids()
    for kind, document in docread.sources().all():
        if document.visibility != Visibility.OWNERS or document.archived:
            continue
        if document.pk in recorded:
            continue
        if DRAFT.search(document.title or ""):
            continue
        out.append((kind, document))
    return out


# "Section 5.1", "Sec. 5.1", "§ 5.1", or "5.1" opening a line (followed by a
# heading or alone on its line, as recorded documents often print it). A bare number with two
# digits after the point ("8.10", which could also be an amount) counts only where it carries
# on its own Article's numbering (``_numbered``).
SECTION = re.compile(
    r"(?im)^[ \t]*(?:(?:section|sec\.)[ \t]+|§[ \t]*)(\d{1,2}(?:\.\d{1,3}){0,2})\b"
    r"|^[ \t]*(\d{1,2}\.\d{1,3})(?:[ \t]*$|[ \t]+(?=[A-Z]))"
)


def _numbered(matches) -> list:
    """The SECTION matches that are sections: a bare "8.10" only right after 8.9 (or 8.10 after
    8.10's twin, a duplicated number), so 8.10 to 8.14 and 3.10 are their own sections
    (D-ASSISTANT-COMMON: they were filed under 8.9 and 3.9) while "12.50" in running text
    never is."""
    out, last = [], None
    for m in matches:
        if m.group(2) and re.fullmatch(r"\d{1,2}\.\d\d", m.group(2)):
            major, minor = (int(x) for x in m.group(2).split("."))
            if last is None or last[0] != major or minor - last[1] not in (0, 1):
                continue
        number = m.group(1) or m.group(2)
        parts = number.split(".")
        if len(parts) >= 2 and parts[1].isdigit():
            last = (int(parts[0]), int(parts[1]))
        out.append(m)
    return out


# "(g)" opening a line, with its words after it or on the next line.
ITEM = re.compile(
    r"(?m)^[ \t]*\((?!(?:ii|iii|iv|vi|vii|viii|ix|xi|xii)\))([a-z]{1,2})\)(?:[ \t]+|[ \t]*$)"
)


# "ARTICLE VI" opening a line, its title on the same line or, only when the
# heading line has no title of its own, the next all-capitals line (never a
# "SECTION 6.1 ..." heading: 0.131.0 review BUG-002); and a page number alone
# on its line.
# "PART 4 - ARCHITECTURAL REVIEW PROCEDURE" and "CHAPTER 2" are headings the same way
# (D-ACORN-APPROVAL, owner 2026-12-19: a Rules quote carried a lighting clause and the next
# Part's heading).
# PART and CHAPTER only as a line of their own (the number, then nothing or " - TITLE" in
# capitals): "PART 3 of the plan..." or a wrapped "CHAPTER 51, AND ..." is running text
# (stand-in SIR-505).
ARTICLE = re.compile(
    r"(?m)^[ \t]*(?:(ARTICLE)[ \t]+([IVXLC]+|\d{1,2})\b"
    r"(?:[ \t.:\-]*$(?:\n[ \t]*)*"
    r"(?:\n?[ \t]*(?!(?:SECTION|SEC\.)[ \t])[A-Z][A-Z0-9 ,.:;'&/()\-]{2,}[ \t]*(?=\n))?"
    r"|[^\n]*)"
    r"|(PART|CHAPTER)[ \t]+([IVXLC]+|\d{1,2})[ \t]*"
    r"(?:[.:\-\u2013\u2014][ \t]*[A-Z][A-Z0-9 ,.:;'&/()\-]*)?[ \t]*$)"
)
HEADINGS = ("Article", "Part", "Chapter")
PAGE_NUMBER = re.compile(r"(?m)^[ \t]*\d{1,3}[ \t]*$")


def _without_articles(text: str) -> tuple[str, list[tuple[int, str]]]:
    """The text with every Article heading taken out, and where each Article
    starts. A heading printed just after its first section's number ("6.1",
    then "ARTICLE VI") leaves that section running on; otherwise the Article
    starts a piece of its own, so the last section of one Article never runs
    on into the next Article's heading or opening words."""
    out, marks, pos = [], [], 0
    for m in ARTICLE.finditer(text):
        out.append(text[pos : m.start()])
        before = _numbered(SECTION.finditer(text, 0, m.start()))
        number_only = before and not text[before[-1].end() : m.start()].strip(" \t\n.")
        if not number_only:
            kind, num = (m.group(1), m.group(2)) if m.group(1) else (m.group(3), m.group(4))
            marks.append((sum(len(x) for x in out), f"{kind.title()} {num}"))
        out.append("\n")
        pos = m.end()
    out.append(text[pos:])
    return "".join(out), marks


def split_sections(text: str) -> list[tuple[str, str]]:
    """(section, text) pieces of a governing document: each Section N.N
    (or § N.N), each lettered item of a section on its own ("5.1(g)"),
    anything still long cut at paragraph ends. Text before the first
    section is section ""; text between an Article's heading and its first
    numbered section is "Article N"."""
    text = PAGE_NUMBER.sub("", text.replace("\r", ""))
    text, articles = _without_articles(text)
    marks = sorted(
        [(m.start(), m.group(1) or m.group(2)) for m in _numbered(SECTION.finditer(text))]
        + articles
    )
    pieces = []
    starts = [(0, ""), *marks]
    for i, (start, number) in enumerate(starts):
        end = starts[i + 1][0] if i + 1 < len(starts) else len(text)
        body = text[start:end].strip()
        if not body:
            continue
        items = list(ITEM.finditer(body)) if number and not number.startswith(HEADINGS) else []
        if not items:
            pieces.extend((number, chunk) for chunk in _cut(body))
            continue
        head = body[: items[0].start()].strip()
        if head:
            pieces.extend((number, chunk) for chunk in _cut(head))
        for j, m in enumerate(items):
            stop = items[j + 1].start() if j + 1 < len(items) else len(body)
            piece = body[m.start() : stop].strip()
            pieces.extend((f"{number}({m.group(1)})", chunk) for chunk in _cut(piece))
    return [(n, t) for n, t in pieces if len(re.sub(r"\W", "", t)) >= 20]


def _cut(text: str) -> list[str]:
    if len(text) <= PASSAGE_CHARS:
        return [text]
    out, buf = [], ""
    for para in re.split(r"\n\s*\n|\n(?=[A-Z(])", text):
        if buf and len(buf) + len(para) > PASSAGE_CHARS:
            out.append(buf.strip())
            buf = ""
        while len(para) > PASSAGE_CHARS:
            out.append(para[:PASSAGE_CHARS].strip())
            para = para[PASSAGE_CHARS:]
        buf += "\n" + para
    if buf.strip():
        out.append(buf.strip())
    return out


def _document_passages(kind: str, document) -> list[dict] | None:
    """None when the document has no text the portal can read. The text is kept word for
    word: quotes show it as written (owner 2026-12-18, a "[removed]" inside a Declaration
    quote). Names and addresses are taken out only on the way to the AI (``ask``)."""
    from community import docread, scantext

    pages = None
    version = document.current_version
    # A scan read by the worker (D-SCAN-TEXT): its agreed and checked text, also when
    # the scan is larger than the reader's own limit.
    if version is not None and docread.downloadable_now(version):
        pages = scantext.pages_for(version)
    if pages is None:
        ok, _why = docread.readable(document)
        if not ok:
            return None
        with version.file.open("rb") as fh:
            data = fh.read(docread.FILE_LIMIT + 1)
        if len(data) > docread.FILE_LIMIT:
            return None
        pages = docread.extract_pages(data, version.content_type)
    if not pages:
        return None
    name = KIND_NAMES.get(kind, "Document") if kind != "amendment" else document.title
    url = reverse("document_detail", args=[document.pk])
    dated = document.dated_on or timezone.localtime(document.created_at).date()
    out = []
    for number, text in split_sections("\n".join(pages)):
        amends = _amended_section(text) if kind == "amendment" else ""
        out.append(
            {
                "source": "document",
                "kind": kind,
                "document": document,
                "title": document.title,
                "label": (
                    f"{name} {number}"
                    if number.startswith(HEADINGS)
                    else f"{name} § {number}"
                    if number
                    else f"{name} (opening)"
                ),
                "url": url,
                "text": (f"(Amends § {amends}, dated {dated.isoformat()}.) " if amends else "")
                + text,
                "section": number or "",
                "amends": amends,
                "dated": dated if kind == "amendment" else None,
            }
        )
    return out


def scrub_passage(text: str, register=None) -> str:
    """A document passage with the register's names, addresses, emails and
    phone numbers removed (signature pages, exhibits): it may go to the AI."""
    register = register if register is not None else _register_words()
    # Over the lines first: a number below its label, or broken over two lines (EXP-002).
    text = contact_numbers.without(text or "", REMOVED)
    lines = [scrub(line, register) for line in text.split("\n")]
    return "\n".join(lines)


AMENDS = re.compile(
    r"(?:Section|Sec\.|§)\s*(\d{1,2}(?:\.\d{1,3}){1,2})(?:\s*\(([a-z]{1,2})\))?", re.I
)
AMENDED = re.compile(
    r"(?:Section|Sec\.|§)\s*(\d{1,2}(?:\.\d{1,3}){1,2})(?:\s*\(([a-z]{1,2})\))?"
    r"[^.]{0,80}?\b(?:is|are)\s+(?:hereby\s+)?(?:amended|deleted|replaced)"
    r"|\bamend\w*\s+(?:\w+\s+){0,3}?(?:Section|Sec\.|§)\s*(\d{1,2}(?:\.\d{1,3}){1,2})"
    r"(?:\s*\(([a-z]{1,2})\))?",
    re.I,
)


def _amended_section(text: str) -> str:
    """The section an amendment passage changes: the one named beside
    "is amended" (or after "amend ... Section"), never the passage's own
    leading number."""
    m = AMENDED.search(text or "")
    if m is None:
        return ""
    number, letter = (m.group(1), m.group(2)) if m.group(1) else (m.group(3), m.group(4))
    return number + (f"({letter.lower()})" if letter else "")


def _base(section: str) -> str:
    return section.split("(", 1)[0]


def with_amendments(passages: list) -> list:
    """Add the amendments of every section found (an amendment found alone
    brings the newer ones of its section too): the newest of each section
    first, so an answer never quotes a section without what amends it."""
    from community.models import AssistantPassage

    sections = {_base(p.section) for p in passages if p.section and p.kind != "amendment"}
    sections |= {_base(p.amends) for p in passages if p.kind == "amendment" and p.amends}
    if not sections:
        return passages
    have = {p.pk for p in passages}
    by_section: dict[str, list] = {}
    for p in (
        AssistantPassage.objects.filter(source="document", kind="amendment")
        .exclude(amends="")
        .order_by("-dated", "-position")
    ):
        if _base(p.amends) in sections and p.pk not in have:
            by_section.setdefault(_base(p.amends), []).append(p)
    newest = [rows[0] for rows in by_section.values()]
    rest = [p for rows in by_section.values() for p in rows[1:]]
    return passages + newest + rest[: max(0, 3 - len(newest))]


def _amendments_of(passage, sent: list) -> list:
    target = passage.amends if passage.kind == "amendment" else passage.section
    if not target:
        return []
    found = [
        p
        for p in sent
        if p.kind == "amendment"
        and p.amends
        and p is not passage
        and _base(p.amends) == _base(target)
        and (p.amends == _base(p.amends) or p.amends == target or "(" not in target)
        and (
            passage.kind != "amendment"
            or (p.dated or datetime.date.min) > (passage.dated or datetime.date.min)
        )
    ]
    return sorted(found, key=lambda p: p.dated or datetime.date.min, reverse=True)


# Bump when split_sections cuts documents differently, so every library is
# rebuilt once (2: Article headings end a piece, 2026-12-18).
# 3: passages kept word for word (D-ASSISTANT-CONTEXT); 4: sections 8.10 and up (D-ASSISTANT-COMMON)
SPLIT_VERSION = 5  # 5: PART and CHAPTER headings (D-ACORN-APPROVAL)


def amended_passages(register=None) -> list[dict]:
    """The amendments the owners passed and that are in effect, each
    section as it reads now (governance, D-AMEND-RECORD), scrubbed like any
    document passage."""
    from governance import services as governance

    out = []
    for p in governance.amendment_passages():
        out.append({**p, "text": scrub_passage(p["text"], register)})
    return out


def fingerprint(
    settings: list[dict] | None = None,
    register=None,
    helps: list[dict] | None = None,
    communities: list[dict] | None = None,
    amended: list[dict] | None = None,
) -> str:
    """Changes when a guide, a document, a setting or the register changes (the
    register is kept in it so the library is rebuilt when a person is renamed, Aikido
    2026-12-17, PR 211; passages are scrubbed with it on the way to the AI)."""
    from community import docread, guides, scantext

    h = hashlib.sha256(f"split:{SPLIT_VERSION}".encode())
    for slug in guides.SLUGS:
        guide = guides.get(slug)
        h.update(f"|{slug}:".encode() + (guide.body if guide else "").encode())
    for kind, document in documents():
        ok, _why = docread.readable(document)
        h.update(
            f"|{kind}:{document.pk}:{document.current_version_id}:{document.title}:"
            f"{document.dated_on}:{ok}:{scantext.marker(document)}".encode()
        )
    for p in settings if settings is not None else _setting_passages():
        h.update(f"|{p['label']}={p['text']}".encode())
    # The How it works pages read today's rules and the board's words (D-ASSISTANT-COMMON).
    for p in helps if helps is not None else _help_passages():
        h.update(f"|{p['label']}={p['text']}".encode())
    # The Community guide's filled topics and board answers (D-COMMUNITY-GUIDE).
    for p in communities if communities is not None else _community_passages():
        h.update(f"|{p['label']}={p['text']}".encode())
    # The amendments the owners passed, as they read now (D-AMEND-RECORD).
    for p in amended if amended is not None else amended_passages(register):
        h.update(f"|{p['label']}={p['text']}".encode())
    h.update(repr(register if register is not None else _register_words()).encode())
    return h.hexdigest()


def ensure_library(*, force: bool = False) -> None:
    """Rebuild the library when the guide or the documents changed."""
    from community.models import AssistantLibrary, AssistantPassage

    settings = _setting_passages()
    helps = _help_passages()
    communities = _community_passages()
    register = _register_words()
    amended = amended_passages(register)
    want = fingerprint(settings, register, helps, communities, amended)
    row = AssistantLibrary.objects.filter(pk=1).first()
    if row is not None and row.fingerprint == want and not force:
        return
    passages, unreadable = _guide_passages() + helps, 0
    for kind, document in documents():
        found = _document_passages(kind, document)
        if found is None:
            unreadable += 1
        else:
            passages.extend(found)
    passages.extend(communities)
    passages.extend(amended)
    passages.extend(settings)
    with transaction.atomic():
        row, _ = AssistantLibrary.objects.select_for_update().get_or_create(pk=1)
        AssistantPassage.objects.all().delete()
        AssistantPassage.objects.bulk_create(
            AssistantPassage(
                source=p["source"],
                kind=p["kind"],
                document=p.get("document"),
                title=p["title"][:200],
                label=p["label"][:200],
                url=p["url"][:300],
                text=p["text"],
                position=i,
                section=p.get("section", "")[:20],
                amends=p.get("amends", "")[:20],
                dated=p.get("dated"),
            )
            for i, p in enumerate(passages)
        )
        row.fingerprint, row.built_at = want, timezone.now()
        row.passages, row.unreadable = len(passages), unreadable
        row.save()
    log.info("assistant library built", extra={"passages": len(passages)})


# --- Finding passages -----------------------------------------------------------------------


# Everyday words and the words governing documents use for the same thing
# (owner 2026-12-17: synonyms before any vector search). Added to the search,
# never sent to the AI.
SYNONYMS = {
    "chicken": "poultry fowl livestock animal",
    "chickens": "poultry fowl livestock animal",
    "hens": "poultry fowl livestock animal",
    "goat": "livestock animal",
    "goats": "livestock animal",
    "horse": "livestock animal",
    "dog": "pet animal nuisance",
    "dogs": "pet animal nuisance",
    "cat": "pet animal",
    "cats": "pet animal",
    "boat": "vessel watercraft vehicle",
    "rv": "recreational vehicle camper trailer",
    "camper": "recreational vehicle trailer",
    "trailer": "vehicle",
    "car": "vehicle",
    "truck": "vehicle commercial",
    "parking": "vehicle park",
    "shed": "structure outbuilding accessory building",
    "garage": "structure building",
    "deck": "structure improvement",
    "patio": "structure improvement",
    "pool": "swimming structure",
    "hot": "spa",
    "fence": "fencing wall",
    "dues": "assessment assessments",
    "fees": "assessment assessments charge",
    "hoa": "association",
    "satellite": "antenna dish",
    "trash": "garbage refuse",
    "garbage": "refuse trash",
    "noise": "nuisance",
    "loud": "nuisance noise",
    "business": "commercial trade residential purpose",
    "sign": "signs signage",
    "flag": "flags display",
    "paint": "color exterior",
    "color": "exterior paint",
    "basketball": "recreational equipment",
    "playset": "play equipment recreational",
    "subdivide": "subdivided subdivision",
    "split": "subdivided subdivision",
    "vote": "votes voting",
    "board": "directors executive",
    # D-ASSISTANT-COMMON (owner 2026-12-18): owners' everyday words for the common questions
    # (community/tests/acorn_questions.yaml), each pointed at the words the documents, the
    # Help guide and the How it works pages use.
    "pets": "pet animal nuisance",
    "autopay": "auto pay automatic payments",
    "same": "equal allocated pro rata",
    "last": "duration continue perpetually terminated",
    "forever": "duration perpetually",
    "update": "change edit",
    "phone": "phones contact details",
    "barking": "nuisance annoyance noise",
    "barks": "nuisance annoyance noise",
    "smoke": "nuisance annoyance",
    "complain": "report problem nuisance violation",
    "complaint": "report problem nuisance violation",
    "neighbor": "nuisance neighborhood",
    "neighbour": "nuisance neighborhood",
    "fee": "assessment assessments charge",
    "late": "late fee grace interest charges",
    "grace": "late grace period",
    "afford": "payment plan late",
    "installments": "payment plan",
    "money": "budget assessments expenses",
    "spent": "budget expenses",
    "budget": "budget expenses reserve",
    "fine": "fines violation violations remedies",
    "fined": "fines violation violations remedies",
    "break": "violate violation violations remedies",
    "breaking": "violate violation violations remedies",
    "buy": "settlement grantees conveyance transfer",
    "buying": "settlement grantees conveyance transfer",
    "bought": "settlement grantees conveyance transfer",
    "buyer": "buyers selling transfer resale certificate",
    "buyers": "selling transfer resale certificate",
    "sell": "selling transfer resale certificate",
    "selling": "transfer resale certificate",
    "closing": "transfer resale certificate settlement",
    "contribution": "reserve settlement grantees",
    "daycare": "business commercial residential",
    "airbnb": "rental lease leasing tenant residential",
    "rent": "lease leasing tenant residential",
    "renting": "lease leasing tenant residential",
    "tenant": "tenants lease residential household",
    "spouse": "household member owners",
    "wife": "household member owners",
    "husband": "household member owners",
    "login": "sign invitation household member",
    "password": "sign forgot reset passkey authenticator",  # nosec B105 - search words
    "locked": "sign recovery",
    "notifications": "notices email text alerts reach",
    "alerts": "text notices reach",
    "tub": "spa pool structure improvement",
    "jacuzzi": "spa pool structure improvement",
    "solar": "panel panels energy exterior structure improvement approval",
    "tree": "trees landscaping planting outside change approval",
    "trees": "landscaping planting outside change approval",
    "lights": "lighting exterior outside change",
    "streetlight": "street lighting common facilities",
    "streetlights": "street lighting common facilities",
    "roads": "streets roadways common facilities",
    "plow": "streets roadways snow common facilities",
    "plows": "streets roadways snow common facilities",
    "snow": "streets roadways common facilities",
    "mailbox": "cluster mailboxes common facilities",
    "mailboxes": "cluster common facilities",
    "clubhouse": "common facilities",
    "amenities": "common facilities",
    "swale": "drainage stormwater surface waters easement",
    "flooding": "drainage stormwater surface waters",
    "floods": "drainage stormwater surface waters",
    "pond": "stormwater management facilities basin",
    "basin": "stormwater management facilities",
    "president": "board officers directors",
    "treasurer": "board officers directors",
    "secretary": "board officers directors",
    "contact": "ask board request reach",
    "email": "ask board request reach",
    "election": "elections vote voting board directors",
    "elections": "vote voting board directors",
    "minutes": "meeting minutes documents",
}


# Words that ask where a document is, not what it says.
ABOUT_A_DOCUMENT = frozenset(
    "read find see copy view get show look open download where".split()  # noqa: SIM905
)
# The How it works pages are long and say a little about many things: at most this many of
# them among the passages sent, so a document's own section is never crowded out.
MAX_HELP_PASSAGES = 2
MAX_NEAR = 2  # how-tos offered when the AI found no answer
STEPS_LINE = "Here's how."
# Over the steps for a "Can I ...?" question: never words that read as permission.
LEAVE_LINE = "This is where to start."
APPROVAL_LINE = "I can't tell you yes or no, but this is how to ask."
ASKS_APPROVAL = "start-a-home-change-request-arc"  # the how-to whose steps ask for approval
MANUAL_SAYS = "This one is best read in the manual's own words."
# In place of a sentence that allowed what the quoted rule forbids (#711).
DOCUMENT_SAYS = "This one is best read in the document's own words."
MANUAL_LINE = (
    "This is how the portal works. The governing documents come first, and the board can change "
    "who approves a step."
)
OTHERS_LINE = "That part of the portal's work is someone else's to do."


def terms(question: str) -> list[str]:
    """The words to search for: no stop words and no document names, then
    the documents' own words for everyday ones (SYNONYMS)."""
    text = question.lower()
    named = any(pattern.search(text) for pattern in NAMED.values())
    # "covenants" names the Declaration but is also what a question is about.
    kept = ["covenants"] if re.search(r"\bcovenants?\b", text) else []
    for pattern in NAMED.values():
        text = pattern.sub(" ", text)
    words = kept + [
        w for w in WORD.findall(text) if w not in STOP and len(w) > 1 and w != "removed"
    ]
    if named and set(words) - {"covenants"} <= ABOUT_A_DOCUMENT:
        # A question about a document itself ("Where can I read the bylaws?") finds where the
        # documents are (D-ASSISTANT-COMMON), never an empty search.
        words += ["governing", "documents"]
    known = learned()
    # A stop word with its own synonyms ("the same for every lot") still brings them.
    plain = [w for w in WORD.findall(text) if w in STOP and w in SYNONYMS]
    extra = [x for w in words + plain for x in (SYNONYMS.get(w) or known.get(w, "")).split()]
    return list(dict.fromkeys(words + extra))[:30]


def learned() -> dict[str, str]:
    """Words the assistant learned (D-ASSISTANT-SYNONYMS), not stopped."""
    from community.models import AssistantSynonym

    return dict(
        AssistantSynonym.objects.filter(stopped=False)
        .exclude(terms="")
        .values_list("word", "terms")
    )


# --- Learning synonyms (owner 2026-12-17: "auto populate the synonym list") ------------------

LEARN_MAX_WORDS = 25  # words sent in the one daily request
LEARN_MAX_TERMS = 6


def _library_words() -> set[str]:
    from community.models import AssistantPassage

    words: set[str] = set()
    for label, text in AssistantPassage.objects.values_list("label", "text").iterator():
        words.update(WORD.findall(f"{label} {text}".lower()))
    return words


_LIBRARY_CACHE: dict = {}
# Capitalised words kept although the library doesn't use them: the portal's own
# names and the person's "I".
KEEP_CAPITALISED = frozenset(
    {"i", "acorn", "hoa", "arc"}
    # Release review BUG-005: calendar words are never names.
    | {
        "january", "february", "march", "april", "may", "june", "july", "august",
        "september", "october", "november", "december", "monday", "tuesday", "wednesday",
        "thursday", "friday", "saturday", "sunday", "christmas", "thanksgiving", "easter",
        "halloween", "pennsylvania",
    }
)  # fmt: skip


def _library_words_cached() -> set[str]:
    """``_library_words`` for the library as it stands, read once per rebuild."""
    from django.db.models import Count, Max

    from community.models import AssistantPassage

    key = tuple(AssistantPassage.objects.aggregate(n=Count("pk"), top=Max("pk")).values())
    if _LIBRARY_CACHE.get("key") != key:
        _LIBRARY_CACHE.clear()
        _LIBRARY_CACHE.update(key=key, words=_library_words())
    return _LIBRARY_CACHE["words"]


_TOKEN = re.compile(r"^([^A-Za-z]*)([A-Za-z][A-Za-z'\u2019-]*)(.*)$", re.S)
# The full stop after these ends no sentence: the next word is a name (#711).
_TITLE = re.compile(r"^\W*(?:dr|mr|mrs|ms|prof|rev)\.$", re.I)


def scrub_unknown_names(text: str) -> str:
    """The question as it goes to the AI and into What people asked: a word
    written with a capital inside a sentence that the library never uses is
    taken for a name the register doesn't hold (a tenant, a guest, a
    contractor) and removed (whole-codebase review 2026-12-18; the rule
    ``learn_synonyms`` already uses). Searching the library still uses the
    whole question, so no search word is lost; the first word of a sentence
    and the portal's own names stay."""
    if not text:
        return text
    library = _library_words_cached()  # none before it is first built: every such word goes (#574)
    out = []
    start = True
    for tok in re.split(r"(\s+)", text):
        if not tok or tok.isspace():
            out.append(tok)
            continue
        title = _TITLE.match(tok)
        m = _TOKEN.match(tok)
        if m and not start:
            word = re.sub(r"['\u2019]s$", "", m.group(2))
            low = word.lower()
            if (
                word[:1].isupper()
                and not word.isupper()
                and low not in library
                and low not in howtos.own_words()
                and low not in STOP
                and low not in KEEP_CAPITALISED
                # 0.138.0 review BUG-03: a product or brand word the owners' list knows
                # (Airbnb, Jacuzzi) is what was asked about, not a name. Only the fixed
                # list: a learned word came from someone's question.
                and low not in SYNONYMS
            ):
                tok = m.group(1) + REMOVED + m.group(3)
        start = bool(re.search(r"[.!?:;]['\")\u201d]*$", tok)) and not title
        out.append(tok)
    return "".join(out)


def learn_synonyms(now=None) -> int:
    """Daily: the words of yesterday's and today's unanswered or "not
    helpful" questions that the library doesn't use and that no synonym
    covers go to the AI in ONE request (single words, never a question);
    only suggested words found in the library are kept. Skipped when the AI
    can't be used or nothing is new. Returns the words learned."""
    from community.models import AssistantQuestion, AssistantSynonym
    from core import ai, ai_usage, features

    now = now or timezone.now()
    # Nothing goes to the AI while the board has the assistant switched off
    # (release review BUG-001).
    if not features.enabled(FEATURE) or not ai_usage.usable(now):
        return 0
    asked = AssistantQuestion.objects.filter(asked_at__gte=now - datetime.timedelta(days=2)).filter(
        Q(outcome=AssistantQuestion.Outcome.NOT_FOUND) | Q(helpful=False)
    )
    library = _library_words()
    if not library:
        return 0
    seen = set(SYNONYMS) | set(AssistantSynonym.objects.values_list("word", flat=True))
    streets, _names, people = _register_words()
    private = {w.lower() for w in [*people, *streets]}
    # A word only one kept question uses is likelier a name or a detail of
    # one household than an everyday word: never sent (Aikido PR 213).
    # Only questions still inside ``assistant.keep_days`` count: a row past
    # its keeping time that the daily purge hasn't removed yet never helps a
    # word qualify (Aikido PR 213, queued for the catch-up).
    from community.rules import rule

    keep = int(rule("assistant.keep_days") or 0)
    kept = AssistantQuestion.objects.filter(asked_at__gte=now - datetime.timedelta(days=keep))
    common: dict[str, int] = {}
    for text in kept.values_list("text", flat=True):
        for w in set(WORD.findall(text.lower())):
            common[w] = common.get(w, 0) + 1
    new: list[str] = []
    for text in asked.values_list("text", flat=True):
        # A word written with a capital anywhere in the question may be a
        # name the register doesn't hold (a tenant, a guest, a contractor):
        # never sent (release review EXP-001).
        named = {w.lower() for w in re.findall(r"[A-Za-z0-9]+", text) if w[:1].isupper()}
        for w in WORD.findall(text.lower()):
            if (
                w in named
                or common.get(w, 0) < 2
                or len(w) < 3
                or len(w) > 40
                or not w.isalpha()
                or w in STOP
                or w in library
                or w in seen
                or w in private
                or w == "removed"
            ):
                continue
            seen.add(w)
            new.append(w)
    new = new[:LEARN_MAX_WORDS]
    if not new:
        return 0
    try:
        suggested = ai.suggest_synonyms(new)
    except ai.AIError:
        log.info("assistant synonyms not learned: AI call failed")
        return 0
    by_word = {}
    for item in suggested:
        if isinstance(item, dict) and str(item.get("word", "")).lower() in new:
            by_word[str(item["word"]).lower()] = item.get("terms") or []
    made = 0
    for w in new:
        keep = []
        for t in by_word.get(w, []):
            t = str(t).lower().strip()
            if t in library and t != w and t not in keep:
                keep.append(t)
        keep = keep[:LEARN_MAX_TERMS]
        AssistantSynonym.objects.get_or_create(
            word=w, defaults={"terms": " ".join(keep), "learned_on": timezone.localdate(now)}
        )
        made += bool(keep)
    log.info("assistant synonyms learned", extra={"asked": len(new), "learned": made})
    return made


def allowed(user, request=None) -> dict:
    """What this person's answers may come from (release B): the Help guides
    they may open (only the owners' guide in a board member's homeowner
    view), every adopted document, and the settings in the board view of the
    board and the manager."""
    from community import guides

    board_view = assistant_mine.board_side(user, request)
    slugs = [
        s
        for s in guides.SLUGS
        if policy.can(user, f"guide.{s}") and (board_view or s == GUIDE_SLUG)
    ]
    settings = board_view and (policy.can(user, "guide.board") or policy.can(user, "guide.manager"))
    approvals = settings and policy.can(user, "approval_rules.view")
    # The How it works pages this person may open on Help (D-ASSISTANT-COMMON).
    from community import help as helpdocs

    pages = []
    if helpdocs.enabled(request):
        pages = [t.slug for t in helpdocs.topics_for(user, request)]
    return {
        "guides": slugs,
        "settings": settings,
        "approvals": approvals,
        "help": pages,
        # Step-by-step how-tos, each by its own permission and switch (D-ASSISTANT-HOWTO).
        "howtos": howtos.keys_for(user, request, board_view=board_view),
        # The manuals' sections, a board member's only (D-ASSISTANT-MANUALS).
        "manuals": manuals.sections_for(user, board_view=board_view),
    }


def guides_to_pick_from(user, scope: dict, request=None) -> list[howtos.HowTo]:
    """The how-tos whose titles the AI may pick from (D-ASSISTANT-PICK). Everyone: those they may
    use. A board or staff member also gets the titles of tasks someone else does, or that they do
    in Board Mode: the answer names those and who does them, never their steps."""
    keys = set(scope["howtos"])
    if howtos.has_two_sides(user):
        keys |= set(howtos.keys_for(user, request, board_view=True))
    if scope["settings"]:
        keys |= {h.key for h in howtos.all_howtos() if howtos.in_use(h, request)}
    return [h for h in howtos.all_howtos() if h.key in keys]


def closest(question: str, choices: list[howtos.HowTo], scope: dict) -> list[howtos.HowTo]:
    """The fallback's guess: the steps this person may take where they are, and what fits best of
    all when that is done elsewhere."""
    mine = [h for h in choices if h.key in scope["howtos"]]
    # The nearest is offered only to someone who asks how, when nothing fits well anywhere.
    near = howtos.asks_how(question) and not search_howtos(question, choices, near=False)
    here = search_howtos(question, mine, near=near)
    everywhere = search_howtos(question, choices, near=near)
    return list(dict.fromkeys([*here, *everywhere[: 1 if here else None]]))


def search_howtos(
    question: str, among: list[howtos.HowTo], *, near: bool = True
) -> list[howtos.HowTo]:
    """The fallback when the AI can't be asked or picks nothing: the how-tos whose words fit the
    question well, each task in it looked up on its own ("add a vendor and pay their invoice").
    When none does, the best one that shares two of its words, unless ``near`` is off."""
    keys = [h.key for h in among]

    def found(text: str) -> list[howtos.Found]:
        # Every word typed, "bylaws" and "rule" too: ``terms`` leaves out what names a document.
        text = howtos.LOG_OUT.sub(
            "sign out", howtos.LOG_IN.sub("sign in", text)
        )  # "log" alone is to record something
        plain = [w for w in WORD.findall(text.lower()) if w not in STOP and w != "removed"]
        extra = [w for w in terms(text) if w not in plain]
        return howtos.search(plain, keys, extra=extra, limit=howtos.MAX_SEARCHED)

    whole, parts = found(question), [found(p) for p in howtos.split_question(question)]
    tasks = list(dict.fromkeys(good[0] for p in parts if (good := [f.howto for f in p if f.good])))
    if len(tasks) >= 2:
        return tasks
    fits = [f.howto for f in whole if f.good] or tasks
    if not fits and near:
        fits = [f.howto for text in (whole, *parts) for f in text if f.close][:1]
    return fits[:MAX_NEAR]


@dataclass
class Shown:
    """Picked how-tos, as this person is shown them."""

    howtos: list[howtos.HowTo] = field(default_factory=list)  # their steps, in working order
    others: list[tuple[str, str]] = field(default_factory=list)  # (task, who does it)
    board_mode: bool = False  # all of it is this person's own, in Board Mode (``others`` names it)


def shown_to(user, picked: list[howtos.HowTo], scope: dict, request=None) -> Shown:
    """What to show for the how-tos picked: the steps of those the person may take here, and by
    name only the parts they can't, those between two shown ones included."""
    mine_keys, wanted = set(scope["howtos"]), []
    for h in picked[: howtos.MAX_PICKED]:
        # A whole job that isn't theirs to do: its parts, when some of them are.
        parts = h.key not in mine_keys and mine_keys & set(h.covers)
        wanted += [howtos.get(k) for k in h.covers] if parts else [h]
    ordered = howtos.in_order([h for h in dict.fromkeys(wanted) if howtos.in_use(h, request)])
    mine = [h for h in ordered if h.key in scope["howtos"]]
    rest = [h for h in ordered if h not in mine]
    if mine and (howtos.has_two_sides(user) or scope["settings"]):
        rest += [
            h
            for h in howtos.between(mine)
            if h.key not in scope["howtos"] and h not in rest and howtos.in_use(h, request)
        ]
    others = [(h.title, howtos.done_by(h, user, request)) for h in rest]
    here = bool(mine) or not rest or not all(howtos.open_to(h, user, request) for h in rest)
    return Shown(mine[: howtos.MAX_PICKED], others, board_mode=not here)


def find(question: str, limit: int = MAX_PASSAGES, *, scope: dict | None = None) -> list:
    """The best passages for the question, across every document and the
    guide (Postgres full-text search, English stemming, any word)."""
    from django.contrib.postgres.search import SearchQuery, SearchRank, SearchVector

    from community.models import AssistantPassage

    words = terms(question)
    if not words:
        return []
    query = SearchQuery(" | ".join(words), search_type="raw", config="english")
    vector = SearchVector("label", weight="A", config="english") + SearchVector(
        "text", weight="B", config="english"
    )
    scope = scope or {"guides": [GUIDE_SLUG], "settings": False}
    where = Q(source="document") | Q(source="guide", kind__in=scope["guides"])
    if scope.get("help"):
        where |= Q(source="help", kind__in=scope["help"])
    where |= Q(source="community")  # the Community guide: everyday facts, for everyone
    if scope["settings"]:
        setting = Q(source="setting")
        if not scope.get("approvals"):
            setting &= ~Q(kind="approval")  # the Approval rules page's readers only
        where |= setting
    ranked = (
        AssistantPassage.objects.filter(where)
        .annotate(rank=SearchRank(vector, query))
        .filter(rank__gt=0.01)
        .order_by("-rank", "position")[: limit * 3]
    )
    out, helps = [], 0
    for p in ranked:
        if p.source == "help":
            if helps >= MAX_HELP_PASSAGES:
                continue
            helps += 1
        out.append(p)
        if len(out) >= limit:
            break
    return out


# --- Answers --------------------------------------------------------------------------------


@dataclass
class Quote:
    label: str
    text: str
    url: str
    cut: bool = False
    source: str = "document"  # document, guide, help, community, setting or manual
    read_once: bool = False  # from a scan nobody compared (#711)

    @property
    def given(self) -> bool:
        """The board's own answer to a question ("Exact answer"): it is the answer, so it shows.
        Any other text is a source: named and linked, its words folded (D-ASSISTANT-SOURCES)."""
        return self.source == "community" and "#g-qa-" in self.url


@dataclass
class Steps:
    """A how-to as the answer shows it: its own words, never the AI's (D-ASSISTANT-HOWTO)."""

    title: str
    text: str
    body: str  # the text with its [[button names]]
    where: str  # "Board Mode": shown to a login with both sides
    button: tuple[str, str]  # (label, url)

    @property
    def blocks(self) -> list[tuple[str, list[str]]]:
        return [
            (kind, [howtos.marked(line) for line in lines])
            for kind, lines in howtos.split(self.body)
        ]


@dataclass
class Answer:
    outcome: str  # answered, not_found, failed, about_me (Acorn's own look), playful (daft)
    summary: str = ""
    quotes: list[Quote] = field(default_factory=list)
    note: str = ""  # the named document is silent
    next_step: tuple[str, str] | None = None  # (label, url)
    question_id: int | None = None  # to rate it
    kept_id: int | None = None  # its row in What people asked, also where nothing is rated
    mine: object = None  # community.assistant_mine.Mine: filled by the portal
    off_topic: bool = False  # nothing in the library or the person's records came close
    serious: bool = False  # about money owed, fines or legal matters: no playful line
    # Answers fit the question (D-ASSISTANT-CONTEXT, owner 2026-12-18): a question about the
    # person's own records leads with ``mine`` and folds the documents; a general question
    # leads with the documents, then what the budget sets and a folded follow-on.
    budget: object = None  # assistant_mine.Mine: what the adopted budget sets
    follow: object = None  # assistant_mine.Mine: the person's own records, folded
    follow_label: str = ""
    cant_see: bool = False  # about their own records, but nothing the portal can show
    # D-ASSISTANT-QUICK: answered by the portal alone, so the documents are offered on demand;
    # ``documents_asked`` is that second ask, whose documents show unfolded.
    quick: bool = False
    documents_asked: bool = False
    # D-ACORN-APPROVAL: the helper's own line over an answer that needs someone's approval
    # ("I love purple, but it's not for me to decide!"). Chosen by the portal, never the AI.
    lead: str = ""
    # D-ACORN-GUIDANCE: the summary rests (in part) on the board's guidance for Acorn, which is
    # never quoted; the answer says it comes from the board.
    guided: bool = False
    # The whole texts the summary was made from (passages and guidance), never shown: a text
    # message checks that none of them is about another home (D-SMS-HELPER).
    rests_on: list[str] = field(default_factory=list)
    # D-ASSISTANT-HOWTO: the steps the answer rests on, the best one first (open, the rest fold);
    # ``board_mode``: a board member in the homeowner view asked for something done in Board Mode.
    steps: list[Steps] = field(default_factory=list)
    board_mode: str = ""  # that side's name ("Board Mode")
    # No answer, but how-tos that fit the question well: offered as the closest, not as the answer
    # (owner's question 2026-12-23), and still counted as unanswered.
    near: list[Steps] = field(default_factory=list)
    # Several tasks: ``steps`` are its parts, in working order (else other ways to do it), and
    # ``others`` the parts someone else does, as (task, "a board member does this").
    in_parts: bool = False
    others: list[tuple[str, str]] = field(default_factory=list)

    @property
    def given(self) -> list[Quote]:
        """The board's exact answers, shown in full."""
        return [q for q in self.quotes if q.given]

    @property
    def folded(self) -> list[Quote]:
        """The passages whose words stay behind "Read the exact words"."""
        return [q for q in self.quotes if not q.given]

    @property
    def sources(self) -> list[Quote]:
        """What the answer rests on, each place named once; one from a scan nobody compared
        says so if any of its pieces does."""
        found: dict[tuple[str, str], Quote] = {}
        for q in self.folded:
            seen = found.get((q.label, q.url))
            if seen is None or (q.read_once and not seen.read_once):
                found[(q.label, q.url)] = q
        return list(found.values())

    @property
    def more_label(self) -> str:
        if self.steps:
            return "See the steps"
        if self.others:
            return "See who does it"
        if any(q.source == "document" for q in self.quotes):
            return "See more from the governing documents"
        if any(q.label.startswith(FAQ_LABEL) for q in self.quotes):
            return "See more from the FAQ"
        if any(q.source == "community" for q in self.quotes):
            return "See more from the Community guide"
        if self.guided and not self.quotes:
            return "See more from what the board has told me"
        if any(q.source == "manual" for q in self.quotes):
            return "See more from the manuals"
        return "See more from the Help guide"


# Questions about money owed, fines or legal matters get a plain sentence when
# Acorn can't answer, never a playful line (owner 2026-12-18; 0.131.0 review BUG-002).
SERIOUS = re.compile(
    r"\b(owe[ds]?|owing|debt|balance|late|fees?|fines?|fined|penalt\w*|liens?|interest|"
    r"collections?|attorney|lawyer|legal|law|lawsuit|sue[ds]?|court|foreclos\w*|"
    r"delinquen\w*|violations?|hearing|appeal)\b",
    re.I,
)


# A question about living here that the library happens not to cover ("Can I have chickens?"
# when the documents say nothing about animals) is "the rulebook is quiet", with Send to the
# board, never "that's beyond my branch" (D-ASSISTANT-COMMON, owner 2026-12-18).
ON_TOPIC = re.compile(
    r"\b(can (?:i|we)|may (?:i|we)|am i allowed|are (?:we|owners|residents) allowed|allowed|"
    r"permitted|rules?|hoa|association|board|neighbou?rs?|home|house|yard|lot|property|"
    r"driveway|garage|pets?|dogs?|cats?|chickens?|animals?|trees?|lawn|grass|trash|"
    r"garbage|recycling|parking|street|road|pond|community|owners?|dues|fees?|"
    r"assessments?)\b",
    re.I,
)


def on_topic(question: str) -> bool:
    return bool(ON_TOPIC.search(question or ""))


def serious(question: str) -> bool:
    return bool(SERIOUS.search(question or ""))


def _audience(user) -> str:
    """Resident or board and staff: never a kind with one person in it."""
    if policy.can(user, "guide.board") or policy.can(user, "guide.manager"):
        return "staff"
    return "resident"


def _sentences(text: str, n: int = 2) -> str:
    parts = re.split(r"(?<=[.!?])\s+", " ".join((text or "").split()))
    return " ".join(parts[:n]).strip()[:400]


# Acorn speaks American English (owner 2026-12-18: "Acorn is using British English, he needs to be
# American - neighbors not neighbours"). The AI is told so; this puts right the common British
# spellings that still slip into its summary. Never applied to quotes, which stay word for word.
US_SPELLING = {
    "neighbour": "neighbor",
    "colour": "color",
    "favour": "favor",
    "honour": "honor",
    "behaviour": "behavior",
    "labour": "labor",
    "harbour": "harbor",
    "rumour": "rumor",
    "centre": "center",
    "metre": "meter",
    "licence": "license",
    "cheque": "check",
    "organis": "organiz",
    "recognis": "recogniz",
    "realis": "realiz",
    "apologis": "apologiz",
    "authoris": "authoriz",
    "prioritis": "prioritiz",
    "summaris": "summariz",
    "minimis": "minimiz",
    "finalis": "finaliz",
    "fulfil": "fulfill",
    "enrol": "enroll",
    "travelled": "traveled",
    "cancelled": "canceled",
    "cancelling": "canceling",
    "judgement": "judgment",
    "programme": "program",
    "defence": "defense",
    "offence": "offense",
    "grey": "gray",
}
_ISE = (
    "organis",
    "recognis",
    "realis",
    "apologis",
    "authoris",
    "prioritis",
    "summaris",
    "minimis",
    "finalis",
)
_SUFFIX = {
    **dict.fromkeys(_ISE, r"(?:e|ed|es|ing|ation|ations)"),
    "fulfil": r"(?:s|ment)?",
    "enrol": r"(?:s|ment|ments)?",
}
_UK = re.compile(
    r"\b(?:"
    + "|".join(
        rf"(?P<w{i}>{word}){_SUFFIX.get(word, r'(?:s|ed|ing|hood|hoods|ly|ful|ish)?')}\b"
        for i, word in enumerate(US_SPELLING)
    )
    + ")",
    re.I,
)


def american(text: str) -> str:
    """``text`` with common British spellings in their American form, keeping capitals."""

    def one(match: re.Match) -> str:
        name = next(k for k, v in match.groupdict().items() if v)
        found = match.group(name)
        us = US_SPELLING[found.lower()]
        if found.isupper():
            us = us.upper()
        elif found[0].isupper():
            us = us[0].upper() + us[1:]
        return us + match.group(0)[len(found) :]

    return _UK.sub(one, text or "")


def _stem(word: str) -> str:
    return word[:5]


NEGATION = re.compile(
    r"\b(not|no|never|nor|cannot|can't|won't|isn't|aren't|prohibited|forbidden)\b", re.I
)


# D-ACORN-APPROVAL (owner 2026-12-19: "I'd prefer it didn't say yes because people see that and
# will think it's permission and miss the rest of the reply"): an answer that rests on someone's
# approval never opens with yes or no, whatever the AI wrote.
APPROVAL = re.compile(r"\b(approv\w*|permission|consent|permit)\b", re.I)
ASKS_LEAVE = re.compile(
    r"^\s*(?:can|may|could|am|are|is|do|does|would|should|will)\s+(?:i|we|my|our|it|they|you)\b"
    r"|\b(?:allowed|okay|ok|permitted)\b",
    re.I,
)
# A yes or no said as a reply: followed by punctuation or by "you", "it" or "not", never "No
# approval is needed" (stand-in SIR-001: that "No" belongs to the sentence).
YES_NO = re.compile(
    r"^\s*(?:yes|no|yep|nope|sure|absolutely|of\s+course)"
    r"(?:\s*[,.!:;-]|(?=\s+(?:you|it|they|not)\b))\s*",
    re.I,
)
# At most four words between "you can" and its condition (SIR-002: a lazy match ran past a
# "without approval" clause to a later "if you get").
_GAP = r"(?:\s+[\w']+){0,4}?"
_YOU_CAN_IF = re.compile(
    r"^(?:you\s+(?:can|may|could|are\s+allowed\s+to|'re\s+allowed\s+to)\b(?!\s+(?:not|never)\b)"
    + _GAP
    + r",?\s*)?"
    r"(?:as\s+long\s+as|so\s+long\s+as|provided(?:\s+that)?|providing|if|once|but\s+only\s+"
    r"(?:if|after|once))\s+you\s+(?:first\s+)?(?:get|obtain|receive|have|secure)\s+",
    re.I,
)
_PROHIBITION = re.compile(
    r"^(?:you\s+(?:can't|cannot|can\s+not|may\s+not|mustn't|must\s+not|are\s+not|aren't|"
    r"should\s+not|shouldn't|(?:(?:can|may|could)\s+)?never)|no\s+one|nobody|never|not)\b",
    re.I,
)
_NOT_WITHOUT = re.compile(
    r"^(?:you\s+(?:can't|cannot|can\s+not|may\s+not|mustn't|must\s+not)\b" + _GAP + r"|not)\s+"
    r"without\s+(?:first\s+)?(?:getting\s+|obtaining\s+|receiving\s+)?",
    re.I,
)


_BARE_YOU_CAN = re.compile(r"^you\s+(?:can|may)\s*[.!]\s*", re.I)
_PERMISSIVE_START = re.compile(
    r"^(?:you\s+(?:can|may|could|are\s+allowed)|if|with|provided|providing|once|as\s+long)\b",
    re.I,
)
# An outright no: nobody's approval will change it (SIR-504), so no "not my call" lead.
_REFUSED = re.compile(
    r"\bnot\s+an?\s+approved\b|\b(?:will|would)\s+not\s+(?:be\s+)?approv|\bwon't\s+approv"
    r"|\bnever\s+(?:be\s+)?approv|\b(?:is|are)\s+not\s+allowed\b|\bprohibited\b",
    re.I,
)
_UNLESS = re.compile(r"\b(?:without|unless|until|before|first)\b", re.I)
# An answer that says approval is NOT needed (SIR-003): no "not my call" lead over it.
_NO_APPROVAL = re.compile(
    r"\b(?:no|don't|doesn't|do\s+not|does\s+not|isn't|aren't|won't|will\s+not|never|without)"
    r"\s+(?:[\w']+\s+){0,4}?"
    r"(?:approv\w*|permission|consent|permit)\b"
    r"|\b(?:approv\w*|permission|consent|permit)\s+(?:is|are)\s+not\s+(?:needed|required)",
    re.I,
)
_FORBIDS = re.compile(
    r"\b(?:can't|cannot|can\s+not|may\s+not|must\s+not|mustn't|never)\b"
    r"|\bno(?:body|\s+one)\s+(?:may|can|is\s+allowed)\b",
    re.I,
)


def needs_approval(summary: str) -> bool:
    return bool(APPROVAL.search(summary or ""))


def refused(summary: str) -> bool:
    """True when the answer is a flat no ("purple is not an approved color", "you can't ...")
    with no approval that would change it."""
    text = summary or ""
    if _REFUSED.search(text):
        return True
    return bool(_FORBIDS.search(text)) and not _UNLESS.search(text)


def says_none_needed(summary: str) -> bool:
    """True when the answer says no approval is needed ("You don't need approval to..."); a
    "can't ... without approval" still needs one."""
    m = _NO_APPROVAL.search(summary or "")
    if not m:
        return False
    if re.search(r"\bnot\s+without\b", summary, re.I):
        return False  # "Not without approval": one is needed
    found = m.group(0).lower()
    if "without" in found and not found.startswith("without"):
        return False  # "never start without approval": one is needed
    return not (found.startswith("without") and _FORBIDS.search(summary))


def without_yes_or_no(summary: str) -> str:
    """The summary with any opening yes or no taken off, when it rests on an approval:
    "Yes, you can, as long as you get approval from the Committee..." becomes "You need
    approval from the Committee...". Anything else is left as written."""
    if not needs_approval(summary) or not YES_NO.match(summary or ""):
        return summary
    rest = YES_NO.sub("", summary, count=1)
    if says_none_needed(rest):
        # "You can repaint in the same color without approval": true as it stands.
        return rest[:1].upper() + rest[1:]
    if _PROHIBITION.match(rest) and not _NOT_WITHOUT.match(rest):
        # "No, you may not build, even with township approval": a refusal stays
        # a refusal; only the opening "No" goes (catch-up #329 BUG-002, #331).
        return rest[:1].upper() + rest[1:]
    for pattern in (_YOU_CAN_IF, _NOT_WITHOUT):
        m = pattern.match(rest)
        if m:
            return "You need " + rest[m.end() :]
    # Anything else still must not read as permission (stand-in SIR-503): a bare "You can." is
    # dropped, a leading "But" goes, and a leftover "you can"/"if"/"with" clause follows a plain
    # "You need approval first."
    rest = _BARE_YOU_CAN.sub("", rest, count=1)
    rest = re.sub(r"^but\s+", "", rest, flags=re.I)
    if _PERMISSIVE_START.match(rest):
        return "You need approval first: " + rest[:1].lower() + rest[1:]
    return rest[:1].upper() + rest[1:]


_THOUSANDS = re.compile(r"(?<=\d),(?=\d{3}(?!\d))")
_ALLOWS = re.compile(r"\b(may|can|could|allowed|permitted|okay|ok)\b", re.I)
# A summary that keeps the rule's condition says no more than the rule does.
_KEEPS = re.compile(
    r"\b(only|unless|until|except|need|needs|must|required?|requires|approv\w*)\b", re.I
)
# Nor one with a limit, unless the rule forbids just what is inside that limit.
_LIMIT = re.compile(r"\b(up to|at most|maximum|no more|less than|under \d|if|within \d)", re.I)
_EXCEPTION = re.compile(r"\b(unless|until|except|only)\b", re.I)
_APPROVAL = re.compile(r"\bapprov\w*", re.I)
# "Even with board approval, sheds may not ...": the rule shuts out just that way around it.
_EVEN_WITH = re.compile(
    r"\b(?:even|regardless|irrespective|whether or not)\b(?:(?!\bwithout\b)[^.,;\n])*", re.I
)
_NEVER_APPROVED = re.compile(r"(?:\b(?:not|never|cannot)|n['\u2019]t)\s+(?:be\s+)?approv", re.I)
_WITHOUT = re.compile(r"\bwithout\b[^.,;]*", re.I)
_NOT_NEEDED = re.compile(
    r"\b(?:not|never)\s+(?:be\s+)?(?:required|needed|necessary)\b|"
    r"\b(?:not|never)\s+(?:need|require)\b|\b(?:needs?|requires?)\s+no\b|"
    r"\bno\s+(?:\w+\s+){1,5}(?:is|are)\s+(?:needed|required|necessary)\b",
    re.I,
)


def _clauses(text: str) -> list[str]:
    parts = re.split(r"(?<=[.!?;])\s+|,\s+(?=(?:but|and no|however)\b)", text or "")
    return [s for s in parts if s.strip()]


def _content(text: str) -> set[str]:
    """The words that carry the meaning, and the figures."""
    text = _THOUSANDS.sub("", text.lower())
    return {_stem(w) for w in WORD.findall(text) if w not in STOP} | set(
        re.findall(r"\d+(?:\.\d+)*", text)
    )


def _approval_helps(said: str, source: str) -> bool:
    """Whether the documents speak of an approval for the same thing: not one for something
    else, one that is refused, or one that changes nothing ("even with approval")."""

    def about(text: str) -> set[str]:
        return {_stem(w) for w in WORD.findall(text.lower()) if w not in _NO_SUBJECT}

    return any(
        _APPROVAL.search(_EVEN_WITH.sub(" ", clause))
        and not _NEVER_APPROVED.search(clause)
        and about(clause) & about(said)
        for clause in _clauses(source)
    )


def _keeps_the_limit(said: str, rule: str, source: str) -> bool:
    """Whether a sentence that allows something keeps the condition or limit of the rule
    closest to it. "Without approval" is no condition: it widens what is allowed."""
    if _KEEPS.search(_WITHOUT.sub(" ", said)):
        # "... with approval" only where the documents speak of an approval that helps.
        return not _APPROVAL.search(said) or _approval_helps(said, source)
    if _WITHOUT.search(said):
        return bool(_NOT_NEEDED.search(rule))
    limit = _LIMIT.search(said)
    if not limit:
        return False
    # What the rule lets through ("... unless they are less than 2 feet wide"), or the figure
    # it stops at ("not taller than 16 feet"): the sentence must name the same.
    named = _content(said[limit.start() :])
    let_through = _EXCEPTION.search(rule)
    if let_through:
        return bool(named & _content(rule[let_through.end() :]))
    figures = {w for w in named if w[0].isdigit()}
    same_words = re.search(rf"\b{re.escape(limit.group(1))}", rule, re.I)
    return not same_words and bool(figures & _content(rule))


# The standing of the asker's own request, said as a fact: "your plans are approved", "the
# committee denied your request" (D-ACORN-OWN-STANDING). A document never knows it, and
# words lifted from a rule about approvals pass the support check. A condition ("until your
# plans are approved", "your plans must be approved") says nothing about where they stand.
_DECIDED = r"(?:pre-?)?(?:approved|denied|granted|rejected|declined|disapproved|accepted)"
_OWN_STANDING = re.compile(
    r"\b(?:you|your)\b(?:(?!\b(?:must|should|shall|needs?|to be)\b)[^.;:!?]){0,80}?"
    r"\b(?:is|are|was|were|has|have|had|got|gets?|been|being|['\u2019](?:s|re|ve))\s+"
    r"(?:(?!to\b)\w+\s+){0,3}?" + _DECIDED + r"\b"
    # "approved your plans", "approved the plans you sent", "denied the request for your shed"
    r"|\b"
    + _DECIDED
    + r"\s+(?:of\s+)?(?:(?:the|a|an|this|that)\s+(?:\w+\s+){1,4}?)?(?:you|your)\b",
    re.I,
)
# A condition before the words ("once your plans are approved") or after them ("is approved
# only if ...") makes it a rule, not a statement.
_STANDING_IF = re.compile(
    r"\b(?:if|until|unless|whether|without|must|needs?|required?)\b"
    # These only without a comma after them: "After review, your plans are approved" says
    # where they stand, "after your plans are approved" doesn't.
    r"|\b(?:once|when|whenever|after|before)\b[^,]*$",
    re.I,
)
_STANDING_ONLY_IF = re.compile(r"\b(?:if|unless|until|once|only when|only after)\b", re.I)


def _states_own_standing(summary: str) -> bool:
    """Whether a sentence of the summary states that the asker's own matter was approved or
    turned down."""
    for sentence in re.split(r"(?<=[.;!?])\s+|\n", summary or ""):
        said = _OWN_STANDING.search(sentence)
        if (
            said is not None
            and not _STANDING_IF.search(sentence[: said.end()])
            and not _STANDING_ONLY_IF.search(sentence[said.end() :])
        ):
            return True
    return False


def _allows_what_is_forbidden(summary: str, passages: list) -> bool:
    """Whether a sentence of the summary says something is allowed, without a limit or a
    condition, while the sentence of the passages closest to it has a "not" (#711)."""
    source = "\n".join(p.text for p in passages)
    lines = [
        ({_stem(w) for w in WORD.findall(s.lower()) if w not in STOP}, s)
        for p in passages
        for s in _clauses(p.text)
    ]
    for said in _clauses(summary):
        if not _ALLOWS.search(said) or NEGATION.search(said):
            continue
        words = {_stem(w) for w in WORD.findall(said.lower()) if w not in STOP}
        nearest = max(lines, key=lambda line: len(words & line[0]), default=None)
        if not nearest or not words & nearest[0] or not NEGATION.search(nearest[1]):
            continue
        if not _keeps_the_limit(said, nearest[1], source):
            return True
    return False


def supported(summary: str, passages: list, question: str = "") -> bool:
    """The support check, from the cited passages alone (never the question):
    every number in the summary is in them, most of its words are, a
    summary that says "not" rests on a passage that does, and one that says
    something is allowed never rests on a sentence that forbids it."""
    source = " ".join(p.text for p in passages).lower()
    # Whole numbers only: "$20" isn't in "$200", nor "5 days" in "15 days" (#711).
    figures = _THOUSANDS.sub("", source)
    # A section number ("4.2.1") is one number.
    for number in re.findall(r"\d+(?:\.\d+)*", _THOUSANDS.sub("", summary)):
        if not re.search(rf"(?<![\d.]){re.escape(number)}(?:\.0+)?(?!\d|\.\d)", figures):
            return False
    if _allows_what_is_forbidden(summary, passages):
        return False
    if NEGATION.search(summary) and not NEGATION.search(source):
        return False
    words = [w for w in WORD.findall(summary.lower()) if w not in STOP and len(w) > 2]
    if not words:
        return False
    known = {_stem(w) for w in WORD.findall(source)}
    hits = sum(1 for w in words if _stem(w) in known)
    return hits * 100 >= len(words) * 60


def _whole_sections(passages: list) -> list[str]:
    """The passages with their titles and the rest of their sections: "Lots 7 and 9 are subject
    to the following" stands above the lettered item that was cited (D-SMS-HELPER)."""
    from community.models import AssistantPassage

    texts = []
    for p in passages:
        texts += [getattr(p, "title", ""), p.label, p.text]
        if getattr(p, "source", "") != "document" or p.document_id is None:
            continue
        rows = AssistantPassage.objects.filter(source=p.source, document_id=p.document_id)
        if p.section:
            base = _base(p.section)
            above = {base.rsplit(".", n)[0] for n in range(1, base.count(".") + 1)}
            near = [r for r in rows.filter(section__startswith=base) if _base(r.section) == base]
            near += rows.filter(section__in=above)
            heading = r"^\s*(?:article|part|chapter)\s"
            named = Q(text__iregex=heading) | Q(section__iregex=heading)
            near += rows.filter(named, position__lt=p.position).order_by("-position")[:1]
        else:
            near = list(rows.filter(position__range=(p.position - 2, p.position + 1)))
        # In one piece: a table's heading may end one passage and its rows start the next.
        near = {r.pk: r for r in near}.values()
        texts.append("\n".join(r.text for r in sorted(near, key=lambda r: r.position)))
    return list(dict.fromkeys(t for t in texts if t))


def _quote(p) -> Quote:
    text = p.text.strip()
    cut = len(text) > QUOTE_CHARS
    if cut:
        text = text[:QUOTE_CHARS].rsplit(" ", 1)[0]
    return Quote(p.label, text, p.url, cut, p.source, _read_once(p))


def _read_once(p) -> bool:
    """Whether a quote comes from a scan that one reader read and nothing compared: a digit
    may be wrong, so the quote says so (#711)."""
    from community import scantext

    if p.source != "document" or p.document is None:
        return False
    reading = scantext.reading_for(p.document.current_version)
    return reading is not None and scantext.read_once(reading, p.text)


def _steps(h: howtos.HowTo, user) -> Steps:
    where = ""
    if howtos.has_two_sides(user):
        where = howtos.board_side_name(user) if h.side == "board" else h.where
    return Steps(h.title, h.text, h.body, where, howtos.button(h))


def _near(clean: str, user, request=None) -> Answer | None:
    """The closest how-tos by their words, for a how question the AI can't be asked about."""
    if not howtos.asks_how(clean):
        return None
    scope = allowed(user, request)
    shown = shown_to(
        user, closest(clean, guides_to_pick_from(user, scope, request), scope), scope, request
    )
    if shown.board_mode:
        return Answer("not_found", board_mode=howtos.board_side_name(user))
    if not shown.howtos:
        return None
    near = [_steps(h, user) for h in shown.howtos]
    return Answer("not_found", near=near, others=shown.others)


def pages_for(user, request=None) -> list[str]:
    """The page keys this person could be sent to: the AI picks from these."""
    return [k for k in sorted(NEXT_STEPS) if _next_step(k, user, request) is not None]


def _next_step(key: str, user, request=None):
    from core import features

    entry = NEXT_STEPS.get(key or "")
    if entry is None:
        return None
    if key in BOARD_STEPS and not assistant_mine.board_side(user, request):
        return None
    label, name, permission, *rest = entry
    if not policy.can(user, permission) or not features.url_name_enabled(name, request):
        return None
    try:
        return label, reverse(name) + (rest[0] if rest else "")
    except NoReverseMatch:
        return None


def _silent_note(question: str, cited: list) -> str:
    """When the question names a document that the cited passages are not from."""
    from community.models import AssistantPassage

    kinds = {p.kind for p in cited if p.source == "document"}
    if not kinds:
        return ""
    in_library = set(
        AssistantPassage.objects.filter(source="document").values_list("kind", flat=True)
    )
    for kind, pattern in NAMED.items():
        if kind == "rules" and not re.search(r"\brules\s+and\s+regulations\b", question, re.I):
            continue  # "rules" alone is an ordinary word
        if pattern.search(question) and kind not in kinds:
            named = KIND_NAMES[kind]
            found = " and ".join(sorted({KIND_NAMES.get(k, "documents") for k in kinds}))
            if kind not in in_library:
                return (
                    f"The {named} aren't among the community's adopted documents in the "
                    f"portal, so this answer comes from the {found}."
                    if kind != "declaration"
                    else f"This answer comes from the {found}."
                )
            return f"The {named} don't cover this; the {found} does."
    return ""


def _record_question(
    text, audience, outcome, cited, *, actor=None, request=None, guidance=(), by_text=False
) -> int | None:
    from community import assistant_insights
    from community.community_guide import guidance_marks
    from community.models import AssistantQuestion
    from community.rules import rule

    # A count must never cost the answer (D-HELPER-INSIGHTS): each guarded alone.
    try:
        topic = assistant_insights.topic_of(text)
    except Exception:
        topic = assistant_insights.OTHER[0]
    try:
        helper = assistant_insights.helper_for(actor, request) if actor is not None else ""
    except Exception:
        helper = ""
    # Helper insights (D-HELPER-INSIGHTS): counts only, one dimension at a
    # time, kept even when the board keeps no questions.
    assistant_insights.record_question(
        outcome=outcome, audience=audience, topic=topic, helper=helper, request=request
    )
    if int(rule("assistant.keep_days") or 0) <= 0:
        return None
    day = timezone.localdate()
    try:
        kept = assistant_insights.helper_kept(helper)
    except Exception:
        kept = ""
    row = AssistantQuestion.objects.create(
        # The day only (claims review SEC-002): never the moment someone asked.
        asked_at=timezone.make_aware(datetime.datetime(day.year, day.month, day.day)),
        audience=audience,
        text=text[:500],
        outcome=outcome,
        # No answer although the board gave guidance: which (its saved copy), so the question
        # comes back to the board's list until that guidance is changed (catch-up #545).
        sources=guidance_marks(guidance)
        if guidance and outcome == "not_found"
        else "; ".join(p.label for p in cited)[:500],
        topic=topic,
        helper=kept,
        by_text=by_text,
    )
    return row.pk


def keep_reply(question_id: int | None, reply: str, *, actor) -> None:
    """The reply a texted question got, for What people asked: links out (one may open the
    person's own request) and their homes' addresses and lots, since the page never says who
    asked."""
    from community.models import AssistantQuestion, Lot

    if question_id is None:
        return
    reply = re.sub(r"https?://\S+", "(link)", reply)
    homes = Lot.objects.for_user(actor).filter(pk__in=policy.roles_for(actor).account_lot_ids)
    for number, address in homes.values_list("number", "street_address"):
        street = re.split(r"[,\n]", (address or "").strip())[0]
        for words in filter(None, (" ".join((address or "").split()), " ".join(street.split()))):
            spaced = r"\s+".join(map(re.escape, words.split()))
            reply = re.sub(spaced, "(their home)", reply, flags=re.I)
        reply = re.sub(rf"\blot {re.escape(str(number))}\b", "(their lot)", reply, flags=re.I)
    AssistantQuestion.objects.filter(pk=question_id, by_text=True).update(reply=reply[:1000])


def thinking() -> str:
    """How hard Acorn thinks before he answers (``assistant.thinking``, D-ASSISTANT-THINKING)."""
    from community.rules import rule

    value = str(rule("assistant.thinking") or "least")
    return value if value in THINKING_LEVELS else "least"


THINKING_LEVELS = ("least", "low", "medium", "high", "google")


def _not_my_call(question: str, summary: str, request=None) -> str:
    """The helper's lead over an approval answer to a "can I...?" question, else ""."""
    if not needs_approval(summary) or says_none_needed(summary) or refused(summary):
        return ""
    if not ASKS_LEAVE.search(question or ""):
        return ""
    from community import acorn_looks, helpers

    quiet = acorn_looks.today(request).occasion.quiet
    return acorn_lines.not_my_call(question, helpers.visit(request).helper, plain=quiet)


def _daft_kind(question: str) -> str | None:
    from community import acorn_daft

    return acorn_daft.kind_of(question)


ASKS_WHY = re.compile(
    r"\b(?:why|what if|what (?:happens?|does|is|are)|what['\u2019]s|how come|"
    r"how (?:does|do|is|are)|when (?:does|do|is|are)|who (?:can|may|sees?|gets?)|does|explain)\b",
    re.I,
)


_AMOUNT_NOW = re.compile(r"\(now: \$[\d,]+(?:\.\d\d)?\)")


def _scrub_manual(text: str, register) -> str:
    """A manual's words for the AI: scrubbed like any passage, but a setting that is an amount
    stays, for it is the community's and nobody's own."""
    amounts = _AMOUNT_NOW.findall(text)
    parts = [scrub_passage(p, register) for p in _AMOUNT_NOW.split(text)]
    return " ".join(f"{p} {a}".strip() for p, a in zip(parts, [*amounts, ""], strict=True))


def _from_manuals(
    question: str, sections: list[manuals.Section], register, actor, request
) -> tuple[Answer, list] | None:
    """The answer from the manuals' sections the AI picked, with the passages it rests on, or
    None. Checked like any answer, and always shown with the manual's own words. Raises AIError."""
    from core import ai

    passages = manuals.choose(question, sections)
    if not passages:
        return None
    sent = [
        {"id": f"P{i + 1}", "label": p.label, "text": _scrub_manual(p.text, register)}
        for i, p in enumerate(passages)
    ]
    result = ai.answer_question(
        scrub_unknown_names(question),
        sent,
        pages_for(actor, request),
        thinking=thinking(),
        manual=True,
    )
    by_id = {s["id"]: p for s, p in zip(sent, passages, strict=True)}
    ids = [i for i in result.get("passages") or [] if isinstance(i, str)]
    cited = list(dict.fromkeys(by_id[i] for i in ids if i in by_id))[:3]
    summary = _sentences(str(result.get("summary") or ""))
    if (
        result.get("found") is not True
        or not cited
        or not summary
        or not supported(summary, cited, question)
    ):
        return None
    # A part left out before it was sent is no word for a person: the quotes speak then.
    summary = MANUAL_SAYS if REMOVED in summary else american(without_yes_or_no(summary))
    found = Answer(
        "answered",
        summary=summary,
        quotes=[_quote(p) for p in cited],
        note=MANUAL_LINE,
        rests_on=_whole_sections(cited),
        next_step=_next_step(str(result.get("next_step") or ""), actor, request),
    )
    return found, cited


def ask(
    question: str, *, actor, request=None, documents: bool = False, by_text: bool = False
) -> Answer:
    """Answer one question. Raises AssistantError for a refusal. ``documents``
    is "See more from the governing documents" under a quick answer: the AI
    reads the documents even though the portal could answer alone. ``by_text``: the answer
    goes to the person's phone (D-SMS-HELPER), so their records are read for that."""
    from core import ai, ai_usage, features

    policy.require(actor, PERMISSION)
    if not features.enabled(FEATURE, request):
        raise AssistantError("I'm switched off just now. The board can still help.")
    raw = " ".join((question or "").split())
    if len(raw) < 3 and not _daft_kind(raw):  # "hi", "yo", "ty" are daft, not empty
        raise AssistantError("Ask me something first!")
    if len(raw) > MAX_QUESTION:
        raise AssistantError(
            f"That's a long one! Could you keep it under {MAX_QUESTION} characters?"
        )
    if len(question) > 4 * MAX_QUESTION:
        question = raw  # mostly spaces
    # Read twice: as typed, since a line break tells a label from its number, and by ``scrub``
    # with single spaces ("4111  1111  1111  1111").
    typed = " ".join(without_contacts(question).split())
    from community import acorn_looks

    # Whose helper speaks: a question by text has no request, only the person (D-SMS-HELPER).
    whose = request if request is not None else SimpleNamespace(user=actor)
    if acorn_looks.asks_about_me(raw):
        # About his own look (D-ACORN-LOOKS): answered from today's look, no AI, no question used.
        return Answer("about_me", summary=acorn_looks.about_me(whose))
    from community import acorn_daft

    playful = acorn_daft.answer(raw, whose)
    if playful:
        # A daft question (D-ACORN-DAFT): the helper's own playful line, no AI, no question used,
        # nothing recorded.
        return Answer("playful", summary=playful)
    quick = None if documents else assistant_mine.quick_for(actor, raw)
    if quick:
        # A clear question about their own records (D-ASSISTANT-QUICK): the portal answers it at
        # once, with no AI call and no question used. Anything it can't show here goes the
        # usual way, so the answer is the same as before, only quicker.
        mine = assistant_mine.answer(
            quick, actor, request, raw, by_text=by_text
        ) or assistant_mine.instead(actor, quick, request)
        if mine is not None:
            kept = _record_question(
                scrub_unknown_names(scrub(typed)),
                _audience(actor),
                "mine",
                [],
                actor=actor,
                request=request,
                by_text=by_text,
            )
            return Answer("mine", mine=mine, quick=True, kept_id=kept)
    if not ai_usage.usable():
        from community import helpers

        kept = None
        near = _near(scrub(typed), actor, request)  # the portal's own steps need no AI
        # Counted with the ones it couldn't answer, so an outage shows (#333 SIR-604): a
        # person's first ones each day, as none of them counts against their own limit.
        if not rate_limit.over(f"assistant-failed:{actor.pk}", FAILED_KEPT, window=86400):
            ensure_library()  # the names to take out are found with its words
            kept = _record_question(
                scrub_unknown_names(scrub(typed)),
                _audience(actor),
                "failed",
                [],
                actor=actor,
                request=request,
                by_text=by_text,
            )
        if near is not None:
            near.kept_id = kept
            return near
        refused = AssistantError(acorn_lines.unavailable(helpers.visit(whose).helper))
        refused.kept_id = kept
        raise refused
    ensure_library()
    clean = scrub(typed)
    audience = _audience(actor)
    scope = allowed(actor, request)
    passages = with_amendments(find(clean, scope=scope))
    # The step-by-step how-tos: the AI picks from their titles, the portal shows their steps.
    asks_how = howtos.asks_how(clean)
    choices = guides_to_pick_from(actor, scope, request)
    likely = closest(clean, choices, scope)
    shown = Shown()
    guidance = _guidance_for(clean)
    answer = Answer(
        "not_found",
        off_topic=not passages
        and not guidance
        and not assistant_mine.personal(clean)
        and not on_topic(clean),
    )
    cited: list = []
    why = bool(scope["manuals"] and ASKS_WHY.search(clean))
    if passages or guidance or likely or asks_how or why or assistant_mine.personal(clean):
        use = _take_one(actor)  # raises AssistantError at the person's limit
        # Labels, titles and settings are scrubbed too (Aikido 2026-12-17, PR
        # 211): a document title or a setting could hold a name or address.
        register = _register_words()
        sent = [
            {
                "id": f"P{i + 1}",
                "label": scrub(p.label, register),
                "text": scrub_passage(p.text, register),
            }
            for i, p in enumerate(passages)
        ]
        # The board's guidance for questions like this one (D-ACORN-GUIDANCE): scrubbed like a
        # passage, sent after the passages and ranked below the rules.
        notes = [
            {"id": f"G{i + 1}", "text": scrub_passage(g.note, register)}
            for i, g in enumerate(guidance)
        ]
        extra = {"guidance": notes} if notes else {}
        titles = [{"id": f"T{i + 1}", "title": h.title} for i, h in enumerate(choices)]
        if titles:
            extra["guides"] = titles
        listed = {f"M{i + 1}": m for i, m in enumerate(scope["manuals"])}
        if listed:
            extra["sections"] = [{"id": i, "title": m.listed} for i, m in listed.items()]
        try:
            result = ai.answer_question(
                scrub_unknown_names(clean),
                sent,
                pages_for(actor, request),
                thinking=thinking(),
                **extra,
            )
        except ai.AIError:
            answer = _near(clean, actor, request) or Answer("failed")
            answer.outcome = "failed"
            # No answer: the question doesn't count against the person.
            _give_back(use, actor)
        else:
            by_id = {s["id"]: p for s, p in zip(sent, passages, strict=True)}
            ids = [i for i in result.get("passages") or [] if isinstance(i, str)]
            cited = list(dict.fromkeys(by_id[i] for i in ids if i in by_id))[:3]
            # Only ids from the list sent count: the AI can't name a guide of its own.
            by_title = {t["id"]: h for t, h in zip(titles, choices, strict=True)}
            ids = [i for i in result.get("guides") or [] if isinstance(i, str)]
            picked = list(dict.fromkeys(by_title[i] for i in ids if i in by_title))
            shown = shown_to(actor, picked[: howtos.MAX_PICKED], scope, request)
            for p in list(cited):
                newest = _amendments_of(p, passages)
                if newest and newest[0] not in cited:
                    cited.append(newest[0])  # the newest amendment always shows
            # The guidance notes the summary rests on: checked like passages, never quoted.
            by_note = {
                n["id"]: SimpleNamespace(text=n["text"], written=g.note)
                for n, g in zip(notes, guidance, strict=True)
            }
            note_ids = [i for i in result.get("guidance") or [] if isinstance(i, str)]
            used = [by_note[i] for i in dict.fromkeys(note_ids) if i in by_note]
            # Checked against the passages as written, shown in American spelling (Aikido PR 240);
            # a repeat of a note is looked for in both spellings (catch-up #551).
            summary = _sentences(str(result.get("summary") or ""))
            standing = _states_own_standing(summary)
            quote_alone = bool(cited) and (standing or _allows_what_is_forbidden(summary, cited))
            if (
                result.get("found") is True
                and (cited or used)
                and summary
                and (quote_alone or (not standing and supported(summary, [*cited, *used], clean)))
                # Every note sent, also one the AI didn't list (0.172.0 review BUG-002).
                and not _repeats_a_note(summary, list(by_note.values()), cited)
                and not (notes and _loosens(summary, cited, clean))
            ):
                summary = DOCUMENT_SAYS if quote_alone else without_yes_or_no(summary)
                answer = Answer(
                    "answered",
                    summary=american(summary),
                    quotes=[_quote(p) for p in cited],
                    note=_silent_note(raw, cited),
                    # Steps bring their own button.
                    next_step=None
                    if shown.howtos
                    else _next_step(str(result.get("next_step") or ""), actor, request),
                    # Pressing Approve in a board how-to is the asker's own call.
                    lead=""
                    if any(h.side == "board" for h in shown.howtos)
                    else _not_my_call(raw, summary, whose),
                    guided=bool(used),
                    rests_on=[*_whole_sections(cited), *(n.written for n in used)],
                )
            elif shown.howtos or (shown.others and not shown.board_mode):
                # The how-tos answer it: the portal's own line stands over their steps.
                cited = []
                line = STEPS_LINE
                if ASKS_LEAVE.search(raw) and not asks_how:
                    asks = any(h.key == ASKS_APPROVAL for h in shown.howtos)
                    line = APPROVAL_LINE if asks else LEAVE_LINE
                answer = Answer("answered", summary=line if shown.howtos else OTHERS_LINE)
            else:
                cited = []
            if answer.outcome == "answered":
                answer.steps = [_steps(h, actor) for h in shown.howtos]
                # Numbered only when they are tasks of one job or were asked about together.
                answer.in_parts = len(shown.howtos) > 1 and bool(
                    howtos.one_job(shown.howtos) or howtos.split_question(clean)
                )
                answer.others = shown.others
            # Stage 2: the AI only names the kind of question; the figures
            # come from the person's own records and never go to the AI.
            intent = str(result.get("intent") or "none")
            if intent in assistant_mine.INTENTS and intent != "none":
                # As typed: the portal reads the lot number the AI was never sent.
                mine = assistant_mine.answer(intent, actor, request, raw, by_text=by_text)
                if mine is None and (answer.outcome != "answered" or answer.guided):
                    # An account question from a login with no home's account: said plainly,
                    # and never counted as a gap the guide could fill (owner 2026-12-21).
                    mine = assistant_mine.instead(actor, intent, request)
                if mine is not None:
                    answer.outcome = "mine" if answer.outcome != "answered" else "answered"
                    answer.mine = mine
            if answer.mine is not None and answer.steps and asks_how:
                # "How do I change my autopay?": the steps lead, their own records fold.
                answer.follow, answer.mine = answer.mine, None
                answer.follow_label = assistant_mine.FOLLOW_LABELS.get(
                    intent, answer.follow.heading
                )
            elif answer.mine is None and intent in assistant_mine.INTENTS and intent != "none":
                # Their own records, but none the portal can show here: said plainly
                # rather than with an unrelated card (owner 2026-12-18).
                answer.cant_see = answer.outcome != "answered"
            if answer.mine is None and answer.follow is None:
                # A general question: the person's own records as a folded follow-on.
                related = str(result.get("related") or "none")
                if related in assistant_mine.FOLLOW_LABELS:
                    # Their open requests only ("Your open ARCs", owner 2026-12-19).
                    key = "my_open_arc" if related == "my_arc" else related
                    follow = assistant_mine.answer(key, actor, request, raw, by_text=by_text)
                    if follow is not None:
                        answer.follow = follow
                        answer.follow_label = assistant_mine.FOLLOW_LABELS[related]
                if answer.outcome == "answered" and assistant_mine.about_assessments(clean):
                    answer.budget = assistant_mine.budget_sets(actor, request)
            ids = [i for i in result.get("sections") or [] if isinstance(i, str)]
            look_in = list(dict.fromkeys(listed[i] for i in ids if i in listed))
            if look_in and answer.outcome == "not_found" and answer.mine is None:
                # No how-to, document or record answers it: the manuals' own words.
                try:
                    found = _from_manuals(clean, look_in, register, actor, request)
                except ai.AIError:
                    answer = _near(clean, actor, request) or Answer("failed")
                    answer.outcome = "failed"
                    _give_back(use, actor)
                else:
                    if found is not None:
                        found[0].follow, found[0].follow_label = answer.follow, answer.follow_label
                        answer, cited = found
    if answer.outcome == "not_found" and answer.mine is None:
        # An own-account question the documents say nothing about (most often "See more from
        # the governing documents" under a quick answer): the portal's answer stands, and it is
        # never counted as a gap the guide could fill (owner 2026-12-21).
        kind = assistant_mine.quick_for(actor, raw)
        if kind:
            mine = assistant_mine.answer(
                kind, actor, request, raw, by_text=by_text
            ) or assistant_mine.instead(actor, kind, request)
            if mine is not None:
                answer.outcome, answer.mine, answer.cant_see = "mine", mine, False
    unanswered = answer.outcome == "not_found" and answer.mine is None
    guessed = unanswered and asks_how and not shown.board_mode
    if guessed:
        shown = shown_to(actor, likely, scope, request)  # the AI picked none: the closest ones
    if unanswered and shown.board_mode:
        answer.board_mode, answer.cant_see = howtos.board_side_name(actor), False
    elif unanswered and shown.howtos and not answer.cant_see:
        answer.near = [_steps(h, actor) for h in shown.howtos]
        answer.others = shown.others
    answer.documents_asked = documents
    answer.kept_id = answer.question_id = _record_question(
        scrub_unknown_names(clean),
        audience,
        # Told where the steps are: no gap for the board to fill.
        "answered" if unanswered and answer.board_mode and not guessed else answer.outcome,
        [*cited, *(SimpleNamespace(label=f"How to: {s.title}") for s in answer.steps)],
        actor=actor,
        request=request,
        guidance=guidance,
        by_text=by_text,
    )
    if answer.board_mode or (answer.mine is not None and answer.outcome == "mine"):
        answer.question_id = None  # nothing to rate: the portal's own figures
    # No audit event per question (claims review SEC-002): with the asker and
    # the moment it would name who asked a question the board reads without
    # names. The person's count (AssistantUse) holds no text.
    return answer


GUIDANCE_RUN = 8  # words in a row shared with a note: a quote, not an answer


def _runs(text: str) -> set[tuple]:
    words = WORD.findall(text.lower())
    return {tuple(words[i : i + GUIDANCE_RUN]) for i in range(len(words) - GUIDANCE_RUN + 1)}


def _repeats_a_note(summary: str, notes: list, cited: list = ()) -> bool:
    """The summary repeats the board's guidance word for word (``GUIDANCE_RUN`` words in a row):
    guidance is never quoted to the person (D-ACORN-GUIDANCE, stand-in SIR-601). Words a
    cited passage has too are the passage's, whatever a note repeats of it."""
    said = _runs(american(summary))
    for passage in cited:
        said -= _runs(american(passage.text))
    return any(said & _runs(american(note.text)) for note in notes)


# Whether words waive or permit something, clause by clause (catch-up #551): "no approval is
# needed", "without asking the board", "sheds are allowed", and, to someone who asked for leave,
# "you can build one". Never a rule or a refusal: "you can't build one without approval", "no
# shed shall be permitted", "allowed only behind the house", "you can once the board approves".
_ASKED_FOR = r"(?:approvals?|permission|permits?|applications?|sign-?off|consent|review)"
_NEED = r"(?:need(?:ed|s|ing)?|requir\w*|necessary|have to|having to|must|apply|ask)"
_CLAUSES = re.compile(r"[.;:!?]+(?:\s+|$)|\n+|,?\s+(?:but|however|although|though)\s+", re.I)
_NEGATIVE = re.compile(
    r"\b(?:no|not|never|nor|neither|none|cannot|nobody|unless|until|only|prohibit\w*|forbid\w*)\b"
    r"|n['\u2019]t\b",
    re.I,
)
_WAIVED = re.compile(
    r"\bno (?:\w+ ){0,2}" + _ASKED_FOR + r"\b(?! (?:is|are|will be|shall be) (?:given|granted))"
    r"|(?:\b(?:not|never|no longer)|n['\u2019]t) "
    r"(?:(?!(?:without|until|unless|before)\b)\w+ ){0,3}?" + _NEED + r"\b"
    r"|\b" + _ASKED_FOR + r" (?:is|are) (?:unnecessary|optional|waived)\b"
    r"|\bno need (?:to|for)\b"
    r"|\b(?:nobody|no one|no (?:\w+ )?(?:owners?|residents?)) "
    r"(?:needs?|(?:is|are) required|ha(?:s|ve) to)\b"
    r"|\b(?:doesn['\u2019]t|don['\u2019]t|does not|do not) (?:mind|object)\b",
    re.I,
)
# The same said without a "no", so a "not" before it turns it round ("don't skip the review").
# "May waive" is left out: the board's choice is not leave. Read in an answer only.
_SKIPPED = re.compile(
    r"(?<!may )(?<!can )(?<!could )(?<!might )"
    r"\b(?:waiv(?:es?|ed|ing)|skip(?:s|ped)?) (?:[\w'\u2019]+ ){0,3}" + _ASKED_FOR + r"\b"
    r"|\b" + _ASKED_FOR + r" can be (?:skipped|waived)\b(?! by| only)"
    r"|\b(?:you|owners?) can skip (?:[\w'\u2019]+ ){0,3}" + _ASKED_FOR + r"\b"
    r"|\bapproves? (?:[\w'\u2019]+ ){0,4}automatically\b|\bautomatically approves?\b",
    re.I,
)
# In a governing passage only these plain words waive an approval (0.172.2 review SIR-803): what
# a passage says beside them must hold no "not", no condition and no penalty.
_RULE_WAIVES = re.compile(
    r"\bno (?:\w+ ){0,3}" + _ASKED_FOR + r" (?:is|are|shall be|will be) (?:need|requir|necess)\w*"
    r"|\b" + _ASKED_FOR + r" (?:is|are|shall|will) not (?:be )?(?:need|requir|necess)\w*"
    r"|\b" + _ASKED_FOR + r" (?:is|are) (?:unnecessary|optional|waived)\b"
    r"|\b(?:do|does|shall|will) not (?:need|require)(?: \w+){0,3} " + _ASKED_FOR + r"\b"
    r"|\bneed not (?:apply|ask|obtain|get|seek)\b(?: \w+){0,3}",
    re.I,
)
_PENALTY = re.compile(
    r"\b(?:fined?|penalt\w*|violat\w*|remov\w*|enforce\w*|liable|declarant\w*)\b", re.I
)
_APPROVAL = re.compile(r"\b(?:approv\w*|" + _ASKED_FOR + r")\b", re.I)
_SENTENCES = re.compile(r"[.!?]+(?:\s+|$)|\n+")
_UNASKED = re.compile(
    r"\bwithout (?:[\w'\u2019]+ ){0,3}(?:" + _ASKED_FOR + r"|asking|applying)\b", re.I
)
_PERMITTED = re.compile(
    r"\b(?:allowed|permitted|exempt|free to|go (?:right )?ahead|(?:fine|okay|ok|welcome) to|"
    r"(?:is|are) (?:fine|okay|ok|acceptable|no problem)|(?:lets|allows|permits) (?:\w+ )?owners?|"
    r"(?:is|are|pre-?) ?approved)"
    r"\b(?! by| in writing| under)",
    re.I,
)
# What follows "you can" in a harmless answer is a way to do something, not leave to do it.
_YOU_CAN = re.compile(
    r"\b(?:you|owners?|residents?|anyone|everyone) (?:can|may|could)\b(?!['\u2019]t)"
    r"(?! (?:also |always |just )?"
    r"(?:call|phone|email|write|contact|ask|find|see|look|check|read|send|submit|apply|request|"
    r"visit|reach|pay|sign|log|view|download|open|choose|vote|attend|tell|report|book|schedule|"
    r"appeal|inspect|seek|petition)\b)",
    re.I,
)
_CONDITION = re.compile(
    r"\b(?:with|after|once|if|when|need\w*|requir\w*|must|get|getting|subject to|"
    r"provided|as long as)\b[^,]*?\b(?:approv\w*|" + _ASKED_FOR + r"|agrees?|says yes)\b",
    re.I,
)
OF_THE_DOCUMENTS = ("document", "setting")


# Words that say nothing about what a clause is about: asking, approving and building.
_NO_SUBJECT = STOP | frozenset(
    WORD.findall(
        """add allow allowed allows application applications apply approval approvals approve
        approved approves ask asking association automatically board build building built can
        community consent don doesn ever exempt fine first free go going hoa home homeowner homes
        house install installed isn aren keep kept leave let lets like lot lots may must need
        needed needs no nobody ok okay one optional owner owners permission permit permits
        permitted place placed please prior property put require required requires resident
        residents review right rule rules shall skip skipped unit use waive waived waives want
        welcome without won written yes"""
    )
)


def _about(text: str) -> set[str]:
    """What a clause is about: its other words, by their first letters, one or many. Figures
    are compared apart (``figures.same``)."""
    text = re.sub(r"\b(?:foot|ft)\b", "feet", figures.taken_out(text).lower())
    words = {w for w in WORD.findall(text) if len(w) > 2}
    bare = (re.sub(r"ies$", "y", w) for w in words - _NO_SUBJECT)
    bare = (re.sub(r"(?<=[xsz])es$|(?<=[cs]h)es$|(?<=[^s])s$|(?<=\w{3})ing$", "", w) for w in bare)
    return {_stem(w) for w in bare}


def _rule_gives_leave(sentence: str, waiver: bool) -> bool:
    """A whole sentence of a governing passage waives an approval (``waiver``) or permits
    something, in so many words: read narrowly, for a yes no document gives does more harm
    than no answer. A permission that speaks of an approval at all is not a plain one."""
    if _PENALTY.search(sentence):
        return False
    m = _RULE_WAIVES.search(sentence)
    if m is not None:
        rest = sentence[: m.start()] + " " + sentence[m.end() :]
        return not (_NEGATIVE.search(rest) or _APPROVAL.search(rest))
    return (
        not waiver
        and (_PERMITTED.search(sentence) or _YOU_CAN.search(sentence)) is not None
        and not _NEGATIVE.search(sentence)
        and not _APPROVAL.search(sentence)
    )


def _is_waiver(clause: str) -> bool:
    """An answer's clause says that no approval is needed, not only that a thing is allowed."""
    return any(p.search(clause) for p in (_WAIVED, _SKIPPED, _UNASKED))


def _leave_given(text: str, *, asked: bool, rule: bool = False, waiver: bool = False) -> list[str]:
    """The clauses of ``text`` that waive or permit something. ``asked``: count "you can" too.
    ``rule``: a governing passage, read narrowly and by whole sentences
    (``_rule_gives_leave``; ``waiver``: only those that waive an approval); an answer is read
    widely."""
    if rule:
        return [s for s in _SENTENCES.split(text or "") if s and _rule_gives_leave(s, waiver)]
    clauses = [c for c in _CLAUSES.split(text or "") if c]
    given = []
    for clause in clauses:
        if _WAIVED.search(clause):
            given.append(clause)
            continue
        for pattern in (_PERMITTED, _SKIPPED, _UNASKED, *([_YOU_CAN] if asked else [])):
            m = pattern.search(clause)
            if m is None or _NEGATIVE.search(clause[: m.start()]):
                continue
            if pattern is not _UNASKED and _CONDITION.search(clause):
                continue
            given.append(clause)
            break
    return given


def _permits(text: str, *, asked: bool, rule: bool = False) -> bool:
    """``text`` waives or permits something."""
    return bool(_leave_given(text, asked=asked, rule=rule))


def _loosens(summary: str, cited: list, question: str = "") -> bool:
    """With the board's guidance in play, the summary waives or permits something no cited
    governing passage does (catch-up #551): a note is never a yes and never sets a rule aside
    (D-ACORN-GUIDANCE), so there is no answer rather than a wrong one. Only the documents and
    settings themselves count, never the note or the Help guides, and only what they permit
    about the same thing: leave to keep two pets waives nothing about a shed (0.172.2 review
    SIR-501), nor leave for a rear yard one in the front. So everything the clause and the
    question are about must be in one permitting clause; a word too many means no answer, the
    safer mistake. The figures must be the same ones too (``figures.same``)."""
    summary, question = figures.plain(summary), figures.plain(question)
    given = _leave_given(summary, asked=bool(ASKS_LEAVE.search(question or "")))
    if not given:
        return False
    texts = [figures.plain(p.text) for p in cited if getattr(p, "source", "") in OF_THE_DOCUMENTS]
    for clause in given:
        waiver = _is_waiver(clause)
        permitting = [
            sentence
            for text in texts
            for sentence in _leave_given(text, asked=True, rule=True, waiver=waiver)
        ]
        about = _about(clause) | _about(question)
        if not about or not any(
            about <= (rule := _about(sentence))
            and figures.same(
                clause,
                summary,
                question,
                sentence,
                ". ".join(s for s in _CLAUSES.split(summary) if s and _about(s) <= rule),
            )
            for sentence in permitting
        ):
            return True
    return False


def _guidance_for(question: str) -> list:
    """The board's guidance for questions like this one (D-ACORN-GUIDANCE), or none."""
    from community import community_guide

    try:
        return community_guide.guidance_for(question)
    except Exception:  # the guide is extra help: a fault there never stops an answer
        log.warning("assistant guidance lookup failed", exc_info=True)
        return []


def _take_one(actor):
    """Count one question for ``actor`` under a lock, so parallel requests
    can't pass the limit together (review EXP-003)."""
    from django.db import connection

    from community.models import AssistantUse

    with transaction.atomic():
        with connection.cursor() as cursor:
            cursor.execute("SELECT pg_advisory_xact_lock(%s, %s)", [7_310_017, actor.pk])
        if over(uses(actor), limits()):
            raise AssistantError(used_up_words(actor))
        # One counter per person per day (release review SEC-001): no row
        # per question, so no time or order ties a kept question to a login.
        day = _periods()["day"][1]
        row, made = AssistantUse.objects.get_or_create(user=actor, at=day)
        if not made:
            AssistantUse.objects.filter(pk=row.pk).update(count=F("count") + 1)
        return row


def _give_back(use, actor) -> None:
    """A failed AI call doesn't use up a question (review BUG-006): a person's first
    ``FAILED_KEPT`` each day. Every try is paid for, so more than that count (#711)."""
    if rate_limit.over(f"assistant-gave-back:{actor.pk}", FAILED_KEPT, window=86400):
        return
    from django.db import connection

    from community.models import AssistantUse

    with transaction.atomic():
        with connection.cursor() as cursor:
            cursor.execute("SELECT pg_advisory_xact_lock(%s, %s)", [7_310_017, use.user_id])
        rows = AssistantUse.objects.filter(pk=use.pk)
        if (rows.values_list("count", flat=True).first() or 0) > 1:
            rows.update(count=F("count") - 1)
        else:
            rows.delete()


def feedback(question_id: int, helpful: bool, *, actor, helper: str = "", request=None) -> None:
    """``helper``: the one that answered, as the page kept it (else the person's own now)."""
    from community.models import AssistantQuestion

    policy.require(actor, PERMISSION)
    rows = AssistantQuestion.objects.filter(pk=question_id, helpful__isnull=True)
    question = rows.first()
    if question is not None and rows.update(helpful=bool(helpful)):
        from community import assistant_insights

        # The question itself keeps its helper only from three users on (#574).
        try:
            helper = helper or assistant_insights.helper_for(actor, request)
        except Exception:
            helper = ""
        assistant_insights.record_feedback(question, bool(helpful), helper=helper)


def purge(now=None) -> int:
    """Delete questions older than ``assistant.keep_days`` and use rows
    older than 40 days (daily task)."""
    from community.models import AssistantQuestion, AssistantSynonym, AssistantUse
    from community.rules import rule

    now = now or timezone.now()
    keep = int(rule("assistant.keep_days") or 0)
    gone, _ = AssistantQuestion.objects.filter(
        asked_at__lt=now - datetime.timedelta(days=keep)
    ).delete()
    used, _ = AssistantUse.objects.filter(
        at__lt=now - datetime.timedelta(days=USE_KEEP_DAYS)
    ).delete()
    from community import assistant_insights

    assistant_insights.purge(now)
    # A word tried for synonyms that matched nothing came from a question:
    # it goes when the questions go (release review EXP-002). Learned words
    # stay, shown to the board on What people asked.
    tried, _ = AssistantSynonym.objects.filter(
        terms="",
        stopped=False,
        learned_on__lt=timezone.localdate(now) - datetime.timedelta(days=keep),
    ).delete()
    # The send-to-board conversation lives in the person's session
    # (D-ASSISTANT-SEND): expired sessions are deleted with it, so that text
    # never outlives the sign-in by more than a day (0.131.0 review EXP-001).
    from django.contrib.sessions.models import Session

    ended, _ = Session.objects.filter(expire_date__lt=now).delete()
    return gone + used + tried + ended


def set_synonym(pk: int, *, stopped: bool, actor, request=None) -> None:
    """A board member stops a learned word, or uses it again (audited)."""
    from audit.services import record_event
    from community.models import AssistantSynonym
    from core import policy

    policy.require(actor, "assistant.review")
    row = AssistantSynonym.objects.filter(pk=pk).first()
    if row is None:
        raise Http404
    if row.stopped != stopped:
        row.stopped = stopped
        row.save(update_fields=["stopped"])
        record_event(
            "assistant.synonym_set",
            actor=actor,
            request=request,
            metadata={"synonym_id": row.pk, "stopped": stopped},
        )


# --- Sending a question to the board (owner 2026-12-18) -----------------------------------
# "if a conversation doesn't get the answer the person's looking for, we need
# to be able to send the question/interaction to the board, and optionally
# (for the user) include the convo history." The person sends it, as their
# own "Ask the board" request; nothing goes to the AI.

SEND_SUBJECT = "Question from the help assistant"  # D-HELPERS: whoever the asker picked


def can_send_to_board(user) -> bool:
    from operations import services as operations

    return bool(
        user.is_authenticated
        and policy.can(user, "request.submit")
        and operations.request_lots(user)
    )


def send_lots(user) -> list:
    from operations import services as operations

    return list(operations.request_lots(user))


SEND_LIMIT = 10_000  # an Ask the board request's description (operations.submit_request)


def conversation_text(exchanges: list[dict], left_out: int = 0) -> str:
    lines = ["", "--- My conversation with the AI help assistant ---"]
    if left_out:
        plural = "s" if left_out != 1 else ""
        lines.append(f"({left_out} earlier question{plural} left out to fit.)")
    for h in exchanges:
        lines += [f"Q: {h.get('q', '')}", f"A: {h.get('a', '')}", ""]
    return "\n".join(lines).rstrip()


MAX_SEND = 2000  # the send page's message box (0.131.0 review EXP-003)


def fit_conversation(message: str, exchanges: list[dict]) -> tuple[list[dict], int]:
    """The newest exchanges that fit with the message in one request, and how
    many older ones are left out: whole exchanges go, never cut mid-way, and
    the request says so (Aikido PR 217)."""
    kept = list(exchanges)
    left = 0
    while kept and len(message) + len(conversation_text(kept, left)) > SEND_LIMIT:
        kept.pop(0)
        left += 1
    return kept, left


def send_to_board(message: str, exchanges: list[dict], *, lot, actor, request=None):
    """Open the person's own general request with their words and, when they
    chose it, the conversation. Returns the request."""
    from audit.services import record_event
    from operations import services as operations
    from operations.models import RequestType

    policy.require(actor, PERMISSION)
    message = (message or "").strip()
    if not message:
        raise AssistantError("Write what you'd like to ask the board.")
    if len(message) > MAX_SEND:
        raise AssistantError(f"Keep the message under {MAX_SEND:,} characters.")
    kept, left_out = fit_conversation(message, exchanges)
    description = message + (conversation_text(kept, left_out) if exchanges else "")
    subject = " ".join(message.split())
    subject = SEND_SUBJECT + ": " + (subject[:70] + ("…" if len(subject) > 70 else ""))
    try:
        made = operations.submit_request(
            lot=lot,
            request_type=RequestType.GENERAL,
            subject=subject,
            description=description,
            actor=actor,
            request=request,
        )
    except operations.OperationsError as exc:
        raise AssistantError(str(exc)) from exc
    record_event(
        "assistant.sent_to_board",
        actor=actor,
        request=request,
        metadata={"request_id": made.pk, "conversation": bool(exchanges)},
    )
    return made
