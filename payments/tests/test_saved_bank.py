"""Pay from a saved bank (D-SAVED-BANK). A fake stands in for
api.stripe.com: nothing here reaches the network, and no key is real."""

import datetime

import pytest
from django.core import mail
from django.core.exceptions import PermissionDenied
from django.urls import reverse
from django.utils import timezone

from audit.models import AuditEvent
from community import services as community
from community.models import Account
from community.tests.factories import days_ago, make_member
from core.append_only import AppendOnlyError
from core.policy import SYSTEM
from core.scoping import system_access
from ledger import services as ledger
from payments import hub, saved_bank, stripe_api, sync
from payments.models import (
    CheckoutState,
    PendingCheckout,
    SavedBankEvent,
    SavedBankKind,
    StripeCustomer,
)
from payments.tests.test_stripe import _contact, _refresh, _return

pytestmark = pytest.mark.django_db


def _start(client, w, *, save=True, user=None, lot=None, charges=None):
    user = user or w["owner"]
    lot = lot or w["lot"]
    client.force_login(user)
    data = {"method": "bank", "charge": [str(c.pk) for c in (charges or [w["c1"]])]}
    if save:
        data["save_bank"] = "1"
    response = client.post(reverse("pay_checkout", args=[lot.pk]), data)
    assert response.status_code == 200, response.content[:300]
    with system_access("t"):
        return PendingCheckout.objects.latest("id")


def _save(client, w, **kwargs):
    """A first bank payment with "Save this bank" ticked, paid and recorded."""
    checkout = _start(client, w, **kwargs)
    w["fake"].pay(checkout.session_id, bank=True, bank_name="CHASE")
    _return(client, checkout)
    assert _refresh(checkout).state == CheckoutState.PAID
    return checkout


def _events(kind=None):
    with system_access("t"):
        qs = SavedBankEvent.objects.all()
        return list(qs.filter(kind=kind) if kind else qs)


def _account(lot):
    with system_access("t"):
        return Account.objects.get(lot=lot, closed_on__isnull=True)


def _audit(name):
    with system_access("t"):
        return list(AuditEvent.objects.filter(action=name))


def _pay_from_saved(client, w, charge, *, user=None, lot=None, confirm=True):
    client.force_login(user or w["owner"])
    data = {"charge": [str(charge.pk)]}
    if confirm:
        data.update(confirm="1", authorize="1")
    return client.post(reverse("pay_saved_bank", args=[(lot or w["lot"]).pk]), data)


def _intent_posts(fake):
    return [c for c in fake.posts() if c["path"] == "/v1/payment_intents"]


# --- Saving -------------------------------------------------------------------------------


def test_nothing_is_saved_without_the_tick(client, w):
    checkout = _start(client, w, save=False)
    body = w["fake"].sessions[checkout.session_id]["_body"]
    assert "customer" not in body
    assert "setup_future_usage" not in body["payment_intent_data"]
    w["fake"].pay(checkout.session_id, bank=True)
    _return(client, checkout)
    assert _refresh(checkout).state == CheckoutState.PAID
    assert _events() == []
    with system_access("t"):
        assert not StripeCustomer.objects.exists()


def test_the_tick_saves_only_on_bank_sessions(client, w):
    client.force_login(w["owner"])
    client.post(
        reverse("pay_checkout", args=[w["lot"].pk]),
        {"method": "credit", "charge": [str(w["c1"].pk)], "save_bank": "1"},
    )
    with system_access("t"):
        checkout = PendingCheckout.objects.latest("id")
    assert checkout.save_bank is False
    assert "customer" not in w["fake"].sessions[checkout.session_id]["_body"]


