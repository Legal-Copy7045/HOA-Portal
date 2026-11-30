"""Bank (ACH) payments the owner can follow (owner, 2026-11-30): processing
payments on My account and beside the one-time payment form, an email once
when a bank payment fails before clearing or is returned after, and the
processing check every 15 minutes. A fake stands in for api.stripe.com."""

import datetime
from pathlib import Path

import pytest
from django.conf import settings
from django.core import mail
from django.urls import reverse
from django.utils import timezone

from community import services as community
from community.models import Account, Person
from community.tests.factories import UserFactory, days_ago, enroll_totp
from core.policy import SYSTEM
from core.scoping import system_access
from ledger import services as ledger
from payments import autopay, sync, tasks
from payments.models import AlertKind, CheckoutState, PaymentAlert, PendingCheckout
from payments.tests.test_stripe import _refresh, _return, _start

pytestmark = pytest.mark.django_db

NOTE = 'data-testid="bank-processing"'
PAY_NOTE = 'data-testid="pay-processing-note"'


def _processing(client, w, user=None):
    checkout = _start(client, w, "bank", user=user)
    pi_id, _ = w["fake"].pay(checkout.session_id, bank=True, status="processing")
    _return(client, checkout)
    assert _refresh(checkout).state == CheckoutState.PROCESSING
    return checkout, pi_id


def _contact(lot, kind):
    user = UserFactory()
    person = community.record_person(display_name=f"{kind} person", actor=SYSTEM)
    with system_access("t"):
        Person.objects.filter(pk=person.pk).update(user=user)
        account = Account.objects.get(lot=lot, closed_on__isnull=True)
    enroll_totp(user)
    community.add_account_contact(account, person=person, kind=kind, actor=SYSTEM)
    return user


def _my_account(client, user, lot=None):
    client.force_login(user)
    query = {"option": "pay", "home": lot.pk} if lot else {}
    response = client.get(reverse("my_account"), query)
    assert response.status_code == 200
    return response.content.decode()


# --- What people see ------------------------------------------------------------------------


def test_owner_sees_the_processing_payment_and_a_note_beside_the_form(client, w):
    checkout, _ = _processing(client, w)
    page = _my_account(client, w["owner"])
    assert NOTE in page
    started = timezone.localtime(checkout.created_at)
    assert (
        f"Bank payment of <strong>$100.00</strong> processing, started {started:%b} "
        f"{started.day}." in page
    )
    assert "Banks usually take 3\u20135 business days." in page
    form = _my_account(client, w["owner"], w["lot"])
    assert PAY_NOTE in form and "already on its way" in form
    response = client.post(reverse("pay_online", args=[w["lot"].pk]), {"amount": "50.00"})
    assert response.status_code == 200 and "Choose how to pay $50.00" in response.content.decode()


def test_another_owner_never_sees_it(client, w):
    _processing(client, w)
    page = _my_account(client, w["owner_b"])
    assert NOTE not in page and "$100.00" not in page
    # A forged home in the address opens nothing of lot A.
    form = _my_account(client, w["owner_b"], w["lot"])
    assert PAY_NOTE not in form and NOTE not in form


def test_view_only_contact_sees_it_without_the_pay_note_tenant_never(client, w):
    _processing(client, w)
    viewer = _contact(w["lot"], "view_only")
    page = _my_account(client, viewer, w["lot"])
    assert NOTE in page and PAY_NOTE not in page
    tenant = _contact(w["lot"], "tenant")
    client.force_login(tenant)
    response = client.get(reverse("my_account"))
    assert response.status_code in (403, 404) or NOTE not in response.content.decode()


def test_former_owner_and_buyer_never_see_the_sellers_payment(client, w):
    _processing(client, w)
    buyer_person = community.record_person(display_name="Buyer", actor=SYSTEM)
    buyer = UserFactory()
    with system_access("t"):
        Person.objects.filter(pk=buyer_person.pk).update(user=buyer)
    enroll_totp(buyer)
    community.transfer_lot(
        w["lot"], new_owners=[buyer_person], transfer_date=days_ago(0), actor=SYSTEM
    )
    client.force_login(w["owner"])
    response = client.get(reverse("my_account"))
    assert response.status_code in (200, 403, 404)
    assert NOTE not in response.content.decode()
    page = _my_account(client, buyer, w["lot"])
    assert NOTE not in page and PAY_NOTE not in page


def test_nothing_shows_once_it_clears(client, w):
    _, pi_id = _processing(client, w)
    w["fake"].settle_ach(pi_id)
    sync.poll_processing()
    assert NOTE not in _my_account(client, w["owner"])


def test_automatic_bank_payment_processing_shows_too(client, aw):
    from payments.tests.test_autopay import _enrol, _events, _post_dues

    _enrol(client, aw, "us_bank_account")
    _post_dues(aw)
    aw["fake"].outcomes[_events()[0].payment_method_id] = ["processing"]
    autopay.run()
    page = _my_account(client, aw["owner"])
    assert "Automatic bank payment of <strong>$200.00</strong> processing" in page
    assert NOTE not in _my_account(client, aw["owner_b"])


# --- Emails -------------------------------------------------------------------------------


def _mails(word):
    return [m for m in mail.outbox if word in m.subject]


