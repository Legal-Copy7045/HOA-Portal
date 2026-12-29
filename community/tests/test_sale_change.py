"""A recorded sale moves to another day or is called off (D-SALE-MOVED). Fictional data only."""

import datetime

import pytest
from django.core import mail
from django.urls import reverse
from django.utils import timezone

from accounts import services as accounts
from accounts.models import Invitation
from audit.models import AuditEvent
from comms.models import Mailing, MailingEvent
from community import sale_change, transfer_flow
from community import services as community
from community.models import Account, AccountContact, ContactKind, GoverningRule, Ownership, Person
from community.services import CommunityError
from community.tests.factories import LONG_AGO, LotFactory, PersonFactory, days_ago, make_member
from core import policy
from core.policy import SYSTEM
from core.scoping import system_access
from ledger import capital_contribution as cc
from ledger import services as ledger
from ledger.models import LedgerEntry

pytestmark = pytest.mark.django_db


def _day(n):
    return timezone.localdate() + datetime.timedelta(days=n)


@pytest.fixture
def w():
    with system_access("test"):
        GoverningRule.objects.update_or_create(
            key="resale.capital_contribution_cents",
            defaults={"value": "50000", "citation": "Declaration 8.12 (test)"},
        )
    board = make_member(board=True)
    community.set_rule(
        key="dues.monthly_cents", value="4000", citation="Declaration 7", actor=board
    )
    lot = LotFactory(street_address="12 Juniper Court")
    seller = make_member(lots=[lot], since=LONG_AGO)
    buyer = PersonFactory(display_name="Lee Okoro", email="lee.okoro@example.org")
    return {"board": board, "lot": lot, "seller": seller, "buyer": buyer}


def _sell(w, on, **contribution):
    return community.transfer_lot(
        w["lot"],
        new_owners=[w["buyer"]],
        transfer_date=on,
        actor=w["board"],
        contribution=contribution or {"method": "charge"},
    )


def _change(w, on, to, **kw):
    return sale_change.change(w["lot"], to=to, expected=on, actor=w["board"], **kw)


def _owners(lot, on):
    with system_access("test"):
        return set(
            Ownership.objects.filter(lot=lot)
            .active(on)
            .values_list("person__display_name", "account__number")
        )


def _accounts(lot):
    with system_access("test"):
        return list(
            Account.objects.filter(lot=lot)
            .order_by("id")
            .values_list("number", "opened_on", "closed_on")
        )


def _owed(lot, number, *kinds):
    """The standing charges on an account: (kind, cents, day)."""
    with system_access("test"):
        rows = LedgerEntry.objects.filter(
            lot=lot, account__number=number, reversed_by__isnull=True
        ).exclude(kind="reversal")
        return [(e.kind, e.amount_cents, e.posted_on) for e in rows if e.kind in kinds]


def _balance(lot, number):
    with system_access("test"):
        rows = LedgerEntry.objects.filter(lot=lot, account__number=number)
        return sum(rows.values_list("amount_cents", flat=True))


@pytest.mark.parametrize(("was", "to"), [(7, 14), (14, 7), (-7, 5), (-7, -2), (5, 0), (-2, -9)])
def test_a_moved_sale_reads_as_if_recorded_for_the_new_day(w, was, to):
    lot, seller = w["lot"], w["seller"].person.display_name
    _sell(w, _day(was))
    first, second = (a[0] for a in _accounts(lot))
    _change(w, _day(was), _day(to))
    assert _accounts(lot) == [(first, LONG_AGO, _day(to)), (second, _day(to), None)]
    assert _owners(lot, _day(to - 1)) == {(seller, first)}
    assert _owners(lot, _day(to)) == {("Lee Okoro", second)}
    # The contribution follows the sale's day, on the buyers' account, once.
    assert _owed(lot, second, "capital_contrib") == [("capital_contrib", 50000, _day(to))]
    assert _owed(lot, first, "capital_contrib") == []
    assert _balance(lot, second) == 50000


