"""Add as tester from a person's page (D163 addendum, owner 2026-12-02).

On test systems only, a board member adds someone from People to the
Testers list with one button on their page. The email (their login's, else
their record's) and the mobile number for texts (``ContactProfile.sms_number``)
are read on the server, never taken from the browser; the label is the name
shown. Owners, the manager, the auditor and the sysadmin are refused (the
sysadmin keeps typed entry on Testers); production is 404 and shows nothing.
Audited by count only, like a typed entry."""

from __future__ import annotations

import pytest
from django.urls import reverse

from audit.models import AuditEvent
from comms import testmail
from comms.models import Tester
from community.models import ContactProfile, Role
from community.tests.factories import LotFactory, PersonFactory, make_member
from core import board_matrix, policy
from core.scoping import system_access

pytestmark = pytest.mark.django_db


@pytest.fixture
def test_system(settings):
    settings.SEED_DEMO_ALLOWED = True
    settings.DEPLOYMENT_STAGE = "poc"
    settings.EMAIL_BACKEND = testmail.BACKEND
    settings.EMAIL_TRANSPORT_BACKEND = "django.core.mail.backends.locmem.EmailBackend"
    settings.EMAIL_REDIRECT_ALL_TO = "fallback-inbox@example.com"
    return settings


@pytest.fixture
def board(client):
    member = make_member(board=True, email="dana.board@example.com")
    client.force_login(member)
    return member


def _mobile(person, number):
    with system_access("test setup"):
        ContactProfile.objects.create(person=person, sms_number=number)


def _add(client, person, **extra):
    return client.post(reverse("person_add_tester", args=[person.pk]), extra)


def test_a_board_member_adds_a_person_with_email_name_and_mobile_from_their_record(
    client, test_system, board
):
    member = make_member(lots=[LotFactory()], email="erin.login@example.com")
    person = member.person
    person.display_name = "Erin Example"
    person.email = "erin.record@example.com"
    with system_access("test setup"):
        person.save()
    _mobile(person, "+16105550188")
    page = client.get(reverse("person_detail", args=[person.pk])).content.decode()
    assert 'data-testid="person-add-tester"' in page
    # Whatever the browser sends besides the person is ignored.
    response = _add(client, person, email="evil@example.com", phone="610-555-0999")
    assert response.status_code == 302
    row = Tester.objects.unscoped("test").get()
    # The login's email wins over the record's; the mobile for texts; the name shown.
    assert (row.email, row.phone, row.label) == (
        "erin.login@example.com",
        "+16105550188",
        "Erin Example",
    )
    assert row.added_by == board
    events = list(AuditEvent.objects.filter(action__startswith="testers."))
    assert [(e.action, e.metadata) for e in events] == [("testers.added", {"count": 1})]
    assert "@" not in str(events[0].metadata) and "555" not in str(events[0].metadata)
    page = client.get(reverse("person_detail", args=[person.pk])).content.decode()
    assert 'data-testid="person-tester"' in page and "On the Testers list" in page
    assert 'data-testid="person-add-tester"' not in page
    # The board does not get a link to the sysadmin's page (it would be a 403).
    assert f'href="{reverse("testers")}"' not in page


def test_a_person_without_a_login_or_mobile_is_added_from_their_record_without_texts(
    client, test_system, board
):
    person = PersonFactory(display_name="Finn Field", email="finn@example.com")
    response = _add(client, person)
    row = Tester.objects.unscoped("test").get()
    assert (row.email, row.phone, row.label) == ("finn@example.com", "", "Finn Field")
    messages = [str(m) for m in response.wsgi_request._messages]
    assert any("no cell number" in m for m in messages)


def _phone(person, value, kind):
    from community.models import ContactMethod

    with system_access("test setup"):
        ContactMethod.objects.create(person=person, kind="phone", value=value, phone_type=kind)


def test_the_cell_phone_on_the_record_is_used_when_none_is_confirmed(client, test_system, board):
    """Owner 2027-01-02: their cell number did not come along, and it could not
    be confirmed before they were a tester with a phone."""
    person = PersonFactory(display_name="Finn Field", email="finn@example.com")
    _phone(person, "+16105550141", "home")
    page = client.get(reverse("person_detail", args=[person.pk])).content.decode()
    assert "No cell number is on it" in page  # a home phone is never used
    _phone(person, "+16105550142", "")
    assert testmail.phone_of(board, person) == "+16105550142"
    _phone(person, "+16105550143", "mobile")
    page = client.get(reverse("person_detail", args=[person.pk])).content.decode()
    assert "their phone ending 0143 are taken" in page
    response = _add(client, person)
    assert Tester.objects.unscoped("test").get().phone == "+16105550143"
    assert any("phone ending 0143" in str(m) for m in response.wsgi_request._messages)
    page = client.get(reverse("person_detail", args=[person.pk])).content.decode()
    assert "Texts go to their phone ending 0143" in page


def test_a_confirmed_number_wins_over_the_record(test_system, board):
    person = PersonFactory(email="finn@example.com")
    _phone(person, "+16105550143", "mobile")
    _mobile(person, "+16105550188")
    assert testmail.phone_of(board, person) == "+16105550188"


def test_a_person_without_any_email_is_refused_cleanly(client, test_system, board):
    person = PersonFactory(email="")
    page = client.get(reverse("person_detail", args=[person.pk])).content.decode()
    assert "Add an email address to their record before adding them as a tester" in page
    response = _add(client, person)
    assert response.status_code == 302
    assert not Tester.objects.unscoped("test").exists()
    assert any("no email address" in str(m) for m in response.wsgi_request._messages)


