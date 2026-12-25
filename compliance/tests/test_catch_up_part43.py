"""Catch-up part 43 (#703): a notice that carries over a sale."""

import datetime
from unittest import mock

import pytest
from django.urls import reverse
from django.utils import timezone

from comms import threads
from comms.models import ThreadMessage
from community import services as community
from community.models import Person
from community.tests.factories import days_ago, make_member
from compliance import services
from compliance.models import Violation
from compliance.tests.test_owner_notices import png
from compliance.tests.test_violations import w  # noqa: F401
from core import search
from core.models import WorkflowEvent
from core.policy import SYSTEM
from core.scoping import system_access
from documents.attachments import attach, attachments_for
from documents.models import Attachment

pytestmark = pytest.mark.django_db


@pytest.fixture
def sold(w):  # noqa: F811
    """A notice with a photo from the seller, the board and the buyer, and the seller's words."""
    noticed = timezone.now() - datetime.timedelta(days=11)
    with mock.patch.object(
        WorkflowEvent._meta.get_field("created_at"), "get_default", lambda: noticed
    ):
        v = services.VIOLATION.apply(w["v"], "send_notice", actor=w["manager"])
    earlier = timezone.now() - datetime.timedelta(days=10)
    label = services.OWNER_FIX_LABEL
    with (
        mock.patch.object(
            Attachment._meta.get_field("uploaded_at"), "get_default", lambda: earlier
        ),
        mock.patch.object(
            ThreadMessage._meta.get_field("created_at"), "get_default", lambda: earlier
        ),
    ):
        seller = attach(v, png("seller.png"), actor=w["owner"], label=label)
        board = attach(v, png("board.png"), actor=w["manager"], label="Evidence")
        threads.post("violation", v, body="The zebrawood bins are mine", actor=w["owner"])
    with system_access("test"):
        Violation.objects.filter(pk=v.pk).update(
            created_at=timezone.now() - datetime.timedelta(days=12),
            noticed_at=timezone.now() - datetime.timedelta(days=11),
        )
    buyer_login = make_member()
    with system_access("test"):
        person = Person.objects.get(user=buyer_login)
    community.transfer_lot(
        lot=w["lot"], new_owners=[person], transfer_date=days_ago(3), actor=SYSTEM
    )
    v.refresh_from_db()  # the sale set it back: the new owner gets a notice of their own
    v = services.VIOLATION.apply(v, "send_notice", actor=w["manager"])
    buyer = attach(v, png("buyer.png"), actor=buyer_login, label=label)
    return {
        "v": v,
        "files": {"seller": seller, "board": board, "buyer": buyer},
        "logins": {"seller": w["owner"], "board": w["board"], "buyer": buyer_login},
    }


@pytest.mark.parametrize(
    ("who", "seen"),
    [
        ("seller", {"seller", "board"}),
        ("buyer", {"buyer", "board"}),
        ("board", {"seller", "buyer", "board"}),
    ],
)
def test_each_owner_sees_the_photos_of_their_own_time(client, sold, who, seen):
    client.force_login(sold["logins"][who])
    page = client.get(reverse("violation_detail", args=[sold["v"].pk])).content.decode()
    for name, file in sold["files"].items():
        address = reverse("violation_file", args=[sold["v"].pk, file.pk])
        assert (address in page) is (name in seen), name
        assert client.get(address).status_code == (200 if name in seen else 404), name


@pytest.mark.parametrize(("who", "found"), [("seller", False), ("buyer", False), ("board", True)])
def test_a_search_finds_only_messages_the_notice_shows(sold, who, found):
    """A former owner's search leaves out the homes they sold, as before."""
    results = [
        r.snippet for g in search.search(sold["logins"][who], "zebrawood") for r in g.results
    ]
    assert bool(results) is found


@pytest.mark.parametrize(
    ("who", "seen"), [("seller", {"seller", "board"}), ("board", {"seller", "buyer", "board"})]
)
def test_the_history_lists_only_the_photos_the_notice_shows(client, sold, who, seen):
    client.force_login(sold["logins"][who])
    page = client.get(reverse("timeline_violation", args=[sold["v"].pk])).content.decode()
    for name in sold["files"]:
        assert (f"{name}.png" in page) is (name in seen), name


def test_a_buyer_has_their_own_room_for_photos(client, sold):
    with mock.patch("compliance.views.OWNER_FIX_PHOTOS_MAX", 2):
        client.force_login(sold["logins"]["buyer"])
        address = reverse("violation_photo", args=[sold["v"].pk])
        for name in ("second.png", "third.png"):
            client.post(address, {"file": png(name)})
    kept = set(attachments_for(sold["v"]).values_list("original_filename", flat=True))
    assert "second.png" in kept and "third.png" not in kept