def test_failure_before_clearing_emails_the_payer_once(
    client, w, django_capture_on_commit_callbacks
):
    checkout, pi_id = _processing(client, w)
    w["fake"].settle_ach(pi_id, ok=False)
    with django_capture_on_commit_callbacks(execute=True):
        sync.poll_processing()
        sync.poll_processing()
        _return(client, checkout)
    assert _refresh(checkout).state == CheckoutState.FAILED
    (email,) = _mails("didn't go through")
    assert email.to == [w["owner"].email]
    assert "$100.00" in email.body and "nothing was taken" in email.body
    assert "https://portal.example.com/my-account/?option=pay&home=" in email.body
    assert ledger.balance(w["lot"].pk) == 15_000
    from audit.models import AuditEvent

    events = AuditEvent.objects.filter(action="payments.failed")
    assert events.count() == 1
    assert set(events.get().metadata) == {"checkout_id", "code"}  # no personal data


def test_a_failed_card_payment_sends_no_bank_email(client, w, django_capture_on_commit_callbacks):
    checkout = _start(client, w, "debit")
    with system_access("t"):
        PendingCheckout.objects.filter(pk=checkout.pk).update(state=CheckoutState.PROCESSING)
    from payments import checkout as flow

    with django_capture_on_commit_callbacks(execute=True):
        flow._from_payment_intent(_refresh(checkout), {"status": "canceled"})
    assert not _mails("didn't go through")


def test_returned_payment_emails_the_payer_once(client, w, django_capture_on_commit_callbacks):
    checkout = _start(client, w, "bank")
    _pi, ch_id = w["fake"].pay(checkout.session_id, bank=True)
    _return(client, checkout)
    w["fake"].charges[ch_id]["status"] = "failed"
    with django_capture_on_commit_callbacks(execute=True):
        sync.poll_recorded()
        sync.poll_recorded()
    (email,) = _mails("was returned")
    assert email.to == [w["owner"].email]
    assert "reversed on your account" in email.body and "$100.00" in email.body
    assert "https://portal.example.com/my-account/?option=pay&home=" in email.body
    with system_access("t"):
        assert PaymentAlert.objects.filter(kind=AlertKind.RETURNED).count() == 1


def test_an_inactive_payer_is_not_emailed(client, w, django_capture_on_commit_callbacks):
    checkout, pi_id = _processing(client, w)
    type(w["owner"]).objects.filter(pk=w["owner"].pk).update(is_active=False)
    w["fake"].settle_ach(pi_id, ok=False)
    with django_capture_on_commit_callbacks(execute=True):
        sync.poll_processing()
    assert _refresh(checkout).state == CheckoutState.FAILED
    assert not _mails("didn't go through")


def test_automatic_payment_failures_keep_their_own_email(
    client, aw, django_capture_on_commit_callbacks
):
    from payments.models import AutopayAttempt
    from payments.tests.test_autopay import _enrol, _events, _pi, _post_dues

    _enrol(client, aw, "us_bank_account")
    _post_dues(aw)
    aw["fake"].outcomes[_events()[0].payment_method_id] = ["processing"]
    autopay.run()
    with system_access("t"):
        attempt = AutopayAttempt.objects.get()
    aw["fake"].settle_ach(_pi(attempt), ok=False)
    with django_capture_on_commit_callbacks(execute=True):
        autopay.poll_attempts(timezone.now() + datetime.timedelta(hours=7))
        sync.poll_processing()
    assert _mails("automatic payment didn't go through")
    assert not _mails("bank payment didn't go through")


# --- Every 15 minutes --------------------------------------------------------------------


def test_processing_is_checked_every_fifteen_minutes(monkeypatch):
    from procrastinate.contrib.django import app

    periodic = app.periodic_registry.periodic_tasks[("payments.tasks.poll_open_checkouts", "")]
    assert periodic.cron == "*/15 * * * *"
    calls = []
    monkeypatch.setattr(sync, "poll_open_checkouts", lambda: calls.append("open") or 0)
    monkeypatch.setattr(sync, "poll_processing", lambda: calls.append("processing") or 0)
    monkeypatch.setattr(sync, "poll_recorded", lambda: calls.append("recorded") or 0)
    monkeypatch.setattr(sync, "sync_balance", lambda: None)
    monkeypatch.setattr(sync, "reconcile", lambda: None)
    tasks.poll_open_checkouts.func(0)
    assert calls == ["open", "processing"]
    calls.clear()
    tasks.daily_sync.func(0)
    assert calls == ["recorded"]  # no longer daily


def test_the_fourteen_day_item_is_made_once(client, w):
    _processing(client, w)
    later = timezone.now() + datetime.timedelta(days=15)
    for minutes in range(0, 60, 15):  # four quarter-hour runs
        sync.poll_processing(now=later + datetime.timedelta(minutes=minutes))
    with system_access("t"):
        stuck = PaymentAlert.objects.filter(key__startswith="stuck-")
        assert stuck.count() == 1
    calls = [c for c in w["fake"].calls if "/v1/payment_intents/" in c["path"]]
    assert len(calls) >= 4  # one Stripe request per run and payment


# --- Phone layout --------------------------------------------------------------------------


def test_notes_wrap_on_phones_with_44px_links():
    css = (Path(settings.BASE_DIR) / "static/css/site.css").read_text()
    assert (
        ".bank-processing .alert, .bank-processing-note { margin: .5rem 0; "
        "overflow-wrap: anywhere; }"
    ) in css
    assert (
        ".bank-processing a, .bank-processing-note a { display: inline-flex; "
        "align-items: center; min-height: 44px; }"
    ) in css
