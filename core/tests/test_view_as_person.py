"""View as a person (owner 2026-11-30): the board sees the portal as one
person's community side (every home, contact role, tenancy and past home),
read-only, never their staff powers, never as themselves."""

import pytest
from django.urls import reverse

from audit.models import AuditEvent
from community.models import Person, Role
from community.tests.factories import LotFactory, make_member
from core import policy
from core.scoping import system_access
from core.tests.test_nav_streamline import _contact, _former_owner

pytestmark = pytest.mark.django_db


def _person(user) -> Person:
    with system_access("test"):
        return Person.objects.get(user=user)


def _view_as(client, viewer, target_user):
    client.force_login(viewer)
    return client.post(reverse("person_preview_start", args=[_person(target_user).pk]))


@pytest.fixture(autouse=True)
def test_system(settings):
    """View as a person exists only on test systems (owner 2026-11-30)."""
    settings.SEED_DEMO_ALLOWED = True
    settings.DEPLOYMENT_STAGE = "poc"


def _production(settings):
    settings.SEED_DEMO_ALLOWED = False
    settings.DEPLOYMENT_STAGE = "production"


@pytest.fixture
def board():
    return make_member(board=True)


def _roles_during(client, viewer):
    """The roles the viewer's pages are drawn with during the preview."""
    from core import preview

    response = client.get(reverse("home"))
    assert response.status_code == 200
    wanted = client.session.get(preview.PERSON_KEY)
    if not wanted:
        return response.wsgi_request.user, policy.roles_for(viewer)
    current = preview.Preview(viewer.pk, lot_id=wanted.get("lot"), person_id=wanted["person"])
    token = preview._current.set(current)
    try:
        return response.wsgi_request.user, policy.roles_for(viewer)
    finally:
        preview._current.reset(token)


def test_an_owner_with_two_homes_shows_both(client, board):
    a, b = LotFactory(), LotFactory()
    owner = make_member(lots=[a, b])
    response = _view_as(client, board, owner)
    assert response.status_code == 302
    page = client.get(reverse("home")).content.decode()
    assert f"Viewing as {_person(owner).display_name}" in page and "(Owner)" in page
    assert client.get(reverse("lot_detail", args=[a.pk])).status_code == 200
    assert client.get(reverse("lot_detail", args=[b.pk])).status_code == 200
    other = LotFactory()
    assert client.get(reverse("lot_detail", args=[other.pk])).status_code in (403, 404)
    assert AuditEvent.objects.filter(
        action="preview.person_started", actor=board, metadata__person_id=_person(owner).pk
    ).exists()


@pytest.mark.parametrize("kind", ["authorized", "view_only", "tenant"])
def test_contacts_and_tenants(client, board, kind):
    lot = LotFactory()
    make_member(lots=[lot])
    user = _contact(lot, kind)
    _view_as(client, board, user)
    _real, roles = _roles_during(client, board)
    expected = {"authorized": policy.AUTHORIZED, "view_only": policy.VIEW_ONLY}.get(
        kind, policy.TENANT
    )
    assert roles.groups == {expected}
    assert policy.BOARD not in roles.groups


def test_a_former_owner_sees_only_history(client, board):
    user = _former_owner()
    _view_as(client, board, user)
    _real, roles = _roles_during(client, board)
    assert roles.groups == {policy.FORMER_OWNER} and not roles.owned_lot_ids
    assert client.get(reverse("my_history")).status_code == 200


def test_a_board_member_is_shown_without_board_powers(client, board):
    other_board = make_member(board=True, lots=[LotFactory()], roles=[Role.ARC_REVIEWER])
    _view_as(client, board, other_board)
    page = client.get(reverse("home")).content.decode()
    assert "Their board or staff powers are not shown." in page
    _real, roles = _roles_during(client, board)
    assert roles.groups == {policy.OWNER} and not roles.offices
    assert client.get(reverse("board_home")).status_code in (403, 404)
    assert client.get(reverse("people")).status_code in (403, 404)


def test_personal_pages_and_ballots_stay_the_viewers(client, board):
    owner = make_member(lots=[LotFactory()])
    _view_as(client, board, owner)
    real, roles = _roles_during(client, board)
    assert real.pk == board.pk  # the request's user is the viewer, so logs name them
    assert roles.person_id == _person(board).pk  # never the person's own ballots or messages
    assert roles.user_id is None  # nothing can be paid or cast


def test_the_preview_is_read_only_and_marks_nothing(client, board):
    from comms.models import AnnouncementRead
    from comms.services import publish_announcement
    from core.models import DashboardVisit

    owner = make_member(lots=[LotFactory()])
    _view_as(client, board, owner)
    assert client.post(reverse("my_profile"), {"phone": "x"}).status_code == 403
    before = DashboardVisit.objects.filter(user=board).count()
    client.get(reverse("home"))
    assert DashboardVisit.objects.filter(user=board).count() == before
    announcement = publish_announcement(title="Pool", body="Open.", actor=make_member(board=True))
    client.get(reverse("announcement_detail", args=[announcement.pk]))
    assert not AnnouncementRead.objects.filter(user=board).exists()


def test_exit_goes_back_to_the_person_and_is_audited(client, board):
    owner = make_member(lots=[LotFactory()])
    _view_as(client, board, owner)
    response = client.post(reverse("owner_preview_stop"))
    assert response["Location"] == reverse("person_detail", args=[_person(owner).pk])
    assert AuditEvent.objects.filter(action="preview.person_stopped", actor=board).exists()
    assert client.get(reverse("people")).status_code == 200


