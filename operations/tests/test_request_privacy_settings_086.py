"""D184 follow-ups (owner 2026-12-08):

(1) "make it configurable": whether a board member or staff member who lives
    at a home sees that home's private requests on the board side. Default as
    before (they see them); off: 404 everywhere on the board side, the rest of
    the board handles it; never with a board of one (D177). Changed with a
    fresh second factor, audited, the board told; on the setup wizard.
(2) "yes": the raiser turns "Share with my household" on or off after
    sending, from the request's page; emailed requests too; nobody else.
"""

from __future__ import annotations

import time

import pytest
from django.urls import reverse

from audit.models import AuditEvent
from comms import threads
from community import services as community
from community.models import Account, GoverningRule, Person, Role
from community.tests.factories import LotFactory, UserFactory, enroll_totp, make_member
from core import my_items
from core.policy import SYSTEM
from core.scoping import system_access
from operations import services
from operations.models import HOUSEHOLD_STAFF_SEE_PRIVATE, OwnerRequest

pytestmark = pytest.mark.django_db

FRESH = {"method": "mfa", "type": "totp"}


def _fresh_client(client, user):
    client.force_login(user)
    session = client.session
    session["account_authentication_methods"] = [{**FRESH, "at": time.time()}]
    session.save()


def _contact(lot, kind):
    user = UserFactory()
    person = community.record_person(display_name=f"{kind} contact", actor=SYSTEM)
    with system_access("test"):
        Person.objects.filter(pk=person.pk).update(user=user)
        account = Account.objects.get(lot=lot, closed_on__isnull=True)
    person.refresh_from_db()
    enroll_totp(user)
    community.add_account_contact(account, person=person, kind=kind, actor=SYSTEM)
    return user


@pytest.fixture
def w():
    lot = LotFactory()
    owner = make_member(lots=[lot])
    board_at_home = make_member(board=True, lots=[lot])
    other_board = make_member(board=True)
    return {
        "lot": lot,
        "owner": owner,
        "board_at_home": board_at_home,
        "board": other_board,
        "manager": make_member(roles=[Role.MANAGER]),
    }


def _ask(w, user=None, *, shared=False, subject="Private noise"):
    return services.submit_request(
        lot=w["lot"],
        request_type="general",
        subject=subject,
        description="Details",
        share_with_household=shared,
        actor=user or w["owner"],
    )


def _sees(user, req) -> bool:
    return OwnerRequest.objects.for_user(user).filter(pk=req.pk).exists()


def _hide(actor):
    community.set_rule(key=HOUSEHOLD_STAFF_SEE_PRIVATE, value="false", actor=actor)


# --- (1) The setting -------------------------------------------------------------------------


def test_default_board_member_at_the_home_still_sees_it_on_the_board_side(w):
    req = _ask(w)
    assert _sees(w["board_at_home"], req)
    assert _sees(w["board"], req)


def test_off_hides_the_households_private_request_from_them_everywhere(w, client):
    req = _ask(w)
    shared = _ask(w, shared=True, subject="Shared noise")
    mine = _ask(w, w["board_at_home"], subject="Board member's own")
    _hide(w["board"])
    member = w["board_at_home"]
    assert not _sees(member, req)
    assert _sees(member, shared) and _sees(member, mine)
    # The rest of the board handles it.
    assert _sees(w["board"], req) and _sees(w["manager"], req)
    client.force_login(member)
    assert client.get(reverse("request_detail", args=[req.pk])).status_code == 404
    assert (
        client.post(reverse("thread_post", args=["request", req.pk]), {"body": "x"}).status_code
        == 404
    )
    inbox_page = client.get(reverse("inbox") + "?view=owners").content.decode()
    assert "Private noise" not in inbox_page
    csv = client.get(reverse("requests") + "?export=csv")
    assert b"Private noise" not in csv.content
    assert all(
        reverse("request_detail", args=[req.pk]) not in i.url for i in my_items.items_for(member)
    )
    from core import subject_timeline

    timeline = subject_timeline._lot(w["lot"].pk, member)
    assert "Private noise" not in str(timeline)
    assert "Private noise" in str(subject_timeline._lot(w["lot"].pk, w["board"]))
    home = client.get(reverse("home")).content.decode()
    assert "Private noise" not in home
    from core import search

    found = [r for g in search.search(member, "Private noise") for r in g.results]
    assert not any(reverse("request_detail", args=[req.pk]) in str(r.url) for r in found)


