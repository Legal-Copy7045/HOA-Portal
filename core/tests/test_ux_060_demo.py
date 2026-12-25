"""Owner UI fix 7 on the demo (owner, 2026-12-02; core/tests/test_ux_060.py): every count
of waiting items equals the rows My items lists, for the demo's board member who owns a
home.

Its own module since D-CI-HALF (owner 2026-12-21): it reads the run's one shared demo
seed (core/tests/seeded_copy.py, copied for this module and rolled back at its end)
instead of running ``seed_demo`` again, about 100 s a run. A module-scoped seed stays
open for every later test of its module, so nothing else lives here. Fictional data
only."""

from __future__ import annotations

import pytest

from core.tests import clock, seeded_copy
from core.tests.test_ux_060 import _assert_counts_match

pytestmark = pytest.mark.django_db


@pytest.fixture(scope="module")
def _seeded(django_db_setup, django_db_blocker):
    # The same seed_demo (oak_creek) with SEED_DEMO_ALLOWED, made once a run.
    with django_db_blocker.unblock(), seeded_copy.demo_module() as ready:
        yield ready


@pytest.fixture
def seeded(_seeded):
    # After midnight, the test runs on the seed's day (core/tests/clock.py).
    with clock.at(_seeded):
        yield


def test_counts_match_rows_for_the_demo_board_member(client, seeded):
    from community.models import Ownership, Person
    from community.tests.factories import enroll_totp
    from core.scoping import system_access

    with system_access("t"):
        owners = Ownership.objects.active().values("person_id")
        person = (
            Person.objects.filter(board_seats__isnull=False, user__isnull=False, pk__in=owners)
            .select_related("user")
            .first()
        )
    assert person is not None, "the demo has a board member who owns a home"
    enroll_totp(person.user)  # a demo login has no second factor until set up
    _assert_counts_match(client, person.user)