def test_saving_with_the_tick_end_to_end(client, w, django_capture_on_commit_callbacks):
    checkout = _start(client, w)
    body = w["fake"].sessions[checkout.session_id]["_body"]
    assert body["customer"].startswith("cus_")
    assert body["payment_intent_data"]["setup_future_usage"] == "off_session"
    # Small-deposit verification was not chosen: automatic verification stays.
    assert body["payment_method_options"]["us_bank_account"]["verification_method"] == "automatic"
    w["fake"].pay(checkout.session_id, bank=True, bank_name="CHASE", last4="1234")
    with django_capture_on_commit_callbacks(execute=True):
        _return(client, checkout)
    (event,) = _events()
    assert event.kind == SavedBankKind.SAVED
    assert (event.bank_name, event.last4) == ("CHASE", "1234")
    assert event.payment_method_id.startswith("pm_") and event.mandate_id.startswith("mandate_")
    assert event.customer_id == body["customer"] and event.user_id == w["owner"].pk
    assert event.account_id == _account(w["lot"]).pk and event.checkout_id == checkout.pk
    (audit,) = _audit("payments.saved_bank_saved")
    assert audit.metadata["saved_bank_id"] == event.pk
    assert set(audit.metadata) == {
        "lot_id",
        "account_id",
        "checkout_id",
        "saved_bank_id",
        "replaced",
    }
    client.force_login(w["owner"])
    page = client.get(
        reverse("my_account") + f"?option=pay&home={w['lot'].pk}&all=1"
    ).content.decode()
    assert 'data-testid="pay-saved-bank"' in page and "CHASE ••1234" in page
    assert 'data-testid="save-bank"' not in page  # nothing to save while one is saved


def test_a_bank_payment_still_processing_saves_nothing_until_paid(client, w):
    checkout = _start(client, w)
    pi_id, _ = w["fake"].pay(checkout.session_id, bank=True, status="processing")
    _return(client, checkout)
    assert _events() == []
    w["fake"].settle_ach(pi_id, ok=False)
    sync.poll_processing()
    assert _refresh(checkout).state == CheckoutState.FAILED
    assert _events() == []  # a bank whose first debit failed is never saved


def test_a_bank_payment_saves_once_it_settles(client, w):
    checkout = _start(client, w)
    pi_id, _ = w["fake"].pay(checkout.session_id, bank=True, status="processing")
    _return(client, checkout)
    w["fake"].settle_ach(pi_id)
    sync.poll_processing()
    sync.poll_processing()
    assert [e.kind for e in _events()] == [SavedBankKind.SAVED]


def _tamper_pm(fake, **changes):
    (pm,) = list(fake.payment_methods.values())
    pm.update(changes)


@pytest.mark.parametrize(
    ("where", "changes", "code"),
    [
        ("pm", {"customer": "cus_someoneelse"}, "payment_method_customer"),
        ("pm", {"type": "card"}, "payment_method_type"),
        ("pm", {"livemode": True}, "livemode"),
        ("mandate", {"type": "single_use"}, "mandate"),
        ("mandate", {"status": "inactive"}, "mandate"),
        ("mandate", {"payment_method": "pm_other"}, "mandate"),
        ("mandate", {"livemode": True}, "mandate"),
        ("pi", {"customer": "cus_someoneelse"}, "customer"),
    ],
)
def test_a_saved_bank_that_does_not_match_is_not_kept(client, w, where, changes, code):
    checkout = _start(client, w)
    pi_id, _ = w["fake"].pay(checkout.session_id, bank=True, status="processing")
    _return(client, checkout)
    fake = w["fake"]
    if where == "pm":
        _tamper_pm(fake, **changes)
    elif where == "mandate":
        (mandate,) = fake.mandates.values()
        mandate.update(changes)
    else:
        fake.intents[pi_id].update(changes)
    fake.settle_ach(pi_id)
    sync.poll_processing()
    assert _refresh(checkout).state == CheckoutState.PAID  # the payment itself stands
    assert _events() == []
    (audit,) = _audit("payments.saved_bank_not_saved")
    assert audit.metadata["code"] == code


def test_the_session_must_be_for_the_accounts_customer(client, w):
    checkout = _start(client, w)
    w["fake"].pay(checkout.session_id, bank=True)
    w["fake"].sessions[checkout.session_id]["customer"] = "cus_someoneelse"
    _return(client, checkout)
    assert _refresh(checkout).state == CheckoutState.MISMATCH
    assert _events() == []


