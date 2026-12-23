"""Phone, account and card numbers written in groups, found in text on its way to the AI
(#514). What a single pattern can say (US phone numbers, one long run of digits) stays with
its reader (``community.assistant``, ``governance.letter_facts``).

A number is read group by group, so that a figure, a year, a date or an amount next to it is
neither taken for a part of it nor cut in two. A line break always ends a number."""

from __future__ import annotations

import re

_SEP = re.compile(r"[ \t\u00a0./()\u2010-\u2013-]{1,3}")
_GROUP = re.compile(r"\d+")
# A foreign number: + (or 00, or 011 as dialed from the US) and a country code. Code 1 is a
# US number, and 7 is the only other code of one digit ("+5 homes" is a change).
_ABROAD = re.compile(r"(?<![\w$.,+])(?:\+ ?|(?:00|011)[ .-]?)(?=[2-9]\d|7[ .(-])")
_NAMED = re.compile(
    r"\b(?:accounts?|accts?|a/c|routing|aba|cards?|visa|mastercard|amex|iban|policy|"
    r"member(?:ship)?|customer|loan)\b\.?"
    r"(?:[ \t]*(?:numbers?\b|nos?\b\.?|nr\b\.?|is\b|are\b|was\b|ending\b|in\b|with\b|[=#:,-])){0,5}"
    r"[ \t]*(?=\d)",
    re.I,
)
# A year, a range of years or a date that stands on its own.
_YEAR = r"(?:19|20)\d\d"
_DATE = re.compile(
    rf"(?:{_YEAR}[-./](?:0?[1-9]|1[0-2])[-./](?:0?[1-9]|[12]\d|3[01])"
    rf"|(?:0?[1-9]|1[0-2])[-./](?:0?[1-9]|[12]\d|3[01])[-./]{_YEAR}"
    rf"|{_YEAR}[-/\u2013](?:{_YEAR}|\d\d)|{_YEAR})(?![-./\u2010-\u2013]?\d)"
)
# "1,250", "45.50", "250 dollars", "12%": an amount, not a group.
_AMOUNT = re.compile(
    r"\d{1,3}(?:,\d{3})+|\d+\.\d\d(?![\d.])|\d+[ \t]*(?:%|percent\b|dollars?\b|usd\b|bucks\b)", re.I
)
_HOUSE = re.compile(r"\d{1,5}[ \t]+[A-Z][a-z]")  # "14 Maple Court"
# Card numbers and IBANs need no word before them.
_CARD = re.compile(
    r"(?<![\d$.,-])(?:\d{4}([ -])\d{4}\1\d{4}\1\d{4}|\d{4}[ -]\d{6}[ -]\d{5})(?![\d-])"
)
_IBAN = re.compile(r"\b[A-Z]{2}\d\d(?: ?[A-Z0-9]{4}){2,7}(?: ?[A-Z0-9]{1,3})?\b")


def _end(text: str, start: int, least: int, enough: int, most: int) -> int | None:
    """Where the number that starts at ``start`` ends, or None when it is not one: at
    ``least`` that many digits in two groups or more, ``most`` at the utmost. A year after
    ``enough`` digits is no part of it."""
    at, digits, count, end, plain = start, 0, 0, start, 0
    while True:
        here = at
        if count:
            sep = _SEP.match(text, at)
            if sep is None:
                break
            here = sep.end()
        group = _GROUP.match(text, here)
        if group is None:
            break
        date = _DATE.match(text, here)
        if count and (
            _AMOUNT.match(text, here) or (digits >= enough and (date or _HOUSE.match(text, here)))
        ):
            break
        stop = date.end() if date else group.end()
        size = sum(c.isdigit() for c in text[here:stop])
        if digits + size > most:
            break
        digits, count, at = digits + size, count + 1, stop
        if date is None:
            plain, end = plain + 1, at
        elif count > 1 and plain > 1:
            end = at  # "7946 2034": a last group that only looks like a year
    size = sum(c.isdigit() for c in text[start:end])
    parts = len(_GROUP.findall(text, start, end))
    return end if size >= least and parts > 1 else None


def spans(text: str) -> list[tuple[int, int]]:
    """Where such numbers stand in the text."""
    found = [
        m.span()
        for m in _CARD.finditer(text)
        if not all(re.fullmatch(_YEAR, g) for g in re.split(r"[ -]", m[0]))
    ]
    found += [
        m.span()
        for m in _IBAN.finditer(text)
        if len(m[0].replace(" ", "")) >= 15 and sum(c.isdigit() for c in m[0]) >= 8
    ]
    # An international number has 15 digits at most; a card 19, and some accounts more.
    for lead, least, enough, most in ((_ABROAD, 8, 12, 15), (_NAMED, 7, 10, 24)):
        for m in lead.finditer(text):
            end = _end(text, m.end(), least, enough, most)
            if end is not None:
                found.append((m.start(), end))
    return sorted(found)


def without(text: str, removed: str = "[removed]") -> str:
    """The text with each such number replaced."""
    out, at = [], 0
    for start, end in spans(text):
        if end <= at:
            continue
        if start >= at:
            out += [text[at:start], removed]
        at = end
    return "".join(out) + text[at:]
