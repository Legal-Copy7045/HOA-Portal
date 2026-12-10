"""D194 follow-up (the reviewer's): at a sale the board chooses which of the
home's documents go to the new owner, on Transfer to new owner's review step
and beside the owners' transfer request on the home's page; the library's
board view filters "This home only" with each document's state. Board and
manager per policy (``document.manage``; the transfer pages are the board's,
``ownership.manage``), scoped, audited with ids. Fictional data; frozen date."""

from __future__ import annotations

import datetime

import pytest
import time_machine
from django.urls import reverse

from audit.models import AuditEvent
from community import services as community
from community.models import Account, GoverningRule, Role
from community.tests.factories import LotFactory, make_member
from core.scoping import system_access
from documents import services
from documents.models import Document
from documents.tests.helpers import pdf

pytestmark = pytest.mark.django_db
NOW = datetime.datetime(2026, 11, 18, 15, 0, tzinfo=datetime.UTC)
TODAY = NOW.date()


@pytest.fixture(autouse=True)
def frozen():
    with time_machine.travel(NOW, tick=False):
        yield


@pytest.fixture
def w():
    with system_access("test"):
        GoverningRule.objects.update_or_create(
            key="resale.capital_contribution_cents",
            defaults={"value": "50000", "citation": "Declaration §8.12 (test)"},
        )
    lot = LotFactory(street_address="31 Aspen Way")
    other = LotFactory(street_address="32 Aspen Way")
    board = make_member(board=True)
    seller = make_member(lots=[lot])

    def make(title, target=lot):
        return services.create_document(
            title=title, category="other", visibility="lot", lot=target, file=pdf(), actor=board
        )

    return {
        "lot": lot,
        "board": board,
        "manager": make_member(roles=[Role.MANAGER]),
        "seller": seller,
        "outsider": make_member(lots=[other]),
        "survey": make("Pool permit (test)"),
        "letter": make("Fence letter (test)"),
        "elsewhere": make("Other home's note (test)", other),
        "public": services.create_document(
            title="Bylaws (test)",
            category="governing",
            visibility="owners",
            file=pdf(),
            actor=board,
        ),
    }


def _to_review(client, w):
    client.force_login(w["board"])
    lot = w["lot"]
    r = client.post(
        reverse("lot_transfer_sale", args=[lot.pk]),
        {"transfer_date": TODAY.isoformat(), "kind": "sale", "contribution_method": "charge"},
    )
    assert r.status_code == 302, r.content.decode()[:500]
    buyer = make_member()
    client.post(
        reverse("lot_transfer_owners", args=[lot.pk]),
        {"action": "add_existing", "person": buyer.person.pk},
    )
    client.post(reverse("lot_transfer_owners", args=[lot.pk]), {"action": "continue"})
    return client.get(reverse("lot_transfer_review", args=[lot.pk]))


def test_the_transfer_review_lists_this_homes_documents_to_choose(client, w):
    page = _to_review(client, w)
    assert page.status_code == 200
    html = page.content.decode()
    assert "Home documents: choose which go to the new owner" in html
    assert "Pool permit (test)" in html and "Fence letter (test)" in html
    assert "Other home's note (test)" not in html and "Bylaws (test)" not in html
    assert "Documents not checked stay with the owners of their time." in html
    shown = [w["survey"].pk, w["letter"].pk]
    response = client.post(
        reverse("home_documents_save", args=[w["lot"].pk]),
        {
            "shown": shown,
            "goes": [w["survey"].pk],
            "next": reverse("lot_transfer_review", args=[w["lot"].pk]),
        },
    )
    assert response["Location"] == reverse("lot_transfer_review", args=[w["lot"].pk])
    w["survey"].refresh_from_db()
    w["letter"].refresh_from_db()
    assert w["survey"].transfers_with_lot and not w["letter"].transfers_with_lot
    event = AuditEvent.objects.get(action="document.transfers_with_lot_set")
    assert event.metadata == {"document_id": w["survey"].pk, "lot_id": w["lot"].pk, "on": True}
    assert event.actor == w["board"]
    # Unchecking it again is recorded too.
    client.post(reverse("home_documents_save", args=[w["lot"].pk]), {"shown": shown})
    w["survey"].refresh_from_db()
    assert not w["survey"].transfers_with_lot
    assert AuditEvent.objects.filter(action="document.transfers_with_lot_set").count() == 2


