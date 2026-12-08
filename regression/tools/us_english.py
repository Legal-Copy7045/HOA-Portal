#!/usr/bin/env python3
"""US English for everything a person sees (owner, 2026-12-02).

    python3 regression/tools/us_english.py            # rewrite in place
    python3 regression/tools/us_english.py --check    # list what it would change, exit 1 if any
    python3 regression/tools/us_english.py --stats    # count per word, change nothing

Idempotent: re-run it after other branches merge. It rewrites British
spellings and vocabulary (``WORDS``, ``PHRASES``) word by word, keeping the
case of the first letter (or all capitals), and only in display text:

- Python (``DISPLAY_PY``): string literals, f-string text outside the braces;
  never docstrings, comments or identifiers, and never a string that looks
  like a stored value or a name (no capital letter and no space, e.g.
  ``"cancelled"``, ``"arc.cancelled"``, ``"tone-grey"``);
- templates (``*.html``, ``*.txt`` under a ``templates`` folder): text between
  tags, the human attributes (``title``, ``alt``, ``placeholder``,
  ``aria-label``, ``data-confirm`` ...) and quoted template-tag strings that
  read as text; never ``<script>``/``<style>`` bodies, other attributes, CSS
  classes, variable or block names;
- JavaScript (``static/js``): string literals, not comments;
- owner-facing Markdown (``docs/manual``, ``docs/glossary.md``): prose outside
  code spans, fenced blocks and link targets.

A match touching ``. / # = _ $ % \\`` (a path, key, audit action, URL or
setting) is left alone, as are the files in ``SKIP``. Stored values (choice
values, enum and JSON keys, audit action names, URL paths and names, file
names) never change; show their display label instead.

``core/tests/test_us_english.py`` uses ``scan`` with ``DENYLIST`` so new
British forms fail CI. Standard library only.
"""

from __future__ import annotations

import argparse
import collections
import io
import re
import subprocess  # nosec B404 - fixed git command on this checkout
import sys
import tokenize
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]

# British -> US, single words (all inflections listed; case is preserved).
WORDS: dict[str, str] = {
    "acknowledgement": "acknowledgment",
    "acknowledgements": "acknowledgments",
    "cancelled": "canceled",
    "cancelling": "canceling",
    "licence": "license",
    "licences": "licenses",
    "licenced": "licensed",
    "colour": "color",
    "colours": "colors",
    "coloured": "colored",
    "behaviour": "behavior",
    "behaviours": "behaviors",
    "labelled": "labeled",
    "labelling": "labeling",
    "neighbour": "neighbor",
    "neighbours": "neighbors",
    "neighbouring": "neighboring",
    "neighbourhood": "neighborhood",
    "centre": "center",
    "centres": "centers",
    "centred": "centered",
    "fulfil": "fulfill",
    "fulfils": "fulfills",
    "fulfilment": "fulfillment",
    "favour": "favor",
    "favours": "favors",
    "favoured": "favored",
    "favourite": "favorite",
    "favourable": "favorable",
    "honour": "honor",
    "honours": "honors",
    "honoured": "honored",
    "labour": "labor",
    "endeavour": "endeavor",
    "grey": "gray",
    "greyed": "grayed",
    "judgement": "judgment",
    "judgements": "judgments",
    "instalment": "installment",
    "instalments": "installments",
    "travelling": "traveling",
    "travelled": "traveled",
    "traveller": "traveler",
    "travellers": "travelers",
    "modelling": "modeling",
    "modelled": "modeled",
    "totalled": "totaled",
    "totalling": "totaling",
    "levelled": "leveled",
    "signalled": "signaled",
    "defence": "defense",
    "offence": "offense",
    "offences": "offenses",
    "ageing": "aging",
    "programme": "program",
    "programmes": "programs",
    "catalogue": "catalog",
    "catalogues": "catalogs",
    "whilst": "while",
    "amongst": "among",
    "learnt": "learned",
    "spelt": "spelled",
    "cheque": "check",
    "cheques": "checks",
    "enquiry": "inquiry",
    "enquiries": "inquiries",
    "enquire": "inquire",
    "rubbish": "trash",
    "petrol": "gas",
    "postcode": "ZIP code",
    "postcodes": "ZIP codes",
    "fortnightly": "every two weeks",
    "fortnight": "two weeks",
    "enrol": "enroll",
    "enrols": "enrolls",
    "enrolment": "enrollment",
    "enrolments": "enrollments",
    "practise": "practice",
    "aluminium": "aluminum",
    "cosy": "cozy",
    "analyse": "analyze",
    "analysed": "analyzed",
    "analysing": "analyzing",
    # "tick" a box is "check" it.
    "tick": "check",
    "ticks": "checks",
    "ticked": "checked",
    "ticking": "checking",
    "untick": "uncheck",
    "unticks": "unchecks",
    "unticked": "unchecked",
    "unticking": "unchecking",
    "tickbox": "checkbox",
    "tickboxes": "checkboxes",
}

