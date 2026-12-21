"""0.89.0 (owner on the preview): the demo sweep of the "Waiting for you" strip
(core.waiting_strip; the unit tests are core/tests/test_waiting_strip.py).

The sweep signs in as every demo persona, in each mode they have, and opens every
menu entry and hub tile that shows a count: the page's strip shows that number and
lists exactly that many items. The run's demo seed is copied for this module
(core/tests/seeded_copy.py) and rolled back at its end, each test in its own
savepoint. Its own module since 0.92.1 (D-SPEED G): a module-scoped seed stays open
for every later test of its module, and the unit tests make homes of their own.
"""

from __future__ import annotations

import pytest

from community.demo.states import PERSONAS
from community.tests.factories import enroll_totp
from core import navigation, policy
from core.scoping import system_access
from core.tests import clock, seeded_copy
from core.tests.test_waiting_strip import _check

pytestmark = pytest.mark.django_db


# --- Demo sweep: every role, every counted menu entry and tile --------------------------------


@pytest.fixture(scope="module")
def _seeded(django_db_setup, django_db_blocker):
    # The run's one seed, copied for this module (core/tests/seeded_copy.py), rolled back
    # at its end: the same seed_demo with SEED_DEMO_ALLOWED and no vendor key.
    with django_db_blocker.unblock(), seeded_copy.demo_module() as began:
        from community.tests.test_demo_coverage import _persona_users

        with system_access("waiting strip sweep"):
            users = _persona_users()
        for user in users.values():
            enroll_totp(user)
        yield users, began


@pytest.fixture
def seeded(_seeded):
    # After midnight, each test runs on the seed's day (core/tests/clock.py).
    users, began = _seeded
    with clock.at(began):
        yield users


# The personas who switch between Homeowner and Board Mode (board members and ARC
# reviewers who own a home): each mode is its own test, so one persona's sweep (up to
# 222 s on CI as one test) no longer sets the end of the run (0.92.1, D-SPEED G). Each
# test checks the persona still has exactly the modes listed here, so none is skipped.
TOGGLED = (
    "president",
    "vice_president",
    "treasurer",
    "secretary",
    "director",
    "arc_reviewer",
    "arc_reviewer_2",
)
SWEEP = [
    pytest.param(p.key, mode, id=f"{p.key}-{mode}" if mode else p.key)
    for p in PERSONAS
    for mode in ((navigation.HOME_MODE, navigation.BOARD_MODE) if p.key in TOGGLED else (None,))
]


@pytest.mark.page_sweep  # sampled on a builder's pull request (D-CI-HALF, core/tests/ci_select.py)
@pytest.mark.parametrize("key, mode", SWEEP)
def test_every_counted_menu_entry_and_tile_opens_a_page_that_says_the_same_number(
    client, seeded, key, mode
):
    toggled = navigation.has_toggle(policy.roles_for(seeded[key]).groups)
    assert toggled == (key in TOGGLED), f"{key}: update TOGGLED (switches modes: {toggled})"
    wrong, positive, zero = _check(client, seeded[key], key, only=mode)
    assert not wrong, wrong
    if not positive + zero:
        # owner_late, joint_b, owner_arc: a sign-in reset waits in front of the portal.
        assert key in ("owner_late", "joint_b", "owner_arc"), key
        # A skipped sweep isn't a passed one: finish the reset as the owner
        # would (its code used; this test's savepoint rolls it back), then
        # sweep the menu behind it.
        from django.utils import timezone

        from accounts import mfa_reset

        with system_access("waiting strip sweep"):
            reset = mfa_reset.open_reset_for(seeded[key])
            assert reset is not None, f"{key}: no menu, and no sign-in reset in front of it"
            type(reset).objects.unscoped("waiting strip sweep").filter(pk=reset.pk).update(
                code_used_at=timezone.now()
            )
        wrong, positive, zero = _check(client, seeded[key], key, only=mode)
        assert not wrong, wrong
        assert positive + zero, f"{key}: still no menu once the reset is finished"
    if key in ("president", "manager", "treasurer") and mode != navigation.HOME_MODE:
        # Board work is on the Board Mode menu (the manager has only the one mode).
        assert positive, "the demo puts work on this role's menu (test_demo_coverage)"
