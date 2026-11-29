"""Drafting and checking the President's letter (D128).

* ``brief``: the style brief sent to Gemini with the facts sheet (tone,
  length, the four headings, "every number from the sheet", the board
  member's own notes).
* ``template_draft``: the letter written from the facts sheet alone, used
  when no Gemini key is configured or the service fails.
* ``check_numbers``: every number in the draft (amounts, percentages,
  counts, dates) must appear in the facts sheet, allowing formatting
  differences ($1,234.00 = 1234 = $1,234); the rest are "unverified" and
  flagged in the editor.
* ``blocks`` / ``highlighted``: the letter's plain format ("## " headings,
  paragraphs, "- " bullet lines), never HTML, for the page, the PDF and the
  email.
"""

from __future__ import annotations

import json
import re
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation

from django.utils.html import escape
from django.utils.safestring import mark_safe

from governance import letter_facts

HEADINGS = ("The year in review", "Our finances", "Looking ahead", "Thank you")
LENGTHS = (400, 600, 800)
MAX_BODY = 12_000
MAX_NOTES = 1_500
TONES = {
    "warm": "warm and friendly",
    "formal": "formal and businesslike, still in plain English",
    "upbeat": "upbeat and encouraging",
}


def brief(*, tone: str, length_words: int, notes: str) -> str:
    low, high = max(length_words - 100, 300), length_words + 100
    text = (
        "You help the volunteer board president of a homeowners association write the "
        "annual President's Letter to every homeowner, about the year that just ended and "
        "the year ahead.\n"
        f"Style: {TONES.get(tone, TONES['warm'])}; plain English a neighbor would use; "
        f"about {length_words} words ({low} to {high}).\n"
        "Use exactly these four headings, in this order, each on its own line starting "
        "with '## ': " + " / ".join(HEADINGS) + ".\n"
        "Under each heading write short paragraphs. You may use a short list with lines "
        "starting '- '. No other formatting: no bold, no links, no tables, no HTML.\n"
        "Facts: use only the facts in the JSON facts sheet. Every number you write "
        "(money amounts, percentages, counts, dates) must appear in the facts sheet "
        "exactly as it is written there. Do not add, subtract, round, total, average or "
        "estimate any number, and do not invent anything. If something is not in the "
        "sheet, leave it out.\n"
        "Never name or describe any person, home, address or owner. Do not add a "
        "greeting line with a name, a signature or a sign-off: the signature is added "
        "afterwards.\n"
    )
    if notes.strip():
        text += (
            "The president asks you to work in these points in their own spirit (they "
            "contain no numbers you may use unless the facts sheet has them):\n"
            + notes.strip()
            + "\n"
        )
    return text


def facts_json(sheet: dict) -> str:
    return json.dumps(letter_facts.for_ai(sheet), indent=1, ensure_ascii=False)


# --- Template draft (no AI) --------------------------------------------------------------


def _sentence(item: dict) -> str:
    value = item["value"]
    if isinstance(value, list):
        return ""
    return f"{item['label']}: {value}."


def template_draft(sheet: dict, *, notes: str = "") -> str:
    """A plain draft from the facts alone: every number comes from the sheet."""
    year = sheet.get("fiscal_year")
    name = sheet.get("association") or "our association"
    by_key = {s["key"]: s for s in sheet.get("sections", [])}
    intro = {
        "year": (
            f"Dear neighbors, as {year} comes to a close, here is a short look back at the "
            f"year for {name}, how our finances stand, and what lies ahead."
        ),
        "finances": "Here is where our money came from and where it went.",
        "ahead": "Here is what the board is planning for the coming year.",
    }
    out: list[str] = []
    for (key, _title), heading in zip(letter_facts.SECTIONS, HEADINGS[:3], strict=True):
        section = by_key.get(key, {"items": []})
        out.append(f"## {heading}")
        out.append(intro[key])
        lines = [s for s in (_sentence(i) for i in section["items"]) if s]
        if lines:
            out.append(" ".join(lines))
        for item in section["items"]:
            if isinstance(item["value"], list) and item["value"]:
                out.append(f"{item['label']}:")
                out.append("\n".join(f"- {v}" for v in item["value"]))
    out.append(f"## {HEADINGS[3]}")
    if notes.strip():
        out.append(notes.strip())
    out.append(
        "Thank you to everyone who served on the board and its committees, volunteered, "
        "or simply looked out for a neighbor this year. It is your community, and the board "
        "is glad to hear from you at any time."
    )
    return "\n\n".join(out)


# --- Numbers -----------------------------------------------------------------------------

_NUMBER = re.compile(r"\$?\d[\d,]*(?:\.\d+)?\s?%?")


def _tokens(text: str):
    """(start, end, raw, Decimal) for each number in ``text``: "$1,234.50",
    "92.5%", "44", "2027". A number glued to letters ("FY2025", "3rd",
    "2nd") is skipped; a trailing comma belongs to the sentence."""
    for m in _NUMBER.finditer(text):
        start, raw = m.start(), m.group(0).rstrip()
        while raw and raw[-1] == ",":
            raw = raw[:-1]
        end = start + len(raw)
        before = text[start - 1] if start else ""
        after = text[end] if end < len(text) else ""
        if (before and (before.isalnum() or before in "._")) or after.isalpha() or after == "_":
            continue
        digits = raw.replace("$", "").replace(",", "").replace("%", "").strip()
        try:
            value = Decimal(digits)
        except InvalidOperation:
            continue
        yield start, end, raw, value


