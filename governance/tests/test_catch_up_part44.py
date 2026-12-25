"""Catch-up part 44 (#712): a public resolution never names an executive session by hand."""

import datetime

import pytest
from django.urls import reverse
from django.utils import timezone

from community.tests.factories import make_member
from governance.models import Meeting, MeetingKind, Resolution

pytestmark = pytest.mark.django_db


@pytest.mark.parametrize(
    ("kind", "recorded"), [(MeetingKind.EXECUTIVE, False), (MeetingKind.BOARD, True)]
)
def test_an_executive_session_is_no_choice_for_a_public_resolution(client, kind, recorded):
    board = make_member(board=True)
    meeting = Meeting.objects.create(
        title="A fictional session",
        kind=kind,
        starts_at=timezone.now() - datetime.timedelta(days=1),
        created_by=board,
    )
    client.force_login(board)
    page = client.get(reverse("resolutions")).content.decode()
    assert ("A fictional session" in page) is recorded
    client.post(
        reverse("resolutions"),
        {
            "kind": "resolution",
            "title": "Snow plowing",
            "text": "Plow at two inches.",
            "adopted_on": timezone.localdate().isoformat(),
            "meeting": meeting.pk,
            "votes_for": 3,
            "votes_against": 0,
            "abstentions": 0,
        },
    )
    assert Resolution.objects.filter(title="Snow plowing").exists() is recorded
