"""US English for everything a person sees (owner, 2026-12-02).

Scans the display text the codemod ``regression/tools/us_english.py`` covers
(Python string literals that read as text, template text and human
attributes, ``static/js`` strings, the owner manual and the glossary) for
British spellings and vocabulary. Stored values and names are skipped by the
same rules (a string with no capital and no space, a path, key, URL or audit
action); a line marked ``# us-english: keep`` keeps a word another system or a
stable test ID needs. Fix a failure by running the codemod, or add the exact
(file, word) to ``ALLOWED`` with the reason.
"""

from __future__ import annotations

import re

import pytest

from regression.tools import us_english as us

# (file, British form as written) pairs that are names or stored values, not
# text. Keep this short; prefer showing a display label instead.
ALLOWED: set[tuple[str, str]] = set()

PRODUCT = [(p, k) for p, k in us.files() if "/tests/" not in p and not p.startswith("conftest")]


def _findings() -> list[str]:
    out = []
    for path, kind in PRODUCT:
        text = (us.ROOT / path).read_text(encoding="utf-8")
        for line, word in us.scan(text, kind):
            if (path, word) in ALLOWED:
                continue
            out.append(f"{path}:{line}: {word!r} -> {us.convert(word)!r}")
    return out


def test_no_british_forms_in_display_text():
    found = _findings()
    assert not found, (
        "British English in display text (run regression/tools/us_english.py):\n"
        + "\n".join(found[:80])
    )


def test_the_scan_covers_every_kind_of_display_text():
    kinds = {k for _, k in PRODUCT}
    assert kinds == {"py", "tpl", "js", "md"}
    paths = {p for p, _ in PRODUCT}
    assert "docs/glossary.md" in paths and "community/help.py" in paths
    assert any(p.startswith("templates/") for p in paths)
    assert not any("/migrations/" in p or p.startswith("regression/") for p in paths)


@pytest.mark.parametrize(
    ("kind", "source", "expected"),
    [
        ("py", 'x = "Request cancelled by the board."\n', 'x = "Request canceled by the board."\n'),
        ("py", 'LABEL = "Neighbour acknowledgements"\n', 'LABEL = "Neighbor acknowledgments"\n'),
        ("py", 'msg = "Tick the box to confirm."\n', 'msg = "Check the box to confirm."\n'),
        ("py", 'msg = f"{n} ticked, sent by post"\n', 'msg = f"{n} checked, sent by mail"\n'),
        ("py", 'help = "Your mobile number"\n', 'help = "Your cell number"\n'),
        ("tpl", '<p title="Untick all">Cancelled</p>', '<p title="Uncheck all">Canceled</p>'),
        ("md", "Owners tick `cancelled` boxes.", "Owners check `cancelled` boxes."),
        ("js", 'out.textContent = n + " ticked";', 'out.textContent = n + " checked";'),
    ],
    ids=["py-sentence", "py-label", "py-tick", "py-fstring", "py-mobile", "tpl", "md", "js"],
)
def test_the_codemod_rewrites_display_text(kind, source, expected):
    assert us.rewrite(source, kind) == expected
    assert us.rewrite(expected, kind) == expected  # idempotent


@pytest.mark.parametrize(
    ("kind", "source"),
    [
        # Stored values, keys, audit action names, URL paths, CSS classes.
        ("py", 'CANCELLED = "cancelled", "Canceled"\n'),
        ("py", 'audit("arc.cancelled", x)\n'),
        ("py", 'path("acknowledgements/<int:pk>/", view)\n'),
        ("py", 'html = f\'<text class="tick" x="{x}">Label</text>\'\n'),
        ("py", 'URL = r"^meetings/(?P<action>cancelled)/$"\n'),
        ("py", 'STATUS = "STATUS:CANCELLED"\n'),
        ("py", 'def f():\n    """Docstrings are not shown: cancelled."""\n'),
        ("py", "# comments are not shown: cancelled\n"),
        ("py", 'with system_access("lapsed acknowledgements"):\n    pass\n'),
        ("py", 'LABELS = ("in favour",)  # us-english: keep (typed by people)\n'),
        ("tpl", '<span class="tone-grey">{% if s == "cancelled" %}x{% endif %}</span>'),
        ("tpl", "{% url 'arc_acknowledgements' %}<script>var cancelled = 1;</script>"),
        ("md", "See `regression/catalogue/x.yaml` and [link](a/cancelled.md)."),
        ("js", '// a comment: ticked\nq("[data-tick-sum]");'),
    ],
    ids=[
        "choice-value",
        "audit-action",
        "url-path",
        "css-class",
        "raw-regex",
        "external-code",
        "docstring",
        "comment",
        "access-reason",
        "keep-marker",
        "tpl-class-and-tag",
        "tpl-url-and-script",
        "md-code-and-link",
        "js-comment-and-selector",
    ],
)
def test_the_codemod_leaves_names_and_stored_values(kind, source):
    assert us.rewrite(source, kind) == source
    assert us.scan(source, kind) == []


def test_the_denylist_names_the_owners_examples():
    for word in (
        "acknowledgement",
        "cancelled",
        "licence",
        "colour",
        "whilst",
        "cheque",
        "postcode",
    ):
        assert word in us.DENYLIST
    for phrase in ("tick the", "by post"):
        assert us.scan(f'x = "Please {phrase} now"\n', "py"), phrase


def test_case_is_kept():
    assert us.convert("Cancelled CANCELLED cancelled") == "Canceled CANCELED canceled"
    assert re.fullmatch(r"ZIP code", us.convert("postcode"))


@pytest.mark.parametrize(
    ("kind", "source"),
    [
        ("py", 'label = "Kind of committee"\n'),
        ("py", 'raise ValueError("Choose what kind of work was done.")\n'),
        ("tpl", "<th>Kind</th>"),
        ("tpl", '<label for="x">Kind of work</label>'),
        ("md", "Every kind of document is kept for its period."),
    ],
    ids=["py-label", "py-sentence", "tpl-heading", "tpl-label", "md"],
)
def test_the_stiff_word_kind_is_reported_never_rewritten(kind, source):
    """Owner 2026-12-05: people say "type" ("Committee type", "Work type")."""
    assert us.scan(source, kind), source
    assert us.rewrite(source, kind) == source  # the right word depends on the sentence


@pytest.mark.parametrize(
    ("kind", "source"),
    [
        ("py", 'kind = "other"\nitem.kind = "a"\nx = {"kind": kind}\n'),
        ("py", 'help = "The column is kind."  # us-english: keep (a CSV column name)\n'),
        ("tpl", '<select name="kind"><option value="a">Type</option></select>'),
        ("tpl", '<a href="?kind={{ k }}">{{ label }}</a>'),
    ],
    ids=["identifiers", "keep-marker", "tpl-name", "tpl-url"],
)
def test_the_stiff_word_check_leaves_names_alone(kind, source):
    assert us.scan(source, kind) == []
