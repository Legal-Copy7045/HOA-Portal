"""Catch-up #399: races and edge cases of online payments, refunds, automatic
payments and the daily check against Stripe. A fake stands in for
api.stripe.com. Fictional data only."""

from __future__ import annotations

import datetime
from unittest import mock

import pytest
from django.db import DatabaseError
from django.urls import reverse
from django.utils import timezone

from community.tests.factories import make_member
from core.models import FeatureSetting
from core.scoping import system_access
from ledger import services as ledger
from payments import (
    autopay,
    bank_status,
    differences,
    refund_receipts,
    refund_requests,
    saved_bank,
    stripe_api,
    sync,
)
from payments import checkout as flow
from payments import services as fees
from payments.models import (
    AlertKind,
    AutopayEventKind,
    CheckoutState,
    EventKind,
    PaymentAlert,
    RefundStep,
    RefundStepKind,
    SavedBankKind,
    StripeEvent,
    StripePayment,
)
from payments.tests.test_autopay import _enrol, _events, _intent_posts, _post_dues
from payments.tests.test_autopay import _start as _start_autopay
from payments.tests.test_saved_bank import _account, _save
from payments.tests.test_saved_bank import _events as _bank_events
from payments.tests.test_stripe import _paid, _refresh, _start
from payments.tests.test_stripe_differences import ORPHAN, _orphan

pytestmark = [pytest.mark.django_db, pytest.mark.usefixtures("fixed_day")]


@pytest.fixture(autouse=True)
def _at_high_security_level(high_security_level):
    """The High security level's rules (D111), as in test_autopay.py."""


def _payment():
    with system_access("t"):
        return StripePayment.objects.select_related("lot", "entry", "checkout").get()


def _alerts(kind, **where):
    with system_access("t"):
        return list(PaymentAlert.objects.filter(kind=kind, **where))


# --- Checkouts ------------------------------------------------------------------------------


@pytest.mark.parametrize("stale", [CheckoutState.PROCESSING, CheckoutState.EXPIRED])
def test_an_older_answer_never_undoes_a_recorded_payment(client, w, stale):
    checkout = _paid(client, w)
    behind = _refresh(checkout)
    behind.state = CheckoutState.OPEN  # as another check read it before the payment
    flow._set_state(behind, stale)
    assert behind.state == CheckoutState.PAID
    assert _refresh(checkout).state == CheckoutState.PAID


def test_an_older_answer_never_ends_a_bank_payment_under_way(client, w):
    checkout = _start(client, w)
    behind = _refresh(checkout)  # read while the payer was still paying
    flow._set_state(_refresh(checkout), CheckoutState.PROCESSING)
    flow._set_state(behind, CheckoutState.EXPIRED)
    assert behind.state == CheckoutState.PROCESSING
    assert _refresh(checkout).state == CheckoutState.PROCESSING


def test_a_failed_answer_read_before_the_payment_changes_nothing(client, w):
    checkout = _paid(client, w)
    behind = _refresh(checkout)
    behind.state = CheckoutState.PROCESSING
    assert flow._from_payment_intent(behind, {"status": "canceled"}) == CheckoutState.PAID
    assert _refresh(checkout).state == CheckoutState.PAID


def test_a_recorded_payment_puts_its_checkout_right(client, w):
    checkout = _paid(client, w)
    with system_access("t"):
        type(checkout).objects.filter(pk=checkout.pk).update(state=CheckoutState.PROCESSING)
    behind = _refresh(checkout)
    assert flow.check(behind) == CheckoutState.PAID
    assert _refresh(checkout).state == CheckoutState.PAID


def test_cancel_after_paying_in_another_tab_shows_the_payment(client, w):
    checkout = _start(client, w)
    w["fake"].pay(checkout.session_id, funding="credit")
    page = client.get(reverse("pay_return", args=[checkout.pk]), {"cancelled": "1"}, follow=True)
    assert "Nothing was charged" not in page.content.decode()
    assert _refresh(checkout).state == CheckoutState.PAID