def test_a_newer_save_replaces_and_detaches_the_old(client, w, django_capture_on_commit_callbacks):
    first = _save(client, w)
    old_pm = _events()[0].payment_method_id
    # Removed first (nothing to save while one is saved), then saved again.
    client.post(reverse("saved_bank_remove", args=[w["lot"].pk]))
    with django_capture_on_commit_callbacks(execute=True):
        second = _save(client, w, charges=[w["c2"]])
    assert first.pk != second.pk
    kinds = [e.kind for e in _events()]
    assert kinds == [SavedBankKind.SAVED, SavedBankKind.REMOVED, SavedBankKind.SAVED]
    assert saved_bank.current(_account(w["lot"]).pk).payment_method_id != old_pm


# --- Paying from it -----------------------------------------------------------------------


def test_pay_from_saved_bank_confirm_then_debit(client, w, django_capture_on_commit_callbacks):
    _save(client, w)
    event = _events()[0]
    client.force_login(w["owner"])
    page = client.get(hub.option_url(w["lot"].pk, hub.PAY, all=1)).content.decode()
    assert 'data-testid="pay-saved-bank"' in page and "from CHASE ••6789" in page
    # The confirm step shows the debit authorization; nothing is sent yet.
    response = _pay_from_saved(client, w, w["c2"], confirm=False)
    assert response.status_code == 200
    text = response.content.decode()
    assert 'data-testid="saved-bank-authorization"' in text and "debit $50.00 once" in text
    pay = reverse("pay_saved_bank", args=[w["lot"].pk])
    anchor = f'action="{pay}#{hub.anchor(w["lot"].pk)}"'
    assert anchor in page and anchor in text  # a refusal opens at this home, not at the top
    assert not _intent_posts(w["fake"])
    # Confirmed but not ticked: still nothing.
    client.post(
        reverse("pay_saved_bank", args=[w["lot"].pk]),
        {"charge": [str(w["c2"].pk)], "confirm": "1"},
    )
    assert not _intent_posts(w["fake"])
    w["fake"].outcomes[event.payment_method_id] = ["processing"]
    response = _pay_from_saved(client, w, w["c2"])
    assert response.status_code == 302
    with system_access("t"):
        checkout = PendingCheckout.objects.latest("id")
    assert response["Location"] == reverse("pay_return", args=[checkout.pk])
    (post,) = _intent_posts(w["fake"])
    body = post["body"]
    assert body["payment_method"] == event.payment_method_id
    assert body["customer"] == event.customer_id and body["mandate"] == event.mandate_id
    assert body["amount"] == "5000" and body["payment_method_types"] == ["us_bank_account"]
    assert post["headers"]["Idempotency-Key"] == saved_bank.idempotency_key(checkout)
    assert checkout.saved_bank_id == event.pk and checkout.method == "bank"
    assert checkout.state == CheckoutState.PROCESSING and checkout.session_id is None
    # No Stripe page: no new Checkout Session for this payment.
    assert len([c for c in w["fake"].posts() if c["path"] == "/v1/checkout/sessions"]) == 1
    page = client.get(response["Location"]).content.decode()
    assert f"bank payment for {w['lot'].label} is processing" in page
    assert ledger.balance(w["lot"].pk) == 5_000
    pi = w["fake"].intents[checkout.payment_intent_id]
    w["fake"].settle_ach(pi["id"])
    sync.poll_processing()
    assert _refresh(checkout).state == CheckoutState.PAID
    assert ledger.balance(w["lot"].pk) == 0
    assert _audit("payments.saved_bank_debit_started")
    assert len(_audit("payments.recorded")) == 2


def test_the_amount_is_the_pay_online_quote(client, w):
    _save(client, w)
    client.force_login(w["owner"])
    response = client.post(
        reverse("pay_saved_bank", args=[w["lot"].pk]),
        {"amount": "999999.00", "confirm": "1", "authorize": "1"},
    )
    assert response.status_code == 200
    assert not _intent_posts(w["fake"])
    assert b"You can pay" in response.content or b"up to" in response.content