def test_nobody_previews_themselves(client):
    board = make_member(board=True, lots=[LotFactory()])
    _view_as(client, board, board)
    _real, roles = _roles_during(client, board)
    assert policy.BOARD in roles.groups  # no preview started
    assert not AuditEvent.objects.filter(action="preview.person_started").exists()


def test_someone_with_no_homeowner_side_cannot_be_viewed_as(client, board):
    manager = make_member(roles=[Role.MANAGER])
    _view_as(client, board, manager)
    assert not AuditEvent.objects.filter(action="preview.person_started").exists()


@pytest.mark.parametrize("role", ["owner", "auditor", "sysadmin", "arc"])
def test_only_the_board_and_manager_may_start_one(client, role):
    target = make_member(lots=[LotFactory()])
    viewer = {
        "owner": lambda: make_member(lots=[LotFactory()]),
        "auditor": lambda: make_member(roles=[Role.AUDITOR]),
        "sysadmin": lambda: make_member(roles=[Role.SYSADMIN]),
        "arc": lambda: make_member(roles=[Role.ARC_REVIEWER]),
    }[role]()
    response = _view_as(client, viewer, target)
    assert response.status_code in (403, 404)
    assert not AuditEvent.objects.filter(action="preview.person_started").exists()


def test_the_person_page_offers_it(client, board):
    owner = make_member(lots=[LotFactory()])
    client.force_login(board)
    page = client.get(reverse("person_detail", args=[_person(owner).pk])).content.decode()
    assert 'data-testid="view-as-person"' in page
    page = client.get(reverse("person_detail", args=[_person(board).pk])).content.decode()
    assert 'data-testid="view-as-person"' not in page


def test_preview_as_owner_on_a_home_views_its_first_owner_as_a_person(client, board):
    lot = LotFactory()
    owner = make_member(lots=[lot, LotFactory()])
    client.force_login(board)
    client.post(reverse("owner_preview_start"), {"lot": lot.pk})
    _real, roles = _roles_during(client, board)
    assert len(roles.owned_lot_ids) == 2  # both of the owner's homes
    page = client.get(reverse("home")).content.decode()
    assert f"Viewing as {_person(owner).display_name}" in page
    response = client.post(reverse("owner_preview_stop"))
    assert response["Location"] == reverse("lot_detail", args=[lot.pk])


def test_a_home_with_nobody_on_the_deed_keeps_the_one_home_view(client, board):
    lot = LotFactory()
    client.force_login(board)
    client.post(reverse("owner_preview_start"), {"lot": lot.pk})
    page = client.get(reverse("home")).content.decode()
    assert "Preview as owner:" in page


def test_demo_personas_cannot_start_one():
    from core import demo_mode

    assert {"owner_preview_start", "person_preview_start"} <= demo_mode.REFUSED_URL_NAMES


# --- Production: not there at all; Preview as owner as it always was -----------------------


def test_on_production_the_start_address_is_404_and_no_button(client, board, settings):
    _production(settings)
    owner = make_member(lots=[LotFactory()])
    assert _view_as(client, board, owner).status_code == 404
    page = client.get(reverse("person_detail", args=[_person(owner).pk])).content.decode()
    assert 'data-testid="view-as-person"' not in page
    assert not AuditEvent.objects.filter(action="preview.person_started").exists()


def test_on_production_a_person_in_the_session_is_ignored(client, board, settings):
    from core import preview

    owner = make_member(lots=[LotFactory()])
    _view_as(client, board, owner)  # started on a test system
    assert client.session.get(preview.PERSON_KEY)
    _production(settings)
    page = client.get(reverse("home")).content.decode()
    assert "Viewing as " not in page
    assert client.get(reverse("people")).status_code == 200  # the viewer's own board view
    assert not client.session.get(preview.PERSON_KEY)


def test_on_production_preview_as_owner_is_the_one_home_view(client, board, settings):
    from core import preview

    _production(settings)
    lot, other = LotFactory(), LotFactory()
    make_member(lots=[lot, other])
    client.force_login(board)
    client.post(reverse("owner_preview_start"), {"lot": lot.pk})
    page = client.get(reverse("home")).content.decode()
    assert "<strong>Preview as owner:</strong>" in page and "Viewing as " not in page
    assert client.session.get(preview.SESSION_KEY) == lot.pk
    assert not client.session.get(preview.PERSON_KEY)
    assert client.get(reverse("lot_detail", args=[lot.pk])).status_code == 200
    assert client.get(reverse("lot_detail", args=[other.pk])).status_code in (403, 404)
    event = AuditEvent.objects.get(action="preview.owner_started")
    assert event.metadata == {"lot_id": lot.pk}
    assert client.post(reverse("my_profile"), {"phone": "x"}).status_code == 403


def test_losing_the_board_seat_ends_a_person_preview(client):
    """Aikido #23: a person preview needed person.manage (the board) to start;
    a manager who also sat on the board and lost the seat loses the preview."""
    from community.models import BoardSeat
    from community.tests.factories import days_ago
    from core import preview

    both = make_member(board=True, roles=[Role.MANAGER])
    owner = make_member(lots=[LotFactory()])
    _view_as(client, both, owner)
    assert client.session.get(preview.PERSON_KEY)
    with system_access("test"):
        BoardSeat.objects.filter(person__user=both).update(
            ended_on=days_ago(0), end_reason="resigned"
        )
    policy.invalidate_roles()
    assert policy.can(both, "portal.preview_as_owner")
    assert not policy.can(both, "person.manage")
    page = client.get(reverse("home")).content.decode()
    assert "Viewing as " not in page
    assert not client.session.get(preview.PERSON_KEY)
