# ruff: noqa: F811  (the scenario fixtures are imported, then used as arguments)
"""D-OWN-ERA (owner 2026-12-15): an account is one owner and one home. An
owner is never liable for charges from before their ownership: a charge
dated when nobody on record owned the home stays off every owner's account
(the board's "no owner on record" group), whatever the order the board
records things in, and what older releases placed on the next owner's
account is moved off. The household shares one account: someone added
without a transfer sees exactly what the existing owners see. Accounts
split only on a transfer of ownership (a sale, or to family after the
owners' death)."""

import datetime

import pytest
from django.urls import reverse
from django.utils import timezone

from community import services as community
from community.models import Ownership
from community.tests.factories import LotFactory, make_member
from core.policy import SYSTEM
from core.scoping import system_access
from ledger import accounts, allocation, services
from ledger.models import LedgerEntry
from ledger.tasks import own_era_check
from ledger.tests.test_fixmoney import (  # noqa: F401  (fixtures)
    _accounts,
    _charge,
    _check,
    _entries,
    _pay,
    _person,
    ago,
    books,
    w,
)

pytestmark = pytest.mark.django_db


def _vacant(w):
    """A home nobody on record owns yet, with the board's rules from ``w``."""
    return {**w, "lot": LotFactory()}


def _own(user, lot, start):
    with system_access("t"):
        return Ownership.objects.get(person__user=user, lot=lot, start_date=start)


def _page(client, user, name="my_account"):
    client.force_login(user)
    return client.get(reverse(name)).content.decode()


def test_charge_from_before_the_first_owner_never_reaches_their_account(client, w, books):
    v = _vacant(w)
    old = _charge(v, 14000, ago(60), "Charge while nobody owned it")
    assert old.account_id is None
    buyer = make_member()
    community.record_ownership(
        person=_person(buyer), lot=v["lot"], start_date=ago(30), actor=w["board"]
    )
    (account,) = _accounts(v["lot"])
    # Not moved onto the new owner's account (before 0.115 it was).
    assert _entries(v["lot"], moved_from=old) == []
    assert services.balance(v["lot"].pk, account=account.pk) == 0
    assert services.amount_due(v["lot"].pk).amount_cents == 0
    assert services.balance(v["lot"].pk, account=None) == 14000  # the board still sees it
    page = _page(client, buyer)
    assert "From before your ownership" not in page
    assert "Charge while nobody owned it" not in page
    assert "$140.00" not in page
    # The board sees it as the home's "No owner on record" money.
    client.force_login(w["board"])
    board_page = client.get(reverse("lot_ledger", args=[v["lot"].pk])).content.decode()
    assert 'data-testid="no-owner-on-record"' in board_page
    assert "$140.00" in board_page
    _check(books)


def test_charge_in_a_gap_between_owners_stays_off_the_next_owners_account(client, w, books):
    community.end_ownership(
        _own(w["owner"], w["lot"], _accounts(w["lot"])[0].opened_on),
        end_date=ago(50),
        actor=w["board"],
    )
    gap = _charge(w, 9000, ago(40), "Gap charge")
    buyer = make_member()
    community.record_ownership(
        person=_person(buyer), lot=w["lot"], start_date=ago(20), actor=w["board"]
    )
    _seller, buyer_account = _accounts(w["lot"])
    assert _entries(w["lot"], moved_from=gap) == []
    assert services.balance(w["lot"].pk, account=buyer_account.pk) == 0
    assert "Gap charge" not in _page(client, buyer)
    _check(books)