def test_an_immediate_decline_makes_it_unusable_and_tells_the_payer(
    client, w, django_capture_on_commit_callbacks
):
    _save(client, w)
    event = _events()[0]
    w["fake"].outcomes[event.payment_method_id] = ["decline:insufficient_funds"]
    mail.outbox.clear()
    with django_capture_on_commit_callbacks(execute=True):
        _pay_from_saved(client, w, w["c2"])
    with system_access("t"):
        checkout = PendingCheckout.objects.latest("id")
    assert checkout.state == CheckoutState.FAILED
    kinds = [e.kind for e in _events()]
    assert kinds == [SavedBankKind.SAVED, SavedBankKind.UNUSABLE]
    assert _events()[-1].code == "insufficient_funds"
    assert saved_bank.current(_account(w["lot"]).pk) is None
    assert w["fake"].payment_methods[event.payment_method_id]["customer"] is None  # detached
    (message,) = [m for m in mail.outbox if "didn't go through" in m.subject]
    assert "can no longer be used" in message.body
    page = client.get(hub.option_url(w["lot"].pk, hub.PAY)).content.decode()
    assert 'data-testid="saved-bank-failed"' in page
    assert 'data-testid="pay-saved-bank"' not in page
    # Never retried.
    saved_bank.poll()
    sync.poll_processing()
    assert len(_intent_posts(w["fake"])) == 1


def test_a_debit_failing_while_processing_makes_it_unusable(client, w):
    _save(client, w)
    event = _events()[0]
    w["fake"].outcomes[event.payment_method_id] = ["processing"]
    _pay_from_saved(client, w, w["c2"])
    with system_access("t"):
        checkout = PendingCheckout.objects.latest("id")
    w["fake"].settle_ach(checkout.payment_intent_id, ok=False, code="account_closed")
    sync.poll_processing()
    assert _refresh(checkout).state == CheckoutState.FAILED
    assert _events()[-1].kind == SavedBankKind.UNUSABLE
    assert _events()[-1].code == "account_closed"
    assert len(_intent_posts(w["fake"])) == 1


def test_a_returned_payment_makes_it_unusable(client, w):
    checkout = _save(client, w)
    charge_id = w["fake"].intents[_refresh(checkout).payment_intent_id]["latest_charge"]
    w["fake"].take_back(charge_id)
    sync.poll_recorded()
    assert [e.kind for e in _events()] == [SavedBankKind.SAVED, SavedBankKind.UNUSABLE]
    assert _events()[-1].code == "returned"


def test_a_debit_stripe_did_not_answer_is_sent_again_with_the_same_key(client, w):
    _save(client, w)
    # Stripe made the payment but every answer was lost (after its retries).
    w["fake"].drop_responses = stripe_api.POST_ATTEMPTS
    _pay_from_saved(client, w, w["c2"])
    with system_access("t"):
        checkout = PendingCheckout.objects.latest("id")
    assert checkout.state == CheckoutState.OPEN and not checkout.payment_intent_id
    saved_bank.poll()
    checkout = _refresh(checkout)
    assert checkout.state == CheckoutState.PAID
    keys = {c["headers"]["Idempotency-Key"] for c in _intent_posts(w["fake"])}
    assert keys == {saved_bank.idempotency_key(checkout)}
    assert len(w["fake"].intents) == 2  # the first payment's and this one: never twice


@pytest.mark.parametrize("field", ["payment_method", "customer", "livemode", "amount", "metadata"])
def test_a_debit_that_does_not_match_is_not_recorded(client, w, field):
    _save(client, w)
    event = _events()[0]
    w["fake"].outcomes[event.payment_method_id] = ["processing"]
    _pay_from_saved(client, w, w["c2"])
    with system_access("t"):
        checkout = PendingCheckout.objects.latest("id")
    pi = w["fake"].intents[checkout.payment_intent_id]
    pi.update(
        {
            "payment_method": {"payment_method": "pm_other"},
            "customer": {"customer": "cus_other"},
            "livemode": {"livemode": True},
            "amount": {"amount": 1},
            "metadata": {"metadata": {"pending_checkout": "0"}},
        }[field]
    )
    w["fake"].settle_ach(pi["id"])
    sync.poll_processing()
    assert _refresh(checkout).state == CheckoutState.MISMATCH
    assert ledger.balance(w["lot"].pk) == 5_000


# --- Who may see, use or remove it -------------------------------------------------------


