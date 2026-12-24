#!/usr/bin/env python3
"""Score which step-by-step guides the help assistant picks (D-ASSISTANT-PICK, owner 2026-12-23).

    python3 regression/assistant/score.py         the word search, the fallback; needs no key
    python3 regression/assistant/score.py --ai    what Gemini picks from the titles, with the
                                                  tokens and seconds of each question

``--ai`` needs a test key in GEMINI_API_KEY and sends only the made-up questions in guides.yaml and
the guides' titles. It needs the test database (the AI's use is counted there). Run it before each
change to the helper and note the score in the pull request.
"""

from __future__ import annotations

import os
import sys
import time
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]


def cases() -> list[dict]:
    return yaml.safe_load((Path(__file__).parent / "guides.yaml").read_text(encoding="utf-8"))


def choices(case: dict) -> list:
    """The guides this asker may be shown, every switch taken as on."""
    from community import howtos

    return [h for h in howtos.all_howtos() if case["as"] == "board" or h.side == "home"]


def right(case: dict, titles: list[str]) -> bool:
    return titles == case["guides"] or titles == case.get("or")


def by_search(case: dict) -> list[str]:
    from community import assistant, howtos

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


def by_ai(case: dict) -> list[str]:
    from community import howtos
    from core import ai

    listed = {f"T{i + 1}": h for i, h in enumerate(choices(case))}
    result = ai.answer_question(
        case["ask"], [], [], guides=[{"id": i, "title": h.title} for i, h in listed.items()]
    )
    picked = [listed[i] for i in result.get("guides") or [] if i in listed]
    return [h.title for h in howtos.in_order(picked)][: howtos.MAX_PICKED]


def main() -> int:
    sys.path.insert(0, str(ROOT))
    os.environ.setdefault("DJANGO_SETTINGS_MODULE", "core.settings.test")
    import django

    django.setup()
    from community import assistant

    assistant.learned = lambda: {}  # the search reads no learned words, so it needs no database
    from core import ai

    use_ai = "--ai" in sys.argv[1:]
    good, seconds, everything = 0, 0.0, cases()
    for case in everything:
        start = time.monotonic()
        try:
            titles = by_ai(case) if use_ai else by_search(case)
        except ai.AIError as exc:  # one busy reply must not lose the whole score
            titles = [f"(no answer: {exc})"]
        seconds += time.monotonic() - start
        ok = right(case, titles) if use_ai else found_by_search(case)
        good += ok
        if not ok:
            print(
                f"MISS  {case['as']}: {case['ask']}\n      wanted {case['guides']}\n      got    {titles}"
            )
    print(f"{good} of {len(everything)} right, {seconds / len(everything):.2f} s a question")
    if use_ai:
        from core.models import AIUsage

        rows = list(AIUsage.objects.order_by("-pk")[: len(everything)])
        print(f"{sum(r.input_tokens for r in rows) // max(len(rows), 1)} input tokens a question")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
