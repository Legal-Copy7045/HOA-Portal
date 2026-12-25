"""The board's manuals as the help assistant quotes them (D-ASSISTANT-MANUALS, owner 2026-12-23).

The how-tos say how to do a task; the manuals in ``docs/manual`` also say why it works that way
and what happens in an unusual case. A board member's question no how-to or document answers is
looked up in the section the AI picks by its title, and the portal quotes the manual's own words
with the manual and section they come from.

What is quoted is the file's text with the notes to its maintainers taken out: version numbers,
decision numbers and dates, and a setting's internal name, which becomes its label and today's
value. A passage that is about sign-in security, keys, servers or how the portal is built is left
out whole, never trimmed (:data:`PRIVATE`); so is one that still holds such a note
(:data:`LEFTOVER`), so nothing half-cleaned is ever shown.
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass
from functools import cache
from pathlib import Path

from django.conf import settings
from django.utils.text import slugify

from core import policy

log = logging.getLogger("hoa.assistant")

HERE = Path(settings.BASE_DIR) / "docs" / "manual"
# Each manual by its file: what it is called and the permission that covers it. Never
# sysadmin-setup, security or operations: they are about the server.
MANUALS = {
    "board": ("Board manual", "guide.board"),
    "finance": ("Finance manual", "finance.view"),
    "arc": ("ARC manual", "guide.arc"),
    "manager": ("Manager's manual", "guide.manager"),
}
PASSAGE_CHARS = 690  # shown whole as a quote (``assistant.QUOTE_CHARS``)
MAX_SECTIONS = 2  # looked up for one question
MAX_PASSAGES = 20  # of those sections, sent to the AI
MANY = 8  # a section with more paragraphs is listed with what they are about
MAX_TOPICS = 14

PRIVATE = re.compile(
    r"\b(?:passkeys?|app check|fresh[ -]checks?|passwords?|"
    r"sign-in (?:methods?|resets?)|(?:re-?)?authenticat\w*|"
    r"recover(?:y|ing) (?:wait|code|method)\w*|recovery|two-step|"
    r"servers?|scripts?|command line|commands?|docker|databases?|back-?ups?|cloudflare|tunnel|"
    r"API|(?<!arrow )keys?|"
    r"encrypt\w*|hash(?:es|ed)?|fingerprints?|certificate is set|seal certificate|"
    r"audit log|background (?:worker|jobs?)|SES|SMTP\w*|DNS|IP address\w*|network|"
    r"activation codes?|security level|system status|error reports?|pre-launch|initial setup mode|"
    r"error signatures?|repository|source code)\b",
    re.I,
)
_DATE = r"20\d\d-\d\d-\d\d"
_VERSION = r"0\.\d{2,3}(?:\.\d+)?"
_DECISION = r"D-[A-Z][A-Z0-9-]+|D\d{1,3}(?:-\w+)?"
LEFTOVER = re.compile(
    rf"`|\b(?:{_DATE}|{_DECISION})\b|(?<![\d.$]){_VERSION}(?![\d%])|\.md\b|docs/|\]\(|\*\*|"
    r"\b(?:Medium|High|Low) (?:preset|\$)|\bdefault \d|(?<![/@.\w])[a-z]+\.[a-z]+_[a-z_]+\b"
)
# A note inside brackets, between commas or semicolons, that is only for the maintainers.
_NOTE = re.compile(
    rf"^(?:(?:since|before|renamed|simplified|owner(?: decision)?|review|claims review|always on "
    rf"since|until|in|now|and|see)\s+)*(?:{_VERSION}|{_DATE}|{_DECISION}|`[a-z_]+\.[a-z_*]+`)"
    r"(?:\s+review)?$",
    re.I,
)
_BRACKETS = re.compile(r"\s*\(([^()]*)\)")
# A setting's internal name, with or without its marks, and the manual's example of its value.
_RULE = re.compile(
    r"`?(?<![/@.\w])([a-z_]+\.[a-z_]+)\b(?!\*)`?"
    r"(?:\s*\((?:default )?(?:\$?\d[^()]*|on|off|yes|no|none)\))?"
)
_ROW_VALUE = re.compile(r"`=([a-z_.]+)`")
_DEFAULT = re.compile(r"\s*\(default [^()]*\)|,? default (?:\d+|[a-z]+)(?=[),;])")
# A switch as the manual found it: "(feature Checks, on)", "Petty cash (off)".
_SWITCHED = re.compile(
    r"\s*\((?:feature )?(?:on|off)(?: by default)?\)|(?<=[a-z]), (?:on|off)(?=\))|"
    r"(?<=\()(?:on|off), (?=[a-z])"
)
_FEATURE = re.compile(r"\b[Ff]eatures?:? \**([A-Z][\w' &-]+)")
# The features a whole section belongs to: "Feature: Petty cash" or "(feature Reserve plan, on)"
# in its opening paragraph, unless that says a part of it needs none. "Feature **Liens**" there
# is about that part alone.
_WHOLE = re.compile(r"\b[Ff]eatures?(?:: \**| )([A-Z][\w', &-]+)")
_NAMED = re.compile(r"(\b[Ff]eatures?:? \**)([A-Z][\w', &-]*\w)")
# How a piece starts that leans on the one before it, which was left out.
_LEANS = re.compile(
    r"(?:It|Its|That|This|They|Their|These|Those|The same|While it|Then|From then on|Until then|"
    r"Otherwise|Either|Both|After that)\b"
)
OFF = " (switched off on this portal)"
NOW_OFF = " (switched off now)"
_BLOCK = re.compile(r"^\s*(?:[-*]|\d{1,2}\.)\s+")
_LEAD = re.compile(r"^\*\*([^*]{3,70}?)[.:]?\*\*")
_SENTENCE = re.compile(r"(?<=[.!?;:])\s+(?=[A-Z\u201c\"*0-9])")


@dataclass(frozen=True)
class Section:
    key: str
    manual: str  # the file's name in MANUALS
    title: str
    blocks: tuple[str, ...]  # paragraphs, list items and table rows, as written

    @property
    def label(self) -> str:
        return f"{MANUALS[self.manual][0]}: {self.title}"

    @property
    def listed(self) -> str:
        """The line the AI picks from: a long section also says what its paragraphs are about."""
        if len(self.blocks) <= MANY:
            return self.label
        leads = (_LEAD.match(_BLOCK.sub("", b)) for b in self.blocks if _quotable(b, live=False))
        topics = [_plain(_SWITCHED.sub("", _without_notes(m.group(1)))) for m in leads if m]
        topics = [t for t in topics if t != "Where" and _clean(t)]
        return f"{self.label} ({'; '.join(topics[:MAX_TOPICS])})" if topics else self.label


@dataclass(frozen=True)
class Passage:
    """A quotable piece, as the answer code reads any passage; never in the library's table."""

    label: str
    text: str
    section_title: str
    url: str = ""  # the manuals have no page of their own
    source: str = "manual"
    kind: str = "manual"
    section: str = ""
    amends: str = ""
    dated: object = None


