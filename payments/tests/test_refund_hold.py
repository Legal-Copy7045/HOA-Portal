"""Credit the board approved to refund online is kept for that refund (D-REFUND-HOLD): a
charge posted before it is made stays open, and the refund then takes the credit. A fake
stands in for api.stripe.com."""

import datetime

import pytest
from django.utils import timezone

from community import services as community
from community.tests.factories import make_member
from core.policy import SYSTEM
from core.scoping import system_access
from ledger import allocation, interest
from ledger import services as ledger
from ledger.models import EntryKind, LedgerEntry
from payments import autopay, refund_requests, sync
from payments.models import StripePayment
from payments.tests.test_stripe import _paid

pytestmark = pytest.mark.django_db


@pytest.fixture
def approved(client, w):
    """A $100 card payment whose $50 charge was a mistake, that $50 approved to go back."""
    for key, value in {
        "dues.monthly_cents": 20000,
        "dues.due_day": 1,
        "late_fee.cents": 2500,
        "late_fee.grace_days": 15,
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


def test_no_late_fee_or_interest_while_the_credit_covers_what_is_open(approved):
    """The owner paid all they owe: what is open only waits for the refund."""
    dues = _post_month(approved)
    ledger.record_payment(
        lot=approved["lot"],
        amount_cents=15_000,
        method="check",
        received_on=timezone.localdate(),
        reference="102",
        actor=approved["board"],
    )
    assert _open(approved) == {dues.pk: 5_000} and ledger.balance(approved["lot"].pk) == 0
    late = datetime.date(2027, 3, 20)
    lots = [c["lot"].pk for c in ledger.late_fee_candidates(year=2027, month=3, on=late)]
    assert approved["lot"].pk not in lots
    policy = interest.current_policy()
    assert interest.principal_for(approved["lot"].pk, dues.account_id, late, policy) == 0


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
