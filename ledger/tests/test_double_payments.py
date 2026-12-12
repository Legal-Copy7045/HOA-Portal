"""Possible double payments in the first 60 days after the books start
(D169): flagged when a month's payments exceed its charges by about one
monthly charge AND the owner paid both through the portal and from outside
it, or the same amount twice; shown on the reconciliation page and the
Finance overview; refund link or "Mark checked" (append-only, audited with
ids only); a My item for the treasurer; never refunded automatically; board
only. All data is fictional."""

from __future__ import annotations

import datetime
import uuid

import pytest
from django.urls import reverse
from django.utils import timezone

from audit.models import AuditEvent
from community import services as community
from community.models import Account, Office, OfficeHolding, Person, Role
from community.tests.factories import LotFactory, make_member
from core.append_only import AppendOnlyError
from core.my_items import items_for
from core.policy import SYSTEM
from core.scoping import system_access
from ledger import double_payments, services
from ledger.models import AccountingSetup, DoublePaymentCheck, EntryKind, LedgerEntry

pytestmark = pytest.mark.django_db
CITE = "Board resolution 2026-12 (test)"


@pytest.fixture
def w():
    community.set_rule(key="dues.monthly_cents", value="4500", citation=CITE, actor=SYSTEM)
    today = timezone.localdate()
    start = today.replace(day=1) - datetime.timedelta(days=1)  # books start: last month's end
    setup = AccountingSetup.get()
    setup.opening_cash_on = start
    setup.opening_cash_cents = 100000
    setup.save()
    lot_a = LotFactory(street_address="1 Alpha Way")
    lot_b = LotFactory(street_address="2 Bravo Way")
    return {
        "board": make_member(board=True),
        "board2": make_member(board=True),
        "manager": make_member(roles=[Role.MANAGER]),
        "lot_a": lot_a,
        "lot_b": lot_b,
        "owner_a": make_member(lots=[lot_a]),
        "owner_b": make_member(lots=[lot_b]),
        "day": today.replace(day=1),
    }


def _dues(lot, day):
    services.post_charge(
        lot=lot,
        kind=EntryKind.OTHER_CHARGE,
        amount_cents=4500,
        description="Monthly assessment share (test)",
        posted_on=day,
        actor=SYSTEM,
    )


def _outside(w, lot, day, cents=4500, method="bill pay"):
    return services.record_payment(
        lot=lot, amount_cents=cents, received_on=day, method=method, actor=w["board"]
    )


def _portal(lot, day, owner, cents=4500):
    """A payment Stripe confirmed (the portal), recorded as the sync does."""
    from payments.models import PendingCheckout, StripePayment

    with system_access("t"):
        entry = LedgerEntry(
            lot=lot,
            posted_on=day,
            kind=EntryKind.PAYMENT,
            amount_cents=-cents,
            description="Payment (online)",
        )
        entry.save()
        person = Person.objects.get(user=owner)
        key = uuid.uuid4().hex
        checkout = PendingCheckout.objects.create(
            nonce=key,
            lot=lot,
            person=person,
            user=owner,
            method="bank",
            base_cents=cents,
            total_cents=cents,
            expires_at=timezone.now() + datetime.timedelta(hours=1),
        )
        StripePayment.objects.create(
            checkout=checkout,
            lot=lot,
            entry=entry,
            payment_intent_id=f"pi_{key}",
            charge_id=f"ch_{key}",
            method="bank",
            base_cents=cents,
        )
    return entry


def _account(lot):
    with system_access("t"):
        return Account.objects.get(lot=lot, closed_on__isnull=True)


def test_bill_pay_and_portal_in_the_same_month_is_flagged(w):
    _dues(w["lot_a"], w["day"])
    _outside(w, w["lot_a"], w["day"])
    _portal(w["lot_a"], w["day"], w["owner_a"])
    found = double_payments.flags()
    assert len(found) == 1
    f = found[0]
    assert f.lot == w["lot_a"] and f.excess_cents == 4500 and f.credit_cents == 4500
    assert "portal" in f.reasons[0].lower()


def test_two_payments_of_the_same_amount_are_flagged(w):
    _dues(w["lot_a"], w["day"])
    _outside(w, w["lot_a"], w["day"])
    _outside(w, w["lot_a"], w["day"], method="check")
    assert [f.reasons for f in double_payments.flags()] == [["2 payments of $45.00"]]


def test_many_payments_name_each_repeated_amount(w):
    # The owner's screenshot (2026-12-12): eight portal payments, three of $40.
    _dues(w["lot_a"], w["day"])
    for cents in (4000, 4000, 1000, 1000, 1500, 1100, 4000, 2000):
        _portal(w["lot_a"], w["day"], w["owner_a"], cents=cents)
    [f] = double_payments.flags()
    assert f.reasons == ["3 payments of $40.00", "2 payments of $10.00"]
    assert f.paid_cents == 18600 and f.excess_cents == 18600 - 4500
    assert f.paid_by == "portal"
    assert [cents for _d, cents, _how in f.payment_rows][:2] == [4000, 4000]


