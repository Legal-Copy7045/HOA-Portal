"""Who may get which texts (D-TEXT-CHOICES, owner 2026-12-24): urgent notices
for anyone with a home here, the board and the manager; reminders and payment
messages only for owners and household members. Fictional data only."""

# ruff: noqa: F811 - pytest fixtures imported by name

import datetime
from unittest import mock

import pytest
from django.core.exceptions import PermissionDenied
from django.urls import reverse
from django.utils import timezone

from comms import mailhold, sms, texts
from comms.models import TextMessage, TextState, UrgentNotice
from comms.tests.test_sms import _profile, fake, sms_on  # noqa: F401 - fixtures
from community import services as community
from community.models import (
    AccountContact,
    BoardSeat,
    ContactKind,
    ContactProfile,
    Person,
    Role,
    RoleAssignment,
    SeatEndReason,
)
from community.tests.factories import LotFactory, make_member
from core.policy import SYSTEM, can
from core.scoping import system_access
from ledger.accounts import current_account_id

pytestmark = [pytest.mark.django_db, pytest.mark.usefixtures("fixed_day")]
FIXED_DAY = datetime.date(2026, 6, 28)  # the day the first reminder for July goes
ALL, URGENT = ("urgent", "dues", "payments"), ("urgent",)
WHO = {
    "owner": ALL,
    "household": ALL,
    "view_only": URGENT,
    "tenant": URGENT,
    "board": URGENT,
    "manager": URGENT,
    "auditor": (),
    "sysadmin": (),
    "nobody": (),
}


def _contact(account_id, kind):
    from community.models import Account

    user = make_member()
    with system_access("t"):
        community.add_account_contact(
            Account.objects.get(pk=account_id),
            person=Person.objects.get(user=user),
            kind=kind,
            actor=SYSTEM,
        )
    return user


@pytest.fixture
def people():
    lot = LotFactory(street_address="1 Alpha Way")
    owner = make_member(lots=[lot])
    account = current_account_id(lot.pk)
    return {
        "owner": owner,
        "household": _contact(account, ContactKind.AUTHORIZED),
        "view_only": _contact(account, ContactKind.VIEW_ONLY),
        "tenant": _contact(account, ContactKind.TENANT),
        "board": make_member(board=True),
        "manager": make_member(roles=[Role.MANAGER]),
        "auditor": make_member(roles=[Role.AUDITOR]),
        "sysadmin": make_member(roles=[Role.SYSADMIN]),
        "nobody": make_member(),
        "lot": lot,
        "account": account,
    }


def _number(who):
    return f"+1215555010{list(WHO).index(who)}"


def _all_on(people, *who):
    """Every switch on, however they came to be: as if left from before."""
    with system_access("t"):
        for name in who or WHO:
            ContactProfile.objects.update_or_create(
                person=Person.objects.get(user=people[name]),
                defaults={
                    "sms_number": _number(name),
                    "sms_verified_at": timezone.now(),
                    "sms_opt_in": True,
                    "sms_dues": True,
                    "sms_payments": True,
                },
            )


def _got(fake):
    return {number for number, _body in fake.sent}


def _noon():
    return timezone.make_aware(datetime.datetime.combine(FIXED_DAY, datetime.time(12)))


def _urgent(people):
    notice = UrgentNotice.objects.create(
        message="Water off", link_path="/", recipients=1, sent_by=people["board"]
    )
    sms.deliver_urgent_notice(notice.pk)


def _end(people, who):
    with system_access("t"):
        person = Person.objects.get(user=people[who])
        if who == "board":
            seat = BoardSeat.objects.get(person=person)
            community.end_board_seat(seat, reason=SeatEndReason.RESIGNED, actor=SYSTEM)
        elif who == "manager":
            community.end_role(RoleAssignment.objects.get(person=person), actor=SYSTEM)
        else:
            community.end_account_contact(AccountContact.objects.get(person=person), actor=SYSTEM)


def test_who_may_choose_and_get_which_texts(people, fake, sms_on):
    _all_on(people)
    ids = [people[who].pk for who in WHO]
    for kind in ALL:
        expected = {people[who].pk for who, kinds in WHO.items() if kind in kinds}
        assert set(community.text_numbers(kind, ids)) == expected, kind
        assert community.text_choice_counts()[kind] == len(expected)
    for who, kinds in WHO.items():
        assert community.text_kinds(people[who]) == kinds, who
        assert can(people[who], "sms.opt_in") is bool(kinds)
    _urgent(people)
    assert _got(fake) == {_number(who) for who, kinds in WHO.items() if kinds}


def test_a_tenant_or_view_only_contact_never_gets_a_payment_text(people, fake, sms_on):
    """Even with the switches left on, and even when named as the payer."""
    community.set_rule(key="dues.monthly_cents", value="4500", citation="Test", actor=SYSTEM)
    _all_on(people, "tenant", "view_only")
    ids = {people["tenant"].pk, people["view_only"].pk}
    assert texts.payment_event("payment_received", user_ids=ids, key="p:1") == 0
    assert texts.queue_dues_reminders(FIXED_DAY) == 0
    assert not ids & texts.owner_logins(people["lot"].pk, people["account"])
    # One made while they could still pay is dropped at the send.
    for pk in ids:
        TextMessage.objects.create(
            user_id=pk,
            kind=texts.PAYMENTS,
            about="payment_received",
            key="p:2",
            expires_at=_noon() + texts.PAYMENT_LIFE,
        )
    assert texts.send_queued(_noon())["skipped"] == 2 and fake.sent == []


