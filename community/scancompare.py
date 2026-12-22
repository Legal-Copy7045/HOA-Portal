"""Word-by-word comparison of two readings of one scanned page (D-SCAN-TEXT).

The first reading (Tesseract) keeps its printed lines; the second (Gemini) is
compared with it as a run of words. Words are compared after the forms that
mean the same thing are made alike (Unicode compatibility forms, curly and
straight quotes, the kinds of dash, a word broken over a line end); capitals,
numbers, section signs and punctuation still count, so "S 5.1" against
"§ 5.1" or "30" against "36" is a difference.

``compare`` returns the runs of first-reading lines where the two disagree,
each with the first reading's lines and the second reading's words for the
same place. Pure functions: no database, no network.
"""

from __future__ import annotations

import difflib
import re
import unicodedata
from dataclasses import dataclass

_SAME = str.maketrans(
    {
        "\u2018": "'",
        "\u2019": "'",
        "\u201a": "'",
        "\u201b": "'",
        "\u201c": '"',
        "\u201d": '"',
        "\u201e": '"',
        "\u2010": "-",
        "\u2011": "-",
        "\u2012": "-",
        "\u2013": "-",
        "\u2014": "-",
        "\u2212": "-",
        "\u00a0": " ",
        "\u00ad": "",
        "\u200b": "",
    }
)
MAX_RUN_CHARS = 4000


def norm(word: str) -> str:
    return unicodedata.normalize("NFKC", word).translate(_SAME).strip()


def _lines(text: str) -> list[str]:
    return (text or "").replace("\r\n", "\n").replace("\r", "\n").split("\n")


def words_by_line(text: str) -> tuple[list[str], list[str], list[int]]:
    """(lines, words, line of each word). A word broken over a line end
    ("assess-" then "ment") is one word on the first line."""
    lines = _lines(text)
    per_line = [line.split() for line in lines]
    words: list[str] = []
    where: list[int] = []
    carry = ""
    for i, parts in enumerate(per_line):
        parts = list(parts)
        if carry and parts:
            words[-1] = carry + parts.pop(0)
            carry = ""
        elif carry:
            carry = ""  # an empty line after a hyphen: keep the hyphen as printed
        for j, word in enumerate(parts):
            last = j == len(parts) - 1
            if last and _breaks(word) and _next_words(per_line, i):
                carry = word[:-1]
            words.append(word)
            where.append(i)
    return lines, words, where


def _breaks(word: str) -> bool:
    return len(word) > 2 and word.endswith("-") and word[-2].isalpha()


def _next_words(per_line: list[list[str]], i: int) -> bool:
    nxt = per_line[i + 1] if i + 1 < len(per_line) else []
    return bool(nxt) and nxt[0][:1].isalpha() and nxt[0][:1].islower()


def plain_words(text: str) -> list[str]:
    return words_by_line(text)[1]


@dataclass(frozen=True)
class Run:
    """Lines ``first`` .. ``first + count - 1`` of the first reading."""

    first: int
    count: int
    first_reading: str
    second_reading: str


def compare(first: str, second: str) -> list[Run]:
    """Where the second reading disagrees with the first, by first-reading
    lines. Two empty readings, or two that agree, give no runs."""
    lines, t_words, where = words_by_line(first)
    g_words = plain_words(second)
    t_norm = [norm(w) for w in t_words]
    g_norm = [norm(w) for w in g_words]
    if t_norm == g_norm:
        return []
    if not t_words:
        # The first reading found nothing: the whole page is one run.
        return [Run(0, max(1, len(lines)), first.strip(), " ".join(g_words)[:MAX_RUN_CHARS])]
    ops = difflib.SequenceMatcher(None, t_norm, g_norm, autojunk=False).get_opcodes()
    n = len(t_words)
    start = list(range(n + 1))  # filled below: second-reading index at each boundary
    end = list(range(n + 1))
    lo: dict[int, int] = {}
    hi: dict[int, int] = {}

    def mark(i: int, j_lo: int, j_hi: int) -> None:
        lo[i] = min(lo.get(i, j_lo), j_lo)
        hi[i] = max(hi.get(i, j_hi), j_hi)

    flagged: set[int] = set()
    for tag, i1, i2, j1, j2 in ops:
        if tag == "equal":
            for k in range(i2 - i1 + 1):
                mark(i1 + k, j1 + k, j1 + k)
            continue
        if i1 < i2:
            flagged.update(where[i] for i in range(i1, i2))
            mark(i1, j1, j1)
            for i in range(i1 + 1, i2):
                mark(i, j1, j2)
            mark(i2, j2, j2)
        else:  # words only the second reading has: the line before them
            flagged.add(where[i1 - 1] if i1 > 0 else where[0])
            mark(i1, j1, j2)
    for i in range(n + 1):
        start[i] = lo.get(i, 0)
        end[i] = hi.get(i, len(g_words))
    first_word: dict[int, int] = {}
    last_word: dict[int, int] = {}
    for i, line in enumerate(where):
        first_word.setdefault(line, i)
        last_word[line] = i
    runs: list[Run] = []
    for group in _groups(sorted(flagged), lines):
        a = first_word[group[0]]
        b = last_word[group[-1]] + 1
        second_words = g_words[start[a] : end[b]]
        runs.append(
            Run(
                first=group[0],
                count=group[-1] - group[0] + 1,
                first_reading="\n".join(lines[group[0] : group[-1] + 1])[:MAX_RUN_CHARS],
                second_reading=" ".join(second_words)[:MAX_RUN_CHARS],
            )
        )
    return runs


def _groups(flagged: list[int], lines: list[str]) -> list[list[int]]:
    """Flagged lines next to each other (blank lines between them count as
    next to each other) are one run."""
    out: list[list[int]] = []
    for line in flagged:
        if out and all(not lines[k].strip() for k in range(out[-1][-1] + 1, line)):
            out[-1].append(line)
        else:
            out.append([line])
    return out


def marked_words(mine: str, other: str) -> list[tuple[str, bool]]:
    """``mine`` as (word, differs) pairs against ``other``, for showing the
    words that differ in the check list."""
    a = plain_words(mine)
    b = [norm(w) for w in plain_words(other)]
    ops = difflib.SequenceMatcher(None, [norm(w) for w in a], b, autojunk=False).get_opcodes()
    out: list[tuple[str, bool]] = []
    for tag, i1, i2, _j1, _j2 in ops:
        out.extend((w, tag != "equal") for w in a[i1:i2])
    return out


CONTROL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")


def clean(text: str, limit: int = MAX_RUN_CHARS) -> str:
    """Text a person typed or a reader returned, safe to keep: no control
    characters, Windows line ends made plain, at most ``limit`` characters."""
    text = (text or "").replace("\r\n", "\n").replace("\r", "\n")
    return CONTROL.sub("", text).strip()[:limit]