def test_cancel_with_nothing_paid_still_says_so(client, w):
    checkout = _start(client, w)
    page = client.get(reverse("pay_return", args=[checkout.pk]), {"cancelled": "1"}, follow=True)
    assert "Payment canceled. Nothing was charged." in page.content.decode()


def test_no_answer_is_not_nothing_charged(client, w):
    checkout = _start(client, w)
    w["fake"].pay(checkout.session_id, funding="credit")
    with mock.patch.object(
        stripe_api, "retrieve_checkout_session", side_effect=stripe_api.StripeError("network")
    ):
        page = client.get(reverse("pay_return", args=[checkout.pk]), {"cancelled": "1"})
    body = page.content.decode()
    assert "Nothing was charged" not in body and "Waiting for the payment provider" in body


def test_cancelling_a_set_up_that_was_finished_says_it_is_on(client, aw):
    setup = _start_autopay(client, aw, "card")
    aw["fake"].complete_setup(setup.session_id)
    page = client.get(reverse("autopay_return", args=[setup.pk]), {"cancelled": "1"}, follow=True)
    body = page.content.decode()
    assert "Nothing was set up" not in body and "Automatic payments are set up" in body
    assert autopay.state(_account(aw["lot"]).pk).status == autopay.ON


def test_every_bank_payment_on_its_way_counts_towards_the_balance(client, w):
    checkout = _start(client, w, method="bank")
    with system_access("t"):
        model = type(checkout)
        model.objects.filter(pk=checkout.pk).update(
            state=CheckoutState.PROCESSING, base_cents=100, total_cents=100
        )
        row = model.objects.get(pk=checkout.pk)
        for n in range(12):
            row.pk, row.session_id = None, f"cs_{n}"
            row.nonce, row.payment_intent_id = f"n{n}", f"pi_{n}"
            row.save(force_insert=True)
    rows = bank_status.processing(w["owner"], w["lot"].pk)
    assert len(rows) == 13
    assert bank_status.covers_balance(rows, 1_300)


def test_automatic_payments_from_a_bank_are_called_a_bank_account():
    assert fees._kind_and_last4("us_bank_account", "", "", "6789") == "bank account ending 6789"
    assert fees._kind_and_last4("bank", "", "", "6789") == "bank account ending 6789"


# --- Turning things off while payments are off ----------------------------------------------


def test_a_payer_can_stop_autopay_while_it_is_switched_off(client, aw):
    _enrol(client, aw, "card", funding="debit")
    FeatureSetting.objects.filter(key="autopay").update(enabled=False)
    page = client.get(reverse("my_account")).content.decode()
    assert 'data-testid="payments-ending"' in page and "Turn off automatic payments" in page
    assert client.post(reverse("autopay_cancel", args=[aw["lot"].pk])).status_code == 302
    assert autopay.state(_account(aw["lot"]).pk).status == autopay.OFF
    assert 'data-testid="payments-ending"' not in client.get(reverse("my_account")).content.decode()


def test_a_payer_can_remove_the_saved_bank_while_payments_are_off(client, w):
    _save(client, w)
    FeatureSetting.objects.filter(key="online_payments").update(enabled=False)
    page = client.get(reverse("my_account")).content.decode()
    assert "Remove saved bank" in page
    assert client.post(reverse("saved_bank_remove", args=[w["lot"].pk])).status_code == 302
    assert saved_bank.current(_account(w["lot"]).pk) is None


def test_another_homes_payments_cannot_be_stopped(client, w, aw):
    _enrol(client, aw, "card", funding="debit")
    client.force_login(w["owner_b"])
    assert client.post(reverse("autopay_cancel", args=[w["lot"].pk])).status_code == 404
    assert client.post(reverse("saved_bank_remove", args=[w["lot"].pk])).status_code == 404
    assert autopay.state(_account(w["lot"]).pk).status == autopay.ON


# --- Automatic payments ---------------------------------------------------------------------