def _is_setting(name: str) -> bool:
    from community import rules

    return name.strip("` ") in rules.REGISTRY


def _without_notes(text: str) -> str:
    """Brackets without the parts that are only for the maintainers; a setting's name stays, to
    become its value today."""

    def tidy(m: re.Match) -> str:
        parts = re.split(r"([;,]\s+)", m.group(1))
        kept = [p for p in parts[::2] if _is_setting(p) or not _NOTE.match(p.strip())]
        if len(kept) == len(parts[::2]):
            return m.group(0)
        inside = ", ".join(p.strip() for p in kept)
        return f" ({inside})" if inside else ""

    return _BRACKETS.sub(tidy, text)


@cache
def _settings_by_label() -> dict[str, str]:
    from community import rules

    return {spec.label: key for key, spec in rules.REGISTRY.items()}


def _table_rows(lines: list[str]) -> list[str]:
    """A table's rows as sentences: "**First cell**: second", or with the columns' headings when
    there are several ("**Invoices**: The manager can: enter; The board decides: approve"), so a
    row never reads as if one column's words belonged to another. A column of defaults is left
    out: a row about a setting carries the setting's name instead, for its value today."""
    rows = [[c.strip() for c in line.strip().strip("|").split("|")] for line in lines]
    skip, heads = None, []
    if len(rows) > 2 and set("".join(rows[1])) <= set("-: "):
        skip = rows[0].index("Default") if "Default" in rows[0] else None
        if len(rows[0]) - (skip is not None) > 2:
            heads = [c.replace("**", "") for c in rows[0]]
        rows = rows[2:]
    out = []
    for r in rows:
        first = r[0].replace("**", "")
        rest = [
            f"{heads[i]}: {c}" if i < len(heads) and heads[i] else c
            for i, c in enumerate(r)
            if i and i != skip and c.strip("\u2014\u2013- ")
        ]
        value = ""
        if skip is not None and first in _settings_by_label():
            value = f" (now: `={_settings_by_label()[first]}`)"  # filled in by _with_settings
        if first and (rest or value):
            out.append(f"**{first}**{value}: " + "; ".join(rest))
    return out


