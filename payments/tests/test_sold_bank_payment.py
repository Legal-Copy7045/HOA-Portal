"""The seller's bank payment is on its way at the sale. Fictional data only."""

import pytest
from django.core import mail
from django.utils import timezone

from community import services as community
from community.models import Account
from community.tests.factories import days_ago, make_member
from core.policy import SYSTEM
from core.scoping import system_access
from ledger import former_owners, services
from ledger.models import EntryKind
from ledger.tests.test_former_owners import _consent, _kept
from payments import sync
from payments.tests.test_bank_status import _processing
from payments.tests.test_stripe import fake, w  # noqa: F401

pytestmark = pytest.mark.django_db


def _sold(client, w):  # noqa: F811
    _checkout, pi_id = _processing(client, w)
    # The seller's own older charge: what is dated on the sale day goes with the home.
    services.post_charge(
        lot=w["lot"],
        kind=EntryKind.OTHER_CHARGE,
        amount_cents=10000,
        description="Older charge",
        posted_on=days_ago(5),
        actor=SYSTEM,
    )
    buyer = make_member()
    community.transfer_lot(
        w["lot"], new_owners=[buyer.person], transfer_date=days_ago(0), actor=SYSTEM
    )
    with system_access("t"):
        old = Account.objects.get(lot=w["lot"], closed_on__isnull=False)
        new = Account.objects.get(lot=w["lot"], closed_on__isnull=True)
    return pi_id, old, new


def test_the_payment_lands_on_the_sellers_account(client, w):  # noqa: F811
    pi_id, old, new = _sold(client, w)
    after_sale = services.balance(w["lot"].pk, account=new.pk)
    before = services.balance(w["lot"].pk, account=old.pk)
    w["fake"].settle_ach(pi_id)
    sync.poll_processing()
    assert services.balance(w["lot"].pk, account=old.pk) == before - 10000
    assert services.balance(w["lot"].pk, account=new.pk) == after_sale


def test_the_seller_is_not_asked_again_for_money_on_its_way(client, w):  # noqa: F811
    _pi, _old, _new = _sold(client, w)
    seller = w["owner"].person
    _consent(seller)
    _kept(seller)
    mail.outbox.clear()
    today = timezone.localdate()
    former_owners.email_statements(year=today.year, month=today.month)
    got = [m for m in mail.outbox if w["owner"].email in m.to]
    assert got
    assert "on its way" in got[0].body
