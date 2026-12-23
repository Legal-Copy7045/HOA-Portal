"""Phone, account and card numbers written in groups, found in text on its way to the AI
(#514). What a single pattern can say (US phone numbers, one long run of digits) stays with
its reader (``community.assistant``, ``governance.letter_facts``).

A number is read group by group, so that a figure, a year, a date or an amount next to it is
neither taken for a part of it nor cut in two. A line break ends a number, unless it is too
short without what the next line starts with (#520)."""

from __future__ import annotations

import re

_SEP = re.compile(r"[ \t\u00a0./()\u2010-\u2013-]{1,3}")
_WRAP = re.compile(r"[ \t\u00a0\u2010-\u2013-]{0,3}\r?\n[ \t\u00a0]{0,20}(?=\d{3})")
_WRAP_NUMBERED = re.compile(
    _WRAP.pattern.replace(r"\d{3}", r"\d{3}|\d\d[ -]\d\d")
)  # "number 1234 56", "78 9012"
_WRAPPED_LINE = 40  # a line this long may have been broken by its width
_FOURS = re.compile(r"\d{4}(?:[ -]\d{4})+")
_LAST_FOUR = re.compile(r"\d{4}(?![\d.,)-])")
_RANGE = re.compile(
    r"\d+[ \t]?[-\u2013][ \t]?\d+[ \t]*(?:%|percent\b|dollars?\b|usd\b)|\d+[.)][ \t]", re.I
)
_GROUP = re.compile(r"\d+")
# A foreign number: + (or 00, or 011 as dialed from the US) and a country code. Code 1 is a
# US number, and 7 is the only other code of one digit ("+5 homes" is a change).
_ABROAD = re.compile(r"(?<![\w$.,+])(?:\+ ?|(?:00|011)[ .-]?)(?=[2-9]\d|7[ .(-])")
_FILL = (
    r"[ \t]*+(?:numbers?\b|nos?\b\.?|nr\b\.?|is\b|are\b|was\b|ending\b|in\b|with\b"
    r"|[=#:,\u2010-\u2015-])"
)
# Whose account it is, before the number: "at First Bank", "(Lakeview Credit Union)",
# "- PNC Bank -" (#530). After "at" or "with" a name with capitals will do ("at Lakeview").
_BANK = (
    r"(?:(?:[ \t]++[(\u2010-\u2015-]?|[(\u2010-\u2015-])[ \t]*+"
    r"(?:(?:at|with)[ \t]++(?:(?-i:[A-Z])|\d{1,2}(?:st|nd|rd|th)\b)[a-z'&.]*"
    r"(?:[ \t]++(?:(?-i:[A-Z])[a-z'&.]*|and|of|the|&)){0,4}"
    r"|(?!(?:to|from|for|by)[ \t]++(?-i:[a-z]))"  # "a loan from the bank", "to savings"
    r"(?:(?:[a-z]|\d{1,2}(?:st|nd|rd|th)\b)[a-z'&.]*+[ \t]++){0,4}"
    r"(?:bank|banking|credit[ \t]++union|fcu|(?-i:Savings|SAVINGS|Trust|TRUST)|(?<=\()savings)\b"
    r"(?:[ \t]++(?:and|&|of|trust|savings|(?-i:[A-Z])[a-z'&.]*)){0,3})"
    # "Lakeview Bank, N.A.", and a name in capitals alone in a bracket: "(LCB)" (0.171.5 review)
    r"(?:,?[ \t]*+(?:N\.?[ \t]?A\b\.?|F\.?S\.?B\b\.?|Inc\b\.?))?"
    r"[ \t]*+\)?|[ \t]*+\((?!(?:HOA|YTD|MTD|GL|USD|FY)\))(?-i:[A-Z]{2,5})\))"
)
_NAMED = re.compile(
    r"\b(?:accounts?|accts?|a/c|routing|aba|cards?|visa|mastercard|amex|iban|policy|"
    r"member(?:ship)?|customer|loan)\b\.?"
    rf"(?:{_FILL}){{0,5}}"
    r"(?:(?:[ \t]++[a-z'&]+){1,4}?(?:[ \t]++is\b|:)"  # "account at First Bank is"
    rf"|{_BANK}(?:{_FILL}){{0,3}})?"
    r"[ \t]*+[(\"'\u201c]?(?=\d)",
    re.I,
)
# "Account number at First Bank:" and the number on the line below it (#520). Without the word
# "number", only a label that names one account: figures stand below a heading too.
_WORD = r"(?:accounts?|accts?|a/c|routing|aba|cards?|iban|policy|loan)"
_NUMBER_WORD = r"(?:numbers?\b|nos?\b\.?|nr\b\.?|#)"
_LABEL = r"(?:(?:19|20)\d\d(?!\d)|[^\d$\r\n]){0,60}?"
_LINES = r"[ \t]*+(?:\r?\n[ \t\u00a0]*+){1,3}+(?:[-*\u2022][ \t]++)?"
# "Account numbers in the budget:" lists accounts of the books, of four digits each.
_BOOKS = r"(?!\d{4}(?:[ \t]+\d{4})*[ \t]*(?:\r?\n|$))"
_BELOW = re.compile(
    rf"\b(?:(?<!\bby )(?:{_WORD}\b\.?[ \t]*+(?:number\b|no\b\.?|nr\b\.?|#)(?:{_LABEL}:)?{_LINES}"
    rf"|{_WORD}\b\.?[ \t]*+(?:numbers|nos)\b\.?(?:{_LABEL}:)?{_LINES}{_BOOKS})"
    rf"|(?:account|acct|a/c|routing|aba|card|iban)\b\.?"
    rf"(?:[ \t]++(?:at|with)\b{_LABEL})?[ \t]*+:{_LINES}"
    rf"|{_WORD}\b{_LABEL}{_LINES}(?:the[ \t]++)?(?:{_WORD}\b\.?[ \t]*+)?(?={_NUMBER_WORD}))"
    rf"(?:{_NUMBER_WORD}[ \t]*+(?:(?:is\b|[=:])[ \t]*+)?)?[(\"'\u201c]?(?=\d)",
    re.I,
)
_NEXT_LISTED = re.compile(r"[)\"'\u201d]?[ \t]*+\r?\n[ \t]*+[-*\u2022][ \t]++[(\"'\u201c]?(?=\d)")
# The next line of the same list with no bullet, when it holds nothing but a number (#530).
_NEXT_LINE = re.compile(
    r"[)\"'\u201d]?[ \t]*+(?:\r?\n[ \t]*+){1,2}+[(\"'\u201c]?"
    r"(?=\d[\d \t./()-]*+[\"'\u201d]?[ \t]*+(?:\r?\n|$))"
)
_LISTS = re.compile(r"\b(?:numbers|nos)\b", re.I)
_SAYS_NUMBER = re.compile(r"\b(?:number|nos?|nr)\b|#", re.I)
# A year, a range of years or a date that stands on its own.
_YEAR = r"(?:19|20)\d\d"
_MONTH, _DAY = r"(?:1[0-2]|0?[1-9])", r"(?:[12]\d|3[01]|0?[1-9])"
_DAY_DATE = (
    rf"(?:{_YEAR}[-./]{_MONTH}[-./]{_DAY}|{_MONTH}[-./]{_DAY}[-./]{_YEAR}"
    rf"|{_MONTH}/{_DAY}/\d\d(?!\d))"
)
_DATE = re.compile(
    rf"(?:{_DAY_DATE}(?:[-\u2013]{_DAY_DATE})?"
    rf"|{_YEAR}[-/\u2013](?:{_YEAR}|\d\d)|{_YEAR})(?![-./\u2010-\u2013]?\d)"
)
# "1,250", "45.50", "250 dollars", "12%": an amount, not a group.
_AMOUNT = re.compile(
    r"\d{1,3}(?:,\d{3})+|\d+\.\d\d(?![\d.])|\d+[ \t]*(?:%|percent\b|dollars?\b|usd\b|bucks\b)", re.I
)
_BALANCE = re.compile(r"\d+\.\d\d(?![.-]?\d)")  # "account: 45210.55"
# "125 homes" after "account 6100" or a whole number is a count of its own.
_COUNT = re.compile(
    r"\d{1,3}[ \t]+"
    r"(?!(?:and|for|from|has|the|was|are|but|not|please|with|now|which|that|when|why)\b)"
    r"[a-z]{3,}"
)
# "44 of 44 homes", "10:30 am", and after one group "5300 bills": no part of a number above.
_TALLY = re.compile(r"\d+(?:[ \t]+(?:of|to)\b|:\d)", re.I)
_COUNT_ANY = re.compile(_COUNT.pattern.replace(r"\d{1,3}", r"\d+(?:[ -]\d+)?", 1))
_AND = re.compile(r"[ \t]*(?:,|&|\band\b|\bor\b|\bto\b)[ \t]*(?=\d)")
_HOUSE = re.compile(r"\d{1,5}[ \t]+[A-Z][a-z]")  # "14 Maple Court"
# Card numbers (they start with 3 to 6, or 22 to 27) and IBANs need no word before them:
# their check digit tells them from a row of figures.
_GAP = r"(?:[ -]|[ \t-]?\r?\n[ \t]{0,20})"  # their own space, or a line break
_CARD = re.compile(
    r"(?<![\d$.,-])(?=[3-6]|2[2-7])"
    rf"(?!(\d{{4}})(?:{_GAP}\1){{3}})"  # one figure four times, a budget by quarter (#535)
    rf"(?:\d{{4}}{_GAP}\d{{4}}{_GAP}\d{{4}}{_GAP}\d{{4}}|\d{{4}}{_GAP}\d{{6}}{_GAP}\d{{5}})(?![\d-])"
)
_IBAN_GAP = r"(?: |[ \t]?\r?\n[ \t]{0,20})?"
_IBAN = re.compile(
    rf"\b[A-Z]{{2}}\d\d(?:{_IBAN_GAP}[A-Z0-9]{{4}}){{2,7}}(?:{_IBAN_GAP}[A-Z0-9]{{1,3}})?\b"
)


