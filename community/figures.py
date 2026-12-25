"""The figures in a permission ("sheds under ten feet are permitted"), read from an answer of the
help assistant and from the rule it rests on, so that a misread size or count is never shown as
allowed (#553). Read narrowly: what can't be told for sure doesn't match, and the assistant then
gives no answer, the safer mistake."""

from __future__ import annotations

import re
from dataclasses import dataclass
from fractions import Fraction

# The figures: "under ten feet", "120 square feet or less", "at most 3 dogs".
_SECTION_REF = re.compile(
    r"^\W*\d+(?:(?:\.\d+)+[.)]?|[.)])(?=\s+(?-i:[A-Z]))"
    r"|(?:\b(?:sections?|sec\.|articles?|art\.|paragraphs?|exhibits?|chapters?)|\u00a7+)"
    r"\s*\d++[\w.]*+(?:\(\w+\))*+(?!\s*(?:feet|foot|ft|inch|in\b|yards?|yd|square|sq|cubic|cu\b"
    r"|['\"\u2019\u201d\u2032\u2033]))",
    re.I,
)
_FRACTION = r"\d++[\s-]+\d++/\d++|\d++/\d++|\d++[\u00bc-\u00be]|[\u00bc-\u00be]"
_UNITS = ("one", "two", "three", "four", "five", "six", "seven", "eight", "nine")
_TEENS = ("ten", "eleven", "twelve", "thirteen", "fourteen", "fifteen", "sixteen", "seventeen")
_TEENS += ("eighteen", "nineteen")
_TENS = ("twenty", "thirty", "forty", "fifty", "sixty", "seventy", "eighty", "ninety")
_VALUES = {
    **{w: n for n, w in enumerate(_UNITS, 1)},
    **{w: n for n, w in enumerate(_TEENS, 10)},
    **{w: n * 10 for n, w in enumerate(_TENS, 2)},
}
_SMALL = (
    rf"(?:(?:{'|'.join(_TENS)})(?:[\s-]+(?:{'|'.join(_UNITS)}))?|{'|'.join([*_TEENS, *_UNITS])})"
)
_BIG = r"(?:hundred|thousand|dozen)"
# "One" counts a thing only before its name: not "you can build one", "no one", "one of them".
_ONE = (
    r"(?<!\bno )\bone\b(?=[\s-]+[a-z])(?!\s+(?:of|in|on|at|if|as|to|by|for|with|without|under|over|"
    r"and|or|but|who|that|may|can|must|is|when|after|before|behind|there|here|yourself)\b)"
)
_FIGURE = re.compile(
    rf"(?:{_FRACTION}|(?<![\w.])\d++(?:,\d++)*+(?:\.\d++)?+"
    rf"|\b(?:(?:a\s+|{_SMALL}[\s-]+)?{_BIG}(?:[\s-]+(?:and\s+)?(?:{_SMALL}[\s-]+)?{_BIG})*"
    rf"(?:[\s-]+(?:and\s+)?{_SMALL})?|(?!one\b){_SMALL})\b|{_ONE})"
    r"(?!\s*(?:st|nd|rd|th)\b)",
    re.I,
)
_ORDINAL = re.compile(r"\b\d+(?:st|nd|rd|th)\b", re.I)
_BY = re.compile(
    r"(?<=\d)(\s?(?:ft|feet|['\"\u2019\u201d\u2032\u2033])?)\s*[x\u00d7]\s*(?=\d)", re.I
)
# "12 by 9 feet": the first figure is in feet too. "6 by 9 in the yard" names no unit.
_NUMBER = r"\d[\d.,/\u00bc-\u00be]{0,12}"
_SHARED_UNIT = re.compile(
    rf"(?<![\w.,/])({_NUMBER})\s{{0,3}}(?=by\s(?:{_NUMBER}\s{{0,3}}by\s){{0,2}}{_NUMBER}"
    r"[\s-]?((?:feet|foot|ft|inch(?:es)?|yards?|yds?)\b"
    r"|['\"\u2019\u201d\u2032\u2033](?!['\w])))",
    re.I,
)
_BELOW, _BELOW_OR_AT, _ABOVE, _ABOVE_OR_AT = "<", "<=", ">", ">="
# Written another way, read the same: clock times, signs.
_WRITTEN = (
    # The stop after "p.m." stays where the sentence ends with it (review SIR-3701).
    (
        re.compile(
            r"\b([ap])\.\s?m\b\.(?=\s+(?!(?:Mon|Tue|Wed|Thu|Fri|Sat|Sun)[a-z]*\b)(?-i:[A-Z])|\s*$)",
            re.I,
        ),
        r"\1m.",
    ),
    (re.compile(r"\b([ap])\.\s?m\b\.?", re.I), r"\1m"),
    (re.compile(r"(?<=\d):00\b"), ""),
    (re.compile(r"<=|\u2264"), " at most "),
    (re.compile(r">=|\u2265"), " at least "),
    (re.compile(r"<"), " less than "),
    (re.compile(r">"), " more than "),
    (re.compile(r"\b(?:less|fewer|smaller) than or equal to\b", re.I), "at most"),
    (re.compile(r"\b(?:more|greater|larger) than or equal to\b", re.I), "at least"),
)
# Words that turn a figure round ("30 days before", "over about 10"). Those not read with their
# figure must be the same ones in the answer and in the rule.
_TURNS = frozenset(
    """above after before below beneath beyond equal exceed exceeding exceeds fewer following from
    greater larger least less max maximum min minimum more most over prior since smaller till under
    until""".split()  # noqa: SIM905
)
_LIMIT_BEFORE = tuple(
    (
        re.compile(
            rf"\b(?:{words})\s+(?:(?:of|to|be|is|a|an|the|about|only|just"
            r"|height|width|size)\s+)*$",
            re.I,
        ),
        kind,
    )
    for words, kind in (
        (
            r"(?:no|not)\s+(?:more|greater|larger|bigger|taller|higher|longer|wider|deeper|heavier)"
            r"\s+than|(?:not|never|without)\s+(?:over|above|exceed(?:ing)?|to\s+exceed)|up\s+to"
            r"|at\s+most|within|max(?:imum)?|limit(?:ed)?",
            _BELOW_OR_AT,
        ),
        (
            r"(?:no|not)\s+(?:less|fewer|smaller|shorter|lower|narrower)\s+than"
            r"|not\s+(?:under|below)|at\s+least|min(?:imum)?",
            _ABOVE_OR_AT,
        ),
        (
            r"under|below|beneath|(?:less|fewer|smaller|shorter|lower|narrower|lighter)\s+than",
            _BELOW,
        ),
        (
            r"over|above|beyond|exceed(?:s|ing)?|(?:more|greater|larger|bigger|taller|higher|longer"
            r"|wider|deeper|heavier)\s+than",
            _ABOVE,
        ),
    )
)
_LIMIT_AFTER = (
    (
        re.compile(
            r"^(?:\s+[a-z]+){0,3}?\s+(?:or|and)\s+(?:less|under|below|fewer|smaller|shorter|lower"
            r"|narrower|lighter)\b|^(?:\s+[a-z]+){0,2}?\s+(?:max(?:imum)?|at\s+most)\b",
            re.I,
        ),
        _BELOW_OR_AT,
    ),
    (
        re.compile(
            r"^(?:\s+[a-z]+){0,3}?\s+(?:or|and)\s+(?:more|over|above|greater|larger|bigger|taller"
            r"|higher|longer|wider|deeper|heavier|up)\b"
            r"|^(?:\s+[a-z]+){0,2}?\s+(?:min(?:imum)?|at\s+least)\b",
            re.I,
        ),
        _ABOVE_OR_AT,
    ),
)
_OR_LESS = re.compile(
    r"^((?:[\s-]+[a-z.]+){0,4}?)\s+(?:or|and)\s+(?:less|fewer|smaller|shorter|lower|narrower"
    r"|lighter|more|greater|larger|bigger|taller|higher|longer|wider|deeper|heavier)\b",
    re.I,
)
_UNITS_OF = tuple(
    (re.compile(rf"^[\s-]*(?:{words})", re.I), unit)
    for words, unit in (
        (r"(?:square|sq\.?)[\s-]*(?:feet|foot|ft)\b", "sqft"),
        (r"(?:square|sq\.?)[\s-]*(?:yards?|yds?)\b", "sqyd"),
        (r"(?:square|sq\.?)[\s-]*(?:inch(?:es)?|in)\b", "sqin"),
        (r"(?:cubic|cu\.?)[\s-]*(?:feet|foot|ft)\b", "cuft"),
        (r"(?:cubic|cu\.?)[\s-]*(?:yards?|yds?)\b", "cuyd"),
        (r"am\b", "am"),
        (r"pm\b", "pm"),
        (r"(?:feet|foot|ft)\b|['\u2019\u2032](?!['\w])", "ft"),
        (r"inch(?:es)?\b|[\"\u201d\u2033]", "in"),
        (r"(?:yards?|yds?)\b", "yd"),
        (r"(?:%|percent\b|per\s+cent\b)", "%"),
        (r"(?:pounds?|lbs?)\b", "lb"),
        (r"hours?\b", "hour"),
        (r"days?\b", "day"),
        (r"weeks?\b", "week"),
        (r"months?\b", "month"),
        (r"years?\b", "year"),
        *(
            (rf"{u}\b", u)
            for u in ("m", "cm", "mm", "km", "kg", "g", "oz", "ml", "gal", "mi", "qt")
        ),
    )
)
_ACROSS = (
    (re.compile(r"\b(?:tall|high|height)\b", re.I), "tall"),
    (re.compile(r"\b(?:wide|width)\b", re.I), "wide"),
    (re.compile(r"\b(?:long|length)\b", re.I), "long"),
    (re.compile(r"\b(?:deep|depth)\b", re.I), "deep"),
)