def test_a_sale_called_off_leaves_the_owners_as_they_were(w):
    lot, seller = w["lot"], w["seller"].person.display_name
    today = timezone.localdate()
    ledger.post_monthly_assessments(year=today.year, month=today.month, actor=SYSTEM)
    first = _accounts(lot)[0][0]
    before = _balance(lot, first)
    _sell(w, today)
    assert policy.roles_for(w["seller"]).owned_lot_ids == frozenset()
    _change(w, today, None)
    number, opened, closed = _accounts(lot)[1]
    assert opened == closed  # never held
    assert _accounts(lot)[0][2] is None
    assert _owners(lot, _day(30)) == {(seller, first)}
    assert (_balance(lot, first), _balance(lot, number)) == (before, 0)
    assert _owed(lot, first, "capital_contrib") == _owed(lot, number, "capital_contrib") == []
    assert lot.pk in policy.roles_for(w["seller"]).owned_lot_ids
    [row] = cc.for_lot(lot.pk)
    assert row["status"] == "called_off"
    # The home can be sold again, on a new account with a contribution of its own.
    _sell(w, _day(3))
    assert _owed(lot, _accounts(lot)[2][0], "capital_contrib") == [
        ("capital_contrib", 50000, _day(3))
    ]


def test_dues_posted_after_the_recorded_day_go_to_who_owns_the_home(w):
    lot = w["lot"]
    today = timezone.localdate()
    due = today.replace(day=1)
    _sell(w, due - datetime.timedelta(days=3))
    ledger.post_monthly_assessments(year=due.year, month=due.month, actor=SYSTEM)
    first, second = (a[0] for a in _accounts(lot))
    assert _owed(lot, second, "assessment") and not _owed(lot, first, "assessment")
    _change(w, due - datetime.timedelta(days=3), _day(40))
    assert _owed(lot, first, "assessment") and not _owed(lot, second, "assessment")


@pytest.mark.parametrize("banked", [False, True])
def test_a_contribution_paid_at_closing_is_taken_back_unless_the_bank_has_it(w, banked):
    lot = w["lot"]
    _sell(w, _day(-1), method="closing", check_reference="4417")
    number = _accounts(lot)[1][0]
    assert _balance(lot, number) == 0
    if banked:
        from ledger import accounting

        with system_access("test"):
            [entry] = LedgerEntry.objects.filter(lot=lot, kind="payment")
        accounting.create_deposit(
            entry_ids=[entry.pk], deposited_on=timezone.localdate(), actor=w["board"]
        )
    _change(w, _day(-1), None)
    # In the bank: it stays as their credit, for the board to refund.
    assert _balance(lot, number) == (-50000 if banked else 0)


def test_a_closing_payment_still_pays_the_contribution_after_a_move(w):
    lot = w["lot"]
    _sell(w, _day(5), method="closing", check_reference="4417")
    _change(w, _day(5), _day(12))
    number = _accounts(lot)[1][0]
    assert _owed(lot, number, "capital_contrib", "payment") == [
        ("capital_contrib", 50000, _day(12)),
        ("payment", -50000, _day(12)),
    ]
    from ledger.allocation import open_charges

    assert open_charges(lot.pk) == []
    # The books keep it in the reserve fund: every copy is the contribution's.
    with system_access("test"):
        copy = LedgerEntry.objects.get(
            lot=lot, kind="capital_contrib", reversed_by__isnull=True, moved_from__isnull=False
        )
    assert cc.fund_of_entries(_day(12))[copy.pk] == "reserve"


def test_an_exemption_of_a_sale_called_off_waits_for_nobody(w):
    from ledger.capital_contribution import board_items

    other = make_member(board=True)
    _sell(w, _day(5), method="exempt", exemption="trust", exemption_reason="Own trust")
    assert board_items(other)
    _change(w, _day(5), None)
    assert board_items(other) == []
    [row] = cc.for_lot(w["lot"].pk)
    with pytest.raises(cc.ContributionError):
        cc.decide(row["c"], approve=False, note="No", actor=other)