def _end(
    text: str, start: int, least: int, enough: int, most: int, numbered: bool = False
) -> int | None:
    """Where the number that starts at ``start`` ends, or None when it is not one: at
    ``least`` that many digits in two groups or more, ``most`` at the utmost. A year after
    ``enough`` digits is no part of it. ``numbered``: the words before it say "number"."""
    if _BALANCE.match(text, start):
        return None
    at, digits, count, end, plain = start, 0, 0, start, 0
    while True:
        here = at
        if count:
            sep = _SEP.match(text, at)
            if sep is None or not _GROUP.match(text, sep.end()):
                sep = _wrapped(text, start, at, count, digits < enough, numbered)
            if sep is None:
                break
            here = sep.end()
        group = _GROUP.match(text, here)
        if group is None:
            break
        date = _DATE.match(text, here)
        if count and (
            _AMOUNT.match(text, here)
            or (digits >= enough and (date or _HOUSE.match(text, here)))
            or ((digits >= enough or (count == 1 and digits >= 4)) and _COUNT.match(text, here))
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


def _wrapped(
    text: str, start: int, at: int, count: int, short: bool, numbered: bool
) -> re.Match | None:
    """The line break inside a number still too ``short`` ("account 1234 5678" and "9012" on
    the next line), or before a card's last four; never one before a date, an amount, a
    count or a list number of its own."""
    sep = (_WRAP_NUMBERED if numbered else _WRAP).match(text, at)
    if sep is None:
        return None
    here = sep.end()
    if any(rx.match(text, here) for rx in (_DATE, _AMOUNT, _COUNT, _HOUSE, _RANGE, _TALLY)):
        return None
    if not short:
        fours = _FOURS.fullmatch(text, start, at)
        return sep if fours and at - start == 14 and _LAST_FOUR.match(text, here) else None
    shorter = re.match(r"\d{2,3}(?!\d)", text[here : here + 4])
    if (count == 1 or shorter) and _COUNT_ANY.match(text, here):
        return None  # "5300 bills", "100-150 homes"
    # After one group only, "account 6100" is a heading unless its line is full, or the
    # words say that it is a number ("account number 1234", "5678").
    full = at - (text.rfind("\n", 0, at) + 1) >= _WRAPPED_LINE
    return sep if count > 1 or full or numbered else None


def _luhn(number: str) -> bool:
    total = 0
    for i, digit in enumerate(reversed(re.sub(r"\D", "", number))):
        n = int(digit) * (1 + i % 2)
        total += n - 9 if n > 9 else n
    return total % 10 == 0


def _iban_end(m: re.Match) -> int | None:
    """Where the IBAN that starts here ends (its check digits tell), or None."""
    ends = [p.end() for p in re.finditer(r"\S+", m[0])]
    while ends:
        whole = re.sub(r"\s", "", m[0][: ends[-1]])
        if len(whole) < 15:
            return None
        if int("".join(str(int(c, 36)) for c in whole[4:] + whole[:4])) % 97 == 1:
            return m.start() + ends[-1]
        ends.pop()
    return None


def spans(text: str) -> list[tuple[int, int]]:
    """Where such numbers stand in the text."""
    found = [m.span() for m in _CARD.finditer(text) if _luhn(m[0])]
    found += [(m.start(), end) for m in _IBAN.finditer(text) if (end := _iban_end(m))]
    # An international number has 15 digits at most; a card 19, and some accounts more.
    for lead, least, enough, most in (
        (_ABROAD, 8, 12, 15),
        (_NAMED, 7, 10, 24),
        (_BELOW, 7, 10, 24),
    ):
        for m in lead.finditer(text):
            start, at = m.start(), m.end()
            numbered = lead is not _ABROAD and bool(_SAYS_NUMBER.search(m[0]))
            while (end := _end(text, at, least, enough, most, numbered)) is not None:
                found.append((start, end))
                more = None if lead is _ABROAD else _AND.match(text, end)
                if more is None and lead is _BELOW:
                    more = _NEXT_LISTED.match(text, end)
                    if more is None and _LISTS.search(m[0]):
                        more = _NEXT_LINE.match(text, end)
                if more is None:
                    break
                start = at = more.end()  # "from account 1234-5678-90 to 9876-5432-10"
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
