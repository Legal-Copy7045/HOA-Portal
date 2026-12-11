"""The lot map's street names (0.92.0; 0.98.0, owner 2026-12-11), named by a board member
as on Settings -> Lot map, so the map a tester or the walk opens is labelled. Only the demo's
two made-up streets; the other three keys stay blank, as a board that has not named them."""

from __future__ import annotations

STREETS = {"loop": "Fictional Meadow Lane", "main": "Imaginary Orchard Way"}


def seed(c) -> None:
    from community import lot_map

    lot_map.save_street_names(STREETS, actor=c.u("secretary"))