# -ise/-isation verbs whose US form is -ize/-ization (explicit stems only, so
# advise, revise, exercise, otherwise, premises ... are never touched).
_ISE_STEMS = (
    "organ",
    "recogn",
    "real",
    "author",
    "summar",
    "priorit",
    "minim",
    "maxim",
    "final",
    "optim",
    "apolog",
    "util",
    "custom",
    "standard",
    "normal",
    "categor",
    "emphas",
    "memor",
    "synchron",
    "special",
    "initial",
    "sanit",
    "visual",
    "personal",
    "central",
    "capital",
    "item",
    "critic",
    "familiar",
    "stabil",
    "penal",
    "legal",
    "neutral",
    "serial",
    "character",
    "harmon",
    "author",
    "subsid",
    "jeopard",
    "computer",
    "digit",
    "local",
    "general",
    "formal",
    "modern",
    "democrat",
    "monet",
    "amort",
)
for _stem in set(_ISE_STEMS):
    for _brit, _us in (
        ("ise", "ize"),
        ("ised", "ized"),
        ("ises", "izes"),
        ("ising", "izing"),
        ("isation", "ization"),
        ("isations", "izations"),
        ("iser", "izer"),
    ):
        WORDS.setdefault(_stem + _brit, _stem + _us)

# Phrases first (longest first); spaces match any run of whitespace.
PHRASES: dict[str, str] = {
    "tick boxes": "checkboxes",
    "tick-boxes": "checkboxes",
    "tick box": "checkbox",
    "tick-box": "checkbox",
    "pre-ticked": "pre-checked",
    "by post": "by mail",
    "in the post": "in the mail",
    "mailing address for post": "mailing address",
    "the address for post": "the mailing address",
    "chose post": "chose mail",
    "email or post": "email or mail",
    "email and post": "email and mail",
    "posted letter": "mailed letter",
    "posted letters": "mailed letters",
    "for the post": "for the mail",
    "postal address": "mailing address",
    "postal addresses": "mailing addresses",
    "full stop": "period",
    "mobile number": "cell number",
    "mobile numbers": "cell numbers",
    "mobile phone": "cell phone",
    "mobile phones": "cell phones",
    "a mobile or": "a cell or",
}

# Stiff words the owner does not want shown (2026-12-05: "kind" where a person
# would say "type"). Reported by the test, never rewritten by the codemod:
# the right word depends on the sentence ("Kind of work" -> "Work type").
STIFF_WORDS: tuple[str, ...] = ("kind", "kinds")

# What the test fails on (British forms; a subset of the map's keys plus the
# phrases the owner named, and the stiff words).
DENYLIST: tuple[str, ...] = tuple(
    sorted(set(WORDS) | {"by post", "tick the", "postal address"} | set(STIFF_WORDS))
)

# Where display text lives (git pathspecs).
DISPLAY_PY = ("*.py",)
DISPLAY_TEMPLATES = (
    "*/templates/*.html",
    "*/templates/*.txt",
    "templates/*.html",
    "templates/*.txt",
)
DISPLAY_JS = ("static/js/*.js",)
DISPLAY_MD = ("docs/manual/*.md", "docs/glossary.md")

