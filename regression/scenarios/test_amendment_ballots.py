"""Persona walks for D-AMEND (owner 2026-12-18): amendment ballots.

Board members draft an amendment ballot for a coming owners' meeting; the
manager, the auditor, an owner and a former owner are refused and nothing is
saved; a visitor is sent to sign in. Every scenario runs in the shared persona
world's savepoint. All data is fictional."""

from __future__ import annotations

import datetime

import pytest
from django.urls import reverse
from django.utils import timezone

pytestmark = pytest.mark.django_db

FUNCTION = "governance.amendment_ballots"
DRAFTERS = {"president", "treasurer", "secretary", "director"}
REFUSED = {"manager", "auditor", "sole_owner", "former_owner"}


@pytest.fixture
def meeting(world):
    from governance import services as gov

    return gov.create_meeting(
        title="Annual meeting (persona amendments)",
        kind="annual",
        location="Lakeview community room",
        starts_at=timezone.now() + datetime.timedelta(days=40),
        actor=world.user("president"),
    )


@pytest.mark.scenario(FUNCTION)
@pytest.mark.parametrize("who", sorted(DRAFTERS | REFUSED))
def test_only_the_board_drafts_an_amendment_ballot(world, as_, who, meeting):
    from governance.models_amendments import AmendmentBallot

    client = as_(who)
    before = AmendmentBallot.objects.count()
    page = client.get(reverse("amendment_new"))
    made = client.post(
        reverse("amendment_new"),
        {
            "title": "Persona amendments",
            "purpose": "Bring the Bylaws up to date (persona walk).",
            "meeting": meeting.pk,
        },
    )
    if who in DRAFTERS:
        assert page.status_code == 200, who
        assert made.status_code == 302, who
        ballot = AmendmentBallot.objects.latest("pk")
        assert ballot.title == "Persona amendments" and ballot.meeting_id == meeting.pk
        assert AmendmentBallot.objects.count() == before + 1
        assert client.get(reverse("amendment_ballot", args=[ballot.pk])).status_code == 200
    else:
        assert page.status_code == 403 and made.status_code == 403, who
        assert AmendmentBallot.objects.count() == before, who


@pytest.mark.scenario(FUNCTION, persona="anonymous")
def test_a_visitor_is_sent_to_sign_in(world, as_, meeting):
    from governance.models_amendments import AmendmentBallot

    client = as_("anonymous")
    response = client.get(reverse("amendment_new"))
    assert response.status_code == 302 and "login" in response["Location"]
    client.post(reverse("amendment_new"), {"title": "x", "purpose": "x", "meeting": meeting.pk})
    assert not AmendmentBallot.objects.filter(title="x").exists()