def test_owner_b_never_sees_uses_or_removes_owner_as_saved_bank(client, w):
    _save(client, w)
    client.force_login(w["owner_b"])
    page = client.get(hub.option_url(w["other_lot"].pk, hub.PAY, all=1)).content.decode()
    assert "CHASE" not in page and 'data-testid="pay-saved-bank"' not in page
    for name in ("pay_saved_bank", "saved_bank_remove"):
        response = client.post(
            reverse(name, args=[w["lot"].pk]),
            {"charge": [str(w["c2"].pk)], "confirm": "1", "authorize": "1"},
        )
        assert response.status_code == 404, name
    # Owner B's own home has no saved bank: B cannot pay from A's.
    response = _pay_from_saved(client, w, w["c2"], user=w["owner_b"], lot=w["other_lot"])
    assert not _intent_posts(w["fake"])
    with pytest.raises(PermissionDenied):
        saved_bank.start(w["owner_b"], w["lot"], charge_ids=[w["c2"].pk])
    with pytest.raises(PermissionDenied):
        saved_bank.remove(w["owner_b"], w["lot"])
    assert [e.kind for e in _events()] == [SavedBankKind.SAVED]


def test_another_payer_sees_it_and_may_remove_it_but_never_pays_from_it(client, w):
    _save(client, w)
    authorized = _contact(w["lot"], "authorized")
    client.force_login(authorized)
    page = client.get(hub.option_url(w["lot"].pk, hub.PAY, all=1)).content.decode()
    assert "saved by another payer" in page and 'data-testid="pay-saved-bank"' not in page
    response = _pay_from_saved(client, w, w["c2"], user=authorized)
    assert response.status_code == 200 and not _intent_posts(w["fake"])
    with pytest.raises(saved_bank.SavedBankError):
        saved_bank.start(authorized, w["lot"], charge_ids=[w["c2"].pk])
    view_only = _contact(w["lot"], "view_only")
    client.force_login(view_only)
    assert client.post(reverse("saved_bank_remove", args=[w["lot"].pk])).status_code in (403, 404)
    client.force_login(authorized)
    client.post(reverse("saved_bank_remove", args=[w["lot"].pk]))
    assert _events()[-1].kind == SavedBankKind.REMOVED
    assert _events()[-1].user_id == authorized.pk


def test_remove_detaches_and_is_audited(client, w, django_capture_on_commit_callbacks):
    _save(client, w)
    event = _events()[0]
    client.force_login(w["owner"])
    with django_capture_on_commit_callbacks(execute=True):
        response = client.post(reverse("saved_bank_remove", args=[w["lot"].pk]))
    assert response.status_code == 302 and response["Location"] == hub.panel_url(w["lot"].pk)
    removed = _events()[-1]
    assert removed.kind == SavedBankKind.REMOVED and removed.code == "owner"
    assert w["fake"].payment_methods[event.payment_method_id]["customer"] is None
    (audit,) = _audit("payments.saved_bank_removed")
    assert audit.metadata == {
        "lot_id": w["lot"].pk,
        "account_id": event.account_id,
        "saved_bank_id": event.pk,
        "code": "owner",
    }
    # Gone from the page, and a second remove is refused politely.
    page = client.get(hub.option_url(w["lot"].pk, hub.PAY, all=1)).content.decode()
    assert 'data-testid="saved-bank"' not in page and 'data-testid="save-bank"' in page
    with pytest.raises(saved_bank.SavedBankError):
        saved_bank.remove(w["owner"], w["lot"])
    response = _pay_from_saved(client, w, w["c2"])
    assert response.status_code == 200 and not _intent_posts(w["fake"])


