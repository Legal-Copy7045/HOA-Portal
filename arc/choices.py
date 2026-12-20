"""Where a project is and what kind it is (0.71.0: several of each).

A request keeps its kinds as a list of names (``project_types``) and its
places as a list of codes (``locations``). Rows from before 0.71.0 hold one
value in the old single columns; every reader goes through ``type_names`` and
``location_codes``, so those read as one-item lists.
"""

from __future__ import annotations

LOCATIONS = [("front", "Front"), ("side", "Side"), ("rear", "Back (rear)"), ("other", "Other")]
LOCATION_CODES = [code for code, _label in LOCATIONS]
# Short words for running text: "Side and back".
_SHORT = {"front": "front", "side": "side", "rear": "back", "other": "other"}


def type_names(listed, legacy: str = "") -> list[str]:
    names = [str(n).strip() for n in (listed or []) if str(n).strip()]
    if not names and (legacy or "").strip():
        names = [legacy.strip()]
    return list(dict.fromkeys(names))


def location_codes(listed, legacy: str = "") -> list[str]:
    codes = [c for c in (listed or []) if c in LOCATION_CODES]
    if not codes and legacy in LOCATION_CODES:
        codes = [legacy]
    return [c for c in LOCATION_CODES if c in codes]  # the form's order


def _soften(name: str) -> str:
    """Lower the first letter of a later name ("hot tub") unless the name
    looks like an acronym or proper word ("HVAC")."""
    if len(name) > 1 and name[1].isupper():
        return name
    return name[:1].lower() + name[1:]


def join_types(names: list[str]) -> str:
    """ "Patio, hot tub"."""
    return ", ".join(n if i == 0 else _soften(n) for i, n in enumerate(names))


def join_locations(codes: list[str]) -> str:
    """ "Side and back"; "Front, side and back"."""
    words = [_SHORT[c] for c in codes if c in _SHORT]
    if not words:
        return ""
    text = words[0] if len(words) == 1 else ", ".join(words[:-1]) + " and " + words[-1]
    return text[:1].upper() + text[1:]