def test_off_hides_it_from_a_manager_who_lives_at_the_home(w):
    staff = make_member(roles=[Role.MANAGER], lots=[w["lot"]])
    req = _ask(w)
    assert _sees(staff, req)
    _hide(w["board"])
    assert not _sees(staff, req)


def test_a_board_of_one_always_sees_every_request(w):
    """D177: the only board member must be able to handle every request."""
    from community.models import BoardSeat

    req = _ask(w)
    _hide(w["board"])
    assert not _sees(w["board_at_home"], req)
    with system_access("t"):
        seat = BoardSeat.objects.get(person=w["board"].person, term_end__isnull=True)
    community.end_board_seat(seat, reason="resigned", actor=SYSTEM)
    # Now the board has one member: the setting cannot hide it from them.
    assert _sees(w["board_at_home"], req)


def test_changing_it_needs_a_fresh_check_is_audited_and_the_board_is_told(
    w, client, django_capture_on_commit_callbacks
):
    client.force_login(w["board"])
    response = client.post(
        reverse("community_rule_save"),
        {"key": HOUSEHOLD_STAFF_SEE_PRIVATE, "value": "false", "citation": ""},
    )
    assert response.status_code == 302
    assert not GoverningRule.objects.filter(key=HOUSEHOLD_STAFF_SEE_PRIVATE).exists()
    with pytest.raises(community.CommunityError):

        class _R:
            session = {"account_authentication_methods": [{**FRESH, "at": 0.0}]}
            user = w["board"]
            method = "POST"

        community.set_rule(
            key=HOUSEHOLD_STAFF_SEE_PRIVATE, value="false", actor=w["board"], request=_R()
        )
    _fresh_client(client, w["board"])
    from unittest import mock

    with (
        mock.patch("community.tasks.notify_board.defer") as told,
        django_capture_on_commit_callbacks(execute=True),
    ):
        response = client.post(
            reverse("community_rule_save"),
            {"key": HOUSEHOLD_STAFF_SEE_PRIVATE, "value": "false", "citation": ""},
        )
    assert response.status_code == 302
    assert GoverningRule.objects.get(key=HOUSEHOLD_STAFF_SEE_PRIVATE).value == "false"
    event = AuditEvent.objects.filter(action="community.rule_changed").last()
    assert event.metadata["key"] == HOUSEHOLD_STAFF_SEE_PRIVATE
    assert "household_private_changed" in [c.kwargs["kind"] for c in told.call_args_list]


def test_the_board_email_names_the_setting(w, mailoutbox):
    from community.tasks import notify_board

    notify_board(kind="household_private_changed")
    message = mailoutbox[-1]
    assert "Owner request privacy setting changed" in message.subject
    assert "private requests" in message.body
    assert reverse("community_settings") in message.body


def test_owners_and_the_manager_cannot_change_it(w, client):
    for user in (w["owner"], w["manager"]):
        _fresh_client(client, user)
        response = client.post(
            reverse("community_rule_save"),
            {"key": HOUSEHOLD_STAFF_SEE_PRIVATE, "value": "false", "citation": ""},
        )
        assert response.status_code in (403, 404)
    assert not GoverningRule.objects.filter(key=HOUSEHOLD_STAFF_SEE_PRIVATE).exists()


def test_it_is_on_the_setup_wizard(w, client):
    from community import setup

    step = next(s for s in setup.STEPS if "Owner requests" in s.groups)
    _fresh_client(client, w["board"])
    page = client.get(reverse("setup_step", args=[step.key])).content.decode()
    assert "Board members and staff see their own household" in page