def test_only_the_enrolment_that_was_checked_is_ended(client, aw):
    _enrol(client, aw, "card", funding="debit")
    account = _account(aw["lot"])
    checked = autopay.state(account.pk).method
    _enrol(client, aw, "card", funding="credit")  # set up again while the check ran
    assert autopay.state(account.pk).method.pk != checked.pk
    assert autopay._cancel(account, code="payer_left", only=checked) is None
    assert autopay.state(account.pk).status == autopay.ON
    assert not _events(AutopayEventKind.CANCELLED)
    now = autopay.state(account.pk).method
    assert autopay._cancel(account, code="payer_left", only=now) is not None


def _unanswered(client, aw):
    """A charge Stripe took but never answered."""
    _enrol(client, aw, "card", funding="debit")
    _post_dues(aw)
    real = stripe_api.transport

    def lost(method, url, data, headers):
        answer = real(method, url, data, headers)
        if method == "POST" and url.endswith("/v1/payment_intents"):
            raise OSError("no answer")
        return answer

    with mock.patch.object(stripe_api, "transport", lost):
        autopay.charge_due(aw["due"])
    with system_access("t"):
        return autopay.AutopayAttempt.objects.select_related("checkout", "account").get()


def _resolve(attempt):
    """As the job runs it, after the 20 hours an unanswered charge waits."""
    with system_access("t"):
        autopay._resolve_unanswered(attempt, timezone.now() + datetime.timedelta(hours=21))


def test_an_unanswered_charge_on_a_later_page_is_found(client, aw):
    attempt = _unanswered(client, aw)
    real = stripe_api.list_payment_intents
    asked = []

    def paged(params):
        asked.append(params)
        if "starting_after" not in params:
            return {"data": [{"id": "pi_newer", "metadata": {}}], "has_more": True}
        return real({k: v for k, v in params.items() if k != "starting_after"})

    before = len(_intent_posts(aw["fake"]))
    with mock.patch.object(stripe_api, "list_payment_intents", paged):
        _resolve(attempt)
    assert [p.get("starting_after") for p in asked] == [None, "pi_newer"]
    assert len(_intent_posts(aw["fake"])) == before
    assert attempt.checkout.payment_intent_id


def test_nothing_is_sent_again_on_half_a_search(client, aw):
    attempt = _unanswered(client, aw)
    before = len(_intent_posts(aw["fake"]))
    endless = {"data": [{"id": "pi_newer", "metadata": {}}], "has_more": True}
    with mock.patch.object(stripe_api, "list_payment_intents", return_value=endless) as asked:
        _resolve(attempt)
    assert asked.call_count == autopay.SEARCH_PAGES
    assert len(_intent_posts(aw["fake"])) == before


def test_a_failed_debit_locks_the_account_before_it_reads_the_bank(client, w):
    checkout = _save(client, w)
    order = []
    real_current = saved_bank.current
    from community.models import Account

    real_lock = Account.objects.select_for_update

    def lock(*a, **kw):
        order.append("lock")
        return real_lock(*a, **kw)

    def current(account_id):
        order.append("read")
        return real_current(account_id)

    with (
        mock.patch.object(Account.objects, "select_for_update", lock),
        mock.patch.object(saved_bank, "current", current),
    ):
        saved_bank.debit_failed(_refresh(checkout), "failed")
    assert order[:2] == ["lock", "read"]
    assert _bank_events(SavedBankKind.UNUSABLE)


# --- Refunds --------------------------------------------------------------------------------


@pytest.fixture
def paid(client, w):
    """The $100 fee paid by credit card with its $3 surcharge."""
    _paid(client, w)
    payment = _payment()
    assert (payment.base_cents, payment.surcharge_cents) == (10_000, 300)
    return {**w, "payment": payment, "board2": make_member(board=True)}


def _surcharge_owed(payment):
    with system_access("t"):
        return PaymentAlert.objects.create(
            kind=AlertKind.SURCHARGE_REFUND,
            key=payment.payment_intent_id,
            lot=payment.lot,
            amount_cents=payment.surcharge_cents,
        )


