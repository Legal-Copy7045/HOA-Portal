"""Scene for the approval-rule flow (D181): a person with a login and no role, the one the
president nominates as sysadmin ("Grant the sysadmin role" needs a different board member)."""

from __future__ import annotations


def setup(scene) -> dict:
    from community import services
    from community.models import Person
    from core.policy import SYSTEM

    n = Person.objects.filter(display_name__startswith="Robin Keys (walk)").count() + 1
    person = services.record_person(
        display_name=f"Robin Keys (walk) {n}",
        email=f"reg-flow-nominee-{n}@example.com",
        actor=SYSTEM,
    )
    scene.login(f"nominee{n}", person, email=f"reg-flow-nominee-{n}@example.com")
    # The flow reads the nominee under one key; the sign-in is theirs alone.
    scene.people["nominee"] = scene.people.pop(f"nominee{n}")
    return {"person_id": person.pk, "name": person.display_name}