# --- (2) The raiser changes sharing -----------------------------------------------------------


def test_the_raiser_shares_and_unshares_from_the_page(w, client):
    co_owner = make_member(lots=[w["lot"]])
    req = _ask(w)
    client.force_login(w["owner"])
    page = client.get(reverse("request_detail", args=[req.pk])).content.decode()
    assert 'data-testid="request-sharing-form"' in page and "Share with my household" in page
    client.post(reverse("request_sharing", args=[req.pk]), {"shared": "1"})
    assert _sees(co_owner, req)
    event = AuditEvent.objects.filter(action="request.sharing_changed").last()
    assert event.metadata == {"shared": True} and event.actor_id == w["owner"].pk
    page = client.get(reverse("request_detail", args=[req.pk])).content.decode()
    assert "Stop sharing with my household" in page
    client.post(reverse("request_sharing", args=[req.pk]), {"shared": "0"})
    assert not _sees(co_owner, req)
    client.force_login(co_owner)
    assert client.get(reverse("request_detail", args=[req.pk])).status_code == 404


def test_nobody_else_changes_sharing(w, client):
    co_owner = make_member(lots=[w["lot"]])
    req = _ask(w, shared=True)
    for user in (co_owner, w["board"], w["manager"], w["board_at_home"]):
        client.force_login(user)
        response = client.post(reverse("request_sharing", args=[req.pk]), {"shared": "0"})
        assert response.status_code in (403, 404), user
        with pytest.raises(services.OperationsError):
            services.set_request_sharing(req, shared=False, actor=user)
    req.refresh_from_db()
    assert req.shared_with_household
    assert not AuditEvent.objects.filter(action="request.sharing_changed").exists()


def test_an_emailed_request_can_be_shared_by_its_raiser_only(w):
    with system_access("t"):
        person = Person.objects.get(user=w["owner"])
    req = services.submit_request_for_person(
        person=person,
        lot=w["lot"],
        request_type="general",
        subject="From email",
        description="y",
        actor=w["board"],
    )
    assert not req.shared_with_household
    with pytest.raises(services.OperationsError):
        services.set_request_sharing(req, shared=True, actor=w["board"])
    services.set_request_sharing(req, shared=True, actor=w["owner"])
    req.refresh_from_db()
    assert req.shared_with_household


def test_tenants_have_no_household_to_share_with(w, client):
    tenant = _contact(w["lot"], "tenant")
    client.force_login(tenant)
    page = client.get(reverse("requests") + "?mine=1&new=1").content.decode()
    assert "Share with my household" not in page
    with pytest.raises(services.OperationsError):
        _ask(w, tenant, shared=True)
    req = _ask(w, tenant)
    assert not services.may_change_sharing(tenant, req)


def test_a_former_owner_cannot_change_sharing(w):
    from django.utils import timezone

    req = _ask(w)
    buyer = make_member()
    with system_access("t"):
        buyer_person = Person.objects.get(user=buyer)
    community.transfer_lot(
        lot=w["lot"], new_owners=[buyer_person], transfer_date=timezone.localdate(), actor=SYSTEM
    )
    assert not services.may_change_sharing(w["owner"], req)
    with pytest.raises(services.OperationsError):
        services.set_request_sharing(req, shared=True, actor=w["owner"])


def test_unsharing_stops_the_households_emails(w, django_capture_on_commit_callbacks):
    from django.core import mail

    co_owner = make_member(lots=[w["lot"]])
    req = _ask(w, shared=True)
    services.set_request_sharing(req, shared=False, actor=w["owner"])
    req.refresh_from_db()
    mail.outbox.clear()
    with django_capture_on_commit_callbacks(execute=True):
        threads.post("request", req, body="Reply", actor=w["board"])
    assert co_owner.email not in {a for m in mail.outbox for a in m.to}
