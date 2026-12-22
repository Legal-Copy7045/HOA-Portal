"""A one-time bank payment that autopay counted for the month, failing after
the month's charge window (0.96.0 review BUG-002, fixed in 0.99.0).

Autopay leaves out money already on its way by a one-time bank payment. If
that payment then fails after the week's window, the month used to stay
unpaid by autopay. Now the month is charged within a week of the failure,
once, and only while it is still owed. A fake stands in for api.stripe.com."""

import datetime

import pytest
from django.utils import timezone

from core.scoping import system_access
from payments import autopay
from payments.models import AutopayAttempt, CheckoutState, PendingCheckout
from payments.tests.test_autopay import _enrol, _intent_posts, _post_dues

pytestmark = [pytest.mark.django_db, pytest.mark.usefixtures("fixed_day")]


@pytest.fixture(autouse=True)
def _at_high_security_level(high_security_level):
    """The High security level's rules (D111), as in test_autopay.py."""


def _bank_payment_for(aw, dues) -> PendingCheckout:
    from payments import checkout as flow

    assert flow.start(aw["owner"], aw["lot"], method="bank", charge_ids=[dues.pk])
    with system_access("t"):
        checkout = PendingCheckout.objects.unscoped("t").order_by("pk").last()
    PendingCheckout.objects.unscoped("t").filter(pk=checkout.pk).update(
        state=CheckoutState.PROCESSING,
        created_at=timezone.make_aware(datetime.datetime.combine(aw["due"], datetime.time(9))),
    )
    return checkout


def _fail(checkout, day: datetime.date) -> None:
    PendingCheckout.objects.unscoped("t").filter(pk=checkout.pk).update(
        state=CheckoutState.FAILED,
        state_changed_at=timezone.make_aware(datetime.datetime.combine(day, datetime.time(12))),
    )


def _attempts(aw):
    with system_access("t"):
        return list(AutopayAttempt.objects.filter(lot=aw["lot"]))


def _days(aw, n: int) -> datetime.date:
    return aw["due"] + datetime.timedelta(days=n)


def test_a_bank_payment_failing_after_the_window_gets_the_month_charged(client, aw):
    _enrol(client, aw, "card", funding="debit")
    dues = _post_dues(aw)
    checkout = _bank_payment_for(aw, dues)
    for day in range(0, autopay.CHARGE_WINDOW_DAYS + 1):
        assert autopay.charge_due(_days(aw, day)) == 0
    assert not _intent_posts(aw["fake"]) and not _attempts(aw)

    _fail(checkout, _days(aw, 9))
    assert autopay.charge_due(_days(aw, 9)) == 1
    (attempt,) = _attempts(aw)
    assert attempt.period == aw["period"] and attempt.try_number == 1
    assert len(_intent_posts(aw["fake"])) == 1
    # Once: later runs leave it to the usual retry rules.
    assert autopay.charge_due(_days(aw, 10)) == 0
    assert len(_attempts(aw)) == 1


def test_the_late_charge_also_runs_early_the_next_month(client, aw):
    """A failure reported after the month ends is still caught within a week."""
    _enrol(client, aw, "card", funding="debit")
    dues = _post_dues(aw)
    checkout = _bank_payment_for(aw, dues)
    assert autopay.charge_due(aw["due"]) == 0
    next_month = _days(aw, 28)
    _fail(checkout, next_month)
    autopay.charge_due(next_month)
    assert [a.period for a in _attempts(aw)] == [aw["period"]]


def test_nothing_is_charged_more_than_a_week_after_the_failure(client, aw):
    _enrol(client, aw, "card", funding="debit")
    dues = _post_dues(aw)
    checkout = _bank_payment_for(aw, dues)
    _fail(checkout, _days(aw, 9))
    # More than a week after the failure: the owner was told it is still due.
    assert autopay.charge_due(_days(aw, 9 + autopay.CHARGE_WINDOW_DAYS + 1)) == 0
    assert not _attempts(aw)