@dataclass(frozen=True)
class Limit:
    """One figure in a permission: which side of it, how much, of what and which way."""

    value: Fraction
    side: str
    unit: str
    way: str

    def allowed_by(self, rule: Limit) -> bool:
        """The rule says this same figure. "Under 10" keeps to a rule of "up to 10", not the
        other way round. Anything the two say differently does not match."""
        tighter = (self.side, rule.side) in ((_BELOW, _BELOW_OR_AT), (_ABOVE, _ABOVE_OR_AT))
        return (
            self.value == rule.value
            and (self.side == rule.side or tighter)
            and self.unit == rule.unit
            and (self.way == rule.way or not (self.way and rule.way))
        )


_VULGAR = {"\u00bc": Fraction(1, 4), "\u00bd": Fraction(1, 2), "\u00be": Fraction(3, 4)}


def _figure_value(figure: str) -> Fraction | None:
    figure = figure.lower().rstrip(",")
    if not figure[0].isdigit() and figure[0] not in _VULGAR:
        return _words_value(figure)
    total = Fraction(0)
    for part in re.findall(r"\d+/\d+|[\d,]+(?:\.\d+)?|[\u00bc-\u00be]", figure):
        try:
            total += _VULGAR[part] if part in _VULGAR else Fraction(part.replace(",", ""))
        except (ValueError, ZeroDivisionError):
            return None
    return total


