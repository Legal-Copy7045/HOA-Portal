"""The next yearly payment My account names is the one that will be taken (#713)."""

from __future__ import annotations

import datetime

import pytest
import time_machine
from django.urls import reverse

from community import services as community
from core.models import FeatureSetting
from core.policy import SYSTEM
from core.scoping import system_access
from ledger import services as ledger
from payments import autopay
from payments.models import StripePayment
from payments.tests.test_autopay import _account, _fresh, _setup

FIXED_DAY = datetime.date(2027, 3, 10)
pytestmark = [pytest.mark.django_db, pytest.mark.usefixtures("fixed_day")]


@pytest.fixture
def yearly(client, fixed_day, w):
    """A home that pays $40 a month by automatic payment once a year, in April."""
    for key, value in (
        ("dues.monthly_cents", 4_000),
        ("dues.due_day", 1),
        ("payments.autopay_review_cents", 1_000_000),
    ):
        community.set_rule(key=key, value=str(value), citation="Decl. 8", actor=SYSTEM)
    FeatureSetting.objects.create(key="autopay", enabled=True)
    lot = w["other_lot"]
    ledger.record_payment(  # what the home still owed
        lot=lot,
        amount_cents=ledger.balance(lot.pk),
        received_on=datetime.date(2027, 3, 9),
        reference="11",
        actor=w["board"],
    )
    _fresh(client, w["owner_b"])
    data = {"method": "us_bank_account", "schedule": "annual", "annual_month": "4"}
    assert client.post(reverse("autopay_start", args=[lot.pk]), data).status_code == 200
    setup = _setup()
    w["fake"].complete_setup(setup.session_id)
    client.get(reverse("autopay_return", args=[setup.pk]), {"session_id": setup.session_id})
    return lot


def _month(year, month):
    with time_machine.travel(datetime.datetime(year, month, 1, 16, tzinfo=datetime.UTC)):
        ledger.post_monthly_assessments(year=year, month=month, actor=SYSTEM)
        autopay.run()


def _taken(lot):
    with system_access("test"):
        return [p.base_cents for p in StripePayment.objects.filter(lot=lot).order_by("id")]


def test_the_next_yearly_payment_shown_is_the_one_taken(yearly):
    _month(2027, 4)
    assert _taken(yearly) == [48_000]
    shown = []
    # Whatever is left of this year's credit, the months until April use it up.
    for month in range(5, 10):
        _month(2027, month)
        with time_machine.travel(datetime.datetime(2027, month, 15, 16, tzinfo=datetime.UTC)):
            shown.append(autopay.next_charge(_account(yearly))[:2])
            assert "$480.00" in autopay.status_line(yearly.pk)["text"]
    assert set(shown) == {(datetime.date(2028, 4, 1), 48_000)}
    for year, month in [(2027, 10), (2027, 11), (2027, 12), (2028, 1), (2028, 2), (2028, 3)]:
        _month(year, month)
    _month(2028, 4)
    assert _taken(yearly) == [48_000, 48_000]


def test_credit_the_months_before_do_not_use_still_comes_off(yearly):
    """$100 more than the year needs: next April takes $380."""
    _month(2027, 4)
    with time_machine.travel(datetime.datetime(2027, 9, 15, 16, tzinfo=datetime.UTC)):
        ledger.record_payment(
            lot=yearly,
            amount_cents=10_000,
            received_on=datetime.date(2027, 9, 15),
            reference="12",
            actor=SYSTEM,
        )
        for month in range(5, 10):
            ledger.post_monthly_assessments(year=2027, month=month, actor=SYSTEM)
        assert autopay.next_charge(_account(yearly))[1] == 38_000


def test_months_before_the_portals_first_charge_use_no_credit(yearly):
    """First charge in June, yearly payment in April: June to March use this home's credit."""
    community.set_rule(
        key="golive.first_charge_on", value="2027-06-01", citation="Resolution 1", actor=SYSTEM
    )
    april = "2028-04"
    with system_access("test"):
        assert autopay._months_before(_account(yearly), april) == 10 * 4_000
