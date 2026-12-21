"""The lot map on the Neighbor directory (owner 2026-12-10).

The shapes are the portal's own drawing of the community's site plan
(``lot_map_layout.json``: positions 1-44 in plat order, streets by key, no
names or addresses). Position N is the community's Nth home in lot-number
order, so the same drawing serves the real homes and the demo's.

What a lot shows (owner 2026-12-10, "All owner names"): its address, its lot
number and every current owner's name, to anyone who may open the directory
(``directory.view``); an owner's email and phone only while that owner is
listed in the directory, each only as they chose there. Former owners never.
"""

from __future__ import annotations

import functools
import json
from pathlib import Path

from audit.services import record_event
from core.policy import can, require
from core.scoping import system_access

LAYOUT_FILE = Path(__file__).with_name("lot_map_layout.json")
STREET_KEYS = ("loop", "main", "west", "north", "east")
STREET_HINTS = {
    "loop": "The curved road from the entrance round the loop",
    "main": "The long road across the middle, out to the north-east",
    "west": "The short road off the loop's west side",
    "north": "The short road north off the long road's far end",
    "east": "The short road south-east off the long road's far end",
}
MAX_NAME = 60
# Where along each road its name sits (as the site plan places them).
LABEL_AT = {"loop": "20%", "main": "27%", "west": "50%", "north": "50%", "east": "50%"}


class LotMapError(ValueError):
    pass


@functools.cache
def layout() -> dict:
    data = json.loads(LAYOUT_FILE.read_text())

    def pts(raw):
        return [(float(x), float(y)) for x, y in raw]

    return {
        "view": tuple(float(v) for v in data["view"]),
        "roads": [pts(ring) for ring in data["roads"]],
        "streets": [{"key": s["key"], "points": pts(s["points"])} for s in data["streets"]],
        "lots": sorted(
            (
                {
                    "position": int(lot["position"]),
                    "points": pts(lot["points"]),
                    # Where the number sits: a fixed distance in from the road,
                    # so a row's numbers line up (owner 2026-12-10).
                    "label": tuple(float(v) for v in lot["label"]),
                }
                for lot in data["lots"]
            ),
            key=lambda lot: lot["position"],
        ),
    }


def _points(points) -> str:
    return " ".join(f"{x:.1f},{y:.1f}" for x, y in points)


def _path(points) -> str:
    head, *rest = points
    return f"M{head[0]:.1f},{head[1]:.1f} " + " ".join(f"L{x:.1f},{y:.1f}" for x, y in rest)


def street_names() -> dict[str, str]:
    from community.models import LotMapSettings

    row = LotMapSettings.objects.first()
    names = row.street_names if row else {}
    return {k: str(names.get(k, "")) for k in STREET_KEYS}


def save_street_names(names: dict, *, actor, request=None):
    """A board member names the streets (newest row wins; audited by count)."""
    from community.models import LotMapSettings

    require(actor, "lot_map.manage")
    clean = {}
    for key in STREET_KEYS:
        value = " ".join(str(names.get(key, "")).split())
        if len(value) > MAX_NAME:
            raise LotMapError(f"A street name can be at most {MAX_NAME} characters.")
        clean[key] = value
    row = LotMapSettings.objects.create(street_names=clean, saved_by=actor)
    record_event(
        "lot_map.streets_named",
        actor=actor,
        request=request,
        target=row,
        metadata={"named": sum(1 for v in clean.values() if v)},
    )
    return row


def _homes():
    """The community's homes in lot-number order, each with its current
    owners and what each owner shares in the directory."""
    from community.models import ContactProfile, Lot, Ownership

    with system_access("lot map: addresses, owner names, opted-in contact details"):
        lots = list(Lot.objects.order_by("number"))
        ownerships = list(
            Ownership.objects.active()
            .select_related("person")
            .order_by("lot_id", "start_date", "id")
        )
        profiles = {
            p.person_id: p
            for p in ContactProfile.objects.filter(person_id__in={o.person_id for o in ownerships})
        }
    owners: dict[int, list] = {}
    for o in ownerships:
        p = profiles.get(o.person_id)
        # 0.108 (owner 2026-12-14): listed unless they hid their details.
        listed = p is None or p.in_directory
        entry = {
            "name": o.person.display_name,
            "hidden": not listed,
            "email": o.person.email if p and listed and p.directory_show_email else "",
            "phone": p.phone if p and listed and p.directory_show_phone else "",
        }
        if entry not in owners.setdefault(o.lot_id, []):
            owners[o.lot_id].append(entry)
    return lots, owners


def map_for(user) -> dict:
    """Everything the map template draws, for one viewer."""
    require(user, "directory.view")
    lots, owners = _homes()
    # A hidden owner's name is left off for neighbors; the board, the
    # manager and the auditor still see who owns each home.
    hidden = {lot_id: sum(1 for o in rows if o["hidden"]) for lot_id, rows in owners.items()}
    if not can(user, "lot.view_all"):
        owners = {lot_id: [o for o in rows if not o["hidden"]] for lot_id, rows in owners.items()}
    person = getattr(user, "person", None)
    mine = set()
    if person is not None:
        from community.models import Ownership

        with system_access("lot map: the viewer's own homes"):
            mine = set(
                Ownership.objects.active().filter(person=person).values_list("lot_id", flat=True)
            )
    shape = layout()
    names = street_names()
    shapes = []
    for spot, lot in zip(shape["lots"], lots, strict=False):
        cx, cy = spot["label"]
        shapes.append(
            {
                "id": lot.pk,
                "number": lot.number,
                "address": lot.label,
                "owners": owners.get(lot.pk, []),
                "hidden": hidden.get(lot.pk, 0),
                "mine": lot.pk in mine,
                "points": _points(spot["points"]),
                "cx": f"{cx:.1f}",
                "cy": f"{cy + 3:.1f}",
            }
        )
    x, y, w, h = shape["view"]
    return {
        "view_box": f"{x:g} {y:g} {w:g} {h:g}",
        "roads": " ".join(_path(ring) + " Z" for ring in shape["roads"]),
        "streets": [
            {
                "key": s["key"],
                "path": _path(s["points"]),
                "name": names[s["key"]],
                "at": LABEL_AT.get(s["key"], "50%"),
            }
            for s in shape["streets"]
        ],
        "lots": shapes,
        "mine": any(lot["mine"] for lot in shapes),
        "unplaced": max(0, len(lots) - len(shape["lots"])),
    }


def placement() -> list[dict]:
    """For the settings page: which home each drawn position shows."""
    from community.models import Lot

    with system_access("lot map: which home each position shows"):
        lots = list(Lot.objects.order_by("number"))
    spots = layout()["lots"]
    return [{"position": s["position"], "lot": lot} for s, lot in zip(spots, lots, strict=False)]


def placement_problem() -> str:
    """A warning for the settings page when matching by position may put a
    home on the wrong drawn lot (0.92.0 review): the homes' count differs from
    the drawing's, or their lot numbers are not one unbroken run."""
    from community.models import Lot

    with system_access("lot map: is each home on its drawn lot"):
        numbers = list(Lot.objects.order_by("number").values_list("number", flat=True))
    drawn = len(layout()["lots"])
    if not numbers:
        return ""
    if len(numbers) != drawn:
        return (
            f"The drawing has {drawn} lots but there are {len(numbers)} homes, so some lots "
            "may show the wrong home. Check the table below before owners use the map."
        )
    if numbers[-1] - numbers[0] != len(numbers) - 1:
        return (
            "The lot numbers have a gap, so some lots may show the wrong home. Check the "
            "table below before owners use the map."
        )
    return ""