def test_charges_an_older_release_put_on_the_new_owners_account_are_moved_off(client, w, books):
    v = _vacant(w)
    buyer = make_member()
    community.record_ownership(
        person=_person(buyer), lot=v["lot"], start_date=ago(30), actor=w["board"]
    )
    (account,) = _accounts(v["lot"])
    # As the rule before 0.115 placed it: dated before the account opened.
    old = _charge(v, 14000, ago(45), "Dues from before", account_id=account.pk)
    paid = _pay(v, 14000, ago(10), "CHK-9", account_id=account.pk, apply_to=[old.pk])
    mine = _charge(v, 5000, ago(5), "My own fine")
    assert services.balance(v["lot"].pk, account=account.pk) == 5000
    assert own_era_check(0) == 1
    (copy,) = _entries(v["lot"], moved_from=old)
    assert copy.account_id is None
    # The new owner's check comes back to them as credit against their own fine.
    assert services.balance(v["lot"].pk, account=account.pk) == -9000
    assert allocation.charge_status(mine) == "paid"
    assert paid.account_id == account.pk
    assert services.balance(v["lot"].pk, account=None) == 14000
    assert "Dues from before" not in _page(client, buyer)
    # Idempotent: nothing more to move.
    assert own_era_check(0) == 0
    assert accounts.before_opening(v["lot"].pk) == []
    _check(books)


def test_late_fee_follows_its_months_dues_off_the_account(w, books):
    v = _vacant(w)
    buyer = make_member()
    community.record_ownership(
        person=_person(buyer), lot=v["lot"], start_date=ago(30), actor=w["board"]
    )
    (account,) = _accounts(v["lot"])
    with system_access("t"):
        dues = LedgerEntry.objects.create(
            lot=v["lot"],
            account_id=account.pk,
            kind="assessment",
            period="2026-10",
            amount_cents=14000,
            posted_on=ago(40),
            description="October dues",
        )
        fee = LedgerEntry.objects.create(
            lot=v["lot"],
            account_id=account.pk,
            kind="late_fee",
            period="2026-10",
            amount_cents=2500,
            posted_on=ago(20),
            description="Late fee",
        )
    services.detach_before_ownership(v["lot"].pk, actor=SYSTEM)
    copies = {c.moved_from_id: c for c in _entries(v["lot"], moved_from__isnull=False)}
    assert set(copies) == {dues.pk, fee.pk}
    assert {c.account_id for c in copies.values()} == {None}
    assert services.balance(v["lot"].pk, account=account.pk) == 0
    _check(books)


def test_a_person_added_to_the_household_sees_what_the_existing_owner_sees(client, w, books):
    _charge(w, 14000, ago(60), "Fine from last spring")
    spouse = make_member()
    # Re-recording the same household with a spouse added: no sale.
    community.transfer_lot(
        w["lot"],
        new_owners=[_person(w["owner"]), _person(spouse)],
        transfer_date=ago(10),
        actor=w["board"],
    )
    (account,) = _accounts(w["lot"])  # one shared account carries on
    owner_page, spouse_page = _page(client, w["owner"]), _page(client, spouse)
    for page in (owner_page, spouse_page):
        assert "Fine from last spring" in page
        assert "From before your ownership" not in page
        assert "$140.00" in page
    assert services.balance(w["lot"].pk, account=account.pk) == 14000
    _check(books)


def test_transfer_to_family_after_the_owners_death_starts_a_new_account(client, w, books):
    _charge(w, 14000, ago(60), "Unpaid fine")
    heir = make_member()
    community.transfer_lot(
        w["lot"],
        new_owners=[_person(heir)],
        transfer_date=ago(10),
        actor=w["board"],
        contribution={"method": "exempt", "exemption": "estate", "exemption_reason": "Estate"},
    )
    estate_account, heir_account = _accounts(w["lot"])
    assert services.balance(w["lot"].pk, account=estate_account.pk) == 14000
    assert services.balance(w["lot"].pk, account=heir_account.pk) == 0
    page = _page(client, heir)
    assert "Unpaid fine" not in page
    assert "From before your ownership" not in page
    _check(books)


def _close(day):
    from ledger.books.models import PeriodClose

    first = day.replace(day=1)
    nxt = (first + datetime.timedelta(days=32)).replace(day=1)
    with system_access("t"):
        PeriodClose.objects.create(
            kind="month",
            period=f"{first:%Y-%m}",
            starts_on=first,
            ends_on=nxt - datetime.timedelta(days=1),
            how="manual",
        )


