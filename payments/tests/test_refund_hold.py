"""Credit the board approved to refund online is kept for that refund (D-REFUND-HOLD): a
charge posted before it is made stays open, and the refund then takes the credit. A fake
stands in for api.stripe.com."""

import datetime
from unittest import mock

import pytest
from django.utils import timezone

from community import services as community
from community.tests.factories import make_member
from core.policy import SYSTEM
from core.scoping import system_access
from ledger import allocation
from ledger import services as ledger
from ledger.models import EntryKind, LedgerEntry
from payments import autopay, refund_requests, sync
from payments import services as payments
from payments.models import AlertKind, PaymentAlert, StripePayment
from payments.tests.test_stripe import _paid

pytestmark = pytest.mark.django_db


@pytest.fixture
def approved(client, w):
    """A $100 card payment whose $50 charge was a mistake, that $50 approved to go back."""
    for key, value in {
        "dues.monthly_cents": 20000,
        "dues.due_day": 1,
    }.items():
        community.set_rule(key=key, value=str(value), citation="Decl. (test)", actor=w["board"])
    _paid(client, w, "debit", funding="debit")
    ledger.reverse_entry(w["c1"], reason="Charged in error", actor=w["board"])
    with system_access("t"):
        payment = StripePayment.objects.select_related("lot", "entry", "checkout").get()
    req = refund_requests.propose(
        payment, account_cents=5_000, reason="Charged in error", actor=w["board"]
    )
    refund_requests.approve(req, actor=make_member(board=True))
    return {**w, "payment": payment, "req": req}


def _post_month(w):
    ledger.post_monthly_assessments(year=2027, month=3, actor=SYSTEM)
    with system_access("t"):
        return LedgerEntry.objects.get(lot=w["lot"], kind=EntryKind.ASSESSMENT)


def _open(w) -> dict[int, int]:
    return {v.entry.pk: v.open_cents for v in allocation.charges(w["lot"].pk)}


def test_a_month_posted_before_the_refund_stays_open_and_the_refund_takes_the_credit(approved):
    dues = _post_month(approved)
    assert _open(approved) == {dues.pk: 20_000}
    assert allocation.free_credit(approved["lot"].pk, account=dues.account_id) == 0
    approved["fake"].refunds[approved["payment"].charge_id] = [
        {"id": "re_test_hold1", "amount": 5_000, "status": "succeeded"}
    ]
    sync.poll_recorded()
    assert refund_requests.status(approved["req"]) == "recorded"
    assert _open(approved) == {dues.pk: 20_000}  # the month, never a line called a refund
    assert ledger.balance(approved["lot"].pk) == 20_000


def test_a_canceled_refund_pays_the_month_at_once(approved):
    dues = _post_month(approved)
    refund_requests.cancel(approved["req"], note="Owner keeps it", actor=approved["board"])
    assert _open(approved) == {dues.pk: 15_000}


def test_one_only_asked_for_keeps_nothing(approved):
    refund_requests.cancel(approved["req"], note="Wrong amount", actor=approved["board"])
    refund_requests.propose(
        approved["payment"], account_cents=5_000, reason="Again", actor=approved["board"]
    )
    dues = _post_month(approved)
    assert _open(approved) == {dues.pk: 15_000}


def test_new_money_and_credit_beyond_the_refund_still_pay_the_month(approved):
    ledger.record_payment(
        lot=approved["lot"],
        amount_cents=3_000,
        method="check",
        received_on=timezone.localdate(),
        reference="101",
        actor=approved["board"],
    )
    dues = _post_month(approved)
    assert _open(approved) == {dues.pk: 17_000}


def test_an_automatic_payment_charges_the_whole_month(approved):
    dues = _post_month(approved)
    account = dues.account_id
    assert autopay.amount_for(approved["lot"].pk, account, "2027-03")[1] == 20_000


def _pay(w, cents: int, number: str):
    ledger.record_payment(
        lot=w["lot"],
        amount_cents=cents,
        method="check",
        received_on=timezone.localdate(),
        reference=number,
        actor=w["board"],
    )


def test_nothing_stays_open_once_the_balance_says_nothing_is_due(approved):
    """No reminder or late fee for a charge the owner was told they don't owe."""
    dues = _post_month(approved)
    _pay(approved, 14_000, "102")
    assert _open(approved) == {dues.pk: 6_000}  # $10 due, and $50 kept
    _pay(approved, 1_000, "103")
    assert _open(approved) == {} and ledger.balance(approved["lot"].pk) == 0


def test_a_bank_payment_on_its_way_is_counted_once(approved):
    dues = _post_month(approved)
    lot, account = approved["lot"].pk, dues.account_id
    assert allocation.on_the_way_to(lot, [(6_000, [])], [dues.pk], account=account) == 6_000
    assert allocation.on_the_way_to(lot, [(6_000, [])], [], account=account) == 0


def test_what_the_next_month_will_cost(approved):
    lot = approved["lot"].pk
    account = approved["payment"].entry.account_id
    assert allocation.left_of_next(lot, account, 20_000) == 20_000
    assert allocation.left_of_next(lot, account, 4_000) == 0  # the credit covers all of it