def test_a_household_member_gets_reminders_and_payment_messages(people, fake, sms_on):
    community.set_rule(key="dues.monthly_cents", value="4500", citation="Test", actor=SYSTEM)
    _all_on(people, "household")
    assert texts.queue_dues_reminders(FIXED_DAY) == 1
    payers = texts.owner_logins(people["lot"].pk, people["account"])
    assert payers == {people["owner"].pk, people["household"].pk}
    assert texts.payment_event("bank_failed", user_ids=payers, key="p:1") == 1
    assert texts.send_queued(_noon())["sent"] == 2
    assert _got(fake) == {_number("household")}


def test_texts_stop_when_the_link_or_role_ends(people, fake, sms_on):
    community.set_rule(key="dues.monthly_cents", value="4500", citation="Test", actor=SYSTEM)
    leaving = ("household", "view_only", "tenant", "board", "manager")
    _all_on(people, *leaving)
    texts.queue_dues_reminders(FIXED_DAY)
    texts.payment_event("payment_received", user_ids=[people["household"].pk], key="p:1")
    assert TextMessage.objects.unscoped("t").filter(state=TextState.QUEUED).count() == 2
    for who in leaving:
        _end(people, who)
    assert community.sms_recipients() == []
    assert texts.send_queued(_noon())["skipped"] == 2
    _urgent(people)
    assert fake.sent == []
    for who in leaving:
        with pytest.raises(PermissionDenied):
            community.set_text_choices(user=people[who], choices={"urgent": True})


def test_a_tenant_sees_and_saves_only_urgent_notices(client, people, fake, sms_on):
    _all_on(people, "tenant")
    assert community.text_choices(people["tenant"])["dues"] is False  # left on from before
    client.force_login(people["tenant"])
    page = client.get(reverse("my_profile")).content.decode()
    assert 'id="text-urgent"' in page
    assert 'id="text-dues"' not in page and 'id="text-payments"' not in page
    assert "reminders and payment messages" not in page
    client.post(reverse("sms_choices"), {"urgent": "on", "dues": "on", "payments": "on"})
    assert community.text_choices(people["tenant"]) == {
        "urgent": True,
        "dues": False,
        "payments": False,
    }


@pytest.mark.parametrize("who", ["board", "manager"])
def test_the_board_and_manager_can_sign_up_without_a_home(
    client, people, fake, sms_on, settings, who
):
    settings.SMS_FROM = "+12155550100"
    client.force_login(people[who])
    page = client.get(reverse("my_profile")).content.decode()
    assert 'data-testid="text-choices-start"' in page and 'name="opt_in"' in page
    assert client.get(reverse("text_contact")).status_code == 200
    client.post(reverse("sms_start"), {"opt_in": "on", "number": "215-555-0142"})
    client.post(reverse("sms_verify"), {"code": fake.code_for("+12155550142")})
    assert _profile(people[who]).sms_opt_in
    assert community.sms_recipients() == ["+12155550142"]


def test_the_message_hold_still_passes_only_the_board(people, fake, sms_on, monkeypatch):
    _all_on(people)
    monkeypatch.setattr(mailhold, "active", lambda: True)
    # Not monkeypatch: it is undone after ``fake``'s own patch, and would leave that one in place.
    with mock.patch.object(sms, "provider", return_value=mailhold.wrap_sms(fake)):
        _urgent(people)
    assert _got(fake) == {_number("board")}


def test_a_held_urgent_text_is_not_released_after_the_role_ends(people, fake, sms_on):
    """Someone who still has another role, but none that gets texts."""
    from comms import mailhold_release

    _all_on(people, "tenant", "auditor")
    body = sms.compose("Water off", "/")
    outcomes = {}
    with mock.patch.object(sms, "provider", return_value=fake):
        for who in ("tenant", "auditor"):
            with system_access("t"):
                person = Person.objects.get(user=people[who])
            held = mock.Mock(channel="text")
            with (
                mock.patch.object(mailhold_release, "_person", return_value=person),
                mock.patch.object(
                    mailhold_release, "open_body", return_value={"to": _number(who), "body": body}
                ),
            ):
                outcomes[who] = mailhold_release._release_one(mock.Mock(), held, mock.Mock())
    assert outcomes == {"tenant": ("released", "urgent"), "auditor": ("skipped", "not_current")}


def test_a_login_switched_off_gets_no_text(people):
    _all_on(people)
    before = community.sms_recipients()
    assert _number("manager") in before
    counted = community.text_choice_counts()["urgent"]
    with system_access("t"):
        type(people["manager"]).objects.filter(pk=people["manager"].pk).update(is_active=False)
        person = Person.objects.get(user=people["manager"])
    assert community.sms_recipients() == [n for n in before if n != _number("manager")]
    assert community.text_choice_counts()["urgent"] == counted - 1
    assert not community.gets_urgent_texts(person)