def _refund(paid, amount, status="succeeded", rid="re_p36_1"):
    paid["fake"].refunds[paid["payment"].charge_id] = [
        {"id": rid, "amount": amount, "status": status}
    ]


def _seen(kind=EventKind.REFUND_SEEN):
    with system_access("t"):
        return StripeEvent.objects.filter(kind=kind).count()


def _watch(paid):
    """As the 15-minute check runs it."""
    with system_access("t"):
        sync.watch_one(paid["payment"])


def test_a_refund_whose_board_item_fails_is_read_again(paid):
    _refund(paid, 5_000)
    with mock.patch.object(sync, "record_event", side_effect=DatabaseError("lost")):
        _watch(paid)
    assert _seen() == 0 and not _alerts(AlertKind.REFUND)
    _watch(paid)
    assert _seen() == 1 and len(_alerts(AlertKind.REFUND)) == 1


def test_a_dispute_whose_board_item_fails_is_read_again(paid):
    disputes = {"data": [{"id": "dp_1", "amount": 10_300}]}
    with mock.patch.object(stripe_api, "list_disputes", return_value=disputes):
        with mock.patch.object(sync, "_alert", side_effect=DatabaseError("lost")):
            _watch(paid)
        assert _seen(EventKind.DISPUTE_SEEN) == 0
        _watch(paid)
        _watch(paid)
    assert _seen(EventKind.DISPUTE_SEEN) == 1 and len(_alerts(AlertKind.DISPUTE)) == 1


def test_the_surcharge_item_waits_until_its_refund_went_through(paid):
    due = _surcharge_owed(paid["payment"])
    _refund(paid, 300, status="pending")
    _watch(paid)
    assert _alerts(AlertKind.SURCHARGE_REFUND, resolved_at__isnull=True) == [due]
    assert not _alerts(AlertKind.REFUND)
    _refund(paid, 300, status="failed")
    _watch(paid)
    assert _alerts(AlertKind.SURCHARGE_REFUND, resolved_at__isnull=True) == [due]
    _refund(paid, 300, rid="re_p36_2")
    _watch(paid)
    assert not _alerts(AlertKind.SURCHARGE_REFUND, resolved_at__isnull=True)


def test_an_old_payments_pending_surcharge_refund_is_read_until_it_ends(paid):
    _surcharge_owed(paid["payment"])
    later = timezone.now() + datetime.timedelta(days=sync.WATCH_DAYS + 30)
    _refund(paid, 300, status="pending")
    assert sync.poll_recorded(now=later) == 1
    assert _alerts(AlertKind.SURCHARGE_REFUND, resolved_at__isnull=True)
    _refund(paid, 300)
    assert sync.poll_recorded(now=later) == 1
    assert not _alerts(AlertKind.SURCHARGE_REFUND, resolved_at__isnull=True)


def test_refunds_made_after_a_pending_surcharge_refund_wait_for_it(paid):
    """Split in the order they were made, so none of the payment's part is lost."""
    _surcharge_owed(paid["payment"])
    charge = paid["payment"].charge_id
    later = {"id": "re_p36_2", "amount": 5_000, "status": "succeeded"}
    first = {"id": "re_p36_1", "amount": 300, "status": "pending"}
    paid["fake"].refunds[charge] = [later, first]  # newest first
    _watch(paid)
    assert _seen() == 0
    paid["fake"].refunds[charge] = [later, first | {"status": "succeeded"}]
    _watch(paid)
    with system_access("t"):
        parts = [(s, b) for _ev, s, b in fees.refund_portions(paid["payment"])]
    assert parts == [(300, 0), (0, 5_000)]
    assert not _alerts(AlertKind.SURCHARGE_REFUND, resolved_at__isnull=True)
    assert len(_alerts(AlertKind.REFUND)) == 1


