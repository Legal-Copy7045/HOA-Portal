"""Fixes from the 0.76.0 security review of the saved bank
(`regression/reviews/saved-bank.md`, SB-1 to SB-5). A fake stands in for
api.stripe.com; fictional data, no real key."""

import datetime

import pytest
from django.core import mail
from django.urls import reverse
from django.utils import timezone

from core.scoping import system_access
from payments import checkout as flow
from payments import saved_bank, stripe_api, sync
from payments.models import CheckoutState, PendingCheckout, SavedBankKind
from payments.tests.test_saved_bank import (
    _account,
    _audit,
    _events,
    _intent_posts,
    _pay_from_saved,
    _save,
    _start,
)
from payments.tests.test_stripe import _refresh, _return, fake, w  # noqa: F401

pytestmark = pytest.mark.django_db


def _latest():
    with system_access("t"):
        return PendingCheckout.objects.latest("id")


def test_pressing_pay_twice_debits_the_bank_once(client, w):  # noqa: F811
    """SB-1."""
    _save(client, w)
    event = _events()[0]
    w["fake"].outcomes[event.payment_method_id] = ["processing", "processing"]
    assert _pay_from_saved(client, w, w["c2"]).status_code == 302
    second = _pay_from_saved(client, w, w["c2"])
    assert second.status_code == 200
    assert "already on its way" in second.content.decode()
    assert len(_intent_posts(w["fake"])) == 1
    with pytest.raises(saved_bank.SavedBankError):
        saved_bank.start(w["owner"], w["lot"], charge_ids=[w["c2"].pk])


def test_the_confirm_step_stops_a_second_press(client, w):  # noqa: F811
    """SB-1: the confirm form disables its button once pressed."""
    _save(client, w)
    response = _pay_from_saved(client, w, w["c2"], confirm=False)
    assert 'data-busy="Sending' in response.content.decode()


def test_saving_needs_no_bank_already_saved_and_waits_out_a_recovery_lock(
    client,
    w,  # noqa: F811
    monkeypatch,
):
    """SB-2: a hand-made "save" never replaces another payer's saved bank,
    and saving is a payment-method change under the D58 lock."""
    from accounts import recovery

    _save(client, w)
    with pytest.raises(flow.PaymentError, match="was saved for this home"):
        flow.start(w["owner"], w["lot"], method="bank", charge_ids=[w["c2"].pk], save_bank=True)
    client.post(reverse("saved_bank_remove", args=[w["lot"].pk]))
    until = timezone.now() + datetime.timedelta(hours=24)
    monkeypatch.setattr(recovery, "locked_until", lambda user: until)
    with pytest.raises(flow.PaymentError):
        flow.start(w["owner"], w["lot"], method="bank", charge_ids=[w["c2"].pk], save_bank=True)
    # Without the tick, paying still works under the lock (as before).
    flow.start(w["owner"], w["lot"], method="bank", charge_ids=[w["c2"].pk])


def test_an_unanswered_debit_is_not_sent_again_after_remove(client, w):  # noqa: F811
    """SB-3."""
    _save(client, w)
    w["fake"].drop_responses = stripe_api.POST_ATTEMPTS
    _pay_from_saved(client, w, w["c2"])
    checkout = _latest()
    assert checkout.state == CheckoutState.OPEN and not checkout.payment_intent_id
    posts = len(_intent_posts(w["fake"]))
    client.post(reverse("saved_bank_remove", args=[w["lot"].pk]))
    saved_bank.poll()
    assert len(_intent_posts(w["fake"])) == posts  # never sent again
    assert _refresh(checkout).state == CheckoutState.UNREACHABLE
    assert _audit("payments.unreachable")


def test_a_bank_not_kept_is_detached_from_the_customer(
    client,
    w,  # noqa: F811
    django_capture_on_commit_callbacks,
):
    """SB-4: a "save" payment whose mandate does not match keeps nothing
    here and leaves nothing on the customer at Stripe."""
    checkout = _start(client, w)
    pi_id, _ = w["fake"].pay(checkout.session_id, bank=True, status="processing")
    _return(client, checkout)
    (mandate,) = w["fake"].mandates.values()
    mandate.update({"type": "single_use"})
    (pm_id,) = list(w["fake"].payment_methods)
    w["fake"].settle_ach(pi_id)
    with django_capture_on_commit_callbacks(execute=True):
        sync.poll_processing()
    assert _refresh(checkout).state == CheckoutState.PAID and _events() == []
    assert w["fake"].payment_methods[pm_id]["customer"] is None


def test_a_bank_kept_is_never_detached_by_the_not_kept_path(client, w):  # noqa: F811
    """SB-4: the account's current saved bank is left alone."""
    _save(client, w)
    event = _events()[0]
    checkout = _latest()
    saved_bank.discard_unkept(
        checkout, {"payment_method": event.payment_method_id, "customer": event.customer_id}
    )
    assert w["fake"].payment_methods[event.payment_method_id]["customer"] == event.customer_id


@pytest.mark.parametrize(
    "failure",
    [
        (403, {"error": {"type": "invalid_request_error", "code": "secret_key_required"}}),
        (400, {"error": {"type": "idempotency_error", "code": "idempotency_error"}}),
    ],
)
def test_a_stripe_refusal_that_is_not_the_bank_keeps_the_bank(client, w, failure):  # noqa: F811
    """SB-5: the key's rights or a reused key are not a bank failure: the
    bank stays saved, the payer is not told it failed, the board checks."""
    _save(client, w)
    mail.outbox = []
    w["fake"].fail_next = failure
    _pay_from_saved(client, w, w["c2"])
    checkout = _latest()
    assert checkout.state == CheckoutState.UNREACHABLE
    assert saved_bank.current(_account(w["lot"]).pk).kind == SavedBankKind.SAVED
    assert not _audit("payments.saved_bank_unusable")
    assert not [m for m in mail.outbox if w["owner"].email in m.to]


def test_the_debit_description_is_fixed_for_the_checkout(client, w):  # noqa: F811
    """SB-5: a resend with the same key sends the same parameters, whatever
    the home's label does meanwhile."""
    _save(client, w)
    event = _events()[0]
    w["fake"].outcomes[event.payment_method_id] = ["processing"]
    _pay_from_saved(client, w, w["c2"])
    checkout = _latest()
    (post,) = _intent_posts(w["fake"])
    assert post["body"]["description"] == f"HOA payment #{checkout.pk} (saved bank)"
    assert w["lot"].label not in post["body"]["description"]