def test_a_closed_months_charge_moves_to_no_account_and_comes_back_on_a_date_fix(w, books):
    """0.117 review BUG-001 and BUG-003: the copy is dated today (the month
    is closed) yet stays on no account; recording the true owner from an
    earlier deed date brings it onto their account."""
    v = _vacant(w)
    buyer = make_member()
    community.record_ownership(
        person=_person(buyer), lot=v["lot"], start_date=ago(30), actor=w["board"]
    )
    (account,) = _accounts(v["lot"])
    old = _charge(v, 14000, ago(75), "Charge in a closed month", account_id=account.pk)
    _close(ago(75))
    assert own_era_check(0) == 1
    (copy,) = _entries(v["lot"], moved_from=old)
    assert copy.account_id is None and copy.posted_on == timezone.localdate()
    assert services.balance(v["lot"].pk, account=account.pk) == 0
    assert own_era_check(0) == 0
    # The board records a co-owner from the true, earlier deed date.
    community.record_ownership(
        person=_person(make_member()), lot=v["lot"], start_date=ago(90), actor=w["board"]
    )
    (back,) = _entries(v["lot"], moved_from=copy)
    assert back.account_id == account.pk
    assert services.balance(v["lot"].pk, account=None) == 0
    _check(books)


def test_a_payment_the_board_put_on_the_buyers_account_stays(w, books):
    """0.117 review BUG-002: a buyer's check dated before the deed, put on
    the buyer's account by hand while the seller's account covered the day,
    is never moved."""
    buyer = make_member()
    community.transfer_lot(
        w["lot"], new_owners=[_person(buyer)], transfer_date=ago(20), actor=w["board"]
    )
    _seller, buyer_account = _accounts(w["lot"])
    dues = _charge(w, 14000, ago(10), "Buyer's dues")
    check = _pay(w, 14000, ago(22), "CHK-PRE", account_id=buyer_account.pk, apply_to=[dues.pk])
    hand = _charge(w, 500, ago(25), "Settlement fee", account_id=buyer_account.pk)
    assert accounts.before_opening(w["lot"].pk) == []
    assert own_era_check(0) == 0
    assert _entries(w["lot"], moved_from=check) == _entries(w["lot"], moved_from=hand) == []
    assert allocation.charge_status(dues) == "paid"
    _check(books)


def test_the_owner_preview_of_a_home_with_no_account_shows_no_money(client, w):
    """0.117 review EXP-002: no account today, nothing is any household's."""
    v = _vacant(w)
    _charge(v, 14000, ago(60), "Charge while nobody owned it")
    assert services.owner_statement(v["lot"].pk, None).entries == []
    assert services.owner_statement(v["lot"].pk, None).balance == 0


def test_add_ownership_on_an_owned_home_asks_whether_it_is_a_sale(client, w):
    """0.117 review EXP-001: a buyer entered with Add ownership would join the
    sellers' account; the form sends a sale to Transfer to new owner."""
    from community.models import Person

    with system_access("t"):
        newcomer = Person.objects.create(display_name="Casey Example")
    client.force_login(w["board"])
    url = reverse("person_add_ownership", args=[newcomer.pk])
    data = {"lot": w["lot"].label, "ownership_type": "joint", "start_date": ago(0).isoformat()}
    response = client.post(url, data, follow=True)
    assert "For a sale, use Transfer to new owner" in response.content.decode()
    with system_access("t"):
        assert not Ownership.objects.filter(person=newcomer).exists()
    client.post(url, {**data, "joins_household": "on"})
    (account,) = _accounts(w["lot"])  # joins the household's account
    with system_access("t"):
        assert Ownership.objects.get(person=newcomer).account_id == account.pk
    # A home nobody owns needs no answer.
    v = _vacant(w)
    client.post(url, {**data, "lot": v["lot"].label})
    with system_access("t"):
        assert Ownership.objects.filter(person=newcomer, lot=v["lot"]).exists()
