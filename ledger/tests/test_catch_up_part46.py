"""Catch-up part 46 (#708): a reversed month charged again, and what a year's figures rest on."""

from __future__ import annotations

import datetime

import pytest
from django.core.exceptions import PermissionDenied
from django.urls import reverse
from django.utils import timezone

from community import services as community
from community.models import CommunityProfile, Role
from community.tests.factories import LotFactory, PersonFactory, make_member, owned_lot
from core.policy import SYSTEM
from core.scoping import system_access
from ledger import disbursements, dues, services, writeoffs
from ledger.books import close, funds, periods
from ledger.books.models import Fund
from ledger.models import AccountingSetup, BankConnection, Budget, EntryKind, LedgerEntry
from ledger.models_dues import RateSource
from payments import autopay

pytestmark = pytest.mark.django_db
D = datetime.date
MONTH = D(2026, 10, 1)


@pytest.fixture
def w():
    funds.ensure_default_categories()
    dues._record(
        amount_cents=4000,
        effective_month=D(2026, 1, 1),
        source=RateSource.RULE,
        citation="t",
        actor=SYSTEM,
    )
    board = make_member(board=True)
    home = owned_lot(street_address="1 Alpha Way")
    owned_lot(street_address="2 Bravo Way")
    return {"board": board, "home": home}


def _post() -> int:
    return services.post_monthly_assessments(year=2026, month=10, actor=SYSTEM)


def _charges(lot):
    with system_access("t"):
        return list(LedgerEntry.objects.filter(lot=lot, kind="assessment").order_by("pk"))


def _reversed(w):
    _post()
    (entry,) = _charges(w["home"])
    services.reverse_entry(entry, reason="Wrong amount", actor=w["board"])
    return entry


def test_a_reversed_month_is_charged_again_only_by_hand(w, client):
    entry = _reversed(w)
    assert _post() == 0  # a reversal may be meant to stay
    client.force_login(w["board"])
    page = client.get(reverse("lot_ledger", args=[w["home"].pk])).content.decode()
    assert "Charge again ($40.00)" in page
    client.post(
        reverse("lot_ledger_action", args=[w["home"].pk, "chargeagain"]),
        {"entry": entry.pk, "cents": "4000"},
    )
    assert services.balance(w["home"].pk) == 4000
    page = client.get(reverse("lot_ledger", args=[w["home"].pk])).content.decode()
    assert "Charge again" not in page
    with pytest.raises(services.LedgerError, match="already charged"):
        services.charge_month_again(entry, actor=w["board"])


def test_it_takes_the_amount_in_effect_now_and_can_be_corrected_twice(w):
    entry = _reversed(w)
    dues._record(
        amount_cents=4500, effective_month=MONTH, source=RateSource.RULE, citation="t", actor=SYSTEM
    )
    second = services.charge_month_again(entry, actor=w["board"])
    assert (second.amount_cents, second.again, second.period) == (4500, 1, "2026-10")
    services.reverse_entry(second, reason="Again", actor=w["board"])
    assert services.charge_month_again(second, actor=w["board"]).again == 2
    assert services.balance(w["home"].pk) == 4500


def test_it_is_dated_today_and_only_at_the_amount_the_page_showed(w):
    entry = _reversed(w)
    with pytest.raises(services.LedgerError, match="has changed"):
        services.charge_month_again(entry, seen_cents=3900, actor=w["board"])
    again = services.charge_month_again(entry, seen_cents=4000, actor=w["board"])
    assert again.posted_on == max(entry.posted_on, timezone.localdate())  # nobody is late at once
    assert again.account_id == entry.account_id


def test_after_a_sale_it_goes_on_the_sellers_account(w):
    entry = _reversed(w)
    seller = entry.account_id
    community.transfer_lot(
        w["home"], new_owners=[PersonFactory()], transfer_date=D(2026, 11, 15), actor=SYSTEM
    )
    entry.refresh_from_db()
    assert services.charge_month_again(entry, actor=w["board"]).account_id == seller


def test_a_yearly_payment_leaves_out_a_reversed_month(w):
    entry = _reversed(w)
    account = entry.account_id
    assert autopay.annual_amount(w["home"].pk, account, "2026-10", "2026-10")[1] == 0
    services.charge_month_again(entry, actor=w["board"])
    assert autopay.annual_amount(w["home"].pk, account, "2026-10", "2026-10")[1] == 4000


def test_owners_and_a_board_members_own_home_are_refused(w):
    entry = _reversed(w)
    for actor in (make_member(lots=[w["home"]]), make_member(board=True, lots=[w["home"]])):
        with pytest.raises((PermissionDenied, services.LedgerError)):
            services.charge_month_again(entry, actor=actor)
    assert len(_charges(w["home"])) == 1
    assert services.charge_month_again(entry, actor=make_member(roles=[Role.MANAGER]))


def test_a_reversed_month_is_not_listed_as_still_to_come(w):
    _reversed(w)
    coming = services.upcoming_charges(0, lot_id=w["home"].pk, months=2, on=MONTH)
    assert MONTH not in {c.due_on for c in coming}


