"""Scene for the household member flow (household_member.flow.js): the owner's home and a
unique fictional name; the ask, the board's approval and what each person sees go through
the pages."""

from __future__ import annotations


def setup(scene) -> dict:
    from community.models import AccountChangeRequest, Ownership

    person = scene.person("owner4")
    lot = Ownership.objects.active().filter(person=person).select_related("lot").first().lot
    n = AccountChangeRequest.objects.filter(name__contains="(walk").count() + 1
    return {
        "lot_id": lot.pk,
        "name": f"Riley Helper (walk {n})",
        "email": f"riley.helper.walk{n}@example.com",
    }
