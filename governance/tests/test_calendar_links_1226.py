"""Nightly walk 2026-12-26: an agenda item made from a governance calendar reminder
links only to a page its reader may open (the manager got a Tax worksheet link
that answered 403)."""

from __future__ import annotations

import pytest
from django.urls import reverse

from community.models import Role
from community.tests.factories import make_member
from governance.models import AgendaItem

pytestmark = pytest.mark.django_db


@pytest.mark.parametrize("page", ["tax_worksheet", "people"])
def test_a_calendar_link_shows_only_to_those_who_can_open_it(client, page):
    url = reverse(page)
    item = AgendaItem.objects.create(title="Calendar reminder", link_url=url)

    client.force_login(make_member(roles=[Role.MANAGER]))
    assert client.get(url).status_code == 403
    response = client.get(reverse("agenda_item", args=[item.pk]))
    assert response.status_code == 200
    assert response.context["source_url"] == ""

    client.force_login(make_member(board=True))
    assert client.get(reverse("agenda_item", args=[item.pk])).context["source_url"] == url
