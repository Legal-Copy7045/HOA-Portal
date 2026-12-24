"""Scores what the help assistant picks for a set of made-up questions
(``assistant_questions.yaml``; D-ASSISTANT-PICK, D-ASSISTANT-MANUALS): the step-by-step guides, and
the manuals' sections for a board member's "why". Used by the ``score_helper`` command and by the
tests. It reads no record of the community, and sends only those questions and the titles.
"""

from __future__ import annotations

import time
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path

import yaml

from community import assistant, howtos, manuals


@dataclass
class Result:
    case: dict
    right: bool
    guides: list[str]
    sections: list[str]
    seconds: float
    error: str = ""


def cases() -> list[dict]:
    path = Path(__file__).with_name("assistant_questions.yaml")
    return yaml.safe_load(path.read_text(encoding="utf-8"))


def choices(case: dict) -> list[howtos.HowTo]:
    """The guides this asker may be shown, every switch taken as on."""
    return [h for h in howtos.all_howtos() if case["as"] == "board" or h.side == "home"]


def right(case: dict, guides: list[str], sections: list[str]) -> bool:
    if guides not in (case["guides"], case.get("or")):
        return False
    wanted = case.get("sections")
    if guides:
        return True  # the steps are shown and no section is read
    return bool(set(wanted) & set(sections)) if wanted else not sections


def by_search(case: dict) -> list[str]:
    if not howtos.asks_how(case["ask"]):
        return []
    return [h.title for h in howtos.in_order(assistant.search_howtos(case["ask"], choices(case)))]


def found_by_search(case: dict) -> bool:
    """The fallback offers up to two "close" guides, so holding the right ones counts."""
    titles = by_search(case)
    return any(
        (set(want) <= set(titles)) if want else not titles
        for want in (case["guides"], case.get("or"))
        if want is not None
    )


def by_ai(case: dict) -> tuple[list[str], list[str]]:
    """What the AI picks from the titles, asked as the helper asks it, with no passages.
    Raises AIError."""
    from core import ai

    guides = {f"T{i + 1}": h for i, h in enumerate(choices(case))}
    parts = {}
    if case["as"] == "board":
        parts = {f"M{i + 1}": m for i, m in enumerate(manuals.all_sections())}
    result = ai.answer_question(
        case["ask"],
        [],
        [],
        thinking=assistant.thinking(),
        guides=[{"id": i, "title": h.title} for i, h in guides.items()],
        sections=[{"id": i, "title": m.listed} for i, m in parts.items()],
    )

    def picked(key: str, listed: dict) -> list:
        ids = [i for i in result.get(key) or [] if isinstance(i, str)]
        return list(dict.fromkeys(listed[i] for i in ids if i in listed))

    shown = howtos.in_order(picked("guides", guides)[: howtos.MAX_PICKED])
    looked = picked("sections", parts)[: manuals.MAX_SECTIONS]
    return [h.title for h in shown], [m.label for m in looked]


def run_ai(questions: list[dict]) -> Iterator[Result]:
    from core import ai

    for case in questions:
        start = time.monotonic()
        guides, sections, error = [], [], ""
        try:
            guides, sections = by_ai(case)
        except ai.AIError as exc:  # one busy reply must not lose the whole score
            error = str(exc)
        ok = not error and right(case, guides, sections)
        yield Result(case, ok, guides, sections, time.monotonic() - start, error)
