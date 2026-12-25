"""0.60.0 (owner: "if a homeowner has one 2FA method, they should be able to
dismiss" it): a homeowner-side login may turn off the "Add a backup sign-in
method" reminder for itself. Owner 2026-12-21 ("as frictionless as possible"):
homeowners no longer get it as a to-do at all; it is an optional step of
Finish setting up, which their dismissal marks skipped. Board members and
staff keep the to-do (no control, 403), and it returns when a role is gained."""

from __future__ import annotations

from unittest import mock

import pytest
from django.test import Client
from django.urls import reverse

from accounts import reminders
from accounts.models import ReminderDismissal
from audit.models import AuditEvent
from community import checklist
from community.models import Person, Role
from community.tests.factories import LotFactory, days_ago, make_member
from core import dashboard_zones, my_items
from core.policy import SYSTEM, invalidate_roles

pytestmark = pytest.mark.django_db

TITLE = "Add a backup sign-in method"
KEY = reminders.BACKUP_SIGNIN
DISMISS = reverse("mfa_reminder_dismiss", args=[KEY])
RESTORE = reverse("mfa_reminder_restore", args=[KEY])


@pytest.fixture
def w():
    lot = LotFactory(street_address="7 Juniper Lane")
    with mock.patch("community.tasks.notify_board.defer"):
        return {
            "owner": make_member(lots=[lot]),
            "co_owner": make_member(lots=[lot]),
            "board": make_member(board=True, lots=[LotFactory()]),
        }


def _titles(user):
    return [i.title for i in my_items.items_for(user)]


def _signin_step(user):
    return next(s for s in checklist.steps(user) if s.key == "signin")


def _fresh(user):
    """The same login with its per-request role cache dropped."""
    invalidate_roles()
    return type(user).objects.get(pk=user.pk)


def test_homeowners_get_no_backup_to_do_only_an_optional_step(client, w):
    owner, co_owner = w["owner"], w["co_owner"]
    assert TITLE not in _titles(owner)
    step = _signin_step(owner)
    assert step.optional and not step.in_my_items and not step.done
    client.force_login(owner)
    assert TITLE not in client.get(reverse("home")).content.decode()
    security = client.get(reverse("mfa_index")).content.decode()
    assert DISMISS in security  # Don't remind me stays on Sign-in and security
    response = client.post(DISMISS, {"next": reverse("mfa_index")})
    assert response.status_code == 302 and response["Location"] == reverse("mfa_index")
    owner = _fresh(owner)
    step = _signin_step(owner)
    assert step.done and step.skipped
    assert "signin" not in [s.key for s in checklist.for_user(owner).waiting]
    assert "Skipped" in client.get(reverse("getting_started")).content.decode()
    # The co-owner of the same home (another login) still has the step waiting.
    assert not _signin_step(co_owner).done


def test_counts_match_the_list(w):
    owner = w["owner"]
    items = my_items.items_for(owner)
    home = dashboard_zones.need_counts(None, items)["home"]["n"]
    assert home == sum(1 for i in items if i.side == my_items.HOME)
    reminders.dismiss(owner, KEY)
    owner = _fresh(owner)
    after = my_items.items_for(owner)
    assert dashboard_zones.need_counts(None, after)["home"]["n"] == sum(
        1 for i in after if i.side == my_items.HOME
    )
    assert sum(c["count"] for c in my_items.counts(after)) == len(after)
    found = checklist.for_user(owner)
    assert found.done == sum(1 for s in found.steps if s.done)


def test_board_member_cannot_dismiss(client, w):
    board = w["board"]
    item = next(i for i in my_items.items_for(board) if i.title == TITLE)
    assert item.dismiss_key == ""
    client.force_login(board)
    # b067: My items lists one side at a time for a board member; the
    # reminder is on the home side (Sign-in and security), so it is read there.
    for url in (reverse("my_items") + "?side=home", reverse("my_items") + "?side=all", "/"):
        page = client.get(url).content.decode()
        assert TITLE in page and DISMISS not in page, url
    assert client.post(DISMISS, {"next": "/"}).status_code == 403
    assert not ReminderDismissal.objects.filter(user=board).exists()
    with pytest.raises(PermissionError):
        reminders.dismiss(board, KEY)
    page = client.get(reverse("mfa_index")).content.decode()
    assert "You have one sign-in method" in page
    assert "Board members and staff keep this reminder" in page


@pytest.mark.parametrize("role", [Role.SYSADMIN, Role.ARC_REVIEWER, Role.AUDITOR])
def test_staff_roles_cannot_dismiss(role):
    user = make_member(lots=[LotFactory()], roles=[role])
    assert not reminders.may_dismiss(user)


def test_unknown_key_is_404(client, w):
    client.force_login(w["owner"])
    for name in ("mfa_reminder_dismiss", "mfa_reminder_restore"):
        assert client.post(reverse(name, args=["anything"])).status_code == 404


def test_get_is_refused_and_csrf_is_required(w):
    csrf = Client(enforce_csrf_checks=True)
    csrf.force_login(w["owner"])
    assert csrf.get(DISMISS).status_code == 405
    assert csrf.post(DISMISS).status_code == 403
    assert not ReminderDismissal.objects.exists()


def test_next_must_be_this_site(client, w):
    client.force_login(w["owner"])
    response = client.post(DISMISS, {"next": "https://example.com/"})
    assert response["Location"] == reverse("mfa_index")


def test_turning_it_back_on(client, w):
    owner = w["owner"]
    client.force_login(owner)
    client.post(DISMISS)
    page = client.get(reverse("mfa_index")).content.decode()
    assert "You have one sign-in method; adding a second keeps you" in page
    assert RESTORE in page
    client.post(RESTORE)
    owner = _fresh(owner)
    assert TITLE not in _titles(owner)  # owners: an optional step, never a to-do
    assert not _signin_step(owner).done
    assert not ReminderDismissal.objects.filter(user=owner).exists()
    page = client.get(reverse("mfa_index")).content.decode()
    assert DISMISS in page and RESTORE not in page


def test_audited_with_the_key_only(w):
    owner = w["owner"]
    assert reminders.dismiss(owner, KEY)
    assert not reminders.dismiss(owner, KEY)  # once
    assert reminders.restore(owner, KEY)
    assert not reminders.restore(owner, KEY)
    events = list(AuditEvent.objects.filter(action__startswith="mfa.reminder_").order_by("pk"))
    assert [e.action for e in events] == ["mfa.reminder_dismissed", "mfa.reminder_restored"]
    for event in events:
        assert event.metadata == {"key": KEY}
        assert event.target_id == str(owner.pk)


def test_gaining_a_board_seat_brings_it_back(w):
    from community import services
    from community.models import SeatType

    owner = w["owner"]
    reminders.dismiss(owner, KEY)
    assert TITLE not in _titles(_fresh(owner))
    person = Person.objects.unscoped("t").get(user=owner)
    with mock.patch("community.tasks.notify_board.defer"):
        services.record_board_seat(
            person=person,
            seat_type=SeatType.OWNER_ELECTED,
            term_start=days_ago(1),
            actor=SYSTEM,
        )
    owner = _fresh(owner)
    assert not reminders.may_dismiss(owner)
    assert TITLE in _titles(owner)
    assert not _signin_step(owner).done


def test_not_shown_with_two_methods(w):
    from allauth.mfa.models import Authenticator

    owner = w["owner"]
    Authenticator.objects.create(user=owner, type=Authenticator.Type.WEBAUTHN, data={})
    assert TITLE not in _titles(owner)
    assert _signin_step(owner).done and not _signin_step(owner).skipped