def _blocks(lines: list[str]) -> tuple[str, ...]:
    out: list[str] = []
    table: list[str] = []
    fresh = True
    for line in [*lines, ""]:
        if line.lstrip().startswith("|"):
            table.append(line)
            continue
        if table:
            out += _table_rows(table)
            table, fresh = [], True
        if not line.strip() or line.startswith("!["):
            fresh = True
        elif fresh or _BLOCK.match(line):
            out.append(line.strip())
            fresh = False
        else:
            out[-1] += " " + line.strip()
    return tuple(out)


def _heading(text: str) -> str:
    text = re.sub(r"\s*\(feature [^()]*\)", "", _without_notes(text))
    return _SWITCHED.sub("", text).strip()


def parse(manual: str, text: str) -> list[Section]:
    out = []
    parts = re.split(r"(?m)^(#{1,3}) (.+)$", text)
    for level, heading, body in zip(parts[1::3], parts[2::3], parts[3::3], strict=True):
        title = "Introduction" if level == "#" else _heading(heading)
        blocks = _blocks(body.splitlines())
        if blocks and _clean(title):
            out.append(Section(f"{manual}-{slugify(title)}", manual, title, blocks))
    return out


@cache
def all_sections() -> tuple[Section, ...]:
    out: list[Section] = []
    for manual in MANUALS:
        path = HERE / f"{manual}.md"
        if path.exists():
            out += parse(manual, path.read_text(encoding="utf-8"))
        else:  # left out of the image: ``.dockerignore`` must let these files in
            log.error("assistant manual missing", extra={"manual": manual})
    return tuple(s for s in out if any(_quotable(b, live=False) for b in s.blocks))


def sections_for(user, *, board_view: bool) -> list[Section]:
    """The sections a board member may be quoted, in the board view; none for anyone else."""
    if not board_view or policy.BOARD not in policy.roles_for(user).groups:
        return []
    mine = {m for m, (_name, permission) in MANUALS.items() if policy.can(user, permission)}
    return [s for s in all_sections() if s.manual in mine]


def _value(spec) -> str:
    from community import rules

    return rules.value_display(spec, rules.rule(spec.key)) or "not set"


def _with_settings(text: str) -> str:
    """A setting's internal name as its label and today's value, in place of the manual's
    example of it: a quote never states a default the board has changed."""
    from community import rules

    def today(m: re.Match) -> str:
        spec = rules.REGISTRY.get(m.group(1))
        if spec is None:
            return m.group(0)  # a permission or an address: LEFTOVER leaves the passage out
        return f"\u201c{spec.shown_label}\u201d (now: {_value(spec)})"

    text = _ROW_VALUE.sub(lambda m: _value(rules.REGISTRY[m.group(1)]), text)

    if not any(_is_setting(m.group(1)) for m in _RULE.finditer(text)):
        return text
    return _DEFAULT.sub("", _RULE.sub(today, text))


def _known(name: str) -> bool:
    from core import features

    return name.strip() in {f.label for f in features.FEATURES}


def _is_off(*names: str) -> bool:
    """One of these is a feature of the portal that is switched off."""
    from core import features

    keys = {f.label: f.key for f in features.FEATURES}
    return any(n in keys and not features.enabled(keys[n]) for n in (x.strip() for x in names))


