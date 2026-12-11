"""The scene for the nightly walk's multi-person flows (D201, owner 2026-12-10).

    python regression/page_setup.py flow-scene <out.json>

Runs against the walkthrough stage's throwaway demo database, after its crawl. It gives each
demo persona a flow needs a sign-in of their own (the fictional test password and an
authenticator app, so the browser signs in through the real pages), then lets each flow set
its scene: ``regression/flows/scene_<key>.py`` with ``setup(scene) -> dict`` (the facts the
flow's ``<key>.flow.js`` reads: ids, names). Services are called only to set a scene that no
page makes (a meeting already running, a fake AI answer); every step of a flow itself goes
through the pages.

The output (sign-in material: never uploaded, removed by the workflow's clean-up and refused
by ``nightly_walk.py artifact``)::

    {"people": {key: {"email", "password", "secret", "name"}}, "flows": {key: {...facts}}}

A scene that cannot be set records ``{"skip": "<why>"}``: the flow is then reported red with
that reason instead of stopping the others.
"""

from __future__ import annotations

import importlib
import json
import pkgutil
import traceback
from pathlib import Path

HERE = Path(__file__).resolve().parent


class Scene:
    """The people of the night's flows, keyed by a short name (``president``, ``owner``...)."""

    def __init__(self):
        self.people: dict[str, dict] = {}
        self.persons: dict[str, object] = {}

    def login(self, key: str, person, email: str = "") -> dict:
        """A sign-in for ``person`` under ``key``: their own login (a new one on ``email`` when
        they have none), the test password and an authenticator app."""
        from allauth.mfa.models import Authenticator

        from accounts.models import User
        from accounts.tests.helpers import PASSWORD
        from community import services
        from community.tests.factories import enroll_totp
        from core.policy import SYSTEM

        if key in self.people:
            return self.people[key]
        if person.user_id is None:
            email = email or f"reg-flow-{key.replace('_', '-')}@example.com"
            user = User.objects.filter(email=email).first() or User.objects.create_user(email)
            services.link_login(person, user, actor=SYSTEM)
            person.refresh_from_db()
        user = person.user
        user.set_password(PASSWORD)
        user.save(update_fields=["password"])
        found = Authenticator.objects.filter(user=user, type="totp").first()
        secret = found.data["secret"] if found is not None else enroll_totp(user)
        self.people[key] = {
            "email": user.email,
            "password": PASSWORD,  # nosec B105 - the fictional demo test password
            "secret": secret,
            "name": person.display_name,
        }
        self.persons[key] = person
        return self.people[key]

    def staff(self, key: str, name: str, role: str) -> dict:
        """A new person holding ``role`` (recorded directly: a throwaway demo database)."""
        from community import services
        from core.policy import SYSTEM

        person = services.record_person(
            display_name=name, email=f"reg-flow-{key.replace('_', '-')}@example.com", actor=SYSTEM
        )
        services._record_role(
            person=person,
            role=role,
            start_date=services.today(),
            appointed_by="",
            citation="",
            actor=SYSTEM,
            request=None,
        )
        return self.login(key, person)

    def person(self, key: str):
        return self.persons[key]


def _base_people(scene: Scene) -> None:
    """The demo community's own people: the four officers, a director without an office, the
    two ARC reviewers, the manager, the sysadmin, the auditor and two owners off the board."""
    from community.models import OfficeHolding, Ownership, Person, Role, RoleAssignment
    from core.scoping import system_access

    with system_access("flow scene: people"):
        for holding in OfficeHolding.objects.active().select_related("person"):
            scene.login(holding.office, holding.person)
        director = (
            Person.objects.filter(board_seats__isnull=False, user__isnull=False)
            .exclude(pk__in=OfficeHolding.objects.active().values("person"))
            .distinct()
            .order_by("pk")
            .first()
        )
        if director is not None:
            scene.login("director", director)
        reviewers = (
            RoleAssignment.objects.active()
            .filter(role=Role.ARC_REVIEWER)
            .select_related("person")
            .order_by("pk")
        )
        for n, row in enumerate(reviewers[:2], 1):
            scene.login(f"arc{n}", row.person)
        for role, key in (
            (Role.MANAGER, "manager"),
            (Role.SYSADMIN, "sysadmin"),
            (Role.AUDITOR, "auditor"),
        ):
            row = RoleAssignment.objects.active().filter(role=role).order_by("pk").first()
            if row is not None:
                scene.login(key, row.person)
        board = Person.objects.filter(board_seats__isnull=False).values("pk")
        staff = RoleAssignment.objects.active().values("person")
        owners = (
            Ownership.objects.active()
            .exclude(person__in=board)
            .exclude(person__in=staff)
            .filter(person__user__isnull=False)
            .select_related("person", "lot")
            .order_by("lot__number")
        )
        seen = set()
        for row in owners:
            if row.person_id in seen:
                continue
            seen.add(row.person_id)
            scene.login(f"owner{len(seen)}" if len(seen) > 1 else "owner", row.person)
            if len(seen) == 4:
                break


def flow_modules() -> list[str]:
    return sorted(
        m.name[len("scene_") :]
        for m in pkgutil.iter_modules([str(HERE)])
        if m.name.startswith("scene_")
    )


def build(out: str, only: set[str] | None = None) -> dict:
    from core.scoping import system_access

    scene = Scene()
    _base_people(scene)
    facts: dict[str, dict] = {}
    for key in flow_modules():
        if only and key not in only:
            continue
        module = importlib.import_module(f"regression.flows.scene_{key}")
        try:
            with system_access(f"flow scene: {key}"):
                facts[key] = module.setup(scene) or {}
        except Exception as exc:  # one flow's scene must not stop the others
            last = traceback.extract_tb(exc.__traceback__)[-1]
            facts[key] = {
                "skip": f"{type(exc).__name__} in {Path(last.filename).name}:{last.lineno}"
            }
    data = {"people": scene.people, "flows": facts}
    Path(out).write_text(json.dumps(data, indent=1), encoding="utf-8")
    return data
