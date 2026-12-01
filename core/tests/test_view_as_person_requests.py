"""View as a person shows the person's own requests (owner 2026-12-01):
what they filed reads as theirs during the preview, read-only, never the
viewer's own filings, never more than the board itself can see, and the
start address stays 404 on production."""

import pytest
from django.urls import reverse

from community.models import Person
from community.tests.factories import LotFactory, make_member
from core.scoping import system_access
from core.tests.test_nav_streamline import _contact
from governance.models import RecordsRequest
from operations.models import OwnerRequest

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def test_system(settings):
    settings.SEED_DEMO_ALLOWED = True
    settings.DEPLOYMENT_STAGE = "poc"


def _person(user) -> Person:
    with system_access("test"):
        return Person.objects.get(user=user)


def _owner_request(lot, user, subject):
    with system_access("test"):
        return OwnerRequest.objects.create(
            lot=lot, requested_by=user, request_type="question", subject=subject, description="x"
        )


def _records_request(user, text):
    with system_access("test"):
        return RecordsRequest.objects.create(requester=_person(user), description=text)


def _view_as(client, viewer, target):
    client.force_login(viewer)
    response = client.post(reverse("person_preview_start", args=[_person(target).pk]))
    assert response.status_code == 302


def test_a_tenant_sees_only_their_own_requests(client):
    lot = LotFactory()
    owner = make_member(lots=[lot])
    tenant = _contact(lot, "tenant")
    board_lot = LotFactory()
    board = make_member(board=True, lots=[board_lot])
    theirs = _owner_request(lot, tenant, "Tenant asks about the pool")
    _owner_request(lot, owner, "Owner asks about the fence")
    _owner_request(board_lot, board, "Board own ask")
    _view_as(client, board, tenant)
    page = client.get(reverse("requests")).content.decode()
    assert "Tenant asks about the pool" in page
    assert "Owner asks about the fence" not in page
    assert "Board own ask" not in page
    assert client.get(reverse("request_detail", args=[theirs.pk])).status_code == 200


@pytest.mark.parametrize("kind", ["authorized", "view_only"])
def test_contacts_see_what_they_filed(client, kind):
    lot = LotFactory()
    make_member(lots=[lot])
    contact = _contact(lot, kind)
    board = make_member(board=True)
    _owner_request(lot, contact, f"{kind} contact asks")
    _view_as(client, board, contact)
    assert f"{kind} contact asks" in client.get(reverse("requests")).content.decode()


def test_records_requests_are_the_persons_never_the_viewers(client):
    owner = make_member(lots=[LotFactory()])
    board = make_member(board=True, lots=[LotFactory()])
    _records_request(owner, "Owner wants the minutes")
    _records_request(board, "Board member wants the budget")
    _view_as(client, board, owner)
    page = client.get(reverse("records_requests")).content.decode()
    assert "Owner wants the minutes" in page
    assert "Board member wants the budget" not in page


def test_the_preview_shows_nothing_the_board_cannot_see(client):
    """Everything the preview reads as the person's own, the board can
    already open without a preview."""
    lot = LotFactory()
    make_member(lots=[lot])
    tenant = _contact(lot, "tenant")
    board = make_member(board=True)
    _owner_request(lot, tenant, "Tenant asks")
    from core import preview

    _view_as(client, board, tenant)
    wanted = client.session[preview.PERSON_KEY]
    token = preview._current.set(
        preview.Preview(board.pk, lot_id=wanted.get("lot"), person_id=wanted["person"])
    )
    try:
        seen = set(OwnerRequest.objects.for_user(board).values_list("pk", flat=True))
    finally:
        preview._current.reset(token)
    assert seen
    board_sees = set(OwnerRequest.objects.for_user(board).values_list("pk", flat=True))
    assert seen <= board_sees


def test_the_requests_stay_read_only(client):
    lot = LotFactory()
    make_member(lots=[lot])
    tenant = _contact(lot, "tenant")
    board = make_member(board=True)
    req = _owner_request(lot, tenant, "Tenant asks")
    _view_as(client, board, tenant)
    response = client.post(reverse("request_action", args=[req.pk, "withdraw"]))
    assert response.status_code in (302, 403)
    req.refresh_from_db()
    assert req.state == "submitted"


def test_outside_a_preview_the_viewer_keeps_their_own(client):
    lot = LotFactory()
    owner = make_member(lots=[lot])
    _owner_request(lot, owner, "My own question")
    client.force_login(owner)
    assert "My own question" in client.get(reverse("requests")).content.decode()


def test_on_production_the_start_address_stays_404(client, settings):
    owner = make_member(lots=[LotFactory()])
    board = make_member(board=True)
    settings.SEED_DEMO_ALLOWED = False
    settings.DEPLOYMENT_STAGE = "production"
    client.force_login(board)
    response = client.post(reverse("person_preview_start", args=[_person(owner).pk]))
    assert response.status_code == 404
