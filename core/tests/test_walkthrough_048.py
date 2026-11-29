"""0.48.0 walkthrough: nobody is offered a link to a page they are refused."""

import pytest
from django.urls import reverse

from community.models import Role
from community.tests.factories import make_member

pytestmark = pytest.mark.django_db


def test_manager_is_not_offered_the_people_page(client):
    client.force_login(make_member(roles=[Role.MANAGER]))
    html = client.get(reverse("lot_list") + "?view=signups").content.decode()
    assert 'href="/board/people/"' not in html


def test_board_still_sees_the_people_link(client):
    client.force_login(make_member(board=True))
    html = client.get(reverse("lot_list") + "?view=signups").content.decode()
    assert 'href="/board/people/"' in html


def test_officer_reminder_on_the_agenda_links_to_people_only_for_the_board(client):
    from core.scoping import system_access
    from governance.models_agenda import AgendaItem

    board = make_member(board=True)
    manager = make_member(roles=[Role.MANAGER])
    with system_access("test: governance calendar item"):
        item = AgendaItem.objects.create(
            kind="other",
            title="Appoint the officers after the election",
            link_url=reverse("people"),
        )
    for user, shown in ((board, True), (manager, False)):
        client.force_login(user)
        html = client.get(reverse("agenda_item", args=[item.pk])).content.decode()
        assert ('href="/board/people/"' in html) is shown
