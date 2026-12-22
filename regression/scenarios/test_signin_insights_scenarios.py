"""Persona walks for D-SIGNIN-EASY (owner 2026-12-21): Sign-in insights.

The sysadmin opens Sign-in insights and sees failed sign-ins as counts with
nothing that names who failed; opening the page changes nothing. The board,
the manager, the auditor and owners are refused with 403, both on the page and
on removing passwords, and a visitor is sent to sign in. All data is fictional."""

from __future__ import annotations

import pytest
from django.urls import reverse

pytestmark = pytest.mark.django_db

FUNCTION = "sysadmin.signin_insights"
REFUSED = ("president", "manager", "auditor", "sole_owner", "phone_only")


@pytest.mark.scenario(FUNCTION)
@pytest.mark.parametrize("who", ["sysadmin"])
def test_the_sysadmin_sees_counts_and_never_who(world, as_, effects, who):
    effects.mark()
    page = as_(who).get(reverse("signin_insights"))
    html = page.content.decode()
    assert page.status_code == 200
    assert world["sole_owner"].email not in html
    assert effects.nothing_changed(), effects.changes()


@pytest.mark.scenario(FUNCTION)
@pytest.mark.parametrize("who", REFUSED)
def test_everyone_else_is_refused(world, as_, effects, who):
    effects.mark()
    client = as_(who)
    assert client.get(reverse("signin_insights")).status_code == 403, who
    assert client.post(reverse("password_purge"), {"who": "all"}).status_code == 403, who
    assert effects.nothing_changed(), effects.changes()


@pytest.mark.scenario(FUNCTION, persona="anonymous")
def test_a_visitor_is_sent_to_sign_in(world, as_, effects):
    effects.mark()
    response = as_("anonymous").get(reverse("signin_insights"))
    assert response.status_code == 302 and "login" in response["Location"]
    posted = as_("anonymous").post(reverse("password_purge"), {"who": "all"})
    assert posted.status_code == 302 and "login" in posted["Location"]
    assert effects.nothing_changed(), effects.changes()
