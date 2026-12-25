"""A bank payment the bank takes back after it cleared (D-BANK-TAKEN-BACK). Stripe
reports it as a dispute that is already final, while the charge stays "succeeded":
the portal reverses the payment by itself, once, and tells the payer and the board."""

import datetime
from unittest import mock

import pytest
import time_machine
from django.utils import timezone

from audit.models import AuditEvent
from core.policy import SYSTEM
from core.scoping import system_access
from ledger import allocation
from ledger import services as ledger
from ledger.models import EntryKind, LedgerEntry
from payments import refund_requests, stripe_api, sync, tasks
from payments.models import AlertKind, EventKind, PaymentAlert, StripeEvent, StripePayment
from payments.tests.test_stripe import _return, _start

pytestmark = pytest.mark.django_db


def _paid(client, w, method="bank"):
    """A payment of the $100 charge that has cleared: (payment, charge id)."""
    checkout = _start(client, w, method)
    kind = {"bank": True} if method == "bank" else {"funding": method}
    _pi, ch_id = w["fake"].pay(checkout.session_id, **kind)
    _return(client, checkout)
    with system_access("t"):
        payment = StripePayment.objects.select_related("entry", "lot", "checkout").get(
            charge_id=ch_id
        )
    assert ledger.balance(w["lot"].pk) == 5_000
    return payment, ch_id


def _alerts(kind, **filters):
    with system_access("t"):
        return list(PaymentAlert.objects.filter(kind=kind, **filters))


def _reversals(payment):
    with system_access("t"):
        return LedgerEntry.objects.filter(reverses=payment.entry).count()


@pytest.mark.parametrize(
    "reason", ["insufficient_funds", "incorrect_account_details", "debit_not_authorized"]
)
def test_the_quarter_hour_check_reverses_it_once_whatever_runs_after(client, w, reason):
    payment, ch_id = _paid(client, w)
    w["fake"].take_back(ch_id, reason=reason)
    assert w["fake"].charges[ch_id]["status"] == "succeeded"  # as at Stripe
    assert sync.poll_recent_refunds() == 1
    assert sync.poll_recent_refunds() == 0  # done with: no more calls about it
    sync.poll_recorded()
    sync.poll_recorded()
    assert ledger.balance(w["lot"].pk) == 15_000
    assert allocation.charge_status(w["c1"]) == "open"
    assert _reversals(payment) == 1
    assert len(_alerts(AlertKind.RETURNED, resolved_at=None)) == 1
    assert _alerts(AlertKind.DISPUTE) == []  # nothing the board could answer
    assert AuditEvent.objects.filter(action="payments.returned").count() == 1


def test_a_banks_question_takes_nothing_until_the_bank_decides(client, w):
    payment, ch_id = _paid(client, w)
    w["fake"].take_back(ch_id, status="warning_needs_response")
    sync.poll_recent_refunds()
    sync.poll_recorded()
    assert ledger.balance(w["lot"].pk) == 5_000 and _reversals(payment) == 0
    (alert,) = _alerts(AlertKind.DISPUTE, resolved_at=None)
    assert "Answer in the Stripe dashboard before its deadline" in alert.detail
    w["fake"].take_back(ch_id, status="lost")
    # The bank may decide after the payment's own 120 days.
    sync.poll_recorded(now=timezone.now() + datetime.timedelta(days=119))
    assert ledger.balance(w["lot"].pk) == 15_000 and _reversals(payment) == 1
    assert _alerts(AlertKind.DISPUTE, resolved_at=None) == []
    assert len(_alerts(AlertKind.RETURNED, resolved_at=None)) == 1


def test_a_question_on_an_old_payment_is_still_followed(client, w):
    payment, ch_id = _paid(client, w)
    later = timezone.now() + datetime.timedelta(days=150)
    with time_machine.travel(later, tick=False):
        w["fake"].take_back(ch_id, status="warning_needs_response")
        sync.poll_recent_refunds()
        assert len(_alerts(AlertKind.DISPUTE)) == 1
    w["fake"].take_back(ch_id, status="lost")
    sync.poll_recorded(now=later + datetime.timedelta(days=20))
    assert _reversals(payment) == 1


@pytest.mark.parametrize("status", ["won", "warning_closed", "prevented"])
def test_a_question_settled_for_the_association_changes_nothing(client, w, status):
    payment, ch_id = _paid(client, w)
    w["fake"].take_back(ch_id, status="warning_needs_response")
    sync.poll_recorded()
    w["fake"].disputes[ch_id][0]["status"] = status
    sync.poll_recorded()
    assert ledger.balance(w["lot"].pk) == 5_000 and _reversals(payment) == 0


@pytest.mark.parametrize("status", ["needs_response", "lost"])
def test_a_card_dispute_stays_the_boards_to_answer(client, w, status):
    payment, ch_id = _paid(client, w, "debit")
    w["fake"].disputes[ch_id] = [{"id": "dp_card000001", "amount": 10_000, "status": status}]
    sync.poll_recent_refunds()
    sync.poll_recorded()
    assert ledger.balance(w["lot"].pk) == 5_000 and _reversals(payment) == 0
    (alert,) = _alerts(AlertKind.DISPUTE)
    assert "The payer disputed $100.00" in alert.detail
    assert _alerts(AlertKind.RETURNED) == []


def test_a_charge_stripe_calls_failed_is_still_reversed(client, w):
    payment, ch_id = _paid(client, w)
    w["fake"].charges[ch_id]["status"] = "failed"
    sync.poll_recorded()
    assert _reversals(payment) == 1