# Never rewritten: history, the regression kit's own records, migrations,
# this tool and its test (they spell the British forms on purpose).
SKIP = re.compile(
    r"(^|/)migrations/|^regression/|^\.github/|^infra/|^scripts/|^docs/(?!manual/|glossary\.md)"
    r"|^CHANGELOG\.md$|^core/tests/test_us_english\.py$"
)

# Characters that make a word part of a name, path, key or setting.
_BEFORE = r"(?<![\w./#=$%\\-])"
_AFTER = r"(?![\w/=(]|\.\w|-\w)"


def _case(src: str, us: str) -> str:
    if src.isupper() and len(src) > 1:
        return us.upper()
    if src[:1].isupper():
        return us[:1].upper() + us[1:]
    return us


def _build() -> re.Pattern:
    phrases = sorted(PHRASES, key=len, reverse=True)
    alts = [r"\s+".join(map(re.escape, re.split(r"\s+", p))) for p in phrases]
    alts += [re.escape(w) for w in sorted(WORDS, key=len, reverse=True)]
    return re.compile(_BEFORE + r"(" + "|".join(alts) + r")" + _AFTER, re.IGNORECASE)


PATTERN = _build()
_LOOKUP = {**{k.lower(): v for k, v in WORDS.items()}, **{k.lower(): v for k, v in PHRASES.items()}}


def _us(match: re.Match) -> str:
    text = match.group(1)
    key = re.sub(r"\s+", " ", text.lower())
    us = _LOOKUP[key]
    # Keep the original line break inside a phrase.
    if "\n" in text and " " in us:
        first, rest = us.split(" ", 1)
        gap = re.search(r"\s+", text).group(0)
        us = first + gap + rest
    if us == "ZIP code" or us.startswith("ZIP"):
        return us if not text.isupper() else us.upper()
    return _case(text, us)


# HTML attributes inside display strings that are names, not text.
_NAME_ATTR = re.compile(
    r"""\b(?:class|id|name|for|href|src|type|value|style|role|data-[\w-]+)\s*=\s*(?:"[^"]*"|'[^']*')"""
)
_TEXT_DATA = ("data-confirm", "data-message", "data-label")


def _masked(text: str) -> list[tuple[int, int]]:
    """Parts of text outside name-like HTML attributes."""
    parts, last = [], 0
    for m in _NAME_ATTR.finditer(text):
        if m.group(0).startswith(_TEXT_DATA):
            continue
        parts.append((last, m.start()))
        last = m.end()
    parts.append((last, len(text)))
    return parts


def convert(text: str, counter: collections.Counter | None = None) -> str:
    def sub(m: re.Match) -> str:
        if counter is not None:
            counter[re.sub(r"\s+", " ", m.group(1).lower())] += 1
        return _us(m)

    out, last = [], 0
    for a, b in _masked(text):
        out.append(text[last:a])
        out.append(PATTERN.sub(sub, text[a:b]))
        last = b
    return "".join(out)


def looks_like_a_name(body: str) -> bool:
    """A string with no capital and no space is a key, value, path or name;
    one with no small letter (``"CANCELLED"``, ``"STATUS:CANCELLED"``) is a
    code another system reads."""
    return not re.search(r"[A-Z\s]", body) or not re.search(r"[a-z]", body)


# --- Python -------------------------------------------------------------