def test_the_household_the_sale_took_off_comes_back_but_not_one_the_board_removed(w):
    lot = w["lot"]
    account = Account.objects.unscoped("test").get(lot=lot)
    tenant, helper = PersonFactory(), PersonFactory()
    for person in (tenant, helper):
        contact = community.add_account_contact(
            account, person=person, kind=ContactKind.TENANT, start_date=days_ago(90), actor=SYSTEM
        )
    community.end_account_contact(contact, actor=w["board"])  # the helper, by hand, today
    _sell(w, timezone.localdate())
    _change(w, timezone.localdate(), None)
    with system_access("test"):
        ends = dict(AccountContact.objects.values_list("person_id", "end_date"))
    assert ends == {tenant.pk: None, helper.pk: timezone.localdate()}


def test_the_first_owners_of_a_home_can_be_moved_or_called_off(w):
    lot = LotFactory(street_address="14 Juniper Court")
    w = {**w, "lot": lot}
    _sell(w, _day(7))
    _change(w, _day(7), _day(9))
    assert _owners(lot, _day(8)) == set()
    [(number, opened, closed)] = _accounts(lot)
    assert (opened, closed) == (_day(9), None)
    assert _owed(lot, number, "capital_contrib") == [("capital_contrib", 50000, _day(9))]
    _change(w, _day(9), None)
    assert _owners(lot, _day(30)) == set() and _balance(lot, number) == 0


def test_dates_that_make_no_sense_are_refused(w):
    _sell(w, _day(7))
    for to, words in [(_day(7), "already recorded"), (LONG_AGO, "Enter a later day")]:
        with pytest.raises(CommunityError, match=words):
            _change(w, _day(7), to)
    with pytest.raises(CommunityError, match="changed since you opened"):
        _change(w, _day(6), None)
    _change(w, _day(7), None)
    with pytest.raises(CommunityError, match="changed since you opened"):
        _change(w, _day(7), None)  # a second press


def test_an_old_sale_is_left_alone(w):
    _sell(w, _day(-sale_change.CHANGE_DAYS - 1))
    assert sale_change.latest(w["lot"]) is None


def test_transferring_again_on_a_later_day_says_how_to_move_the_sale(w):
    """It said "transfer recorded" and changed nothing."""
    _sell(w, _day(7))
    with pytest.raises(CommunityError, match="Change this sale"):
        _sell(w, _day(14))


def test_ending_the_buyers_on_their_first_day_never_charges_the_sellers(w):
    """The way boards undid a sale before: the contribution goes, never to the sellers."""
    lot = w["lot"]
    [bought] = _sell(w, timezone.localdate())
    community.end_ownership(bought, end_date=timezone.localdate(), actor=w["board"])
    community.record_ownership(
        person=w["seller"].person, lot=lot, start_date=timezone.localdate(), actor=w["board"]
    )
    for number, _opened, _closed in _accounts(lot):
        assert _owed(lot, number, "capital_contrib") == []


def test_both_sides_are_told_and_the_invitation_is_closed(w, monkeypatch):
    monkeypatch.setattr("accounts.tasks.send_invitation.defer", lambda **kw: None)
    _sell(w, _day(7))
    invitation = accounts.create_invitation(person=w["buyer"], actor=w["board"])
    mail.outbox = []
    done = _change(w, _day(7), _day(14))
    day = community._long_date(_day(14))
    assert {m.to[0] for m in mail.outbox} == {w["seller"].email, "lee.okoro@example.org"}
    assert all(day in m.body for m in mail.outbox) and not done["not_told"]
    assert Invitation.objects.unscoped("t").get(pk=invitation.pk).revoked_at is None
    mail.outbox = []
    _change(w, _day(14), None)
    [theirs] = [m for m in mail.outbox if m.to == [w["seller"].email]]
    assert "You are still the owner on record" in theirs.body
    assert Invitation.objects.unscoped("t").get(pk=invitation.pk).revoked_at is not None


def test_someone_with_no_email_is_named_for_the_board(w):
    with system_access("test"):
        Person.objects.filter(pk=w["buyer"].pk).update(email="")
    _sell(w, _day(7))
    assert _change(w, _day(7), None)["not_told"] == ["Lee Okoro"]


