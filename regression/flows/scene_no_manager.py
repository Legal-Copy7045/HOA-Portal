"""Scene for the no-manager flow (no_manager.flow.js, 0.98.0): every manager serving, the day,
and a records request description. The flow itself ends each manager's role on their person
page, walks a records request with only the board, and grants the role back on the same page,
so the dark-mode pass after the flows finds the manager as before."""

from __future__ import annotations


def setup(scene) -> dict:
    from django.utils import timezone

    from community.models import Role, RoleAssignment
    from governance.models import RecordsRequest

    # Every manager serving (the demo's, and the walk's own crawl login for the manager role).
    managers = sorted(
        set(
            RoleAssignment.objects.active()
            .filter(role=Role.MANAGER)
            .values_list("person_id", flat=True)
        )
    )
    if not managers:
        return {"skip": "the demo has no manager"}
    n = RecordsRequest.objects.filter(description__contains="(walk").count() + 1
    return {
        "managers": managers,
        "today": timezone.localdate().isoformat(),
        "description": f"The pond contract, no manager serving (walk {n})",
    }