def _forms(value: Decimal) -> set[Decimal]:
    """A fact's number and the forms a draft may write it in: as is, and
    rounded to a whole number ($1,234.56 as $1,235; 92.5% as 93%)."""
    out = {value.normalize()}
    out.add(value.quantize(Decimal(1), rounding=ROUND_HALF_UP).normalize())
    return out


def allowed_numbers(sheet: dict) -> set[Decimal]:
    allowed: set[Decimal] = set()
    for text in letter_facts.all_text(sheet):
        for _s, _e, _raw, value in _tokens(text):
            allowed |= _forms(value)
    for key in ("fiscal_year", "next_year"):
        if isinstance(sheet.get(key), int):
            allowed.add(Decimal(sheet[key]))
    for key in ("year_start", "year_end"):
        for _s, _e, _raw, value in _tokens(str(sheet.get(key, ""))):
            allowed.add(value.normalize())
    return allowed


def check_numbers(text: str, sheet: dict) -> list[str]:
    """The numbers in ``text`` the facts sheet does not hold, as written
    (each once, in order)."""
    allowed = allowed_numbers(sheet)
    out: list[str] = []
    for _s, _e, raw, value in _tokens(text):
        if value.normalize() not in allowed and raw not in out:
            out.append(raw)
    return out


def missing_headings(text: str) -> list[str]:
    found = {line[3:].strip().casefold() for line in text.splitlines() if line.startswith("## ")}
    return [h for h in HEADINGS if h.casefold() not in found]


# --- The letter's plain format -----------------------------------------------------------


def clean(text: str) -> str:
    """Normalise a draft: no carriage returns, trailing spaces or markup
    beyond "## " headings and "- " bullets; at most ``MAX_BODY`` characters."""
    text = (text or "").replace("\r\n", "\n").replace("\r", "\n")
    lines = []
    for line in text.split("\n"):
        line = line.rstrip()
        stripped = line.lstrip()
        if stripped.startswith("#"):
            line = "## " + stripped.lstrip("#").strip().strip("*").strip()
        elif stripped.startswith(("* ", "• ")):
            line = "- " + stripped[2:].strip()
        line = line.replace("**", "").replace("__", "")
        lines.append(line)
    out = "\n".join(lines).strip()
    return re.sub(r"\n{3,}", "\n\n", out)[:MAX_BODY]


def blocks(text: str) -> list[tuple[str, object]]:
    """("heading", str), ("para", str) and ("bullets", [str]) blocks."""
    out: list[tuple[str, object]] = []
    para: list[str] = []
    bullets: list[str] = []

    def flush():
        nonlocal para, bullets
        if para:
            out.append(("para", " ".join(para)))
            para = []
        if bullets:
            out.append(("bullets", bullets))
            bullets = []

    for line in (text or "").split("\n"):
        s = line.strip()
        if not s:
            flush()
        elif s.startswith("## "):
            flush()
            out.append(("heading", s[3:].strip()))
        elif s.startswith("- "):
            if para:
                out.append(("para", " ".join(para)))
                para = []
            bullets.append(s[2:].strip())
        else:
            if bullets:
                out.append(("bullets", bullets))
                bullets = []
            para.append(s)
    flush()
    return out


def _marked(text: str, unverified: set[str]) -> str:
    """Escaped text with each unverified number wrapped in <mark>."""
    if not unverified:
        return escape(text)
    pieces, pos = [], 0
    for start, end, raw, _value in _tokens(text):
        if raw in unverified:
            pieces.append(escape(text[pos:start]))
            pieces.append(
                f'<mark class="unverified" title="Not in the facts sheet">{escape(raw)}</mark>'
            )
            pos = end
    pieces.append(escape(text[pos:]))
    return "".join(pieces)


def highlighted(text: str, unverified: list[str] | None = None) -> str:
    """The letter as HTML (escaped; headings, paragraphs, lists), with the
    unverified numbers marked. Never the draft's own markup."""
    marks = set(unverified or [])
    html = []
    for kind, payload in blocks(text):
        if kind == "heading":
            html.append(f"<h3>{_marked(payload, marks)}</h3>")
        elif kind == "para":
            html.append(f"<p>{_marked(payload, marks)}</p>")
        else:
            items = "".join(f"<li>{_marked(i, marks)}</li>" for i in payload)
            html.append(f"<ul>{items}</ul>")
    return mark_safe("\n".join(html))  # noqa: S308  # nosec B308 B703 - every piece escaped above


def plain_text(text: str) -> str:
    """The letter as plain text (email, paper mail): headings in capitals."""
    out = []
    for kind, payload in blocks(text):
        if kind == "heading":
            out.append(str(payload).upper())
        elif kind == "para":
            out.append(str(payload))
        else:
            out.append("\n".join(f"  - {i}" for i in payload))
    return "\n\n".join(out)