def test_a_payment_the_service_could_not_find_is_not_called_uncharged(client, w):
    checkout = _start(client, w)
    with system_access("t"):
        type(checkout).objects.filter(pk=checkout.pk).update(state=CheckoutState.UNREACHABLE)
    page = client.get(reverse("pay_return", args=[checkout.pk]), {"cancelled": "1"}, follow=True)
    body = page.content.decode()
    assert "Nothing was charged" not in body and "could not find this payment" in body


def test_a_refund_that_would_read_as_the_surcharge_is_refused(paid):
    payment = paid["payment"]
    assert refund_requests.stripe_amount(payment, 291) == 300
    _surcharge_owed(payment)
    with pytest.raises(refund_requests.RefundRequestError, match="same as the card surcharge"):
        refund_requests.stripe_amount(payment, 291)
    assert refund_requests.stripe_amount(payment, 5_000) == 5_150


def _approved(paid):
    ledger.reverse_entry(paid["c1"], reason="Charged in error", actor=paid["board"])
    req = refund_requests.propose(
        paid["payment"], account_cents=5_000, reason="Paid twice", actor=paid["board"]
    )
    refund_requests.approve(req, actor=paid["board2"])
    return req


def test_a_refund_stored_as_failed_is_never_booked(paid):
    req = _approved(paid)
    with system_access("t"):
        event = StripeEvent.objects.create(
            payment=paid["payment"],
            kind=EventKind.REFUND_SEEN,
            stripe_id="re_late",
            amount_cents=req.stripe_cents,
        )
    locked = []
    real = refund_requests.lock

    def lock(model, key):
        real(model, key)
        locked.append(model)
        if model is StripeEvent:  # the other check stored the failure just before
            refund_receipts.note_status(paid["payment"], "re_late", "failed")

    with (
        mock.patch.object(refund_requests, "lock", lock),
        pytest.raises(refund_requests.RefundRequestError, match="did not go through"),
    ):
        refund_requests._record(req, paid["payment"], "re_late", req.stripe_cents)
    assert StripeEvent in locked and event.pk
    assert refund_requests.status(req) == "approved"


def test_no_reminder_for_a_refund_canceled_meanwhile(paid):
    req = _approved(paid)
    real = refund_requests.lock
    once = []

    def lock(model, key):
        real(model, key)
        if not once:
            once.append(1)
            refund_requests.cancel(req, note="Not needed", actor=paid["board"])

    later = timezone.now() + datetime.timedelta(days=refund_requests.REMIND_DAYS + 1)
    with mock.patch.object(refund_requests, "lock", lock):
        assert refund_requests.remind(now=later) == 0
    with system_access("t"):
        assert not RefundStep.objects.filter(kind=RefundStepKind.REMINDED).exists()


# --- The daily check against Stripe ---------------------------------------------------------


def test_a_clean_check_settles_the_earlier_days_items(w, monkeypatch):
    _orphan(w)
    assert not sync.reconcile().ok
    with system_access("t"):
        PaymentAlert.objects.create(kind=AlertKind.MISMATCH, key="m1", detail="Another problem")
    monkeypatch.setattr(sync, "PAYMENT_TYPES", ())  # the difference is gone
    assert sync.reconcile().ok
    (alert,) = _alerts(AlertKind.RECONCILIATION)
    assert alert.resolved_at and "next daily check" in alert.resolution
    assert _alerts(AlertKind.MISMATCH, resolved_at__isnull=True)


def test_the_same_difference_checked_again_that_day_opens_no_new_item(w, monkeypatch):
    _orphan(w)
    noon = timezone.localtime().replace(hour=12, minute=0, second=0, microsecond=0)
    at = [noon + datetime.timedelta(minutes=n) for n in range(4)]
    sync.reconcile(now=at[0])
    with system_access("t"):
        PaymentAlert.objects.filter(kind=AlertKind.RECONCILIATION).update(resolved_at=at[0])
    sync.reconcile(now=at[1])  # the day's job run again
    assert len(_alerts(AlertKind.RECONCILIATION)) == 1
    types = sync.PAYMENT_TYPES
    monkeypatch.setattr(sync, "PAYMENT_TYPES", ())
    sync.reconcile(now=at[2])  # gone
    monkeypatch.setattr(sync, "PAYMENT_TYPES", types)
    sync.reconcile(now=at[3])  # and back
    assert len(_alerts(AlertKind.RECONCILIATION)) == 2
    # Another difference beside it: the open item is still the one to look at.
    more = [{"code": "payout_does_not_add_up", "id": "po_another"}]
    monkeypatch.setattr(sync, "check_payouts_against_bank", lambda payouts: more)
    sync.reconcile(now=at[3] + datetime.timedelta(minutes=1))
    assert len(_alerts(AlertKind.RECONCILIATION)) == 2