def _py_spans(source: str) -> list[tuple[int, int, bool]]:
    """(start, end, is_fstring) offsets of display string literals."""
    lines = source.splitlines(keepends=True)
    starts = [0]
    for line in lines:
        starts.append(starts[-1] + len(line))

    def off(pos: tuple[int, int]) -> int:
        return starts[pos[0] - 1] + pos[1]

    toks = list(tokenize.generate_tokens(io.StringIO(source).readline))
    spans = []
    skip_kinds = {tokenize.NL, tokenize.COMMENT}
    i = 0
    fstart = getattr(tokenize, "FSTRING_START", None)
    fend = getattr(tokenize, "FSTRING_END", None)
    while i < len(toks):
        tok = toks[i]
        if tok.type == tokenize.STRING or (fstart is not None and tok.type == fstart):
            # Find the end of this literal (an f-string spans many tokens).
            j = i
            if tok.type == fstart:
                depth = 0
                while j < len(toks):
                    if toks[j].type == fstart:
                        depth += 1
                    elif toks[j].type == fend:
                        depth -= 1
                        if depth == 0:
                            break
                    j += 1
            # Docstring or bare string statement: skip.
            prev = i - 1
            while prev >= 0 and toks[prev].type in skip_kinds:
                prev -= 1
            nxt = j + 1
            while nxt < len(toks) and toks[nxt].type in skip_kinds:
                nxt += 1
            bare = (
                prev < 0 or toks[prev].type in (tokenize.NEWLINE, tokenize.INDENT, tokenize.DEDENT)
            ) and (nxt >= len(toks) or toks[nxt].type in (tokenize.NEWLINE, tokenize.ENDMARKER))
            prefix = re.match(r"[A-Za-z]*", tok.string).group(0).lower()
            keep = any(KEEP in lines[n - 1] for n in range(tok.start[0], toks[j].end[0] + 1))
            keep = keep or _marked_above(lines, tok.start[0])
            if (
                not bare
                and not keep
                and not ("r" in prefix or "b" in prefix)
                and not _is_name_call_arg(toks, i)
            ):
                spans.append(
                    (off(tok.start), off(toks[j].end), tok.type == fstart or _is_f(tok.string))
                )
            i = j + 1
            continue
        i += 1
    return spans


# A line marked with this comment keeps its British strings (a stored value
# or a word another system sends; say why next to it).
KEEP = "us-english: keep"

# Calls whose string arguments are reasons or keys, never shown to a person.
NAME_CALLS = {"system_access", "internal", "unscoped", "getLogger", "re.compile", "compile"}


def _marked_above(lines: list[str], lineno: int) -> bool:
    """A comment-only line just above a literal marks it (for lines too long to carry it)."""
    if lineno < 2:
        return False
    above = lines[lineno - 2].strip()
    return KEEP in above and above.startswith(("#", "{#"))


def _line_kept(text: str, start: int, end: int) -> bool:
    """The line of a match carries the keep marker, or a comment-only line above it does."""
    a = text.rfind("\n", 0, start) + 1
    b = text.find("\n", end)
    line = text[a : b if b >= 0 else len(text)]
    if KEEP in line:
        return True
    return _marked_above(text.split("\n"), text.count("\n", 0, start) + 1)


def _is_name_call_arg(toks, i) -> bool:
    k = i - 1
    while k >= 0 and toks[k].type in (tokenize.NL, tokenize.COMMENT):
        k -= 1
    if k < 1 or toks[k].string != "(":
        return False
    return toks[k - 1].type == tokenize.NAME and toks[k - 1].string in NAME_CALLS


def _is_f(literal: str) -> bool:
    prefix = re.match(r"[A-Za-z]*", literal).group(0).lower()
    return "f" in prefix


def _literal_parts(literal: str, is_f: bool) -> list[tuple[int, int]]:
    """Offsets (within the literal) of its text, outside any {expression}."""
    m = re.match(r"[A-Za-z]*('''|\"\"\"|'|\")", literal)
    if not m:
        return []
    q = m.group(1)
    body_start, body_end = m.end(), len(literal) - len(q)
    if body_end <= body_start:
        return []
    if not is_f:
        return [(body_start, body_end)]
    parts, depth, k, seg = [], 0, body_start, body_start
    while k < body_end:
        ch = literal[k]
        if depth == 0 and literal.startswith("{{", k):
            k += 2
            continue
        if ch == "{":
            if depth == 0:
                parts.append((seg, k))
            depth += 1
        elif ch == "}" and depth > 0:
            depth -= 1
            if depth == 0:
                seg = k + 1
        k += 1
    if depth == 0:
        parts.append((seg, body_end))
    return parts


