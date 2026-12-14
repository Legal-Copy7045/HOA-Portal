"""Documents related to my Property (0.108, owner 2026-12-14): the Documents
page carries a tile per home the viewer holds an account for, leading to
that home's consolidated documents on My home. Another home is never
listed; a person with no home sees no tile. Fictional data only."""

from __future__ import annotations

import pytest
from django.urls import reverse

from community.tests.factories import LotFactory, make_member

pytestmark = pytest.mark.django_db


def test_an_owner_sees_their_own_home_and_no_other(client):
    mine, other = LotFactory(), LotFactory()
    owner = make_member(lots=[mine])
    make_member(lots=[other])
    client.force_login(owner)
    page = client.get(reverse("documents")).content.decode()
    assert 'data-testid="my-property"' in page
    assert "Documents related to my Property" in page
    assert reverse("my_lot") + f"#home-docs-{mine.pk}" in page
    assert f"#home-docs-{other.pk}" not in page
    # The tile leads to the section it names.
    home = client.get(reverse("my_lot")).content.decode()
    assert f'id="home-docs-{mine.pk}"' in home


def test_a_board_member_without_a_home_sees_no_tile(client):
    LotFactory()
    board = make_member(board=True)
    client.force_login(board)
    page = client.get(reverse("documents")).content.decode()
    assert 'data-testid="my-property"' not in page


def test_a_search_or_folder_view_leaves_it_off(client):
    owner = make_member(lots=[LotFactory()])
    client.force_login(owner)
    page = client.get(reverse("documents") + "?q=budget").content.decode()
    assert 'data-testid="my-property"' not in page
