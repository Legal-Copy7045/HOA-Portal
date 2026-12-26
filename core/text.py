"""Small text helpers for values that end up in headers, subjects or filenames."""

from __future__ import annotations

import unicodedata


def single_line(value: str | None) -> str:
    """One line of plain text: every control or line/paragraph separator
    becomes a space (review C6: a newline in a title broke email subjects), and so does
    half of a broken character, which the database refuses."""
    out = []
    for ch in value or "":
        category = unicodedata.category(ch)
        out.append(" " if category in ("Cc", "Cf", "Cs", "Zl", "Zp") else ch)
    return " ".join("".join(out).split())


def ended(text: str) -> str:
    """A title at the end of a sentence: with a period, unless it ends with
    its own question mark, exclamation point or period (#690)."""
    text = (text or "").rstrip()
    return text if text.endswith((".", "?", "!")) else f"{text}."
