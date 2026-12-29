"""The capacity a signature was given in ("signing as", D142).

Every signature or acknowledgement record keeps, from the moment it is made,
the capacity its signer acted in: the home they signed for ("Owner of 12
Example Lane"), or the office or role ("President, Oak Creek Farms
Homeowners Association", "Director, ...", "Member, Architectural Review
Committee"). It is a stored snapshot on the append-only record itself, never
looked up again: ownership and offices change, the record does not. A home is
named by its street line only (the owner's ruling, 2026-11-29: "Just the
first line is sufficient"), never city, state or ZIP.

Records made before D142 have no stored capacity and show
``NOT_RECORDED``; nothing is inferred afterwards. The capacity goes in the
record, never in the audit log (it can carry an address).
"""

from __future__ import annotations

import datetime
from dataclasses import dataclass

from django.db import models

NOT_RECORDED = "(capacity not recorded)"


class CapacityKind(models.TextChoices):
    OWNER = "owner", "Owner of a home"
    CONTACT = "contact", "Household member for a home"
    NEIGHBOR = "neighbor", "Neighbor at a home (paper form)"
    OFFICE = "office", "Office"
    DIRECTOR = "director", "Director"
    COMMITTEE = "committee", "Committee member"
    MANAGER = "manager", "Community manager"
    SIGNER = "signer", "Signer"


@dataclass(frozen=True)
class Capacity:
    kind: str
    line: str
    address: str = ""

    def fields(self) -> dict:
        """The model fields of ``SigningCapacityFields`` for this capacity."""
        return {
            "signing_kind": self.kind,
            "signing_as": self.line[:300],
            "signing_address": self.address[:200],
        }


class SigningCapacityFields(models.Model):
    """The stored "signing as" snapshot. Set when the record is created and
    never changed (the records using it are append-only: model, trigger,
    runtime grants). Blank on records made before D142."""

    signing_kind = models.CharField(max_length=12, blank=True, choices=CapacityKind.choices)
    # The whole line as shown: "Owner of 12 Example Lane".
    signing_as = models.CharField(max_length=300, blank=True)
    # The street line of the home signed for, when it was for a home.
    signing_address = models.CharField(max_length=200, blank=True)

    class Meta:
        abstract = True

    @property
    def signing_as_display(self) -> str:
        return self.signing_as or NOT_RECORDED


def street_line(text: str) -> str:
    """The first line of an address, on one line ("12 Example Lane"): for a
    typed address the part before the first comma or line break."""
    lines = (text or "").strip().splitlines()
    first = lines[0] if lines else ""
    first = first.split(",")[0]
    return " ".join(first.split())


def association_name() -> str:
    from community.models import CommunityProfile

    return " ".join((CommunityProfile.get().legal_name or "").split())


def owner_of(address: str) -> Capacity:
    return Capacity(CapacityKind.OWNER, f"Owner of {address}", address)


def contact_for(address: str) -> Capacity:
    return Capacity(CapacityKind.CONTACT, f"Household member for {address}", address)


def neighbor_at(address: str, how: str = "signed paper form") -> Capacity:
    """A signature on paper entered by staff (or by an old emailed link): the
    home it was asked of, not a claim about who the signer is."""
    return Capacity(CapacityKind.NEIGHBOR, f"Neighbor at {address} ({how})", address)


def _held(codes) -> str:
    """ "Treasurer", or both offices of someone holding two: "Secretary and Treasurer"."""
    from community.models import Office

    labels = dict(Office.choices)
    return " and ".join(labels.get(c, c) for c in sorted(codes))


def office(codes) -> Capacity:
    return Capacity(CapacityKind.OFFICE, f"{_held(codes)}, {association_name()}")


def director() -> Capacity:
    return Capacity(CapacityKind.DIRECTOR, f"Director, {association_name()}")


def committee_member(name: str) -> Capacity:
    return Capacity(CapacityKind.COMMITTEE, f"Member, {' '.join((name or '').split())}")


