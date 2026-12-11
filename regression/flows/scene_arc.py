"""Scene for the ARC flow (regression/flows/arc.flow.js): an applicant whose recorded neighbors
are owners off the board, each neighbor home's first owner with a sign-in of their own.

No ARC data is made here: the applicant files the request through the pages."""

from __future__ import annotations


def setup(scene) -> dict:
    from arc.signoffs import neighbors_of
    from community.models import Ownership, Person, RoleAssignment

    board = set(Person.objects.filter(board_seats__isnull=False).values_list("pk", flat=True))
    staff = set(RoleAssignment.objects.active().values_list("person_id", flat=True))
    taken = board | staff

    def owners(lot):
        return list(
            Ownership.objects.active().filter(lot=lot).select_related("person").order_by("pk")
        )

    rows = (
        Ownership.objects.active()
        .filter(person__user__isnull=False)
        .exclude(person__in=taken)
        .select_related("person", "lot")
        .order_by("lot__number")
    )
    for row in rows:
        lots = neighbors_of(row.lot)
        if not lots:
            continue
        found = [owners(lot) for lot in lots]
        if not all(found) or any(o.person_id in taken for each in found for o in each):
            continue
        if any(o.person_id == row.person_id for each in found for o in each):
            continue
        scene.login("arc_applicant", row.person)
        neighbors = []
        for n, each in enumerate(found, 1):
            scene.login(f"arc_neighbor{n}", each[0].person)
            neighbors.append({"key": f"arc_neighbor{n}", "lot": each[0].lot.label})
        # Someone else entirely: an owner who is neither the applicant nor asked.
        involved = {row.lot_id, *(lot.pk for lot in lots)}
        other = (
            Ownership.objects.active()
            .exclude(lot_id__in=involved)
            .exclude(person__in=taken)
            .select_related("person")
            .order_by("lot__number")
            .first()
        )
        scene.login("arc_other_owner", other.person)
        return {"lot": row.lot.label, "neighbors": neighbors}
    return {"skip": "no owner whose neighbors are all owners off the board"}