def _plain(text: str) -> str:
    text = _BLOCK.sub("", text)
    text = re.sub(r"\[([^\]]+)\]\(#[^)]*\)", r"\1", text)
    text = re.sub(r"`(/[a-z/]+)`", r"\1", text)  # an address on the portal
    text = re.sub(r"(?<!\*)\*([^*\n]+)\*(?!\*)", r"\1", text)
    return re.sub(r"\s+", " ", text.replace("**", "")).strip()


def _whole(parts: list[str]) -> list[str]:
    """Parts cut inside brackets or quotation marks are joined again."""
    out: list[str] = []
    for part in parts:
        last = out[-1] if out else ""
        if last.count("(") > last.count(")") or last.count('"') % 2:
            out[-1] = f"{last} {part}"
        else:
            out.append(part)
    return out


def _pieces(text: str) -> list[str]:
    """A long paragraph cut between sentences, so that each piece is shown whole."""
    out, buf = [], ""
    sentences = [
        part
        for sentence in _SENTENCE.split(text)
        for part in (
            re.split(r"(?<=;)\s+", sentence) if len(sentence) > PASSAGE_CHARS else [sentence]
        )
    ]
    for sentence in _whole(sentences):
        if buf and len(buf) + len(sentence) + 1 > PASSAGE_CHARS:
            out.append(buf)
            buf = ""
        buf = f"{buf} {sentence}".strip()
    return [*out, buf] if buf else out


def _clean(text: str) -> bool:
    return not PRIVATE.search(text) and not LEFTOVER.search(text)


def _quotable(block: str, *, live: bool = True) -> list[str]:
    """What may be quoted of a paragraph. ``live``: with today's settings in it; without, only to
    tell whether there is anything at all."""
    lead = _LEAD.match(_BLOCK.sub("", block))
    if lead and PRIVATE.search(lead.group(1)):
        return []  # a paragraph about sign-in methods: none of it
    text = _SWITCHED.sub("", _without_notes(block))
    text = _with_settings(text) if live else _RULE.sub("", _ROW_VALUE.sub("", text))
    out, dropped = [], False
    for piece in _pieces(_plain(text)):
        # A piece that leans on one left out ("The same when...") goes with it.
        dropped = not _clean(piece) or (dropped and bool(_LEANS.match(piece)))
        if not dropped:
            out.append(piece)
    return out


def passages(section: Section) -> list[Passage]:
    """The section's quotable pieces, in order, with today's settings in them. What is about a
    feature that is switched off says so."""

    def about(text: str) -> list[str]:
        lead = _LEAD.match(_BLOCK.sub("", text))
        return [*_FEATURE.findall(text), *([_SWITCHED.sub("", lead.group(1))] if lead else [])]

    title = re.sub(r"\s*\(.*", "", section.title)
    where = section.blocks[0] if section.blocks[0].startswith("**Where") else ""
    whole = [] if "needs no feature" in where else _WHOLE.findall(where)
    named = [n for names in whole for n in names.split(",") if _known(n)]
    all_off = _is_off(title) or bool(named and all(_is_off(n) for n in named))

    def piece(block: str) -> tuple[str, str]:
        """The label and the text: a section's opening paragraph says beside its name which of
        the features it names is off; any other paragraph about one is marked as a whole."""
        if all_off:
            return section.label + OFF, block
        if block == where:
            return section.label, _NAMED.sub(
                lambda m: m[1] + ",".join(n + NOW_OFF * _is_off(n) for n in m[2].split(",")),
                block,
            )
        return section.label + (OFF if _is_off(*about(block)) else ""), block

    return [
        Passage(label, p, section.title)
        for label, block in map(piece, section.blocks)
        for p in _quotable(block)
    ]


def choose(question: str, sections: list[Section]) -> list[Passage]:
    """The pieces of the picked sections to answer from, in the manual's order: all of them, or
    in a long section those that share the most words with the question."""
    found = [p for s in sections[:MAX_SECTIONS] for p in passages(s)]
    if len(found) <= MAX_PASSAGES:
        return found
    words = {w[:5] for w in re.findall(r"[a-z]{4,}", question.lower())}

    def shared(p: Passage) -> int:
        return len(words & {w[:5] for w in re.findall(r"[a-z]{4,}", p.text.lower())})

    best = sorted(range(len(found)), key=lambda i: (-shared(found[i]), i))[:MAX_PASSAGES]
    return [found[i] for i in sorted(best)]
