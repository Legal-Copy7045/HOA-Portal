"""The draft budget's line edit forms (owner, 2026-11-29: seasonal lines).

Each line shows its name, its year and twelve month boxes labelled by the
fiscal year's months, with "Left to place" rendered here from the same rule
the page's script uses (``budget_versions.placement``), so it reads without
script too. A refused save comes back with what was typed (``typed``).
"""

from __future__ import annotations

import calendar

from core.money import parse_cents
from ledger import budget_versions

TONES = {
    "even": "neutral",
    "total": "neutral",
    "left": "info",
    "over": "warning",
    "placed": "success",
}


def _plain(cents: int) -> str:
    sign = "-" if cents < 0 else ""
    cents = abs(cents)
    return f"{sign}{cents // 100}.{cents % 100:02d}"


def _parse(text: str) -> int | None:
    try:
        return parse_cents(text) if (text or "").strip() else None
    except ValueError:
        return None


def typed_from(post) -> dict:
    """What a person typed into one line's form, to show it again."""
    return {
        "name": post.get("name", ""),
        "annual": (post.get("annual") or "").strip(),
        "months": [(post.get(f"m{i}") or "").strip() for i in range(1, 13)],
    }


def rows(lines, months: list[tuple[int, int]], typed: dict | None = None) -> list[dict]:
    """One form per line. ``typed`` maps a line's id to what was typed and
    the refusal: {"name", "annual", "months", "error"}."""
    typed = typed or {}
    out = []
    for line in lines:
        t = typed.get(line.pk)
        if t is None:
            name = line.name
            annual = _plain(line.annual_cents)
            values = [_plain(c) for c in line.month_cents] if line.month_cents else [""] * 12
        else:
            name, annual, values = t["name"], t["annual"], t["months"]
        p = budget_versions.placement(_parse(annual), [_parse(v) for v in values])
        out.append(
            {
                "line": line,
                "name": name,
                "annual": annual,
                "boxes": [
                    {
                        "n": i + 1,
                        "label": calendar.month_abbr[m],
                        "long": f"{calendar.month_name[m]} {y}",
                        "value": values[i],
                    }
                    for i, (y, m) in enumerate(months)
                ],
                "placed": p,
                "placed_text": budget_versions.placement_text(p),
                "placed_tone": TONES[p["state"]],
                "error": (t or {}).get("error", ""),
            }
        )
    return out