def manager() -> Capacity:
    return Capacity(CapacityKind.MANAGER, f"Community manager, {association_name()}")


def for_home(person, lot, on: datetime.date | None = None) -> Capacity | None:
    """Owner of, or household member for, ``lot`` on ``on`` (today): the
    capacity a person signs in for that home, or None when they are neither.
    The caller chooses the home (the one the signature is for); it is never
    "the first home on file"."""
    from community.models import AccountContact, ContactKind, Ownership
    from core.scoping import system_access

    if person is None or lot is None:
        return None
    address = lot.label
    with system_access("signing capacity"):
        if Ownership.objects.active(on).filter(person=person, lot=lot).exists():
            return owner_of(address)
        if (
            AccountContact.objects.active(on)
            .filter(person=person, account__lot=lot, kind=ContactKind.AUTHORIZED)
            .exists()
        ):
            return contact_for(address)
    return None


def homes_for(person, on: datetime.date | None = None) -> list:
    """The homes a person may sign for (owned, or a household member), in
    address order: the choice shown when a signature could be for any of them."""
    from community.models import AccountContact, ContactKind, Lot, Ownership, sorted_homes
    from core.scoping import system_access

    if person is None:
        return []
    with system_access("signing capacity: homes"):
        owned = Ownership.objects.active(on).filter(person=person).values_list("lot_id", flat=True)
        contact = (
            AccountContact.objects.active(on)
            .filter(person=person, kind=ContactKind.AUTHORIZED)
            .values_list("account__lot_id", flat=True)
        )
        lots = list(Lot.objects.filter(pk__in=set(owned) | set(contact)))
    return sorted_homes(lots)


def board_member(person, on: datetime.date | None = None) -> Capacity | None:
    """The office held on ``on`` (today), else "Director" while on the
    board; None for someone with neither."""
    from community.models import BoardSeat, OfficeHolding
    from core.scoping import system_access

    if person is None:
        return None
    with system_access("signing capacity: offices"):
        codes = list(
            OfficeHolding.objects.active(on).filter(person=person).values_list("office", flat=True)
        )
        if codes:
            return office(codes)
        if BoardSeat.objects.active(on).filter(person=person).exists():
            return director()
    return None


def board_offices(person_ids, on: datetime.date, *, acted: bool = False) -> dict[int, str]:
    """Each person's place on the board on ``on``, in words and without the
    association's name: the office or offices held that day ("President",
    "Secretary and Treasurer"), else "Director" for a board seat, else "Board
    member" when the portal holds neither for that day. ``acted``: they voted or signed that
    day, so for someone who left the board later the same day it is what ended then (#680)."""
    from community.models import BoardSeat, OfficeHolding
    from core.scoping import system_access

    ids = set(person_ids)
    held: dict[int, list[str]] = {}
    with system_access("board offices on a day"):
        for pk, code in (
            OfficeHolding.objects.active(on)
            .filter(person_id__in=ids)
            .values_list("person_id", "office")
        ):
            held.setdefault(pk, []).append(code)
        seated = set(
            BoardSeat.objects.active(on)
            .filter(person_id__in=ids)
            .values_list("person_id", flat=True)
        )
        left = ids - set(held) - seated if acted else set()
        if left:
            for pk, code in OfficeHolding.objects.filter(
                person_id__in=left, end_date=on
            ).values_list("person_id", "office"):
                held.setdefault(pk, []).append(code)
            seated |= set(
                BoardSeat.objects.filter(person_id__in=left, ended_on=on).values_list(
                    "person_id", flat=True
                )
            )
    return {
        pk: _held(held[pk]) if pk in held else "Director" if pk in seated else "Board member"
        for pk in ids
    }


def person_of(user):
    from community.models import Person
    from core.scoping import system_access

    if user is None or getattr(user, "pk", None) is None:
        return None
    with system_access("signing capacity: person"):
        return Person.objects.filter(user=user).first()
