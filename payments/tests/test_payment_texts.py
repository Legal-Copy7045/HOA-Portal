"""D-TEXT-CHOICES: the payment texts go beside the payment emails, only to
people who chose them; the emails are unchanged."""

import pytest
from django.core import mail
from django.utils import timezone

from comms.models import TextMessage
from community import services as community
from community.models import ContactProfile, Person
from community.tests.factories import days_ago, make_member
from core.models import FeatureSetting
from core.policy import SYSTEM
from core.scoping import system_access
from payments import autopay, sync
from payments.tests.test_autopay import _account, _enrol, _events, _post_dues
from payments.tests.test_bank_status import _processing
from payments.tests.test_stripe import _return, _start

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def texts_on(monkeypatch):
    FeatureSetting.objects.update_or_create(key="sms", defaults={"enabled": True})
    monkeypatch.setattr("comms.sms.can_send", lambda: True)


def _choose(user, **on):
    with system_access("t"):
        ContactProfile.objects.update_or_create(
            person=Person.objects.get(user=user),
            defaults={"sms_number": "+12155550123", "sms_verified_at": timezone.now(), **on},
        )


def _abouts():
    return list(TextMessage.objects.unscoped("t").values_list("about", "user_id"))


def test_a_payment_that_goes_through(client, w, django_capture_on_commit_callbacks):
    _choose(w["owner"], sms_payments=True)
    checkout = _start(client, w, "debit")
    w["fake"].pay(checkout.session_id)
    with django_capture_on_commit_callbacks(execute=True):
        _return(client, checkout)
    assert _abouts() == [("payment_received", w["owner"].pk)]
    assert [m for m in mail.outbox if "Payment received" in m.subject]


def test_nothing_without_the_payment_switch(client, w, django_capture_on_commit_callbacks):
    _choose(w["owner"], sms_opt_in=True, sms_dues=True)
    checkout = _start(client, w, "debit")
    w["fake"].pay(checkout.session_id)
    with django_capture_on_commit_callbacks(execute=True):
        _return(client, checkout)
    assert _abouts() == []


def test_a_bank_payment_that_fails(client, w, django_capture_on_commit_callbacks):
    _choose(w["owner"], sms_payments=True)
    _checkout, pi_id = _processing(client, w)
    w["fake"].settle_ach(pi_id, ok=False)
    with django_capture_on_commit_callbacks(execute=True):
        sync.poll_processing()
        sync.poll_processing()
    assert _abouts() == [("bank_failed", w["owner"].pk)]


def test_a_bank_payment_that_comes_back(client, w, django_capture_on_commit_callbacks):
    _choose(w["owner"], sms_payments=True)
    checkout = _start(client, w, "bank")
    _pi, ch_id = w["fake"].pay(checkout.session_id, bank=True)
    with django_capture_on_commit_callbacks(execute=True):
        _return(client, checkout)
        w["fake"].charges[ch_id]["status"] = "failed"
        sync.poll_recorded()
    assert ("bank_returned", w["owner"].pk) in _abouts()


def test_an_automatic_payment_that_fails(client, aw, django_capture_on_commit_callbacks):
    _choose(aw["owner"], sms_payments=True)
    _enrol(client, aw)
    _post_dues(aw)
    aw["fake"].outcomes[_events()[0].payment_method_id] = ["insufficient_funds"]
    with django_capture_on_commit_callbacks(execute=True):
        autopay.run()
    assert _abouts() == [("autopay_failed", aw["owner"].pk)]


def _review(aw, account_id):
    from types import SimpleNamespace

    return SimpleNamespace(
        pk=7,
        lot=aw["lot"],
        lot_id=aw["lot"].pk,
        account_id=account_id,
        total_cents=100,
        schedule="",
        created_at=timezone.now(),
    )


def test_an_automatic_payment_the_board_did_not_approve(client, aw, monkeypatch):
    from payments import autopay_review

    _choose(aw["owner"], sms_payments=True)
    monkeypatch.setattr(autopay_review, "what_text", lambda *a, **k: "July")
    autopay_review._email(_review(aw, _account(aw["lot"]).pk), declined_reason="Check the amount")
    assert _abouts() == [("autopay_not_made", aw["owner"].pk)]


def _sell(lot):
    buyer = make_member()
    with system_access("t"):
        person = Person.objects.get(user=buyer)
    community.transfer_lot(lot, new_owners=[person], transfer_date=days_ago(0), actor=SYSTEM)
    _choose(buyer, sms_payments=True)
    return buyer


def test_the_buyers_hear_nothing_about_the_sellers_payment(
    client, aw, monkeypatch, django_capture_on_commit_callbacks
):
    """SIR-002: after a sale, a payment on the seller's account is the payer's
    alone, by text and by email."""
    from payments import autopay_review

    monkeypatch.setattr(autopay_review, "what_text", lambda *a, **k: "July")
    _enrol(client, aw)
    old = _account(aw["lot"]).pk
    waiting = _review(aw, old)  # held for the board before the sale
    buyer = _sell(aw["lot"])
    seller = aw["owner"]
    assert autopay.payer_emails(old, seller) == {seller.email}
    assert buyer.email in autopay.payer_emails(_account(aw["lot"]).pk)
    _choose(seller, sms_payments=True)
    autopay.text_payers(old, seller, key="attempt:1:failed")
    assert _abouts() == [("autopay_failed", seller.pk)]
    mail.outbox.clear()
    with django_capture_on_commit_callbacks(execute=True):
        autopay_review._email(waiting, declined_reason="Check the amount")
    assert [a for m in mail.outbox for a in m.recipients()] == [seller.email]
    assert set(_abouts()) == {("autopay_failed", seller.pk), ("autopay_not_made", seller.pk)}


def test_a_replaced_payment_method_is_the_one_told_about(client, aw):
    """SIR-538: an approval charges the method on now, so its owner is told."""
    from payments import autopay_review
    from payments.models import AutopayEvent, AutopayEventKind

    _enrol(client, aw)
    waiting = _review(aw, _account(aw["lot"]).pk)
    other = make_member()
    with system_access("t"):
        first = AutopayEvent.objects.filter(kind=AutopayEventKind.ENROLLED).get()
        assert autopay_review._payer(waiting) == aw["owner"]
        first.pk, first.kind, first.user = None, AutopayEventKind.REPLACED, other
        first._state.adding = True
        first.save()
    assert autopay_review._payer(waiting) == other


def test_someone_removed_from_the_home_hears_nothing_of_a_declined_payment(client, aw, monkeypatch):
    """0.162 review BUG-002: they had set it up; automatic payments ended since."""
    from payments import autopay_review

    monkeypatch.setattr(autopay_review, "what_text", lambda *a, **k: "July")
    former = make_member()
    _choose(former, sms_payments=True)
    monkeypatch.setattr(autopay_review, "_payer", lambda review: former)
    mail.outbox.clear()
    autopay_review._email(_review(aw, _account(aw["lot"]).pk), declined_reason="Check the amount")
    told = {a for m in mail.outbox for a in m.recipients()}
    assert former.email not in told and _abouts() == []
