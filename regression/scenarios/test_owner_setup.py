"""Persona walks for D-OWNER-SETUP (owner 2026-12-19): the owner setup wizard.

Every login on the deed of a current home opens the wizard and skips a step (the board's
Owner setup table then counts it); staff, residents who are not on a deed and former owners
are refused with 403 and nothing is recorded; a visitor is sent to sign in. All data is
fictional."""

from __future__ import annotations

import pytest
from django.urls import reverse

pytestmark = pytest.mark.django_db


def _rows(**lookup):
    from community.models import OwnerSetupProgress
    from core.scoping import system_access

    with system_access("scenario: owner setup rows"):
        return list(OwnerSetupProgress.objects.filter(**lookup))


FUNCTION = "owners.setup_wizard"
ALLOWED = {"president", "sole_owner", "joint_a"}
REFUSED = {"manager", "auditor", "sysadmin", "tenant", "view_only", "former_owner"}


@pytest.mark.scenario(FUNCTION)
@pytest.mark.parametrize("who", sorted(ALLOWED | REFUSED))
def test_each_persona_opens_the_wizard_or_is_refused(world, as_, who):
    client = as_(who)
    start = client.get(reverse("owner_setup"))
    skipped = client.post(reverse("owner_setup_step", args=["home"]), {"action": "skip"})
    if who in ALLOWED:
        assert start.status_code == 302, who
        assert skipped.status_code == 302, who
        (row,) = _rows(person__user=world.user(who))
        assert row.home_at is not None, who
    else:
        assert start.status_code == 403 and skipped.status_code == 403, who
        assert _rows(person__user=world.user(who)) == [], who


@pytest.mark.scenario(FUNCTION, persona="anonymous")
def test_a_visitor_is_sent_to_sign_in(world, as_):
    client = as_("anonymous")
    for url in (reverse("owner_setup"), reverse("owner_setup_step", args=["home"])):
        response = client.get(url)
        assert response.status_code == 302 and "login" in response["Location"]
    assert _rows() == []
