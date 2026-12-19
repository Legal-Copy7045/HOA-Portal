"""Persona walks for D-COMMUNITY-GUIDE (owner 2026-12-18): the Community guide.

Every persona with community pages reads Help, Community guide and sees the filled topic;
only board members open the board's page and save a topic; everyone else is refused with
403 and nothing is saved; a visitor is sent to sign in. All data is fictional."""

from __future__ import annotations

import pytest
from django.urls import reverse

pytestmark = pytest.mark.django_db

FUNCTION = "help.community_guide"
EDITORS = {"president", "treasurer", "secretary", "director"}
READERS = EDITORS | {
    "manager",
    "auditor",
    "sysadmin",
    "arc_reviewer",
    "sole_owner",
    "tenant",
    "view_only",
}
REFUSED = {"former_owner"}


@pytest.fixture
def filled(world):
    from community import community_guide as cg

    cg.save_topic(
        "trash_day",
        values={"pickup_day": "Tuesday", "hauler": "Hillcrest Disposal"},
        runner="Lakeview Township",
        actor=world.user("president"),
    )


@pytest.mark.scenario(FUNCTION)
@pytest.mark.parametrize("who", sorted(READERS | REFUSED))
def test_each_persona_reads_or_edits_or_is_refused(world, as_, who, filled):
    from community.models import GuideEntry

    client = as_(who)
    page = client.get(reverse("community_guide"))
    if who in READERS:
        assert page.status_code == 200, who
        assert "Hillcrest Disposal" in page.content.decode(), who
    else:
        assert page.status_code == 403, who
    manage = client.get(reverse("community_guide_manage"))
    saved = client.post(
        reverse("community_guide_edit", args=["water"]),
        {"action": "save", "v_company_or_authority": "Lakeview Water"},
    )
    if who in EDITORS:
        assert manage.status_code == 200 and saved.status_code == 302, who
        assert GuideEntry.objects.filter(key="water").count() == 1
    else:
        assert manage.status_code == 403 and saved.status_code == 403, who
        assert not GuideEntry.objects.filter(key="water").exists(), who


@pytest.mark.scenario(FUNCTION, persona="anonymous")
def test_a_visitor_is_sent_to_sign_in(world, as_):
    from community.models import GuideEntry

    client = as_("anonymous")
    for url in (reverse("community_guide"), reverse("community_guide_manage")):
        response = client.get(url)
        assert response.status_code == 302 and "login" in response["Location"]
    assert not GuideEntry.objects.exists()