def _words_value(words: str) -> Fraction:
    total = part = 0
    for word in re.split(r"[\s-]+", words):
        if word in ("hundred", "dozen"):
            part = (part or 1) * (100 if word == "hundred" else 12)
        elif word == "thousand":
            total, part = total + (part or 1) * 1000, 0
        else:
            part += _VALUES.get(word, 0)
    return Fraction(total + part)


def _by(text: str) -> str:
    return _SHARED_UNIT.sub(r"\1 \2 ", _BY.sub(r"\1 by ", text))


def plain(text: str) -> str:
    """``text`` with its figures written one way: "8 a.m." as "8 am", "two (2) dogs" as "two
    dogs", "12x9" as "12 by 9". Done before the text is cut into sentences."""
    text = text or ""
    for pattern, words in _WRITTEN:
        text = pattern.sub(words, text)
    return _TWICE.sub(_once, text)


_TWICE = re.compile(
    rf"({_FIGURE.pattern})([\s-]{{0,3}}(?:(?:square|cubic|sq|cu)\b\.?\s?)?[a-z]{{0,8}})\s?"
    rf"\(\s?({_FIGURE.pattern})([^()]{{0,20}})\)",
    re.I,
)


def _unit(after: str) -> str:
    return next((name for pattern, name in _UNITS_OF if pattern.match(after)), "")


