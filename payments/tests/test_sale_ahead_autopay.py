"""Full review 12-28 (reviewer 1): a sale recorded ahead of its day. The previous owners'
notice says automatic payments have been stopped; they are charged on the next due day.
Fictional data only."""

import datetime

import pytest

from community import services as community
from community import transfer_flow
from community.tests.factories import PersonFactory
from payments import autopay
from payments.tests import test_autopay as ta

pytestmark = pytest.mark.django_db
EXEMPT = {"method": "exempt", "exemption": "other", "exemption_reason": "test"}


def test_the_notice_of_a_sale_dated_ahead_does_not_say_autopay_has_stopped(
    client, aw, django_capture_on_commit_callbacks
):
    lot = aw["lot"]
    ta._enrol(client, aw)
    sale_day = aw["due"] + datetime.timedelta(days=5)  # recorded today, closing after the due day
    community.transfer_lot(
        lot,
        new_owners=[PersonFactory()],
        transfer_date=sale_day,
        actor=aw["board"],
        contribution=EXEMPT,
    )
    paras = transfer_flow.notice_paragraphs(
        lot, sale_day, has_login=True, balance_cents=0, as_of=community.today()
    )
    said_stopped = any("Automatic payments for this home have been stopped" in p for p in paras)
    ta._post_dues(aw)
    with django_capture_on_commit_callbacks(execute=True):
        autopay.charge_due(aw["due"])
    charged = len(ta._intent_posts(aw["fake"]))
    print("notice says stopped:", said_stopped, "| charges sent on the due day:", charged)
    assert not (said_stopped and charged), (
        "the notice said nothing more is charged automatically, and the seller's card was charged"
    )
