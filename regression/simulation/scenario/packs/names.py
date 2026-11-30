"""The scenario packs' names and the ``--scenario`` value (no Django needed:
sim.py and run.py read it before Django is set up)."""

from __future__ import annotations

ORDER = (
    "sale_in_collections",
    "contested_election",
    "special_assessment_plans",
    "claim_and_project",
    "year_end",
    "board_turnover",
    "bank_noise",
)


def parse(value: str | None) -> tuple[str, ...]:
    """``all``, ``none`` or names separated by commas, as a tuple of names
    (ValueError for an unknown name)."""
    text = (value or "all").strip().lower()
    if text in ("", "all"):
        return ORDER
    if text == "none":
        return ()
    names = [n.strip() for n in text.split(",") if n.strip()]
    unknown = [n for n in names if n not in ORDER]
    if unknown:
        raise ValueError(
            f"unknown scenario pack(s): {', '.join(unknown)} (choose from all, none, "
            + ", ".join(ORDER)
            + ")"
        )
    return tuple(n for n in ORDER if n in names)
