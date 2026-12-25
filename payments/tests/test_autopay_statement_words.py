"""What automatic payments mean for the amount due on a statement (#653), and the yearly
amount My account names (#674 point 3). A fake stands in for api.stripe.com."""

import datetime

import pytest

from core.scoping import system_access
from ledger import collection_policy, statement_email
from payments import autopay
from payments.tests.test_autopay import MONTHLY, _account, _enrol, _events, _post_dues
from payments.tests.test_autopay_annual import _clear_other_charges, _limit, _shift
from payments.tests.test_autopay_annual import _enrol as _enrol_yearly

pytestmark = pytest.mark.django_db

OLD = 15_000  # the world's two open charges, which autopay never pays


def _line(aw):
    return statement_email.month_line(
        _account(aw["lot"]), year=aw["due"].year, month=aw["due"].month
    )


def _next_yearly(aw):
    account = _account(aw["lot"])
    with system_access("t"):
        return autopay._next_annual(account, autopay.state(account.pk))[:2]


def test_only_what_autopay_leaves_is_asked_for(client, aw):
    _enrol(client, aw, "card", funding="debit")
    _post_dues(aw)
    line = _line(aw)
    assert line.due_cents == OLD + MONTHLY and line.to_pay_cents == OLD
    assert "$200.00 will be paid automatically on" in line.text
    assert "It doesn't include the other $150.00 you owe: please pay that yourself." in line.text


def test_nothing_is_asked_for_when_autopay_pays_it_all(client, aw):
    _enrol(client, aw, "card", funding="debit")
    _clear_other_charges(aw)
    _post_dues(aw)
    line = _line(aw)
    assert line.due_cents == MONTHLY and line.to_pay_cents == 0
    assert "please pay" not in line.text.lower()


def test_a_paused_autopay_is_asked_for_as_before(client, aw, django_capture_on_commit_callbacks):
    _enrol(client, aw, "card")
    _clear_other_charges(aw)
    _post_dues(aw)
    aw["fake"].outcomes[_events()[0].payment_method_id] = ["authentication_required"]
    with django_capture_on_commit_callbacks(execute=True):
        autopay.run()
    assert _line(aw).to_pay_cents == MONTHLY
    assert autopay.retry_cents(aw["lot"].pk) == 0


def test_a_planned_second_try_is_counted_until_it_is_made(
    client, aw, django_capture_on_commit_callbacks
):
    _enrol(client, aw, "card")
    _clear_other_charges(aw)
    _post_dues(aw)
    aw["fake"].outcomes[_events()[0].payment_method_id] = ["decline:insufficient_funds"]
    with django_capture_on_commit_callbacks(execute=True):
        autopay.run()
    assert autopay.retry_cents(aw["lot"].pk) == MONTHLY
    after = aw["due"] + datetime.timedelta(days=1)
    assert collection_policy.reminder_asks(aw["lot"].pk, after) == 0


def test_a_planned_second_try_never_hides_an_older_debt(
    client, aw, django_capture_on_commit_callbacks
):
    """Review: a yearly try is for twelve months, most of them not charged yet."""
    _limit(aw, 1_000_000)
    _enrol_yearly(client, aw, "card")
    _post_dues(aw)
    aw["fake"].outcomes[_events()[0].payment_method_id] = ["decline:insufficient_funds"]
    with django_capture_on_commit_callbacks(execute=True):
        autopay.run()
    assert autopay.retry_cents(aw["lot"].pk) > OLD + MONTHLY
    after = aw["due"] + datetime.timedelta(days=1)
    assert collection_policy.reminder_asks(aw["lot"].pk, after) == OLD


@pytest.mark.parametrize(
    "ahead, taken_off",
    [
        (MONTHLY, 0),  # used up by the month before
        (2 * MONTHLY, 0),  # by both months
        (3 * MONTHLY, MONTHLY),  # one month is left over for the yearly payment
    ],
)
def test_the_yearly_amount_uses_todays_credit_for_the_months_before(client, aw, ahead, taken_off):
    in_two_months = _shift(aw["due"], 2)
    _clear_other_charges(aw, extra=ahead)
    _enrol_yearly(client, aw, "card", month=in_two_months.month)
    when, base = _next_yearly(aw)
    assert when == in_two_months
    assert base == 12 * MONTHLY - taken_off


def test_a_yearly_payment_due_this_month_takes_all_the_credit(client, aw):
    _clear_other_charges(aw, extra=MONTHLY)
    _enrol_yearly(client, aw, "card")
    _when, base = _next_yearly(aw)
    assert base == 11 * MONTHLY


@pytest.mark.parametrize(
    ("where", "value"),
    [("autopay_pause.paused", True), ("opening_hold.held", True), ("autopay._no_real_money", True)],
    ids=["board_pause", "opening_balances", "setup_mode"],
)
def test_nothing_is_said_to_be_paid_while_every_charge_is_on_hold(
    client, aw, monkeypatch, where, value
):
    _enrol(client, aw, "card")
    _clear_other_charges(aw)
    _post_dues(aw)
    assert _line(aw).to_pay_cents == 0
    monkeypatch.setattr(f"payments.{where}", lambda *a: value)
    line = _line(aw)
    assert line.to_pay_cents == MONTHLY and autopay.ON_HOLD_LINE in line.text
    assert "will be paid automatically" not in line.text


@pytest.mark.parametrize("paused", [True, False])
def test_a_second_try_that_is_on_hold_is_asked_for(
    client, aw, monkeypatch, django_capture_on_commit_callbacks, paused
):
    _enrol(client, aw, "card")
    _post_dues(aw)
    aw["fake"].outcomes[_events()[0].payment_method_id] = ["decline:insufficient_funds"]
    with django_capture_on_commit_callbacks(execute=True):
        autopay.run()
    monkeypatch.setattr("payments.autopay_pause.paused", lambda: paused)
    assert autopay.retry_cents(aw["lot"].pk) == (0 if paused else MONTHLY)


def test_a_second_try_leaves_out_what_a_payment_on_its_way_pays(
    client, aw, monkeypatch, django_capture_on_commit_callbacks
):
    from payments import bank_status

    _limit(aw, 1_000_000)
    _enrol_yearly(client, aw, "card")
    dues = _post_dues(aw)
    aw["fake"].outcomes[_events()[0].payment_method_id] = ["decline:insufficient_funds"]
    with django_capture_on_commit_callbacks(execute=True):
        autopay.run()
    owed = {dues.pk: MONTHLY}
    assert autopay.retry_pays(aw["lot"].pk, owed) == MONTHLY
    monkeypatch.setattr(bank_status, "all_on_the_way", lambda lot_id: [(MONTHLY, [dues.pk])])
    assert autopay.retry_cents(aw["lot"].pk) > 0  # the months to come
    assert autopay.retry_pays(aw["lot"].pk, owed) == 0