def test_paying_an_old_balance_through_both_ways_is_not_flagged(w):
    # An owed opening balance paid partly by bill pay and partly through the
    # portal used to look like a double payment.
    services.post_charge(
        lot=w["lot_a"],
        kind=EntryKind.OTHER_CHARGE,
        amount_cents=4500,
        description="Opening balance (test)",
        posted_on=w["day"] - datetime.timedelta(days=40),
        actor=SYSTEM,
    )
    _dues(w["lot_a"], w["day"])
    _outside(w, w["lot_a"], w["day"])
    _portal(w["lot_a"], w["day"], w["owner_a"])
    assert double_payments.flags() == []
    # Paying a month more than that still flags, with the old balance named.
    _portal(w["lot_a"], w["day"], w["owner_a"])
    [f] = double_payments.flags()
    assert f.owed_before_cents == 4500 and f.excess_cents == 4500


def test_a_credit_from_before_is_not_counted_as_owed(w):
    _outside(w, w["lot_a"], w["day"] - datetime.timedelta(days=40), cents=2000)
    _dues(w["lot_a"], w["day"])
    _outside(w, w["lot_a"], w["day"])
    _portal(w["lot_a"], w["day"], w["owner_a"])
    [f] = double_payments.flags()
    assert f.owed_before_cents == 0 and f.excess_cents == 4500


def test_paying_off_an_old_balance_is_not_flagged(w):
    # An opening balance paid in two different amounts, both outside the portal.
    services.post_charge(
        lot=w["lot_a"],
        kind=EntryKind.OTHER_CHARGE,
        amount_cents=9000,
        description="Opening balance (test)",
        posted_on=w["day"] - datetime.timedelta(days=40),
        actor=SYSTEM,
    )
    _dues(w["lot_a"], w["day"])
    _outside(w, w["lot_a"], w["day"], cents=8000)
    _outside(w, w["lot_a"], w["day"], cents=5500, method="check")
    assert double_payments.flags() == []


def test_a_small_overpayment_is_not_flagged(w):
    _dues(w["lot_a"], w["day"])
    _outside(w, w["lot_a"], w["day"], cents=4500)
    _portal(w["lot_a"], w["day"], w["owner_a"], cents=1000)
    assert double_payments.flags() == []


def test_only_the_first_sixty_days_after_the_books_start(w):
    setup = AccountingSetup.get()
    setup.opening_cash_on = w["day"] - datetime.timedelta(days=200)
    setup.save()
    _dues(w["lot_a"], w["day"])
    _outside(w, w["lot_a"], w["day"])
    _portal(w["lot_a"], w["day"], w["owner_a"])
    assert double_payments.flags() == []


def test_no_books_no_check(w):
    setup = AccountingSetup.get()
    setup.opening_cash_on = None
    setup.save()
    assert double_payments.window() is None and double_payments.flags() == []


def test_page_rows_with_refund_and_mark_checked(w, client):
    _dues(w["lot_a"], w["day"])
    _outside(w, w["lot_a"], w["day"])
    _portal(w["lot_a"], w["day"], w["owner_a"])
    client.force_login(w["board"])
    html = client.get(reverse("double_payments")).content.decode()
    assert "<h1>Possible double payments</h1>" in html and "1 to look at" in html
    assert 'data-testid="double-row"' in html
    assert "Mark checked" in html
    # Amounts paid read as positive, one chip per payment, and the note's
    # label is hidden for screen readers only (it showed as a stray "Note").
    assert "-$45.00" not in html and html.count('class="chip"') == 2
    assert "$45.00 more than owed" in html
    assert 'class="sr-only" for="note-' in html
    month = f"{w['day']:%Y-%m}"
    r = client.post(
        reverse("double_payment_check", args=[_account(w["lot_a"]).pk]),
        {"month": month, "note": "Owner asked to keep it as credit"},
    )
    assert r.status_code == 302
    check = DoublePaymentCheck.objects.unscoped("t").get()
    assert check.checked_by == w["board"] and check.month == month
    assert double_payments.flags() == []
    ev = AuditEvent.objects.get(action="ledger.double_payment_checked")
    assert ev.metadata == {"account_id": _account(w["lot_a"]).pk, "month": month}
    with pytest.raises(AppendOnlyError):
        check.delete()
    # Nothing was refunded.
    assert not LedgerEntry.objects.unscoped("t").filter(kind=EntryKind.REFUND).exists()


@pytest.mark.parametrize("on", [True, False])
def test_refund_link_only_with_disbursements_on(w, client, on):
    from core import features

    _dues(w["lot_a"], w["day"])
    _outside(w, w["lot_a"], w["day"])
    _portal(w["lot_a"], w["day"], w["owner_a"])
    features.set_feature("disbursements", on, actor=w["board"])
    client.force_login(w["board"])
    refund = f"kind=refund&amp;account={_account(w['lot_a']).pk}"
    html = client.get(reverse("double_payments")).content.decode()
    assert (refund in html) is on


