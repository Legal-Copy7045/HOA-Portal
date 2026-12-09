"""D194 (owner 2026-12-09, "Seller-only + goes with home"; an outside review's
privacy finding): a document for one home is seen by the owners of that home in
the period it was added (``core.scoping.owner_era_q`` on ``created_at``), so a
buyer never opens what the board shared with the seller, and the seller keeps
their own (read-only). One marked "Goes with the home" is seen by every current
owner. The board and the manager are unaffected. The date is frozen."""

from __future__ import annotations

import datetime
from unittest import mock

import pytest
import time_machine
from django.urls import reverse

from audit.models import AuditEvent
from community import services as community
from community.models import Role
from community.tests.factories import LotFactory, make_member
from core.policy import SYSTEM
from core.scoping import system_access
from documents import services
from documents.models import Document
from documents.tests.helpers import pdf
from governance import services as governance

pytestmark = pytest.mark.django_db
NOW = datetime.datetime(2026, 11, 18, 15, 0, tzinfo=datetime.UTC)
TODAY = NOW.date()


@pytest.fixture(autouse=True)
def frozen():
    with time_machine.travel(NOW, tick=False):
        yield


def _dated(doc, days_ago):
    with system_access("test: when the document was added"):
        Document.objects.filter(pk=doc.pk).update(
            created_at=NOW - datetime.timedelta(days=days_ago)
        )
    doc.refresh_from_db()
    return doc


@pytest.fixture
def w():
    lot = LotFactory(street_address="21 Willow Run")
    other = LotFactory(street_address="22 Willow Run")
    board = make_member(board=True)
    manager = make_member(roles=[Role.MANAGER])
    # An owner for 300 days who also owns a second home, so they keep a login
    # that may read owners' documents after the sale (a former owner with no
    # home and no role reads no documents at all: unchanged policy).
    seller = make_member(lots=[lot, LotFactory(street_address="5 Kept Lane")])

    def make(title, *, days_ago, goes=False):
        doc = services.create_document(
            title=title, category="other", visibility="lot", lot=lot, file=pdf(), actor=board
        )
        if goes:
            services.set_transfers_with_lot(doc, value=True, actor=board)
        return _dated(doc, days_ago)

    sellers = make("Fence approval letter (seller)", days_ago=30)
    survey = make("Boundary survey", days_ago=60, goes=True)
    buyer = make_member()
    with mock.patch("community.tasks.notify_board.defer"):
        community.transfer_lot(
            lot,
            new_owners=[buyer.person],
            transfer_date=TODAY - datetime.timedelta(days=10),
            contribution={"method": "exempt", "exemption": "other", "exemption_reason": "Test"},
            actor=SYSTEM,
        )
    buyers = make("Driveway permit note (buyer)", days_ago=3)
    return {
        "lot": lot,
        "other": other,
        "board": board,
        "manager": manager,
        "seller": seller,
        "buyer": buyer,
        "outsider": make_member(lots=[other]),
        "sellers": sellers,
        "survey": survey,
        "buyers": buyers,
        "make": make,
    }


def visible(user):
    docs = Document.objects.for_user(user).filter(visibility="lot")
    return set(docs.values_list("title", flat=True))


def _urls(doc):
    return [
        reverse("document_detail", args=[doc.pk]),
        reverse("document_download", args=[doc.pk]),
    ]


def test_the_buyer_never_sees_the_sellers_home_documents(client, w):
    assert visible(w["buyer"]) == {"Boundary survey", "Driveway permit note (buyer)"}
    client.force_login(w["buyer"])
    for url in _urls(w["sellers"]):
        assert client.get(url).status_code == 404, url
    page = client.get(reverse("documents")).content.decode()
    assert "Fence approval letter" not in page and "Boundary survey" in page
    found = services.search_documents(Document.objects.for_user(w["buyer"]), "Fence")
    assert not found.exists()