def test_nobody_changes_a_sale_they_are_a_party_to(w, client):
    """Neither side, on the board: the seller after the day, the buyer before it."""
    lot = w["lot"]
    selling = make_member(lots=[lot], since=LONG_AGO, board=True)
    buying = make_member(board=True)
    community.transfer_lot(
        lot, new_owners=[buying.person], transfer_date=_day(-1), actor=w["board"]
    )
    url = reverse("lot_sale_change", args=[lot.pk])
    for user in (selling, buying):
        with pytest.raises(CommunityError):
            sale_change.change(lot, to=None, expected=_day(-1), actor=user)
        client.force_login(user)
        assert client.get(url).status_code == 302
        assert url not in client.get(reverse("lot_detail", args=[lot.pk])).content.decode()
        client.post(url, {"action": "call_off", "expected": _day(-1).isoformat()})
    assert _owners(lot, _day(0)) == {(buying.person.display_name, _accounts(lot)[1][0])}


def test_owners_and_the_manager_never_change_a_sale(w, client):
    _sell(w, _day(7))
    url = reverse("lot_sale_change", args=[w["lot"].pk])
    for user in (w["seller"], make_member(lots=[LotFactory()])):
        client.force_login(user)
        assert client.get(url).status_code in (403, 404)
        assert client.post(url, {"action": "call_off"}).status_code in (403, 404)


def test_the_board_moves_and_calls_off_a_sale_from_the_home_page(w, client):
    lot = w["lot"]
    _sell(w, _day(7))
    client.force_login(w["board"])
    url = reverse("lot_sale_change", args=[lot.pk])
    assert url in client.get(reverse("lot_detail", args=[lot.pk])).content.decode()
    page = client.get(url).content.decode()
    assert "The closing is on another day" in page and "Call off the sale" in page
    with system_access("test"):
        account = Account.objects.get(lot=lot, closed_on=None).pk
    data = {"action": "move", "account": account, "new_date": _day(14).isoformat()}
    # A page showing another sale of the same day changes nothing.
    r = client.post(url, {**data, "expected": _day(7).isoformat(), "account": account + 1})
    assert "changed since you opened the page" in r.content.decode()
    r = client.post(url, {**data, "expected": _day(7).isoformat(), "new_date": ""})
    assert "Enter the new transfer date" in r.content.decode()
    mail.outbox = []
    r = client.post(
        url,
        {**data, "expected": _day(7).isoformat()},
        follow=True,
    )
    assert "The sale is now recorded for" in r.content.decode()
    assert mail.outbox == []  # the box was not ticked
    r = client.post(
        url,
        {**data, "action": "call_off", "expected": _day(14).isoformat(), "tell": "1"},
        follow=True,
    )
    assert "The sale is called off." in r.content.decode()
    assert len(mail.outbox) == 2
    assert AuditEvent.objects.filter(action="ownership.sale_changed").count() == 2


def test_the_old_notice_waiting_in_paper_mail_is_not_sent(w):
    lot, seller = w["lot"], w["seller"].person
    _sell(w, _day(7))
    facts = {"as_of": _day(0), "balance": None, "pdf": None, "continuing": False}
    mailing_id = transfer_flow._prepare_letters(
        lot,
        [(seller, "9 Hillcrest Lane\nLakeview, PA 19000")],
        _day(7),
        facts=facts,
        actor=w["board"],
        request=None,
    )
    transfer_flow.audit_step(
        "sellers_told",
        actor=w["board"],
        lot=lot,
        request=None,
        metadata={"no_address": str(seller.pk), "transfer_date": _day(7).isoformat()},
    )
    _change(w, _day(7), _day(14))
    with system_access("test"):
        assert MailingEvent.objects.get(mailing_id=mailing_id).kind == "discarded"
        assert Mailing.objects.count() == 1
    [meta] = transfer_flow.waiting_forwarding(lot.pk).values()
    assert meta["transfer_date"] == _day(14).isoformat()
    _change(w, _day(14), None)
    assert transfer_flow.waiting_forwarding(lot.pk) == {}


@pytest.mark.parametrize("to", [6, None])
def test_the_buyers_own_check_for_the_contribution_stays_theirs(w, to):
    lot = w["lot"]
    _sell(w, _day(-5))
    first, second = (a[0] for a in _accounts(lot))
    ledger.record_payment(
        lot=lot, amount_cents=50000, received_on=_day(-2), reference="221", actor=w["board"]
    )
    _change(w, _day(-5), _day(to) if to else None)
    assert _balance(lot, first) == 0
    assert _owed(lot, second, "payment") == [("payment", -50000, _day(-2))]
    # Moved: it still pays the contribution. Called off: theirs to get back.
    assert _balance(lot, second) == (0 if to else -50000)
    if to:
        from ledger.allocation import open_charges

        assert open_charges(lot.pk) == []


