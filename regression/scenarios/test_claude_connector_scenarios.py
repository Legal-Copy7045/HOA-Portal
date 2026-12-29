"""Persona walks for D-CONNECTOR (owner 2026-12-21): the Claude connector.

With the board's switch on, each board member opens their own Claude connector
page; everyone without a board seat is refused with 403 and a visitor is sent
to sign in. Opening the page changes nothing, and /mcp without a token answers
401 with the sign-in hint Claude follows. The OAuth flow itself, the tools and
their scoping are covered by accounts/tests/test_connector.py. All data is
fictional."""

from __future__ import annotations

import pytest
from django.urls import reverse

pytestmark = pytest.mark.django_db

FUNCTION = "board.claude_connector"
BOARD = ("president", "treasurer", "secretary", "director")
REFUSED = ("manager", "auditor", "sysadmin", "sole_owner", "tenant", "former_owner")


@pytest.fixture
def connector_on(world, settings):
    from core import features
    from core.policy import SYSTEM

    settings.PORTAL_BASE_URL = "https://portal.example.test"
    features.set_feature("claude_connector", True, actor=SYSTEM)


@pytest.mark.scenario(FUNCTION)
@pytest.mark.parametrize("who", BOARD)
def test_a_board_member_opens_their_own_page(world, as_, effects, who, connector_on):
    effects.mark()
    page = as_(who).get(reverse("connector_page"))
    assert page.status_code == 200, who
    assert "Claude" in page.content.decode()
    assert effects.nothing_changed(), effects.changes()


@pytest.mark.scenario(FUNCTION)
@pytest.mark.parametrize("who", REFUSED)
def test_everyone_else_is_refused(world, as_, effects, who, connector_on):
    effects.mark()
    assert as_(who).get(reverse("connector_page")).status_code == 403, who
    assert effects.nothing_changed(), effects.changes()


@pytest.mark.scenario(FUNCTION, persona="anonymous")
def test_a_visitor_is_sent_to_sign_in_and_mcp_asks_for_a_token(world, as_, connector_on):
    visitor = as_("anonymous")
    response = visitor.get(reverse("connector_page"))
    assert response.status_code == 302 and "login" in response["Location"]
    mcp = visitor.post(reverse("mcp_endpoint"), "{}", content_type="application/json")
    assert mcp.status_code == 401
    assert "resource_metadata=" in mcp["WWW-Authenticate"]