def test_a_failure_inside_the_window_is_left_to_the_usual_charge(client, aw):
    _enrol(client, aw, "card", funding="debit")
    dues = _post_dues(aw)
    checkout = _bank_payment_for(aw, dues)
    assert autopay.charge_due(aw["due"]) == 0
    _fail(checkout, _days(aw, 3))
    assert autopay.charge_due(_days(aw, 3)) == 1
    assert autopay.charge_due(_days(aw, 9)) == 0
    assert len(_attempts(aw)) == 1


def test_a_month_paid_another_way_is_not_charged(client, aw, monkeypatch):
    _enrol(client, aw, "card", funding="debit")
    dues = _post_dues(aw)
    checkout = _bank_payment_for(aw, dues)
    _fail(checkout, _days(aw, 9))
    monkeypatch.setattr(autopay, "month_amount", lambda *a, **k: ([], 0))
    monkeypatch.setattr(autopay, "amount_for", lambda *a, **k: (None, 0))
    assert autopay.charge_due(_days(aw, 9)) == 0
    assert not _attempts(aw)


def test_a_failed_payment_chosen_for_another_charge_starts_nothing(client, aw):
    """0.99.0 review BUG-002: only a payment for the month's own charges left
    the month to it; one for a fine never did."""
    from core.policy import SYSTEM
    from ledger import services as ledger

    _enrol(client, aw, "card", funding="debit")
    _post_dues(aw)
    fine = ledger.post_charge(
        lot=aw["lot"],
        kind="other_charge",
        amount_cents=5_000,
        description="Fictional fine",
        posted_on=aw["due"],
        actor=SYSTEM,
    )
    checkout = _bank_payment_for(aw, fine)
    _fail(checkout, _days(aw, 9))
    assert autopay.charge_due(_days(aw, 9)) == 0
    assert not _attempts(aw)


def test_a_late_charge_that_is_declined_stops_the_same_runs_next_charge(client, aw):
    """0.99.0 review BUG-001: a hard decline pauses autopay; the same run
    does not then charge the new month on the paused card."""
    from ledger import services as ledger
    from payments.tests.test_autopay import _events

    _enrol(client, aw, "card", funding="debit")
    dues = _post_dues(aw)
    checkout = _bank_payment_for(aw, dues)
    year, month = (
        (aw["due"].year + 1, 1) if aw["due"].month == 12 else (aw["due"].year, aw["due"].month + 1)
    )
    next_due = aw["due"].replace(year=year, month=month)
    _fail(checkout, next_due)
    ledger.post_monthly_assessments(year=year, month=month, actor=aw["board"])
    aw["fake"].outcomes[_events()[0].payment_method_id] = ["decline:expired_card"]
    autopay.charge_due(next_due)
    assert [a.period for a in _attempts(aw)] == [aw["period"]]
    assert autopay.state(_attempts(aw)[0].account_id).status != autopay.ON


def test_in_the_first_portal_month_the_window_runs_from_the_first_charge_day(client, aw):
    """Go-live (#426 SIR-702): the first charge month's window opens on the
    first charge day, and the late failure catch-up counts from it too."""
    from community import services as community

    _enrol(client, aw, "card", funding="debit")
    dues = _post_dues(aw)
    checkout = _bank_payment_for(aw, dues)
    first = _days(aw, 10)
    community.set_rule(
        key="golive.first_charge_on",
        value=first.isoformat(),
        citation="Board resolution 2027-02 (test)",
        actor=aw["board"],
    )
    for day in range(10, 10 + autopay.CHARGE_WINDOW_DAYS + 1):
        assert autopay.charge_due(_days(aw, day)) == 0
    _fail(checkout, _days(aw, 19))
    assert autopay.charge_due(_days(aw, 19)) == 1
    assert [a.period for a in _attempts(aw)] == [aw["period"]]
