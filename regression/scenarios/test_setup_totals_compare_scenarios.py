"""Persona walks for D-SETUP-FUNNEL and D-COMPARE (owner 2026-12-22).

The owner setup totals on Site use are the board's: counts with nobody named.
Compare portals is for the board and sysadmins: saving this portal's file gives
one with no person in it, and comparing it changes nothing but the audit log.
Everyone else is refused and a visitor is sent to sign in. All data is
fictional."""

from __future__ import annotations

import pytest
from django.core.files.uploadedfile import SimpleUploadedFile
from django.urls import reverse

from community import settings_compare

pytestmark = pytest.mark.django_db

TOTALS = "board.owner_setup_totals"
COMPARE = "board.compare_portals"


@pytest.mark.scenario(TOTALS)
@pytest.mark.parametrize("who", ["president", "treasurer"])
def test_the_board_sees_totals_and_never_a_name(world, as_, effects, who):
    effects.mark()
    page = as_(who).get(reverse("site_use"))
    html = page.content.decode()
    assert page.status_code == 200 and "funnel" in page.context
    assert world["sole_owner"].email not in html
    assert effects.nothing_changed(), effects.changes()


@pytest.mark.scenario(TOTALS)
@pytest.mark.parametrize("who", ["sysadmin", "manager", "auditor", "sole_owner", "phone_only"])
def test_everyone_else_is_refused_the_totals(world, as_, effects, who):
    effects.mark()
    assert as_(who).get(reverse("site_use")).status_code == 403, who
    assert effects.nothing_changed(), effects.changes()


@pytest.mark.scenario(TOTALS, persona="anonymous")
def test_a_visitor_never_reaches_the_totals(world, as_, effects):
    effects.mark()
    response = as_("anonymous").get(reverse("site_use"))
    assert response.status_code == 302 and "login" in response["Location"]
    assert effects.nothing_changed(), effects.changes()


@pytest.mark.scenario(COMPARE)
@pytest.mark.parametrize("who", ["president", "sysadmin"])
def test_a_portal_saved_and_compared_with_itself(world, as_, effects, who):
    client, address = as_(who), reverse("config_compare")
    effects.mark()
    saved = client.post(address, {"step": "save"})
    assert saved.status_code == 200 and "attachment" in saved["Content-Disposition"]
    assert world["sole_owner"].email.encode() not in saved.content
    file = SimpleUploadedFile("other.portal-settings.txt", saved.content, "text/plain")
    page = client.post(address, {"step": "compare", "file": file})
    assert page.status_code == 200 and "Nothing to look at" in page.content.decode()
    changed = effects.changes()
    assert not (changed["emails"] or changed["mailings"] or changed["runs"])
    assert sorted(changed["audit"]) == ["config.compared", "config.settings_saved"]


@pytest.mark.scenario(COMPARE)
@pytest.mark.parametrize("who", ["manager", "auditor", "sole_owner", "phone_only"])
def test_everyone_else_can_neither_save_nor_compare(world, as_, effects, who):
    effects.mark()
    client, address = as_(who), reverse("config_compare")
    assert client.get(address).status_code == 403, who
    assert client.post(address, {"step": "save"}).status_code == 403, who
    assert effects.nothing_changed(), effects.changes()
    assert settings_compare.PERMISSION == "config.export"


@pytest.mark.scenario(COMPARE, persona="anonymous")
def test_a_visitor_can_neither_save_nor_compare(world, as_, effects):
    effects.mark()
    for response in (
        as_("anonymous").get(reverse("config_compare")),
        as_("anonymous").post(reverse("config_compare"), {"step": "save"}),
    ):
        assert response.status_code == 302 and "login" in response["Location"]
    assert effects.nothing_changed(), effects.changes()
