"""0.69.0 (owner 2026-12-03, decision 6): Roll-out, Sign-ups and Invitations
are one page named "Invitations"; the old addresses redirect there. Fictional
data only."""

from __future__ import annotations

import re

import pytest
from django.urls import reverse

from community.tests.factories import LotFactory, make_member
from core.tests.test_nav_streamline import role_users

pytestmark = pytest.mark.django_db


@pytest.fixture
def users():
    return role_users(make_member(board=True, lots=[LotFactory()]))


def test_one_page_with_its_parts(client, users):
    client.force_login(users["board"])
    page = client.get(reverse("rollout")).content.decode()
    assert re.search(r"<h1>Invitations</h1>", page)
    assert "Roll-out" not in page
    for part in ("Add a person", "Invite many", "Invite one person", "Who has signed up"):
        assert part in page, part
    assert page.index("Add a person") < page.index("Invite many")
    assert "Every invitation" in page and "Official notices" in page
    assert reverse("people") in page


def test_old_addresses_redirect_to_the_new_place(client, users):
    client.force_login(users["board"])
    response = client.get(reverse("invitations"))
    assert response.status_code == 302 and response["Location"].startswith(reverse("rollout"))
    response = client.get(reverse("lot_list") + "?view=signups")
    assert response.status_code == 302 and response["Location"] == reverse("rollout")


def test_statuses_are_plain_words(client, users):
    from accounts import rollout

    text = " ".join(rollout.STATUS_LABELS.values())
    assert "authenticator" not in text.lower() and "bounces" not in text.lower()
    assert rollout.STATUS_LABELS["bounced"] == "Email does not arrive"


@pytest.mark.parametrize("role", ["owner", "manager", "auditor", "sysadmin", "arc_reviewer"])
def test_only_the_board_opens_the_page(client, users, role):
    client.force_login(users[role])
    assert client.get(reverse("rollout")).status_code == 403


def test_a_sysadmin_still_re_sends_and_revokes_from_the_old_address(client, users):
    client.force_login(users["sysadmin"])
    page = client.get(reverse("invitations"))
    assert page.status_code == 200
    assert b"Invitations" in page.content and b"Roll-out" not in page.content