def test_a_home_with_no_owner_never_holds_up_the_month(w):
    LotFactory(street_address="3 Empty Way")
    setup = AccountingSetup.get()
    setup.opening_cash_on, setup.opening_cash_cents = D(2026, 9, 30), 0
    setup.save()
    bank = BankConnection.objects.create(
        provider="file", display_name="Operating", created_by=w["board"]
    )
    funds.save_account(
        bank, fund=Fund.OPERATING, is_primary=True, opening_balance_cents=0, actor=SYSTEM
    )

    def check():
        return next(c for c in close.evaluate_month("2026-10").checks if c.key == "assessments")

    (item,) = check().open_items
    assert "2 home(s)" in item.title + item.detail
    _post()
    assert not check().open_items


def test_a_written_off_charge_is_not_paid_in_the_years_credit(w):
    _post()
    (charge,) = _charges(w["home"])
    proposal = writeoffs.propose(
        lot=w["home"],
        charge_ids=[charge.pk],
        reason="bankruptcy",
        citation="Collection policy §6",
        lien="none",
        actor=w["board"],
    )
    writeoffs.approve(proposal, actor=make_member(board=True))
    with system_access("t"):
        assert not disbursements.assessments_paid(2026)
    writeoffs.recover(proposal, amount_cents=1500, reference="77", actor=w["board"])
    with system_access("t"):  # what the owner paid after all counts
        assert [cents for _a, cents in disbursements.assessments_paid(2026)] == [1500]


def test_a_recovery_counts_on_a_charge_a_late_sale_moved(w):
    _post()
    (charge,) = _charges(w["home"])
    proposal = writeoffs.propose(
        lot=w["home"],
        charge_ids=[charge.pk],
        reason="bankruptcy",
        citation="Collection policy §6",
        lien="none",
        actor=w["board"],
    )
    writeoffs.approve(proposal, actor=make_member(board=True))
    writeoffs.recover(proposal, amount_cents=1500, reference="77", actor=w["board"])
    community.transfer_lot(
        w["home"], new_owners=[PersonFactory()], transfer_date=D(2026, 9, 20), actor=SYSTEM
    )
    copy = _charges(w["home"])[-1]
    assert copy.moved_from_id == charge.pk
    with system_access("t"):
        assert writeoffs.recovered_on()[copy.pk] == 1500
        assert [cents for _a, cents in disbursements.assessments_paid(2026)] == [1500]


@pytest.mark.parametrize("used", ["budget", "closed month", ""])
def test_the_fiscal_year_keeps_its_start_once_it_is_used(w, used, monkeypatch):
    profile = CommunityProfile.get()
    if used == "budget":
        Budget.objects.create(fiscal_year=2026, status="adopted", adopted_on=D(2026, 1, 2))
    if used == "closed month":  # with the imported history, too
        monkeypatch.setattr(periods, "standing_closes", lambda kind="month": {"2026-09": 1})

    def save(month):
        community.update_profile(
            legal_name=profile.legal_name, fiscal_year_start_month=month, actor=w["board"]
        )

    save(profile.fiscal_year_start_month)  # the rest of the form still saves
    if used:
        with pytest.raises(community.CommunityError, match="can't change any more"):
            save(7)
    else:
        save(7)
    assert CommunityProfile.get().fiscal_year_start_month == (1 if used else 7)


def test_a_standing_charge_offers_nothing(w):
    _post()
    (entry,) = _charges(w["home"])
    assert entry.kind == EntryKind.ASSESSMENT
    assert not services.charge_again_choices(w["home"], [entry])


def test_a_charge_moved_by_a_late_sale_is_charged_again_to_the_buyer(w, client):
    _post()
    seller = _charges(w["home"])[0].account_id
    community.transfer_lot(
        w["home"], new_owners=[PersonFactory()], transfer_date=D(2026, 9, 20), actor=SYSTEM
    )
    copy = _charges(w["home"])[-1]
    assert copy.moved_from_id and copy.account_id != seller
    services.reverse_entry(copy, reason="Wrong amount", actor=w["board"])
    assert services.charge_again_choices(w["home"], _charges(w["home"])) == {copy.pk: 4000}
    again = services.charge_month_again(copy, actor=w["board"])
    assert again.account_id == copy.account_id


def test_a_sale_recorded_later_leaves_the_sellers_month_with_the_seller(w):
    entry = _reversed(w)
    seller = entry.account_id
    services.charge_month_again(entry, actor=w["board"])
    community.transfer_lot(
        w["home"], new_owners=[PersonFactory()], transfer_date=D(2026, 11, 15), actor=SYSTEM
    )
    with system_access("t"):
        standing = LedgerEntry.objects.get(
            lot=w["home"], kind="assessment", reversed_by__isnull=True
        )
    assert standing.account_id == seller


def test_a_month_before_the_portals_first_charge_is_never_charged_again(w, monkeypatch):
    from ledger import go_live

    entry = _reversed(w)
    monkeypatch.setattr(go_live, "first_charge_on", lambda: D(2026, 11, 1))
    assert services.charge_again_choices(w["home"], [entry]) == {}
    with pytest.raises(services.LedgerError):
        services.charge_month_again(entry, actor=w["board"])


def test_a_month_no_account_covers_is_never_charged_to_todays_owner(w, monkeypatch):
    """The seller left before the due day and the buyer came later."""
    from ledger import accounts

    entry = _reversed(w)
    assert entry.account_id is not None
    real = accounts.account_on
    monkeypatch.setattr(
        accounts, "account_on", lambda lot, on: None if on.month == 10 else real(lot, on)
    )
    assert real(w["home"].pk, timezone.localdate()) is not None
    assert services.charge_month_again(entry, actor=w["board"]).account_id is None