def py_display_strings(source: str):
    """(start, end) source offsets of display text inside string literals."""
    for start, end, is_f in _py_spans(source):
        literal = source[start:end]
        if is_f:
            # Join the literal's text to decide whether it reads as text.
            pieces = []
            for a, b in _literal_parts(literal, True):
                pieces.append(literal[a:b])
            # A nested f-string (rare) is treated as one piece.
            parts = _literal_parts(literal, True)
            if looks_like_a_name(" ".join(pieces).strip()) and " " not in "".join(pieces):
                continue
            for a, b in parts:
                yield start + a, start + b
        else:
            parts = _literal_parts(literal, False)
            if not parts:
                continue
            a, b = parts[0]
            if looks_like_a_name(literal[a:b]):
                continue
            yield start + a, start + b


def _rewrite(text: str, spans, counter) -> str:
    out, last = [], 0
    for a, b in sorted(spans):
        out.append(text[last:a])
        out.append(convert(text[a:b], counter))
        last = b
    out.append(text[last:])
    return "".join(out)


# --- Templates ----------------------------------------------------------

_TEXT_ATTRS = (
    "title",
    "alt",
    "placeholder",
    "aria-label",
    "aria-description",
    "summary",
    "label",
    "data-confirm",
    "data-message",
    "data-label",
    "data-confirm-text",
    "data-busy",
    "content",
)
_TPL_TOKEN = re.compile(
    r"\{#.*?#\}|\{%.*?%\}|\{\{.*?\}\}|<script\b.*?</script>|<style\b.*?</style>|<!--.*?-->|<[^>]*>",
    re.DOTALL | re.IGNORECASE,
)
_ATTR = re.compile(r"""\s([\w:-]+)\s*=\s*("([^"]*)"|'([^']*)')""")
_QUOTED = re.compile(r""""([^"\n]*)"|'([^'\n]*)'""")


def _template_tag_strings(tag: str, base: int):
    """Quoted strings inside a {% %} or {{ }} tag that read as text."""
    if re.match(r"\{%\s*(url|static|include|extends|load|block|endblock|with|cycle|now)\b", tag):
        # include ... with title="..." can carry text after `with`.
        m = re.search(r"\bwith\b", tag) if tag.lstrip("{% ").startswith("include") else None
        if not m:
            return
        start = m.end()
    else:
        start = 0
    for q in _QUOTED.finditer(tag, start):
        body = q.group(1) if q.group(1) is not None else q.group(2)
        if looks_like_a_name(body):
            continue
        a = q.start(1) if q.group(1) is not None else q.start(2)
        yield base + a, base + a + len(body)


def template_display_spans(text: str):
    last = 0
    for m in _TPL_TOKEN.finditer(text):
        if m.start() > last:
            yield last, m.start()
        tok = m.group(0)
        if tok.startswith(("{%", "{{")):
            yield from _template_tag_strings(tok, m.start())
        elif tok.startswith("<") and not tok.startswith(("<script", "<style", "<!--", "<SCRIPT")):
            for a in _ATTR.finditer(tok):
                if a.group(1).lower() in _TEXT_ATTRS:
                    grp = 3 if a.group(3) is not None else 4
                    value = a.group(grp)
                    # Template tags inside the value: only its plain text.
                    vbase = m.start() + a.start(grp)
                    vlast = 0
                    for inner in re.finditer(r"\{%.*?%\}|\{\{.*?\}\}", value):
                        yield vbase + vlast, vbase + inner.start()
                        yield from _template_tag_strings(inner.group(0), vbase + inner.start())
                        vlast = inner.end()
                    yield vbase + vlast, vbase + len(value)
        last = m.end()
    if last < len(text):
        yield last, len(text)


# --- JavaScript ---------------------------------------------------------

