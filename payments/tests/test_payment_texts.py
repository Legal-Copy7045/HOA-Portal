"""D-TEXT-CHOICES: the payment texts go beside the payment emails, only to
people who chose them; the emails are unchanged."""

import pytest
from django.core import mail
from django.utils import timezone

from comms.models import TextMessage
from community.models import ContactProfile, Person
from core.models import FeatureSetting
from core.scoping import system_access
from payments import autopay, sync
from payments.tests.test_autopay import _enrol, _events, _post_dues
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


def test_an_automatic_payment_the_board_did_not_approve(aw):
    from types import SimpleNamespace
    from unittest import mock

    from payments import autopay_review

    _choose(aw["owner"], sms_payments=True)
    review = SimpleNamespace(
        pk=7, lot=aw["lot"], lot_id=aw["lot"].pk, account_id=None, total_cents=100, schedule=""
    )
    with mock.patch.object(autopay_review, "what_text", return_value="July"):
        autopay_review._email(review, declined_reason="Check the amount")
    assert _abouts() == [("autopay_not_made", aw["owner"].pk)]