def test_someone_already_listed_gets_a_friendly_message(client, test_system, board):
    person = PersonFactory(email="gail@example.com")
    Tester.objects.create(email="GAIL@example.com")
    response = _add(client, person)
    assert Tester.objects.unscoped("test").count() == 1
    assert any("already on the Testers list" in str(m) for m in response.wsgi_request._messages)
    assert not AuditEvent.objects.filter(action="testers.added").exists()


def test_the_list_limit_holds(client, test_system, board, monkeypatch):
    monkeypatch.setattr(testmail, "MAX_TESTERS", 1)
    Tester.objects.create(email="one@example.com")
    response = _add(client, PersonFactory())
    assert Tester.objects.unscoped("test").count() == 1
    assert any("at most 1" in str(m) for m in response.wsgi_request._messages)


def test_the_board_adds_from_people_and_the_sysadmin_keeps_the_list():
    """The sysadmin has no People access (no owner data by virtue of the
    role), so the link sits behind ``user|can:"testers.manage"`` for a
    board member who is also the sysadmin (core/tests/test_walkthrough_061.py)."""
    assert policy.PERMISSIONS["testers.add_person"] == frozenset({policy.BOARD})
    assert policy.PERMISSIONS["testers.manage"] == frozenset({policy.SYSADMIN})


@pytest.mark.parametrize("who", ["owner", "manager", "auditor", "sysadmin"])
def test_only_the_board_may_add_from_people(client, test_system, who):
    users = {
        "owner": lambda: make_member(lots=[LotFactory()]),
        "manager": lambda: make_member(roles=[Role.MANAGER]),
        "auditor": lambda: make_member(roles=[Role.AUDITOR]),
        "sysadmin": lambda: make_member(roles=[Role.SYSADMIN]),
    }
    client.force_login(users[who]())
    person = PersonFactory(email="target@example.com")
    assert _add(client, person).status_code in (403, 404)
    assert not Tester.objects.unscoped("test").exists()
    with pytest.raises(Exception):  # noqa: B017 - PermissionDenied or a TesterError
        testmail.add_person(actor=users[who](), request=None, person_id=person.pk)
    assert not Tester.objects.unscoped("test").exists()


def test_an_owner_cannot_add_a_co_owner_or_themselves(client, test_system):
    lot = LotFactory()
    owner = make_member(lots=[lot])
    co_owner = make_member(lots=[lot])
    client.force_login(owner)
    for person in (owner.person, co_owner.person):
        assert _add(client, person).status_code in (403, 404)
    assert not Tester.objects.unscoped("test").exists()


def test_production_is_404_and_the_person_page_shows_nothing(client, settings, board):
    settings.SEED_DEMO_ALLOWED = False
    person = PersonFactory()
    assert _add(client, person).status_code == 404
    page = client.get(reverse("person_detail", args=[person.pk])).content.decode()
    assert 'data-testid="person-tester"' not in page
    with pytest.raises(testmail.TesterError, match="only on test systems"):
        testmail.add_person(actor=board, request=None, person_id=person.pk)
    assert not Tester.objects.unscoped("test").exists()


def test_a_board_member_may_add_themselves(client, test_system, board):
    """Testers is a list setting, not anyone's matter: no own-matter rule applies."""
    _add(client, board.person)
    assert Tester.objects.unscoped("test").get().email == "dana.board@example.com"


def test_the_permission_is_a_board_action_the_board_may_narrow(test_system):
    assert "testers.add_person" in board_matrix.board_actions()
    assert "testers.add_person" not in board_matrix.LOCKED


def test_the_testers_page_says_where_the_board_adds_from_people(client, test_system):
    client.force_login(make_member(roles=[Role.SYSADMIN]))
    page = client.get(reverse("testers")).content.decode()
    assert "Board members can add someone from People with Add as tester on their page." in page


# --- 0.63.0 review EXP-002: the sysadmin's Testers page shows no board-added contact -----


def test_the_sysadmin_page_never_shows_a_board_added_persons_email_or_mobile(
    client, test_system, board
):
    member = make_member(lots=[LotFactory()], email="erin.private@example.com")
    person = member.person
    person.display_name = "Erin Example"
    with system_access("test setup"):
        person.save()
    _mobile(person, "+16105550177")
    _add(client, person)
    row = Tester.objects.unscoped("test").get()
    assert row.from_people and row.person_id == person.pk
    # The board member sees what they already may see on the person page.
    page = client.get(reverse("person_detail", args=[person.pk])).content.decode()
    assert "On the Testers list" in page
    # A typed row (the sysadmin's own entry) keeps its details.
    sysadmin = make_member(roles=[Role.SYSADMIN], email="sys.admin@example.com")
    testmail.add(
        actor=sysadmin, request=None, email="typed.tester@example.com", phone="610-555-0144"
    )
    client.force_login(sysadmin)
    page = client.get(reverse("testers")).content.decode()
    for secret in ("erin.private", "555-0177", "5550177"):
        assert secret not in page
    assert "Erin Example" in page and "added from People by the board" in page
    assert "typed.tester@example.com" in page and "+16105550144" in page
    # Remove still works by id.
    client.post(reverse("testers"), {"action": "remove", "tester": str(row.pk)})
    assert not Tester.objects.unscoped("test").filter(pk=row.pk).exists()


def test_a_typed_row_is_not_marked_as_from_people(test_system):
    sysadmin = make_member(roles=[Role.SYSADMIN], email="sys.admin2@example.com")
    row = testmail.add(actor=sysadmin, request=None, email="typed2@example.com")
    assert not row.from_people and row.person_id is None