def test_a_refund_of_another_amount_ends_it(approved):
    """The board records that one by hand, then cancels the request: until then only the
    $10.00 that went back is kept (#744)."""
    approved["fake"].refunds[approved["payment"].charge_id] = [
        {"id": "re_test_other1", "amount": 1_000, "status": "succeeded"}
    ]
    sync.poll_recorded()
    dues = _post_month(approved)
    assert _open(approved) == {dues.pk: 16_000}


def test_a_refund_of_another_amount_pays_the_month_posted_before_it(approved):
    dues = _post_month(approved)
    assert _open(approved) == {dues.pk: 20_000}
    approved["fake"].refunds[approved["payment"].charge_id] = [
        {"id": "re_test_other2", "amount": 1_000, "status": "succeeded"}
    ]
    sync.poll_recorded()
    assert _open(approved) == {dues.pk: 16_000}


def test_a_check_refund_never_leaves_the_kept_credit_short(approved):
    """Another refund recorded meanwhile takes credit first; nothing goes below zero."""
    dues = _post_month(approved)
    with system_access("t"):
        LedgerEntry.objects.create(
            lot=approved["lot"],
            account_id=dues.account_id,
            posted_on=timezone.localdate(),
            kind=EntryKind.REFUND,
            amount_cents=5_000,
            description="Refund by check",
        )
    assert _open(approved) == {dues.pk: 20_000}
    assert allocation.unapplied_credit(approved["lot"].pk) == 0


def test_one_the_board_recorded_by_hand_keeps_nothing(approved):
    """It could not be recorded by itself, so the request stays open until it is canceled."""
    approved["fake"].refunds[approved["payment"].charge_id] = [
        {"id": "re_test_hand1", "amount": 5_000, "status": "succeeded"}
    ]
    refused = refund_requests.RefundRequestError("the payment moved")
    with mock.patch.object(refund_requests, "_record", side_effect=refused):
        sync.poll_recorded()
    lot = approved["lot"].pk
    account = approved["payment"].entry.account_id
    assert refund_requests.held_by_account(lot) == {account: 5_000}  # not on the account yet
    with system_access("t"):
        alert = PaymentAlert.objects.get(kind=AlertKind.REFUND)
    assert "then cancel the request" in alert.detail
    _says_do_not_repeat(approved)  # from the moment Stripe shows it
    payments.record_refund(alert, actor=approved["board"])
    assert refund_requests.status(approved["req"]) == refund_requests.APPROVED
    assert refund_requests.held_by_account(lot) == {}
    _says_do_not_repeat(approved)


def _says_do_not_repeat(w):
    """A second refund at Stripe would give the money away twice."""
    late = timezone.now() + datetime.timedelta(days=10)
    (step,) = refund_requests.describe(w["req"], w["board"])["stripe_steps"]
    assert "Don't make this refund again" in step
    assert "cancel it" in refund_requests.describe(w["req"])["status_words"]
    with mock.patch.object(timezone, "now", return_value=late):
        [item] = refund_requests.board_items(w["board"])
    assert item.title.startswith("Cancel the refund") and "Don't make it again" in item.detail
    assert refund_requests.remind(late) == 0


def test_one_made_before_it_was_approved_is_not_asked_for_again(approved):
    later = timezone.now() + datetime.timedelta(hours=1)
    approved["fake"].refunds[approved["payment"].charge_id] = [
        {"id": "re_test_early1", "amount": 5_000, "status": "succeeded"}
    ]
    refused = refund_requests.RefundRequestError("the payment moved")
    with mock.patch.object(refund_requests, "_record", side_effect=refused):
        sync.poll_recorded()
    with mock.patch.object(refund_requests, "approved_at", return_value=later):
        _says_do_not_repeat(approved)


def test_one_that_fails_at_stripe_is_still_to_be_made(approved):
    """Nothing went back: the credit stays kept, also once its item is closed."""
    refund = {"id": "re_test_fail1", "amount": 5_000, "status": "succeeded"}
    approved["fake"].refunds[approved["payment"].charge_id] = [refund]
    refused = refund_requests.RefundRequestError("the payment moved")
    with mock.patch.object(refund_requests, "_record", side_effect=refused):
        sync.poll_recorded()
    _says_do_not_repeat(approved)
    refund["status"] = "failed"
    sync.poll_recorded()
    with system_access("t"):
        PaymentAlert.objects.filter(kind=AlertKind.REFUND).update(resolved_at=timezone.now())
    account = approved["payment"].entry.account_id
    assert refund_requests.held_by_account(approved["lot"].pk) == {account: 5_000}
    assert len(refund_requests.describe(approved["req"], approved["board"])["stripe_steps"]) > 1
    assert refund_requests.remind(timezone.now() + datetime.timedelta(days=10)) == 1


def test_one_made_after_the_payment_was_reversed_has_nothing_to_record(approved):
    ledger.reverse_entry(approved["payment"].entry, reason="Bank", actor=approved["board"])
    approved["fake"].refunds[approved["payment"].charge_id] = [
        {"id": "re_test_rev1", "amount": 5_000, "status": "succeeded"}
    ]
    sync.poll_recorded()
    with system_access("t"):
        alert = PaymentAlert.objects.get(kind=AlertKind.REFUND)
    assert alert.detail.endswith("Cancel its approved refund request too.")
