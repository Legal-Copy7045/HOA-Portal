"""A refund made by hand on an older payment while the portal was down is still found by
the daily check, however long that was. A fake stands in for api.stripe.com."""

import datetime

import pytest
import time_machine
from django.utils import timezone

from payments import sync, tasks
from payments.models import AlertKind
from payments.tests.test_bank_taken_back import _alerts, _paid

pytestmark = pytest.mark.django_db


@pytest.mark.parametrize("down", [{"hours": 3}, {"days": 3}, {"days": 20}])
def test_a_refund_on_an_old_payment_is_found_after_an_outage(client, w, down):
    _payment, ch_id = _paid(client, w)
    refunded = timezone.now() + datetime.timedelta(days=sync.WATCH_DAYS + 10)
    with time_machine.travel(refunded - datetime.timedelta(hours=1), tick=False):
        tasks.daily_sync(0)  # the last check before the outage
    w["fake"].refunds[ch_id] = [
        {
            "id": "re_test_outage1",
            "amount": 2_000,
            "status": "succeeded",
            "created": int(refunded.timestamp()),
        }
    ]
    with time_machine.travel(refunded + datetime.timedelta(**down), tick=False):
        assert sync.poll_recent_refunds() == 0
        assert not _alerts(AlertKind.REFUND)
        tasks.daily_sync(0)
        tasks.daily_sync(0)
    assert len(_alerts(AlertKind.REFUND)) == 1
