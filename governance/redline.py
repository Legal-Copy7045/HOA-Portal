"""Word-by-word redline of a proposed amendment (owner 2026-12-18).

On screen removed words are struck through and added words underlined; the
same marks print in black and white (owner: "the paper we send might only be
black and white"), so nothing relies on color: removed words are also put in
[square brackets] and added words are bold and underlined.
"""

from __future__ import annotations

import difflib
import re

from django.utils.html import format_html, format_html_join
from django.utils.safestring import SafeString

SAME, REMOVED, ADDED = "same", "removed", "added"
TOKEN = re.compile(r"\s+|[^\s]+")


def pieces(before: str, after: str) -> list[tuple[str, str]]:
    """(kind, text) runs that turn ``before`` into ``after``, word by word
    (spaces kept with the words they follow)."""
    a = TOKEN.findall(before or "")
    b = TOKEN.findall(after or "")
    out: list[tuple[str, str]] = []

    def add(kind: str, text: str) -> None:
        if not text:
            return
        if out and out[-1][0] == kind:
            out[-1] = (kind, out[-1][1] + text)
        else:
            out.append((kind, text))

    matcher = difflib.SequenceMatcher(a=a, b=b, autojunk=False)
    for op, i1, i2, j1, j2 in matcher.get_opcodes():
        if op == "equal":
            add(SAME, "".join(a[i1:i2]))
            continue
        if op in ("delete", "replace"):
            add(REMOVED, "".join(a[i1:i2]))
        if op in ("insert", "replace"):
            add(ADDED, "".join(b[j1:j2]))
    return out


def html(before: str, after: str) -> SafeString:
    """The redline as HTML: <del> for removed words (in brackets), <ins>
    for added ones. Every word is escaped."""
    parts = []
    for kind, text in pieces(before, after):
        if kind == SAME:
            parts.append(format_html("{}", text))
        elif kind == REMOVED:
            parts.append(format_html('<del class="rl-del">[{}]</del>', text.strip() or text))
            if text != text.rstrip():
                parts.append(" ")
        else:
            parts.append(format_html('<ins class="rl-ins">{}</ins>', text.strip() or text))
            if text != text.rstrip():
                parts.append(" ")
    return format_html_join("", "{}", ((p,) for p in parts))


def plain(before: str, after: str) -> str:
    """The redline as plain text (letters, email): [removed] and {added}."""
    out = []
    for kind, text in pieces(before, after):
        if kind == SAME:
            out.append(text)
        elif kind == REMOVED:
            out.append(f"[{text.strip()}]" + (" " if text != text.rstrip() else ""))
        else:
            out.append(f"{{{text.strip()}}}" + (" " if text != text.rstrip() else ""))
    return "".join(out)


def paragraphs(text: str) -> SafeString:
    """Plain text as escaped paragraphs."""
    paras = [p.strip() for p in re.split(r"\n\s*\n", text or "") if p.strip()]
    return format_html_join("", "<p>{}</p>", ((p,) for p in paras))