def test_a_sale_detaches_it_and_the_buyer_is_never_offered_it(
    client, w, django_capture_on_commit_callbacks
):
    _save(client, w)
    event = _events()[0]
    buyer = make_member()
    from community.models import Person

    with system_access("t"):
        buyer_person = Person.objects.get(user=buyer)
    with django_capture_on_commit_callbacks(execute=True):
        community.transfer_lot(
            w["lot"], new_owners=[buyer_person], transfer_date=days_ago(0), actor=SYSTEM
        )
    ended = _events()[-1]
    assert ended.kind == SavedBankKind.REMOVED and ended.code == "ownership_ended"
    assert ended.account_id == event.account_id
    assert w["fake"].payment_methods[event.payment_method_id]["customer"] is None
    new_account = _account(w["lot"])
    assert new_account.pk != event.account_id
    assert saved_bank.current(new_account.pk) is None
    client.force_login(buyer)
    page = client.get(hub.option_url(w["lot"].pk, hub.PAY, all=1)).content.decode()
    assert "CHASE" not in page and 'data-testid="pay-saved-bank"' not in page
    # The seller can no longer pay for the home, from any bank.
    with pytest.raises(PermissionDenied):
        saved_bank.start(w["owner"], w["lot"], amount_cents=1_000)
    # The buyer's first save makes a new customer for the new account.
    with system_access("t"):
        assert StripeCustomer.objects.filter(account=new_account).count() == 0


def test_a_sale_while_the_first_payment_was_on_its_way_saves_nothing(
    client, w, django_capture_on_commit_callbacks
):
    checkout = _start(client, w)
    pi_id, _ = w["fake"].pay(checkout.session_id, bank=True, status="processing")
    _return(client, checkout)
    buyer = community.record_person(display_name="Buyer", actor=SYSTEM)
    community.transfer_lot(w["lot"], new_owners=[buyer], transfer_date=days_ago(0), actor=SYSTEM)
    w["fake"].settle_ach(pi_id)
    with django_capture_on_commit_callbacks(execute=True):
        sync.poll_processing()
    assert _events() == []
    (audit,) = _audit("payments.saved_bank_not_saved")
    assert audit.metadata["code"] in ("account_closed", "payer_left")
    (pm,) = w["fake"].payment_methods.values()
    assert pm["customer"] is None


def test_saved_bank_records_are_append_only(client, w):
    _save(client, w)
    event = _events()[0]
    with pytest.raises(AppendOnlyError):
        event.save()
    with pytest.raises(AppendOnlyError), system_access("t"):
        SavedBankEvent.objects.filter(pk=event.pk).update(code="x")
    with pytest.raises(AppendOnlyError), system_access("t"):
        SavedBankEvent.objects.filter(pk=event.pk).delete()


def test_scoped_to_the_account_people(client, w):
    _save(client, w)
    with system_access("t"):
        assert SavedBankEvent.objects.filter(lot=w["lot"]).count() == 1
    assert SavedBankEvent.objects.for_user(w["owner"]).count() == 1
    assert SavedBankEvent.objects.for_user(w["owner_b"]).count() == 0


def test_paying_from_or_removing_it_waits_out_a_recovery_lock(client, w, monkeypatch):
    """D58: no payment-method changes for a while after an account recovery,
    as for automatic payments."""
    import datetime

    from django.utils import timezone

    from accounts import recovery

    _save(client, w)
    until = timezone.now() + datetime.timedelta(hours=24)
    monkeypatch.setattr(recovery, "locked_until", lambda user: until)
    with pytest.raises(saved_bank.SavedBankError):
        saved_bank.start(w["owner"], w["lot"], charge_ids=[w["c2"].pk])
    with pytest.raises(saved_bank.SavedBankError):
        saved_bank.remove(w["owner"], w["lot"])
    assert not _intent_posts(w["fake"])
    assert [e.kind for e in _events()] == [SavedBankKind.SAVED]


def test_no_bank_is_saved_once_a_sale_is_recorded_ahead(client, w):
    """Catch-up #462 (SIR-958): the seller's payment goes ahead; saving is not offered, and
    a page opened before the sale was recorded saves nothing."""
    from payments import saved_bank

    assert saved_bank.for_payer(w["owner"], w["lot"])["can_save"] is True
    with system_access("t"):
        account = _account(w["lot"])
        account.closed_on = timezone.localdate() + datetime.timedelta(days=20)
        account.save()
    assert saved_bank.for_payer(w["owner"], w["lot"])["can_save"] is False
    checkout = _start(client, w)
    assert checkout.save_bank is False
    assert "customer" not in w["fake"].sessions[checkout.session_id]["_body"]