def test_one_the_board_reversed_by_hand_is_not_reversed_again(client, w):
    payment, ch_id = _paid(client, w)
    ledger.reverse_entry(payment.entry, reason="Returned", actor=w["board"])
    w["fake"].take_back(ch_id)
    sync.poll_recorded()
    assert ledger.balance(w["lot"].pk) == 15_000 and _reversals(payment) == 1
    assert len(_alerts(AlertKind.RETURNED)) == 1


def test_the_daily_job_finds_one_on_an_old_payment_after_an_outage(client, w):
    """The quarter-hour check was down for two days, and the payment is past the daily
    check's own 120 days."""
    payment, ch_id = _paid(client, w)
    later = timezone.now() + datetime.timedelta(days=130)
    w["fake"].take_back(ch_id)
    w["fake"].disputes[ch_id][0]["created"] = int((later - datetime.timedelta(days=2)).timestamp())
    with time_machine.travel(later, tick=False):
        assert sync.poll_recent_refunds() == 0
        tasks.daily_sync(0)
    assert _reversals(payment) == 1


def test_the_daily_job_looks_again_when_stripe_did_not_answer_about_a_payment(client, w):
    """Otherwise the next one would look back only a week, and never see it."""
    payment, ch_id = _paid(client, w)
    later = timezone.now() + datetime.timedelta(days=130)
    w["fake"].take_back(ch_id)
    w["fake"].disputes[ch_id][0]["created"] = int((later - datetime.timedelta(days=2)).timestamp())
    with time_machine.travel(later, tick=False):
        with (
            mock.patch.object(
                stripe_api, "retrieve_charge", side_effect=stripe_api.StripeError(500)
            ),
            pytest.raises(stripe_api.StripeError),
        ):
            sync.poll_missed_refunds()
        assert _reversals(payment) == 0
        sync.poll_missed_refunds()
    assert _reversals(payment) == 1


def test_refunds_are_still_seen_when_disputes_cannot_be_read(client, w):
    payment, ch_id = _paid(client, w)
    w["fake"].refunds[ch_id] = [{"id": "re_tb000001", "amount": 1_000, "status": "succeeded"}]
    error = stripe_api.StripeError(500)
    with (
        mock.patch.object(stripe_api, "list_disputes", side_effect=error),
        system_access("t"),
        pytest.raises(stripe_api.StripeError),
    ):
        sync.watch_one(payment)
    assert len(_alerts(AlertKind.REFUND)) == 1
    with system_access("t"):
        assert not StripeEvent.objects.filter(kind=EventKind.RETURNED).exists()


def test_an_approved_refund_of_it_is_stopped(client, w):
    """Refunding a payment the bank took back would give the money away twice."""
    checkout = _start(client, w, "bank")
    _pi, ch_id = w["fake"].pay(checkout.session_id, bank=True)
    _return(client, checkout)
    ledger.record_payment(
        lot=w["lot"],
        amount_cents=20_000,
        received_on=timezone.localdate(),
        reference="1001",
        actor=SYSTEM,
    )
    with system_access("t"):
        payment = StripePayment.objects.select_related("entry").get(charge_id=ch_id)
    req = refund_requests.propose(
        payment, account_cents=5_000, reason="Paid too much", actor=w["board"]
    )
    with mock.patch("core.approval_rules.alone", return_value="test"):
        refund_requests.approve(req, actor=w["board"])
    assert refund_requests.status(req) == refund_requests.APPROVED
    w["fake"].take_back(ch_id)
    sync.poll_recorded()
    assert _reversals(payment) == 1
    (alert,) = _alerts(AlertKind.RETURNED)
    assert "Don't make its approved refund" in alert.detail
    (step,) = refund_requests.describe(req, w["board"])["stripe_steps"]
    assert "Don't make this refund" in step
    [item] = refund_requests.board_items(w["board"])
    assert item.title.startswith("Cancel the refund") and "Don't make" in item.detail
    assert refund_requests.remind(timezone.now() + datetime.timedelta(days=10)) == 0


def test_no_returned_check_fee_is_added_by_itself(client, w):
    """The board's fee is for a check the bank returns; an online payment gets none."""
    from community import services as community

    community.set_rule(
        key="collections.returned_check_fee_cents",
        value="3500",
        citation="Resolution (test)",
        actor=w["board"],
    )
    _payment, ch_id = _paid(client, w)
    fees = LedgerEntry.objects.unscoped("t").filter(kind=EntryKind.OTHER_CHARGE)
    before = fees.count()
    w["fake"].take_back(ch_id)
    sync.poll_recorded()
    assert fees.count() == before
    assert ledger.balance(w["lot"].pk) == 15_000


@pytest.mark.parametrize("status", ["won", "warning_closed", "prevented"])
def test_a_question_already_over_asks_nothing_of_the_board(client, w, status):
    _payment, ch_id = _paid(client, w)
    w["fake"].disputes[ch_id] = [{"id": "dp_over00001", "amount": 10_000, "status": status}]
    sync.poll_recorded()
    assert not _alerts(AlertKind.DISPUTE)


def test_part_of_a_payment_taken_back_is_the_boards_to_correct(client, w):
    payment, ch_id = _paid(client, w)
    w["fake"].disputes[ch_id] = [{"id": "dp_part00001", "amount": 4_000, "status": "lost"}]
    sync.poll_recorded()
    (alert,) = _alerts(AlertKind.DISPUTE)
    assert "correct the account" in alert.detail and _reversals(payment) == 0


def test_a_refund_of_a_payment_taken_back_says_the_payer_may_have_it_twice(client, w):
    _payment, ch_id = _paid(client, w)
    w["fake"].take_back(ch_id)
    w["fake"].refunds[ch_id] = [{"id": "re_tb000002", "amount": 1_000, "status": "succeeded"}]
    sync.poll_recorded()
    (alert,) = _alerts(AlertKind.REFUND)
    assert "twice" in alert.detail
