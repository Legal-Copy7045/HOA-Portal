"""Persona walks for D-OWNER-SETUP (owner 2026-12-19): the owner setup wizard.

Every login on the deed of a current home opens the wizard and skips a step (the board's
Owner setup table then counts it); staff, residents who are not on a deed and former owners
are refused with 403 and nothing is recorded; a visitor is sent to sign in. All data is
fictional."""

from __future__ import annotations

import datetime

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


# --- Co-owner invitations and passwordless sign-up (catch-up #298) ---------------------------

INVITE = "owners.coowner_invite"
SIGNUP = "owners.passwordless_signup"


def _invitations(person):
    from accounts.models import Invitation
    from core.scoping import system_access

    with system_access("scenario: co-owner invitations"):
        return list(Invitation.objects.filter(person=person))


def _co_owner_without_login(world, who):
    """A fictional co-owner of the inviting owner's first home (an owner
    persona's own home; sole_owner's for everyone refused)."""
    from community import services as community
    from core.policy import SYSTEM

    lot = world[who if who in ALLOWED else "sole_owner"].lots[0]
    person = community.record_person(display_name="Robin Co (demo)", email="", actor=SYSTEM)
    community.record_ownership(
        person=person, lot=lot, start_date=datetime.date(2020, 1, 1), actor=SYSTEM
    )
    return person


@pytest.mark.scenario(INVITE)
@pytest.mark.parametrize("who", sorted(ALLOWED | REFUSED))
def test_each_persona_invites_a_co_owner_or_is_refused(world, as_, who):
    from unittest import mock

    robin = _co_owner_without_login(world, who)
    client = as_(who)
    with mock.patch("accounts.tasks.send_invitation.defer"):
        response = client.post(
            reverse("owner_setup_step", args=["home"]),
            {"action": "invite", "person": robin.pk, "email": "robin.co@example.com"},
        )
    if who in ALLOWED:
        assert response.status_code == 302, who
        (inv,) = _invitations(robin)
        assert inv.email == "robin.co@example.com" and inv.invited_by_id == world.user(who).pk
    else:
        assert response.status_code == 403, who
        assert _invitations(robin) == [], who


@pytest.mark.scenario(INVITE, persona="anonymous")
def test_a_visitor_cannot_invite_a_co_owner(world, as_):
    robin = _co_owner_without_login(world, "sole_owner")
    response = as_("anonymous").post(
        reverse("owner_setup_step", args=["home"]),
        {"action": "invite", "person": robin.pk, "email": "robin.co@example.com"},
    )
    assert response.status_code == 302 and "login" in response["Location"]
    assert _invitations(robin) == []


@pytest.mark.scenario(SIGNUP, persona="sole_no_login")
def test_an_owner_without_a_login_signs_up_with_no_password(world, client_factory):
    import re

    from django.core import mail

    from accounts import services
    from accounts.models import User
    from community.models import Person
    from core.policy import SYSTEM
    from core.scoping import system_access

    person = world["sole_no_login"].person
    with system_access("scenario: an email for the invitation"):
        Person.objects.filter(pk=person.pk).update(email="no.login@example.com")
        person.refresh_from_db()
    inv = services.create_invitation(person=person, actor=SYSTEM, send_email=False)
    mail.outbox = []
    services.send_invitation_email(inv.pk)
    token = re.search(r"/invite/([^/\s]+)/", mail.outbox[-1].body).group(1)
    browser = client_factory()
    browser.get(reverse("invite_landing", args=[token]))
    accepted = browser.post(reverse("invite_accept"), {"step": "passwordless"})
    assert accepted["Location"] == reverse("mfa_index")
    user = User.objects.get(email="no.login@example.com")
    assert not user.has_usable_password()


@pytest.mark.scenario(SIGNUP, persona="anonymous")
def test_a_visitor_without_a_valid_link_gets_no_login(world, as_):
    from accounts.models import User

    before = User.objects.count()
    visitor = as_("anonymous")
    visitor.get(reverse("invite_landing", args=["not-a-real-link"]))
    response = visitor.post(reverse("invite_accept"), {"step": "passwordless"})
    assert response.status_code in (302, 403, 404)
    assert "mfa" not in response.get("Location", "")
    assert User.objects.count() == before
