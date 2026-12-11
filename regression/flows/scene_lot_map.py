"""Scene for the lot map flow (lot_map.flow.js, 0.98.0): the demo's named streets (seeded by
``community/demo/states/lot_map.py``) and which lot to tap; nothing is changed."""

from __future__ import annotations


def setup(scene) -> dict:
    from community import lot_map

    streets = [name for name in lot_map.street_names().values() if name]
    return {"streets": streets, "tap_index": 5}
