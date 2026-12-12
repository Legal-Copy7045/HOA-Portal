"""Persona walks for D-GUIDES (owner 2026-12-12): the illustrated guides in Help.

Each persona opens every guide and one picture of each through the real pages: exactly
their roles' guides open (the board every guide), every other guide and its pictures are
refused with 403, and a visitor is sent to sign in. Reading a guide changes nothing.
All data is fictional."""

from __future__ import annotations

import pytest
from django.urls import reverse

from community import guides

pytestmark = pytest.mark.django_db

FUNCTION = "help.guides"
ALL = set(guides.SLUGS)
MINE = {
    "president": ALL,
    "treasurer": ALL,
    "secretary": ALL,
    "director": ALL,
    "manager": {"owners", "manager"},
    "auditor": {"auditor"},
    "sysadmin": {"sysadmin"},
    "arc_reviewer": {"owners", "arc"},
    "sole_owner": {"owners"},
    "tenant": {"owners"},
    "view_only": {"owners"},
    "former_owner": set(),
}


@pytest.mark.scenario(FUNCTION)
@pytest.mark.parametrize("who", sorted(MINE))
def test_each_persona_reads_exactly_its_own_guides(world, as_, effects, who):
    client = as_(who)
    effects.mark()
    opened = set()
    for slug in guides.SLUGS:
        page = client.get(reverse("guide", args=[slug]))
        picture = client.get(reverse("guide_picture", args=[slug, guides.get(slug).pictures[0]]))
        if page.status_code == 200:
            opened.add(slug)
            assert picture.status_code == 200 and picture["Content-Type"] == "image/png"
        else:
            assert page.status_code == 403, (who, slug, page.status_code)
            assert picture.status_code == 403, (who, slug, picture.status_code)
    assert opened == MINE[who], who
    listing = client.get(reverse("guides"))
    if not MINE[who]:
        assert listing.status_code == 403
    else:
        # A list even with one guide (0.100.0: a forward read as a broken page).
        assert listing.status_code == 200
        body = listing.content.decode()
        for slug in guides.SLUGS:
            assert (reverse("guide", args=[slug]) in body) == (slug in MINE[who]), (who, slug)
    assert effects.nothing_changed(), effects.changes()


@pytest.mark.scenario(FUNCTION, persona="anonymous")
def test_a_visitor_is_sent_to_sign_in(world, as_, effects):
    client = as_("anonymous")
    effects.mark()
    for url in (
        reverse("guides"),
        reverse("guide", args=["owners"]),
        reverse("guide_picture", args=["owners", guides.get("owners").pictures[0]]),
    ):
        response = client.get(url)
        assert response.status_code == 302 and "login" in response["Location"]
    assert effects.nothing_changed(), effects.changes()