_JS_TOKEN = re.compile(r"//[^\n]*|/\*.*?\*/|\"(?:[^\"\\\n]|\\.)*\"|'(?:[^'\\\n]|\\.)*'", re.DOTALL)


def js_display_spans(text: str):
    for m in _JS_TOKEN.finditer(text):
        tok = m.group(0)
        if tok.startswith("/"):
            continue
        body = tok[1:-1]
        if looks_like_a_name(body) or body.lstrip().startswith(("[", "input", ".", "#")):
            continue
        yield m.start() + 1, m.end() - 1


# --- Markdown -----------------------------------------------------------

_MD_SKIP = re.compile(r"```.*?```|`[^`\n]*`|\]\([^)]*\)|<[^>\n]*>|https?://\S+", re.DOTALL)


def md_display_spans(text: str):
    last = 0
    for m in _MD_SKIP.finditer(text):
        yield last, m.start()
        last = m.end()
    yield last, len(text)


# --- Driver -------------------------------------------------------------


def files() -> list[tuple[str, str]]:
    def ls(*specs: str) -> list[str]:
        out = subprocess.run(  # nosec B603 B607 - fixed git command
            ["git", "ls-files", "--", *specs], cwd=ROOT, capture_output=True, text=True, check=True
        ).stdout
        return [p for p in out.split("\n") if p and not SKIP.search(p)]

    result = [(p, "py") for p in ls(*DISPLAY_PY)]
    result += [(p, "tpl") for p in ls(*DISPLAY_TEMPLATES)]
    result += [(p, "js") for p in ls(*DISPLAY_JS)]
    result += [(p, "md") for p in ls(*DISPLAY_MD)]
    return result


SPANS = {"tpl": template_display_spans, "js": js_display_spans, "md": md_display_spans}


def display_spans(text: str, kind: str):
    if kind == "py":
        try:
            return list(py_display_strings(text))
        except (tokenize.TokenError, SyntaxError, IndentationError):
            return []
    return [(a, b) for a, b in SPANS[kind](text) if b > a]


def rewrite(text: str, kind: str, counter: collections.Counter | None = None) -> str:
    return _rewrite(text, display_spans(text, kind), counter)


def scan(text: str, kind: str, words=DENYLIST, allow=frozenset()) -> list[tuple[int, str]]:
    """(line number, British form) for each denied form in display text."""
    alts = sorted(words, key=len, reverse=True)
    pat = re.compile(
        _BEFORE
        + r"("
        + "|".join(r"\s+".join(map(re.escape, w.split())) for w in alts)
        + r")"
        + _AFTER,
        re.IGNORECASE,
    )
    found = []
    for a, b in display_spans(text, kind):
        for pa, pb in _masked(text[a:b]):
            for m in pat.finditer(text, a + pa, a + pb):
                word = re.sub(r"\s+", " ", m.group(1).lower())
                if word in allow:
                    continue
                if _line_kept(text, m.start(), m.end()):
                    continue
                found.append((text.count("\n", 0, m.start()) + 1, m.group(1)))
    return found


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument(
        "--check", action="store_true", help="change nothing; exit 1 when a file would change"
    )
    ap.add_argument(
        "--stats", action="store_true", help="change nothing; count replacements per word"
    )
    ap.add_argument("paths", nargs="*", help="limit to these files")
    args = ap.parse_args(argv)
    counter: collections.Counter = collections.Counter()
    changed = []
    for path, kind in files():
        if args.paths and path not in args.paths:
            continue
        full = ROOT / path
        text = full.read_text(encoding="utf-8")
        new = rewrite(text, kind, counter)
        if new != text:
            changed.append(path)
            if not (args.check or args.stats):
                full.write_text(new, encoding="utf-8")
    for word, n in counter.most_common():
        print(f"{n:5d}  {word} -> {_LOOKUP[word]}")
    print(f"{len(changed)} file(s) {'would change' if args.check or args.stats else 'changed'}")
    if args.check:
        for p in changed:
            print("  " + p)
    return 1 if args.check and changed else 0


if __name__ == "__main__":
    sys.exit(main())