def test_the_same_differences_are_emailed_again_only_on_mondays(w, monkeypatch):
    """#808: after a restore the board got the same email every day."""
    told = []
    monkeypatch.setattr(sync, "_email_board_and_sysadmins", told.append)
    _orphan(w)
    monday = timezone.localtime().replace(hour=9, minute=0, second=0, microsecond=0)
    monday += datetime.timedelta(days=7 - monday.weekday())
    for n in range(7):
        sync.reconcile(now=monday + datetime.timedelta(days=n))
    assert told == [1] and len(_alerts(AlertKind.RECONCILIATION)) == 1
    sync.reconcile(now=monday + datetime.timedelta(days=7))
    assert told == [1, 1]
    more = [{"code": "payout_does_not_add_up", "id": "po_new"}]
    monkeypatch.setattr(sync, "check_payouts_against_bank", lambda payouts: more)
    sync.reconcile(now=monday + datetime.timedelta(days=8))  # something new
    assert told == [1, 1, 2]


@pytest.mark.parametrize(
    ("cents", "matches"), [(10_000, True), (9_709, True), (9_000, False), (10_100, False)]
)
def test_a_payment_recorded_again_by_hand_is_no_difference(w, cents, matches):
    """#808: with the reference the board was given, with or without the card surcharge."""
    from payments.models import StripeBalanceTransaction

    line = StripeBalanceTransaction(payment_intent_id="pi_test_again", amount_cents=10_000)
    ledger.record_payment(
        lot=w["lot"],
        received_on=timezone.localdate(),
        amount_cents=cents,
        method="other",
        reference="pi_test_again",
        actor=w["board"],
    )
    with system_access("t"):
        assert sync._matches(line, sync._recorded_by_hand()) is matches
    assert not sync._matches(StripeBalanceTransaction(amount_cents=10_000), {"": 10_000})


def test_a_proposal_whose_difference_went_away_can_still_be_answered(client, w, monkeypatch):
    board2 = make_member(board=True)
    _orphan(w)
    sync.reconcile()
    closure = differences.propose(
        code="stripe_without_ledger",
        stripe_id=ORPHAN,
        reason="A test payment left behind.",
        actor=w["board"],
    )
    monkeypatch.setattr(sync, "PAYMENT_TYPES", ())
    sync.reconcile()
    shown = differences.page(board2)
    assert shown["open"] == [] and [d["id"] for d in shown["gone"]] == [ORPHAN]
    client.force_login(board2)
    page = client.get(reverse("online_payments")).content.decode()
    assert 'data-testid="difference-gone"' in page
    assert reverse("stripe_difference_decide", args=[closure.pk]) in page
    assert "matches</span>" in page  # it doesn't count as a difference


def test_a_second_refund_on_its_way_is_not_taken_for_the_surcharge(paid):
    """The first one settles the surcharge in the same check (#619)."""
    _surcharge_owed(paid["payment"])
    charge = paid["payment"].charge_id
    first = {"id": "re_p36_1", "amount": 300, "status": "succeeded"}
    second = {"id": "re_p36_2", "amount": 300, "status": "pending"}
    paid["fake"].refunds[charge] = [second, first]  # newest first
    _watch(paid)
    assert _seen() == 2
    assert not _alerts(AlertKind.SURCHARGE_REFUND, resolved_at__isnull=True)
