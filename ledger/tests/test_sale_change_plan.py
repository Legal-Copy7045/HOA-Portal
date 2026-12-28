# ruff: noqa: F811
"""A payment plan or a late opening balance, and a changed sale (D-SALE-MOVED-MONEY)."""

import datetime

import pytest

from community import sale_change
from community import services as community
from community.models import Account
from community.tests.factories import PersonFactory, make_member, owned_lot
from core.scoping import system_access
from ledger import opening_import, payment_plans, services
from ledger.tests.test_late_fee_auto import on_day, rule
from ledger.tests.test_plan_kept import DUES, _month, plan  # noqa: F401

pytestmark = pytest.mark.django_db
D = datetime.date


def bals(lot):
    with system_access("t"):
        ids = list(Account.objects.filter(lot=lot).order_by("id").values_list("pk", flat=True))
    return [services.balance(lot.pk, account=a) for a in ids]


def sell(lot, on, board):
    community.transfer_lot(lot, new_owners=[PersonFactory()], transfer_date=on, actor=board)


def test_a_kept_plan_survives_a_wrong_sale_day_that_is_corrected(plan):
    """Sale of March 20 typed as February 5; both installments and months were paid by check."""
    for m in (2, 3):
        _month(plan, m, pays=100_00 + DUES)
    before = bals(plan.lot)
    assert before == [400_00]
    with on_day(2027, 3, 27):
        sell(plan.lot, D(2027, 2, 5), plan.board)
        sale_change.change(plan.lot, to=D(2027, 3, 20), expected=D(2027, 2, 5), actor=plan.board)
    with on_day(2027, 3, 28):
        payment_plans.check_plans()
    assert bals(plan.lot) == [400_00, 0]


def test_a_kept_plan_survives_a_right_sale_called_off(plan):
    for m in (2, 3):
        _month(plan, m, pays=100_00 + DUES)
    with on_day(2027, 3, 20):
        sell(plan.lot, D(2027, 3, 20), plan.board)
    with on_day(2027, 4, 1):
        from core.policy import SYSTEM

        services.post_monthly_assessments(year=2027, month=4, actor=SYSTEM)
    with on_day(2027, 4, 5):
        sale_change.change(plan.lot, to=None, expected=D(2027, 3, 20), actor=plan.board)
    with on_day(2027, 4, 10):
        services.record_payment(
            lot=plan.lot, amount_cents=100_00 + DUES, received_on=D(2027, 4, 10), actor=plan.board
        )
    with on_day(2027, 4, 26):
        payment_plans.check_plans()
        o = payment_plans.overview(plan)
        assert o["paid_cents"] == 300_00 and payment_plans.status(plan) == "active"
        assert bals(plan.lot) == [300_00, 0]


@pytest.mark.parametrize("called_off", [False, True])
def test_an_opening_balance_loaded_after_a_sale_is_the_sellers(called_off):
    with on_day(2027, 4, 5):
        rule("dues.monthly_cents", 45_00)
        board = make_member(board=True)
        lot = owned_lot()
        sell(lot, D(2027, 4, 5), board)
    with on_day(2027, 4, 10):
        opening_import._post_lines(
            [(lot.pk, 300_00, 0)],
            {lot.pk: lot},
            as_of=D(2027, 3, 31),
            words="Balance carried over",
            ref=opening_import.REF_PREFIX + "x",
        )
        assert bals(lot) == [300_00, 0]
        to = None if called_off else D(2027, 4, 1)
        sale_change.change(lot, to=to, expected=D(2027, 4, 5), actor=board)
    assert bals(lot) == [300_00, 0]
