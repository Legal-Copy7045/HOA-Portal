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
from django.core.exceptions import PermissionDenied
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


def _added(lot, board, title, days_ago):
    """A home document added ``days_ago`` (its first version uploaded then too)."""
    with time_machine.travel(NOW - datetime.timedelta(days=days_ago), tick=False):
        return services.create_document(
            title=title, category="other", visibility="lot", lot=lot, file=pdf(), actor=board
        )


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
        doc = _added(lot, board, title, days_ago)
        if goes:
            services.set_transfers_with_lot(doc, value=True, actor=board)
        return doc

    sellers = make("Fence approval letter (seller)", days_ago=30)
    survey = make("Boundary survey", days_ago=60, goes=True)
    buyer = make_member()
    # Recorded on its own date (the sale-day and back-dated cases are below).
    with (
        time_machine.travel(NOW - datetime.timedelta(days=10), tick=False),
        mock.patch("community.tasks.notify_board.defer"),
    ):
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


def test_the_setting_is_a_board_decision_audited_and_read_only_for_the_manager(client, w):
    for who in ("buyer", "outsider"):
        client.force_login(w[who])
        response = client.post(
            reverse("document_transfers_with_lot", args=[w["sellers"].pk]),
            {"transfers_with_lot": "on"},
        )
        assert response.status_code in (403, 404), who
    w["sellers"].refresh_from_db()
    assert w["sellers"].transfers_with_lot is False
    # Reviewer Q3: a board decision; the manager sees the state, read-only.
    client.force_login(w["manager"])
    page = client.get(reverse("document_detail", args=[w["sellers"].pk])).content.decode()
    assert 'data-testid="goes-with-home"' not in page
    assert 'data-testid="goes-with-home-readonly"' in page
    response = client.post(
        reverse("document_transfers_with_lot", args=[w["sellers"].pk]),
        {"transfers_with_lot": "on"},
    )
    assert response.status_code == 403
    with pytest.raises(PermissionDenied):
        services.set_transfers_with_lot(w["sellers"], value=True, actor=w["manager"])
    client.force_login(w["board"])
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
    assert event.actor == w["board"]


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


# --- Security review fixes (2026-12-10) ----------------------------------------------------------


def _sale(lot, *, transfer_date, recorded_on):
    buyer = make_member()
    with (
        time_machine.travel(
            datetime.datetime.combine(recorded_on, datetime.time(15), tzinfo=datetime.UTC),
            tick=False,
        ),
        mock.patch("community.tasks.notify_board.defer"),
    ):
        community.transfer_lot(
            lot,
            new_owners=[buyer.person],
            transfer_date=transfer_date,
            contribution={"method": "exempt", "exemption": "other", "exemption_reason": "Test"},
            actor=SYSTEM,
        )
    return buyer


def _home(board, title_day_pairs):
    lot = LotFactory(street_address="40 Elm Row")
    seller = make_member(lots=[lot, LotFactory(street_address="41 Kept Row")])
    docs = {}
    for title, days_ago in title_day_pairs:
        docs[title] = _added(lot, board, title, days_ago)
    return lot, seller, docs


def test_on_the_sale_day_both_sides_see_that_days_documents(w):
    """Reviewer Q1: a document added on the day of the sale is seen by both."""
    lot, seller, _docs = _home(
        w["board"], [("Before (test)", 5), ("Sale day (test)", 0), ("After (test)", -1)]
    )
    buyer = _sale(lot, transfer_date=TODAY, recorded_on=TODAY)
    assert {"Before (test)", "Sale day (test)"} <= visible(seller)
    assert "Sale day (test)" in visible(buyer) and "Before (test)" not in visible(buyer)


def test_a_back_dated_transfer_leaves_the_seller_what_came_before_it_was_recorded(w):
    """Reviewer Q1: the seller keeps documents up to the later of the end date
    and the day the transfer was recorded; the buyer sees from their start."""
    lot, seller, _docs = _home(
        w["board"],
        [("Old letter (test)", 40), ("In the gap (test)", 12), ("After recording (test)", 2)],
    )
    buyer = _sale(lot, transfer_date=TODAY - datetime.timedelta(days=20), recorded_on=TODAY)
    # Recorded today, ending 20 days ago: the gap belongs to both sides.
    assert {"Old letter (test)", "In the gap (test)", "After recording (test)"} <= visible(seller)
    assert "Old letter (test)" not in visible(buyer)
    assert {"In the gap (test)", "After recording (test)"} <= visible(buyer)


def test_a_seller_recorded_on_time_sees_nothing_added_after_the_sale_day(w):
    lot, seller, _docs = _home(w["board"], [("Mine (test)", 30), ("Next owner's (test)", 2)])
    ten_days_ago = TODAY - datetime.timedelta(days=10)
    _sale(lot, transfer_date=ten_days_ago, recorded_on=ten_days_ago)
    assert "Mine (test)" in visible(seller) and "Next owner's (test)" not in visible(seller)


def test_a_former_owner_downloads_only_a_version_from_their_time(client, w):
    """Security review C-3: a new version the board adds after the sale is the
    buyer's; the former owner keeps the version of their own period."""
    old = w["sellers"]  # its first version was uploaded 30 days ago
    services.add_version(old, file=pdf("v2.pdf", b"%PDF-1.4 newer"), note="", actor=w["board"])
    old.refresh_from_db()
    assert old.current_version.number == 2
    assert services.version_for(w["seller"], old).number == 1
    assert services.version_for(w["board"], old).number == 2
    client.force_login(w["seller"])
    response = client.get(reverse("document_download", args=[old.pk]))
    assert response.status_code == 200
    services.set_transfers_with_lot(old, value=True, actor=w["board"])
    assert services.version_for(w["buyer"], old).number == 2


def test_nobody_decides_what_goes_with_their_own_home(client, w):
    """D65 (security review B-4): a board member who owns (or owned) the home
    is refused, audited, and offered no control."""
    owner_board = make_member(board=True, lots=[w["other"]])
    doc = services.create_document(
        title="Own home note (test)",
        category="other",
        visibility="lot",
        lot=w["other"],
        file=pdf(),
        actor=w["board"],
    )
    with pytest.raises(services.DocumentError):
        services.set_transfers_with_lot(doc, value=True, actor=owner_board)
    with pytest.raises(services.DocumentError):
        services.set_home_documents(
            w["other"], shown_ids=[doc.pk], going_ids=[doc.pk], actor=owner_board
        )
    doc.refresh_from_db()
    assert doc.transfers_with_lot is False
    assert AuditEvent.objects.filter(action="policy.own_matter_refused").exists()
    client.force_login(owner_board)
    page = client.get(reverse("document_detail", args=[doc.pk])).content.decode()
    assert 'data-testid="goes-with-home"' not in page
    assert not services.home_documents(w["other"], owner_board)
