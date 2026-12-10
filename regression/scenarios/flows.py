"""Shared steps for the end-to-end hand-off scenarios (``test_flow_*.py``,
owner 2026-12-08, 0.88.0: "I want to make sure the process flows end-to-end not
just each step in a unit test").

Each flow walks a whole multi-person process through the pages, one actor at a
time. After every step :func:`handed_to` checks the hand-off: the people who
must act next have it in their My items (board side, counted on the My items
page) and can open it; everybody else with a login does not have it. Each flow
runs with a manager serving and with none (:func:`no_manager`, D188).
"""

from __future__ import annotations

import datetime

from django.urls import reverse
from django.utils import timezone

from regression.scenarios import personas as P

BOARD = frozenset(P.BOARD)


def staff(manager: bool) -> frozenset:
    """Who does the manager's work: the board and the manager, or the board
    alone when no manager serves."""
    return BOARD | {"manager"} if manager else BOARD


def first_staff(manager: bool) -> str:
    """The one who takes the manager's step in a flow."""
    return "manager" if manager else "treasurer"


def no_manager(world) -> None:
    """End the manager's role (yesterday) and check no manager serves."""
    from community import services as community
    from community.models import Role, RoleAssignment
    from core import policy
    from core.manager_routing import manager_serving
    from core.policy import SYSTEM
    from core.scoping import system_access

    with system_access("flow: end the manager"):
        rows = list(
            RoleAssignment.objects.active().filter(
                role=Role.MANAGER, person=world["manager"].person
            )
        )
    for row in rows:
        community.end_role(
            row, end_date=timezone.localdate() - datetime.timedelta(days=1), actor=SYSTEM
        )
    policy.invalidate_roles()
    for persona in world.personas.values():
        if persona.user is not None:
            persona.user.__dict__.pop("_roles_cache", None)
    assert not manager_serving()


def setup(world, manager: bool) -> None:
    if not manager:
        no_manager(world)


def _bare(url: str) -> str:
    return url.split("#")[0].split("?")[0]


def waiting_on(world, url: str) -> set[str]:
    """Every persona with a login whose My items has a board-side row opening
    ``url`` (the work for the association, not their own home's tracking)."""
    from core import policy
    from core.my_items import BOARD_SIDE, items_for

    policy.invalidate_roles()
    out = set()
    for key in P.KEYS:
        user = world[key].user
        if user is None:
            continue
        user.__dict__.pop("_roles_cache", None)
        if any(i.side == BOARD_SIDE and _bare(i.url) == url for i in items_for(user)):
            out.add(key)
    return out


def handed_to(world, as_, url: str, expected, *, step: str) -> None:
    """After ``step``: exactly ``expected`` have it waiting in My items; one of
    them sees it on the My items page and every one of them opens it."""
    got = waiting_on(world, url)
    assert got == set(expected), (
        f"after {step}: waiting on {sorted(got)}, expected {sorted(expected)}"
    )
    for key in sorted(expected):
        assert as_(key).get(url).status_code == 200, (step, key)
    if expected:
        first = sorted(expected)[0]
        listing = as_(first).get(reverse("my_items") + "?side=all").content.decode()
        assert f'href="{url}' in listing, (step, first)


def page(as_, who: str, url: str) -> str:
    response = as_(who).get(url)
    assert response.status_code == 200, (who, url, response.status_code)
    return response.content.decode()


def emailed(effects, who_keys, words: str = "") -> None:
    """Each of ``who_keys`` got an email (since the mark) holding ``words``."""
    for key in who_keys:
        mails = effects.emailed(key)
        assert any(words in (m.subject + m.body) for m in mails), (key, words, len(mails))
