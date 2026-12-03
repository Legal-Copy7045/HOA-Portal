"""0.69.0 (owner 2026-12-03, decision 4): Welcome is part of Getting started;
Help has no What's where section; Ask the board is last and large. Fictional
data only."""

from __future__ import annotations

import pytest
from django.urls import reverse

from community import checklist
from community.tests.factories import LotFactory, make_member

pytestmark = pytest.mark.django_db


@pytest.fixture
def owner():
    return make_member(lots=[LotFactory()])


def test_welcome_redirects_to_getting_started(client, owner):
    client.force_login(owner)
    response = client.get(reverse("welcome"))
    assert response.status_code == 302 and response["Location"] == reverse("getting_started")


def test_getting_started_has_the_welcome_and_the_stepper_opens_at_the_first_open_step(
    client, owner
):
    client.force_login(owner)
    page = client.get(reverse("getting_started")).content.decode()
    assert "Welcome to" in page
    response = client.get(reverse("getting_started_flow"))
    first = checklist.first_waiting(checklist.for_user(owner))
    assert response["Location"] == checklist.step_url(first.key)


def test_no_where_things_are_step_and_no_whats_where_section(client, owner):
    assert "tour" not in [s.key for s in checklist.steps(owner)]
    client.force_login(owner)
    page = client.get(reverse("help")).content.decode()
    assert "What&#x27;s where" not in page and "What's where" not in page
    assert 'id="whats-where"' not in page
    assert "help-tile-welcome" not in page


def test_ask_the_board_is_last_and_large_on_help(client, owner):
    client.force_login(owner)
    page = client.get(reverse("help")).content.decode()
    assert page.rindex("help-ask-button") > page.rindex("More answers")
    assert "btn-large" in page
