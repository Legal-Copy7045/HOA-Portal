"""No letter goes to a home its reader has sold or left (D-RIGHT-HOME, owner
2026-12-28: "we have to be absolutely sure that the right letter goes to the right
house"). Internal: whoever sends the letter checks its own permission."""

from __future__ import annotations

from core.scoping import system_access


def _streets(text: str) -> list[str]:
    """Each line of an address as a street to compare, without the town when the whole
    address was typed on one line ("1 Alpha Way, Anytown, PA 19380")."""
    from comms.postgrid import split_one_line
    from community.transfer_flow import _street_key

    lines = [line for line in (text or "").splitlines() if line.strip()]
    keys = (_street_key((split_one_line(line) or [line])[0]) for line in lines)
    return [key for key in keys if key]


def at_home(address: str, street: str) -> bool:
    """Whether the postal ``address`` is that of the home at ``street``."""
    return bool(home := _streets(street)[:1]) and home[0] in _streets(address)


def left_home_at(address: str, person_ids, *, rows=None) -> str:
    """The street of the home at ``address`` when one of these people had it and none of
    them owns it or lives there today; else "". ``rows``: every deed row of theirs as
    (person, home, street, whether it is current), when the caller has read them."""
    from community.models import Ownership, Person
    from community.services import current_homes

    ids = {int(p) for p in person_ids}
    if not (address or "").strip() or not ids:
        return ""
    with system_access("a letter's address: a home they left"):
        if rows is None:
            deeds = Ownership.objects.filter(person_id__in=ids)
            now = set(deeds.active().values_list("pk", flat=True))
            rows = [
                (person, lot, street, pk in now)
                for pk, person, lot, street in deeds.values_list(
                    "pk", "person_id", "lot_id", "lot__street_address"
                )
            ]
        here = [r for r in rows if r[0] in ids and at_home(address, r[2])]
        if not here or any(current for _p, _l, _s, current in here):
            return ""
        lots = {lot for _p, lot, _s, _c in here}
        for person in Person.objects.filter(pk__in=ids):  # sold, but still living there
            if any(home.pk in lots for home in current_homes(person)):
                return ""
    return here[0][2].splitlines()[0]


def left_by_name(name: str, address: str) -> str:
    """The same for a letter that only says who it is to: the home at ``address`` when
    ``name`` is one of its earlier owners and nobody of that name is there today."""
    from community.models import AccountContact, Lot, Ownership
    from operations.one_approver import same_name

    if not (address or "").strip() or not (name or "").strip():
        return ""
    with system_access("a letter's address: a home they left"):
        for lot in Lot.objects.all():
            if not at_home(address, lot.street_address):
                continue
            deeds = Ownership.objects.filter(lot=lot).select_related("person")
            now = [d.person for d in deeds.active()]
            now += [
                c.person
                for c in AccountContact.objects.active()
                .filter(account__lot=lot, person__isnull=False)
                .select_related("person")
            ]
            if any(same_name(name, p.display_name) for p in now):
                continue
            if any(same_name(name, d.person.display_name) for d in deeds):
                return lot.street_address.splitlines()[0]
    return ""


def address_today(person_id: int, lot_id: int) -> str:
    """Where this person gets mail about that home now ("" when nowhere is known)."""
    from community.models import Lot, Person
    from community.services import postal_address

    with system_access("a letter's address: where they get mail now"):
        person = Person.objects.filter(pk=person_id).first()
        lot = Lot.objects.filter(pk=lot_id).first()
    return postal_address(person, lot)[0].strip() if person and lot else ""


def same_address(one: str, other: str) -> bool:
    """The same street and town however they are typed: on one line or several, with
    "Street" or "St", with or without the last four digits of the ZIP."""
    from comms.postgrid import parse_address
    from community.transfer_flow import _street_key

    a, b = (parse_address("x", (text or "").splitlines()) for text in (one, other))
    if a is None or b is None:
        return _street_key(" ".join((one or "").split())) == _street_key(
            " ".join((other or "").split())
        )
    return all(
        _street_key(x) == _street_key(y)
        for x, y in (
            (f"{a.line1} {a.line2}", f"{b.line1} {b.line2}"),
            (a.city, b.city),
            (a.state, b.state),
            (a.zip[:5], b.zip[:5]),
        )
    )
