"""No letter goes to a home its reader has sold or left (D-RIGHT-HOME, owner
2026-12-28: "we have to be absolutely sure that the right letter goes to the right
house"). Internal: whoever sends the letter checks its own permission."""

from __future__ import annotations

from dataclasses import replace

from comms import recipient_check
from core.scoping import system_access


def _read(text: str) -> tuple[list[str], tuple[str, str]]:
    """An address as its lines without the town, and the town's name and ZIP code ("" when
    it gives none); also when it was all typed on one line."""
    from comms import postgrid

    lines, town = [], ("", "")
    for line in (text or "").splitlines():
        if not line.strip():
            continue
        whole = postgrid.split_one_line(line)
        if whole:
            lines.append(whole[0])
        elif not postgrid.is_city_line(line):
            lines.append(line)
            continue
        read = postgrid.parse_address("x", ["1 A St", whole[1] if whole else line])
        town = (recipient_check.squeezed(read.city), read.zip[:5]) if read else town
    return lines, town


_UNIT = {"unit", "bldg", "fl", "lot"}


def _only_unit(line: str) -> bool:
    """An apartment on a line of its own ("Apt 4", "2nd Floor", "Rear"): part of the street
    over it. "PA 19380" or a phone number is not."""
    read = recipient_check.street("1 Main", line)
    return (
        read.typed == "main"
        and any(c.isalpha() for c in line)
        and any(kind in _UNIT for kind, _n in read.numbers)
    )


def _street(lines: list[str]) -> recipient_check.Street:
    """The first line's street, with the apartment lines right under it, or over it."""
    n = 1
    read = recipient_check.street(*lines[:n])
    while n < len(lines) and (_only_unit(lines[n]) or not (read.house or read.typed)):
        n += 1
        read = recipient_check.street(*lines[:n])
    return read


def _same(read: recipient_check.Street, at: recipient_check.Street) -> bool:
    """One home. A lot's number beside a house number may be missing on one side."""
    if read.house and at.house and not all("lot" in dict(x.numbers) for x in (read, at)):
        read, at = (
            replace(x, numbers=tuple(n for n in x.numbers if n[0] != "lot")) for x in (read, at)
        )
    if not (at.numbers or at.typed):
        return False
    return read == at or (bool(read.house) and recipient_check.same_street(read, at))


def _run_on(text: str) -> list[str]:
    """Its lines with the street and the town in one and nothing between them:
    "1 Alpha Way Anytown, PA 19380"."""
    from comms import postgrid

    return [
        line
        for line in (text or "").splitlines()
        if postgrid.is_city_line(line)
        and not postgrid.split_one_line(line)
        and any(c.isdigit() for c in line.split()[0])
    ]


# "St" may begin a town: "St Louis".
_GOES_ON = (recipient_check.COMMON_SUFFIXES | {"ext"}) - {"st"}


def _starts(text: str) -> list[recipient_check.Street]:
    """The streets such a line may begin with, never one cut before its apartment or its
    "Way"."""
    out = []
    for line in _run_on(text):
        words = line.split()
        for n in range(2, len(words)):
            after = recipient_check.street("1 Main", words[n])
            unit = any(
                recipient_check.street("1 Main", " ".join(words[n:end])).numbers[1:]
                for end in (n + 1, n + 2)
            )
            start, before = (recipient_check.street(" ".join(words[:m])) for m in (n, n - 1))
            cut = start == before and start.typed == before.typed  # ends in "Apt"
            if not (unit or cut or after.suffix in _GOES_ON):
                out.append(start)
    return out


def at_home(address: str, street: str) -> bool:
    """Whether the postal ``address`` is that of the home at ``street``: the same street
    and apartment, and the same town when both give one."""
    home, town = _read(street)
    lines, other = _read(address)
    found = [_street(lines[n:]) for n in range(len(lines))]
    if home:
        at = _street(home)
        same = any(_same(read, at) for read in found) or at in _starts(address)
    else:
        whole = [[recipient_check.street(x) for x in _run_on(t)] for t in (street, address)]
        same = any(read in _starts(street) for read in found) or any(
            x in whole[1] for x in whole[0]
        )
    if not same:
        return False
    return not (all(town) and all(other)) or town[0] == other[0] or town[1] == other[1]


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

    a, b = (parse_address("x", (text or "").splitlines()) for text in (one, other))
    if a is None or b is None:
        plain = [" ".join((text or "").casefold().split()) for text in (one, other)]
        return plain[0] == plain[1]
    return recipient_check.street(a.line1, a.line2) == recipient_check.street(
        b.line1, b.line2
    ) and (recipient_check.squeezed(a.city), a.state, a.zip[:5]) == (
        recipient_check.squeezed(b.city),
        b.state,
        b.zip[:5],
    )