def test_the_save_never_touches_another_homes_documents(client, w):
    client.force_login(w["board"])
    client.post(
        reverse("home_documents_save", args=[w["lot"].pk]),
        {"shown": [w["elsewhere"].pk], "goes": [w["elsewhere"].pk]},
    )
    w["elsewhere"].refresh_from_db()
    assert not w["elsewhere"].transfers_with_lot


def test_owners_cannot_save_and_the_redirect_stays_on_the_home(client, w):
    for who in ("seller", "outsider"):
        client.force_login(w[who])
        response = client.post(
            reverse("home_documents_save", args=[w["lot"].pk]), {"goes": [w["letter"].pk]}
        )
        assert response.status_code in (403, 404), who
    w["letter"].refresh_from_db()
    assert not w["letter"].transfers_with_lot
    client.force_login(w["board"])
    response = client.post(
        reverse("home_documents_save", args=[w["lot"].pk]), {"next": "https://example.com/x"}
    )
    assert response["Location"] == reverse("lot_detail", args=[w["lot"].pk])


def test_beside_the_owners_transfer_request_for_the_board_not_the_manager(client, w):
    with system_access("test"):
        account = Account.objects.get(lot=w["lot"], closed_on__isnull=True)
    community.request_account_change(
        account,
        action="transfer",
        settlement_date=TODAY + datetime.timedelta(days=20),
        actor=w["seller"],
    )
    client.force_login(w["board"])
    page = client.get(reverse("lot_detail", args=[w["lot"].pk])).content.decode()
    assert 'data-testid="home-documents"' in page and "Fence letter (test)" in page
    # A board decision (reviewer Q3): never on the manager's view of the home.
    client.force_login(w["manager"])
    page = client.get(reverse("lot_detail", args=[w["lot"].pk])).content.decode()
    assert 'data-testid="home-documents"' not in page


def test_no_list_on_the_home_page_without_a_transfer_request(client, w):
    client.force_login(w["board"])
    page = client.get(reverse("lot_detail", args=[w["lot"].pk])).content.decode()
    assert 'data-testid="home-documents"' not in page


def test_the_library_filters_this_home_only_with_each_state(client, w):
    services.set_transfers_with_lot(w["survey"], value=True, actor=w["board"])
    for who in ("board", "manager"):
        client.force_login(w[who])
        html = client.get(reverse("documents"), {"home": "1"}).content.decode()
        assert 'data-testid="home-only-filter"' in html
        assert "Pool permit (test)" in html and "Bylaws (test)" not in html
        assert "Goes with the home" in html and "Stays with the owners of its time" in html


def test_owners_get_no_filter_and_no_state(client, w):
    client.force_login(w["seller"])
    html = client.get(reverse("documents"), {"home": "1"}).content.decode()
    assert 'data-testid="home-only-filter"' not in html
    assert 'data-testid="goes-with-home-state"' not in html
    assert "Bylaws (test)" in html  # the filter is ignored for owners
    assert set(Document.objects.for_user(w["seller"]).values_list("title", flat=True)) >= {
        "Pool permit (test)",
        "Fence letter (test)",
        "Bylaws (test)",
    }


def test_only_the_documents_the_page_showed_change(client, w):
    """Security review B-5: a document not on the page that was posted (added
    or changed since) is left as it is; one transaction, rows locked."""
    services.set_transfers_with_lot(w["letter"], value=True, actor=w["board"])
    client.force_login(w["board"])
    client.post(
        reverse("home_documents_save", args=[w["lot"].pk]),
        {"shown": [w["survey"].pk], "goes": [w["survey"].pk]},
    )
    w["survey"].refresh_from_db()
    w["letter"].refresh_from_db()
    assert w["survey"].transfers_with_lot and w["letter"].transfers_with_lot


def test_the_manager_cannot_save_the_list(client, w):
    client.force_login(w["manager"])
    response = client.post(
        reverse("home_documents_save", args=[w["lot"].pk]),
        {"shown": [w["letter"].pk], "goes": [w["letter"].pk]},
    )
    assert response.status_code == 403
    w["letter"].refresh_from_db()
    assert not w["letter"].transfers_with_lot