def _once(m: re.Match) -> str:
    """ "ten (10) feet", "six feet (6')": the figure in brackets repeats the one before it."""
    unit, again = _unit(m.group(2)), _unit(m.group(4))
    same_unit = unit == again or not again or not m.group(2).strip()
    if (
        _figure_value(m.group(1)) == _figure_value(m.group(3))
        and same_unit
        and (again or not m.group(4).strip())
    ):
        if again and not unit:  # "six (6 inches)": the unit is in the brackets
            # The stop of "(6 ft.)" isn't the end of the sentence ("six (6 ft.) if approved").
            return m.group(3) + m.group(4).rstrip(" .") + m.group(2)
        return m.group(1) + m.group(2)
    return m.group(0)


def _turns(text: str) -> list[str]:
    return sorted(w for w in re.findall(r"[a-z]+", taken_out(text).lower()) if w in _TURNS)


def limits(text: str) -> list[Limit] | None:
    """The figures in a clause, or None when one can't be read. Section numbers are left out."""
    text = _by(_SECTION_REF.sub(" ", text or ""))
    if re.search(r"\d", _ORDINAL.sub(" ", _FIGURE.sub(" ", text))):
        return None  # ".5", "R5"
    found = list(_FIGURE.finditer(text))
    out = []
    for n, m in enumerate(found):
        value = _figure_value(m.group(0))
        if value is None:
            return None
        before = text[found[n - 1].end() if n else 0 : m.start()]
        after = text[m.end() : found[n + 1].start() if n + 1 < len(found) else len(text)]
        unit, rest = "", after
        for pattern, name in _UNITS_OF:
            if u := pattern.match(after):
                unit, rest = name, after[u.end() :]
                break
        side = next((kind for p, kind in _LIMIT_BEFORE if p.search(before)), "") or next(
            (kind for p, kind in _LIMIT_AFTER if p.search(rest)), ""
        )
        near = re.match(r"[\s-]*(?:in\s+)?\w*", rest).group(0)
        lead = " ".join(before.split()[-5:]) if not n else ""
        way = next((w for p, w in _ACROSS if p.search(near)), "") or next(
            (w for p, w in _ACROSS if p.search(lead)), ""
        )
        out.append(Limit(value, side, unit, way))
    return out


def same(clause: str, summary: str, question: str, sentence: str, stated: str) -> bool:
    """The permitting clause of an answer says no figure the rule's sentence doesn't, and the
    answer leaves none of the rule's out: "sheds under 20 feet are allowed", or just "sheds are
    allowed", is not what "sheds under ten feet are permitted" says (#553). ``stated``: the
    parts of the answer about the same thing, where the rule's figures must stand; a figure
    anywhere in the ``summary`` must be one of the rule's. A figure in the
    question that the rule doesn't have ("a 20 foot shed") gets no yes either. What can't be
    told for sure doesn't match."""
    read = [limits(t) for t in (clause, sentence, summary, question, stated)]
    if any(found is None for found in read):
        return False
    said, rule, whole, asked, about_it = read
    with_figures = [clause, *(s for s in re.split(r"[.;!?]+\s+", summary) if limits(s))]
    if (said or rule) and any(_turns(s) != _turns(sentence) for s in with_figures):
        return False
    if (
        # Which figure is for what can't be told, so only the same figures in the same order.
        len(rule) > 1
        and any(not limit.way for limit in (*said, *rule))
        and (
            len(said) != len(rule)
            or not all(a.allowed_by(b) for a, b in zip(said, rule, strict=True))
        )
    ):
        return False
    return (
        all(any(limit.allowed_by(r) for r in rule) for limit in (*said, *whole))
        and all(any(limit.allowed_by(r) for limit in about_it) for r in rule)
        and {(limit.value, limit.unit) for limit in asked}
        <= {(limit.value, limit.unit) for limit in rule}
    )


def taken_out(text: str) -> str:
    """``text`` without its figures, the words that say which side of them ("less than 10",
    "10 feet or less") and section numbers."""
    text = _by(_SECTION_REF.sub(" ", text or ""))
    out = ""
    parts = _FIGURE.split(text)
    for n, part in enumerate(parts):
        if n:
            part = _OR_LESS.sub(r"\1 ", part, count=1)
        if n < len(parts) - 1:
            for pattern, _side in _LIMIT_BEFORE:
                part = pattern.sub(" ", part)
        out += " " + part
    return out