@pytest.mark.parametrize("to", [6, None])
def test_the_buyers_own_check_for_dues_stays_theirs(w, to):
    """A check the buyers gave for more than the contribution never pays the
    sellers' charges when the sale moves later or is called off."""
    lot = w["lot"]
    _sell(w, _day(-5))
    first, second = (a[0] for a in _accounts(lot))
    ledger.record_payment(
        lot=lot, amount_cents=90000, received_on=_day(-2), reference="222", actor=w["board"]
    )
    _change(w, _day(-5), _day(to) if to else None)
    assert _owed(lot, second, "payment") == [("payment", -90000, _day(-2))]
    assert _owed(lot, first, "payment") == []


def test_a_sale_never_reaches_into_an_earlier_owners_time(w):
    """The home had no owner for a while between the two (first case), and one of the
    sellers left before the others (second)."""
    lot = w["lot"]
    with system_access("test"):
        [own] = Ownership.objects.filter(lot=lot)
    community.end_ownership(own, end_date=_day(-20), actor=w["board"])
    _sell(w, _day(-10))
    with pytest.raises(CommunityError, match="had the home until"):
        _change(w, _day(-10), _day(-25))
    _change(w, _day(-10), _day(-20))
    assert [a[1:] for a in _accounts(lot)] == [(LONG_AGO, _day(-20)), (_day(-20), None)]


def test_a_co_owner_who_left_earlier_keeps_their_day(w):
    lot = w["lot"]
    partner = PersonFactory(display_name="Dana Fields")
    row = community.record_ownership(person=partner, lot=lot, start_date=LONG_AGO, actor=w["board"])
    community.end_ownership(row, end_date=_day(-20), actor=w["board"])
    _sell(w, _day(-10))
    with pytest.raises(CommunityError, match="had the home until"):
        _change(w, _day(-10), _day(-25))
    _change(w, _day(-10), None)
    assert {name for name, _n in _owners(lot, _day(0))} == {w["seller"].person.display_name}


def test_an_exemption_declined_after_a_move_charges_the_new_day(w):
    lot, other = w["lot"], make_member(board=True)
    _sell(w, _day(5), method="exempt", exemption="trust", exemption_reason="Own trust")
    _change(w, _day(5), _day(12))
    [row] = cc.for_lot(lot.pk)
    cc.decide(row["c"], approve=False, note="No trust deed", actor=other)
    assert _owed(lot, _accounts(lot)[1][0], "capital_contrib") == [
        ("capital_contrib", 50000, _day(12))
    ]


def test_a_tenant_the_board_took_off_before_a_late_recording_stays_off(w):
    lot = w["lot"]
    with system_access("test"):
        account = Account.objects.get(lot=lot)
    contact = community.add_account_contact(
        account=account,
        person=PersonFactory(display_name="Terry Vale"),
        kind=ContactKind.TENANT,
        start_date=LONG_AGO,
        actor=w["board"],
    )
    community.end_account_contact(contact, actor=w["board"])
    _sell(w, _day(-6))
    _change(w, _day(-6), None)
    with system_access("test"):
        contact = AccountContact.objects.get(pk=contact.pk)
    assert contact.end_date is not None


def test_a_co_owner_added_after_the_sale_never_held_the_home_either(w):
    lot = w["lot"]
    _sell(w, _day(-10))
    community.record_ownership(
        person=PersonFactory(display_name="Robin Okoro"),
        lot=lot,
        start_date=_day(-4),
        actor=w["board"],
    )
    _change(w, _day(-10), None)
    with system_access("test"):
        buyers = Ownership.objects.filter(lot=lot, start_date__gte=_day(-10))
        days = {(o.start_date, o.end_date) for o in buyers}
    assert days == {(_day(-10), _day(-10))}
    assert _accounts(lot)[1][1:] == (_day(-10), _day(-10))
