"""Acorn speaks American English (owner 2026-12-18: "Acorn is using British English, he needs to
be American - neighbors not neighbours"). The AI is told to use US spelling, common British
spellings left in its summary are put right, and his fixed lines and pages are checked here.
Quotes from the governing documents stay word for word. All data is fictional."""

from __future__ import annotations

import re
from pathlib import Path
from types import SimpleNamespace

from django.conf import settings

from community import acorn_daft, acorn_lines, assistant
from core import ai

BRITISH = re.compile(
    r"\b(neighbour\w*|colour\w*|favourite|honour\w*|behaviour\w*|centre\w*|licence\w*|cheque\w*"
    r"|organis\w*|recognis\w*|realis(?:e|ed|es|ing|ation)\b|apologis\w*|programme\w*|grey\b"
    r"|judgement\w*|travelled|cancelled|enrolment|fulfilment|mum\b|autumn)",
    re.I,
)


def _strings(value):
    if isinstance(value, str):
        yield value
    elif isinstance(value, dict):
        for v in value.values():
            yield from _strings(v)
    elif isinstance(value, (tuple, list)):
        for v in value:
            yield from _strings(v)


def test_his_fixed_lines_are_american():
    found = []
    for module in (acorn_lines, acorn_daft):  # acorn_daft: D-ACORN-DAFT's playful answers
        for name in dir(module):
            if name.isupper() and not name.startswith("_"):
                found += [s for s in _strings(getattr(module, name)) if BRITISH.search(s)]
    assert found == []


def test_his_pages_and_panel_are_american():
    folder = Path(settings.BASE_DIR, "templates/community/assistant")
    for page in folder.glob("*.html"):
        text = re.sub(r"\{#.*?#\}", "", page.read_text(), flags=re.S)  # comments aside
        text = re.sub(r"<svg.*?</svg>|<defs>.*?</defs>", "", text, flags=re.S)
        assert not BRITISH.search(text), (page.name, BRITISH.search(text).group(0))


def test_the_help_guides_he_reads_are_american():
    for guide in Path(settings.BASE_DIR, "community/guide_files").glob("*.txt"):
        match = BRITISH.search(guide.read_text())
        assert match is None, (guide.name, match and match.group(0))


def test_the_ai_is_told_to_write_american_english():
    assert "American English with US spelling" in ai.ASSISTANT_SYSTEM


def test_british_spellings_in_a_summary_are_put_right():
    said = "Neighbours can't change the colour, and the Centre must be organised; realistic."
    assert assistant.american(said) == (
        "Neighbors can't change the color, and the Center must be organized; realistic."
    )
    assert assistant.american("fulfilment and enrolment") == "fulfillment and enrollment"
    assert assistant.american("NEIGHBOUR") == "NEIGHBOR"
    assert assistant.american("greyhound") == "greyhound"


def test_the_support_check_sees_the_summary_as_written():
    """Aikido PR 240: a passage spelled "colour" still supports a summary that repeats it; the
    American spelling is applied only to what is shown."""
    import inspect

    source = inspect.getsource(assistant.ask)
    assert "supported(summary, [*cited, *used], clean)" in source
    assert "summary=american(summary)" in source
    passage = SimpleNamespace(text="The colour of every fence must be approved by the committee.")
    said = "The fence colour must be approved by the committee."
    assert assistant.supported(said, [passage])
    assert assistant.american(said) == "The fence color must be approved by the committee."