def test_the_seller_keeps_their_own_read_only_and_nothing_after(client, w):
    """A seller who still owns another home keeps the sold home's documents
    from their own period (``former_periods``), read-only."""
    assert visible(w["seller"]) == {"Fence approval letter (seller)", "Boundary survey"}
    client.force_login(w["seller"])
    assert client.get(reverse("document_detail", args=[w["sellers"].pk])).status_code == 200
    assert client.get(reverse("document_download", args=[w["sellers"].pk])).status_code == 200
    for url in _urls(w["buyers"]):
        assert client.get(url).status_code == 404, url
    # Read-only: a former owner manages nothing.
    response = client.post(
        reverse("document_transfers_with_lot", args=[w["sellers"].pk]),
        {"transfers_with_lot": "on"},
    )
    assert response.status_code in (403, 404)


def test_a_document_marked_goes_with_the_home_reaches_the_buyer(client, w):
    client.force_login(w["buyer"])
    for url in _urls(w["survey"]):
        assert client.get(url).status_code == 200, url
    services.set_transfers_with_lot(w["sellers"], value=True, actor=w["board"])
    assert "Fence approval letter (seller)" in visible(w["buyer"])


def test_a_joint_owner_who_joined_later_sees_only_their_own_era(w):
    before_joint = w["make"]("Gutter repair note", days_ago=7)  # the buyer's era only
    joint = make_member()
    community.record_ownership(
        person=joint.person,
        lot=w["lot"],
        start_date=TODAY - datetime.timedelta(days=5),
        actor=SYSTEM,
    )
    assert before_joint.title in visible(w["buyer"])
    assert visible(joint) == {"Boundary survey", "Driveway permit note (buyer)"}


def test_the_board_and_the_manager_are_unaffected(w):
    every = {
        "Fence approval letter (seller)",
        "Boundary survey",
        "Driveway permit note (buyer)",
    }
    assert visible(w["board"]) == every
    assert visible(w["manager"]) == every


def test_other_homes_owners_see_none_of_it(client, w):
    assert visible(w["outsider"]) == set()
    client.force_login(w["outsider"])
    for doc in (w["sellers"], w["survey"], w["buyers"]):
        for url in _urls(doc):
            assert client.get(url).status_code == 404, url


def test_the_setting_is_board_and_manager_only_and_audited(client, w):
    for who in ("buyer", "outsider"):
        client.force_login(w[who])
        response = client.post(
            reverse("document_transfers_with_lot", args=[w["sellers"].pk]),
            {"transfers_with_lot": "on"},
        )
        assert response.status_code in (403, 404), who
    w["sellers"].refresh_from_db()
    assert w["sellers"].transfers_with_lot is False
    client.force_login(w["manager"])
    page = client.get(reverse("document_detail", args=[w["sellers"].pk])).content.decode()
    assert 'data-testid="goes-with-home"' in page and "recorded easement" in page
    response = client.post(
        reverse("document_transfers_with_lot", args=[w["sellers"].pk]),
        {"transfers_with_lot": "on"},
    )
    assert response.status_code == 302
    w["sellers"].refresh_from_db()
    assert w["sellers"].transfers_with_lot is True
    event = AuditEvent.objects.filter(action="document.transfers_with_lot_set").latest("id")
    assert event.metadata == {"document_id": w["sellers"].pk, "lot_id": w["lot"].pk, "on": True}
    assert event.actor == w["manager"]


def test_only_a_home_document_can_go_with_the_home(w):
    public = services.create_document(
        title="Declaration", category="governing", visibility="owners", file=pdf(), actor=w["board"]
    )
    with pytest.raises(services.DocumentError, match="one home"):
        services.set_transfers_with_lot(public, value=True, actor=w["board"])


def test_existing_home_documents_default_to_the_owners_of_their_period(w):
    assert Document._meta.get_field("transfers_with_lot").default is False
    assert w["sellers"].transfers_with_lot is False


def test_a_records_request_never_offers_the_buyer_the_sellers_document(w):
    from governance.models import RecordsRequest

    with system_access("test"):
        req = RecordsRequest(requester=w["buyer"].person)
    offered = set(governance.documents_requester_may_open(req).values_list("title", flat=True))
    assert "Fence approval letter (seller)" not in offered
    assert "Boundary survey" in offered


def test_a_seller_with_no_home_left_reads_no_documents_as_before(w):
    from community.models import Ownership

    with system_access("test"):
        kept = Ownership.objects.active().get(
            person=w["seller"].person, lot__street_address="5 Kept Lane"
        )
    community.end_ownership(kept, actor=SYSTEM)
    assert visible(w["seller"]) == set()
