"""Owner report 2026-12-04: the open-incidents notice sat in the middle of
System status's folded sections. An open incident now leads the page; with
none open, the line to declare one lives in the Incidents and timeline card."""

import pytest
from django.urls import reverse

from community.models import Role
from community.tests.factories import make_member
from core import incidents
from core.tests.ops_pages import ops_page

pytestmark = pytest.mark.django_db


def _page(client, user):
    client.force_login(user)
    return ops_page(client, "system_status").content.decode()


def test_no_open_incident_is_inside_the_timeline_card(client):
    page = _page(client, make_member(roles=[Role.SYSADMIN]))
    assert 'id="open-incidents"' not in page
    card = page[page.index('id="timeline"') :]
    assert "No open incident" in card[:400]
    assert 'data-testid="incident-declare"' in card
    assert page.index('id="timeline"') > page.index('id="health"')


def test_open_incident_leads_the_page(client):
    sysadmin = make_member(roles=[Role.SYSADMIN])
    incident = incidents.declare(
        title="Outgoing email down",
        kind="operational",
        severity="sev3",
        summary="Provider tests show the relay refusing the key.",
        actor=sysadmin,
    )
    page = _page(client, sysadmin)
    top = page.index('id="open-incidents"')
    assert top < page.index('id="health"')
    assert reverse("incident_detail", args=[incident.pk]) in page[top : top + 600]
    assert "1 open" in page[page.index('id="timeline"') :][:400]