def test_shown_on_reconciliation_and_finance_overview(w, client):
    _dues(w["lot_a"], w["day"])
    _outside(w, w["lot_a"], w["day"])
    _portal(w["lot_a"], w["day"], w["owner_a"])
    client.force_login(w["board"])
    html = client.get(reverse("finance_overview")).content.decode()
    assert "Possible double payments (1)" in html
    html = client.get(reverse("reconcile"), follow=True).content.decode()
    assert 'data-testid="double-payments-notice"' in html


def test_my_item_for_the_treasurer(w):
    _dues(w["lot_a"], w["day"])
    _outside(w, w["lot_a"], w["day"])
    _portal(w["lot_a"], w["day"], w["owner_a"])
    # Nobody holds the office: the whole board sees it.
    assert any("Possible double payments (1)" in i.title for i in items_for(w["board"]))
    with system_access("t"):
        OfficeHolding.objects.create(
            person=Person.objects.get(user=w["board2"]),
            office=Office.TREASURER,
            start_date=w["day"] - datetime.timedelta(days=30),
        )
    assert any("Possible double payments" in i.title for i in items_for(w["board2"]))
    assert not any("Possible double payments" in i.title for i in items_for(w["board"]))
    for who in (w["owner_a"], w["manager"]):
        assert not any("double payments" in i.title.lower() for i in items_for(who))


def test_owners_and_the_manager_are_refused(w, client):
    _dues(w["lot_b"], w["day"])
    _outside(w, w["lot_b"], w["day"])
    _portal(w["lot_b"], w["day"], w["owner_b"])
    month = f"{w['day']:%Y-%m}"
    for who in (w["owner_a"], w["owner_b"], w["manager"]):
        client.force_login(who)
        assert client.get(reverse("double_payments")).status_code == 403
        r = client.post(
            reverse("double_payment_check", args=[_account(w["lot_b"]).pk]), {"month": month}
        )
        assert r.status_code in (403, 404)
    assert not DoublePaymentCheck.objects.unscoped("t").exists()


def test_own_home_is_listed_without_buttons_and_refused(w, client):
    own = LotFactory(street_address="9 Own Way")
    member = make_member(board=True, lots=[own])
    _dues(own, w["day"])
    _outside(w, own, w["day"])
    _portal(own, w["day"], member)
    client.force_login(member)
    html = client.get(reverse("double_payments")).content.decode()
    assert "Your own home" in html
    with pytest.raises(double_payments.DoublePaymentError):
        double_payments.mark_checked(_account(own).pk, f"{w['day']:%Y-%m}", actor=member)
    assert AuditEvent.objects.filter(action="policy.own_matter_refused").exists()


def test_a_month_not_flagged_cannot_be_marked(w):
    with pytest.raises(double_payments.DoublePaymentError, match="not flagged"):
        double_payments.mark_checked(_account(w["lot_a"]).pk, "2026-01", actor=w["board"])


# --- Refunds clear only the month they settle (BUG-005) --------------------------------


def _refund(lot, day, cents):
    with system_access("t"):
        entry = LedgerEntry(
            lot=lot,
            posted_on=day,
            kind=EntryKind.REFUND,
            amount_cents=cents,
            description="Refund of a double payment (test)",
        )
        entry.save()
    return entry


def _double(w, day):
    _dues(w["lot_a"], day)
    _outside(w, w["lot_a"], day)
    _portal(w["lot_a"], day, w["owner_a"])


def test_a_refund_of_the_excess_clears_the_flag(w):
    _double(w, w["day"])
    _refund(w["lot_a"], w["day"], 4500)
    assert double_payments.flags() == []


def test_a_reversed_refund_leaves_the_flag(w):
    _double(w, w["day"])
    refund = _refund(w["lot_a"], w["day"], 4500)
    services.reverse_entry(refund, reason="Entered in error (test)", actor=SYSTEM)
    assert [f.lot for f in double_payments.flags()] == [w["lot_a"]]


def test_a_smaller_refund_leaves_the_flag(w):
    _double(w, w["day"])
    _refund(w["lot_a"], w["day"], 1000)  # an unrelated small refund
    assert [f.excess_cents for f in double_payments.flags()] == [4500]


def test_one_refund_clears_one_month_only(w):
    nxt = (w["day"] + datetime.timedelta(days=32)).replace(day=1)
    _double(w, w["day"])
    _refund(w["lot_a"], w["day"], 4500)
    _double(w, nxt)  # the next month the owner pays twice again
    found = double_payments.flags()
    assert [(f.lot, f.month) for f in found] == [(w["lot_a"], f"{nxt.year:04d}-{nxt.month:02d}")]


def test_a_refund_before_the_payments_does_not_clear_them(w):
    nxt = (w["day"] + datetime.timedelta(days=32)).replace(day=1)
    # Refunds something else the month before: a credit the owner had then
    # (a refund with no credit behind it would read as money still owed).
    _outside(w, w["lot_a"], w["day"], cents=4500)
    _refund(w["lot_a"], w["day"], 4500)
    _double(w, nxt)
    assert len(double_payments.flags()) == 1
