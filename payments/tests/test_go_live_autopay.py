"""Automatic payments around go-live (go-live plan, owner 2026-12-21):

* G3: before the portal's first charge (``golive.first_charge_on``) autopay
  charges nothing and the next automatic payment shown is on that day;
* G6: one board member pauses every automatic payment at once; resuming
  waits for a different board member (approval rule
  ``payments.autopay_resume``).

A fake stands in for api.stripe.com: nothing here reaches the network."""

from __future__ import annotations

import datetime
import time

import pytest
from django.core.exceptions import PermissionDenied
from django.test import RequestFactory
from django.urls import reverse
from django.utils import timezone

from audit.models import AuditEvent
from community import services as community
from community.models import Role
from community.tests.factories import make_member
from core import delayed
from core.policy import SYSTEM
from payments import autopay, autopay_pause
from payments.models import AutopayPauseAll
from payments.tests.test_autopay import _account, _enrol, _intent_posts, _post_dues

pytestmark = pytest.mark.django_db
CITE = "Board resolution 2027-02 (test)"


def fresh(user):
    request = RequestFactory().post("/")
    request.user = user
    request.session = {
        "account_authentication_methods": [{"method": "mfa", "type": "totp", "at": time.time()}]
    }
    return request


def _first_charge(aw, day):
    community.set_rule(
        key="golive.first_charge_on", value=day.isoformat(), citation=CITE, actor=aw["board"]
    )


# --- G3: nothing is charged before the first portal charge --------------------------------


def test_autopay_charges_nothing_before_the_first_charge(client, aw):
    _enrol(client, aw, "card")
    _post_dues(aw)
    _first_charge(aw, aw["due"] + datetime.timedelta(days=40))
    autopay.run()
    autopay.charge_due(aw["due"])
    assert _intent_posts(aw["fake"]) == []


def test_autopay_charges_from_the_first_charge_day(client, aw):
    _enrol(client, aw, "card")
    _post_dues(aw)
    _first_charge(aw, aw["due"].replace(day=1))
    autopay.run()
    assert len(_intent_posts(aw["fake"])) == 1


def test_the_next_automatic_payment_is_on_the_first_charge_day(client, aw):
    _enrol(client, aw, "card")
    first = (aw["due"] + datetime.timedelta(days=70)).replace(day=1)
    _first_charge(aw, first)
    when, amount, _surcharge = autopay.next_charge(_account(aw["lot"]))
    assert (when.year, when.month) == (first.year, first.month)
    assert amount > 0


def test_a_first_charge_day_after_the_due_day_still_charges_its_month(client, aw):
    # Release stand-in SIR-502: the month's window opens on the first charge day.
    _enrol(client, aw, "card")
    _post_dues(aw)
    first = aw["due"] + datetime.timedelta(days=10)
    _first_charge(aw, first)
    autopay.charge_due(first - datetime.timedelta(days=1))
    assert _intent_posts(aw["fake"]) == []
    autopay.charge_due(first)
    assert len(_intent_posts(aw["fake"])) == 1


def test_set_up_between_the_due_day_and_the_first_charge_day_keeps_its_retry(aw):
    """Stand-in SIR-523: the enrollment charge_due charges also owns the second
    try, a board-approved charge and one sent again."""
    from types import SimpleNamespace

    due = aw["due"].replace(day=1)
    first = due + datetime.timedelta(days=14)
    row = SimpleNamespace(schedule=autopay.MONTHLY, period=due.strftime("%Y-%m"))

    def owns(day):
        since = timezone.make_aware(datetime.datetime.combine(day, datetime.time(12)))
        return autopay._still_owns(autopay.State(autopay.ON, since=since), row)

    between = first - datetime.timedelta(days=1)
    assert not owns(between)  # a normal month: the next one is its first
    _first_charge(aw, first)
    assert owns(between) and owns(first)
    assert not owns(first + datetime.timedelta(days=1))


def test_a_yearly_payer_s_first_month_window_opens_on_the_first_charge_day(client, aw):
    # Release stand-in SIR-601: the yearly charge too.
    import dataclasses

    _enrol(client, aw, "card")
    first = aw["due"] + datetime.timedelta(days=10)
    _first_charge(aw, first)
    account = _account(aw["lot"])
    st = dataclasses.replace(autopay.state(account.pk), annual_month=first.month)
    from core.scoping import system_access

    with system_access("t"):
        assert autopay.next_annual_date(account, st) == first


# --- G6: pause every automatic payment ----------------------------------------------------


@pytest.fixture
def second(aw):
    return make_member(board=True)


def test_one_board_member_pauses_every_automatic_payment(client, aw):
    _enrol(client, aw, "card")
    _post_dues(aw)
    autopay_pause.pause(actor=aw["board"], request=fresh(aw["board"]), reason="Wrong amount")
    assert autopay_pause.paused()
    autopay.run()
    assert _intent_posts(aw["fake"]) == []
    row = AutopayPauseAll.get()
    assert row.reason == "Wrong amount" and row.changed_by == aw["board"]
    assert AuditEvent.objects.filter(
        action="payments.autopay_pause_changed", metadata__on=True
    ).exists()


def _no_answer(monkeypatch):
    """Stripe never receives the next charge."""
    from payments import stripe_api

    def lost(*args, **kwargs):
        raise stripe_api.StripeError(0)

    monkeypatch.setattr(stripe_api, "create_payment_intent", lost)


def test_a_charge_stripe_never_received_is_not_sent_again_while_paused(
    client, aw, second, monkeypatch
):
    _enrol(client, aw, "card")
    _post_dues(aw)
    with monkeypatch.context() as patch:
        _no_answer(patch)
        autopay.run()
    later = timezone.now() + datetime.timedelta(hours=2)
    autopay_pause.pause(actor=aw["board"], request=fresh(aw["board"]), reason="Wrong amount")
    autopay.poll_attempts(later)
    assert _intent_posts(aw["fake"]) == []
    action = autopay_pause.propose_resume(actor=aw["board"], request=fresh(aw["board"]))
    delayed.agree(action, actor=second, request=fresh(second))
    autopay.poll_attempts(later)
    assert len(_intent_posts(aw["fake"])) == 1


@pytest.mark.parametrize("why", ["paid by hand", "a week later", "stopped"])
def test_a_held_charge_no_longer_due_is_closed_not_sent(client, aw, second, monkeypatch, why):
    """An owner told to pay it themselves is never charged a second time."""
    from core.scoping import system_access
    from ledger import services as ledger
    from payments.models import AutopayAttempt, CheckoutState, PaymentAlert

    _enrol(client, aw, "card")
    dues = _post_dues(aw)
    with monkeypatch.context() as patch:
        _no_answer(patch)
        autopay.run()
    autopay_pause.pause(actor=aw["board"], request=fresh(aw["board"]), reason="Wrong amount")
    later = timezone.now() + datetime.timedelta(hours=2)
    if why == "paid by hand":
        # Twice the month: an older charge on the home is paid first.
        ledger.post_credit(
            lot=aw["lot"], amount_cents=2 * dues.amount_cents, description="Paid", actor=SYSTEM
        )
    elif why == "a week later":
        later += datetime.timedelta(days=7)
    else:
        client.post(reverse("autopay_cancel", args=[aw["lot"].pk]))
    action = autopay_pause.propose_resume(actor=aw["board"], request=fresh(aw["board"]))
    delayed.agree(action, actor=second, request=fresh(second))
    autopay.poll_attempts(later)
    assert _intent_posts(aw["fake"]) == []
    with system_access("t"):
        (attempt,) = AutopayAttempt.objects.select_related("checkout")
        assert attempt.checkout.state == CheckoutState.EXPIRED
        if why != "stopped":
            assert autopay.state(attempt.account_id).status == autopay.ON
        # It holds no month.
        assert autopay._monthly_held(attempt.account_id) == set()
    assert AuditEvent.objects.filter(action="payments.autopay_not_sent").count() == 1
    # The board is told only while some of it is still owed.
    told = PaymentAlert.objects.unscoped("t").filter(key__startswith="not-sent-").count()
    assert told == (0 if why == "paid by hand" else 1)


def test_a_held_yearly_charge_closed_unsent_leaves_its_months_to_monthly_charges(client, aw):
    """After a switch to monthly the yearly charge is never sent, and a closed
    one holds none of its months (approved by the board or not)."""
    import dataclasses

    from core.scoping import system_access
    from payments.models import AutopayAttempt, AutopayReview, CheckoutState, PendingCheckout

    _enrol(client, aw, "card")
    _post_dues(aw)
    autopay.run()
    with system_access("t"):
        attempt = AutopayAttempt.objects.select_related("checkout").get()
        first, year = aw["period"], aw["period"][:4]
        checkout = attempt.checkout
        checkout.pk, checkout.nonce, checkout.payment_intent_id = None, "f" * 64, None
        checkout.state = CheckoutState.OPEN
        checkout.save(force_insert=True)
        yearly = AutopayAttempt.objects.create(
            schedule=autopay.ANNUAL,
            covers_from=first,
            covers_through=first,
            lot_id=attempt.lot_id,
            account_id=attempt.account_id,
            period=year,
            payment_method_id=attempt.payment_method_id,
            idempotency_key="autopay-test-annual",
            checkout=checkout,
        )
        assert autopay._still_due(yearly, timezone.now())[0] is False  # monthly now
        AutopayReview.objects.create(
            lot_id=attempt.lot_id,
            account_id=attempt.account_id,
            schedule=autopay.ANNUAL,
            period=year,
            covers_from=first,
            covers_through=first,
            method="card",
            base_cents=1,
            surcharge_cents=0,
            total_cents=1,
            limit_cents=0,
            expires_at=timezone.now(),
        )
        st = dataclasses.replace(autopay.state(attempt.account_id), schedule=autopay.ANNUAL)
        assert autopay.covered_by_annual(attempt.account_id, first, st)
        PendingCheckout.objects.unscoped("t").filter(pk=checkout.pk).update(
            state=CheckoutState.EXPIRED
        )
        assert not autopay.covered_by_annual(attempt.account_id, first, st)


def test_a_run_under_way_stops_when_the_board_pauses(client, aw, monkeypatch):
    """The run looked at the setting before the pause: each charge looks again."""
    from payments.models import AutopayAttempt

    _enrol(client, aw, "card")
    _post_dues(aw)
    autopay_pause.pause(actor=aw["board"], request=fresh(aw["board"]), reason="Wrong amount")
    monkeypatch.setattr(autopay_pause, "paused", lambda: False)
    autopay.run()
    assert _intent_posts(aw["fake"]) == []
    assert not AutopayAttempt.objects.unscoped("t").exists()
    # Paused between recording the charge and sending it: not sent either.
    monkeypatch.setattr(autopay_pause, "paused_now", lambda: False)
    autopay.run()
    assert _intent_posts(aw["fake"]) == []


def test_no_retry_approved_charge_or_resend_before_the_first_charge(client, aw, monkeypatch):
    from payments import autopay_review

    _enrol(client, aw, "card")
    _post_dues(aw)
    with monkeypatch.context() as patch:
        _no_answer(patch)
        autopay.run()
    _first_charge(aw, aw["due"] + datetime.timedelta(days=40))
    autopay.poll_attempts(timezone.now() + datetime.timedelta(hours=2))
    assert _intent_posts(aw["fake"]) == []

    def looked(*args, **kwargs):
        raise AssertionError("nothing is looked for before the first charge")

    monkeypatch.setattr(autopay_review, "approved_uncharged", looked)
    monkeypatch.setattr(autopay, "_is_soft", looked)
    assert autopay.charge_approved() == 0 and autopay.retry_due() == 0


def test_pausing_needs_a_reason_and_a_fresh_check(aw):
    with pytest.raises(autopay_pause.PauseError):
        autopay_pause.pause(actor=aw["board"], request=fresh(aw["board"]), reason="  ")
    stale = RequestFactory().post("/")
    stale.user = aw["board"]
    stale.session = {}
    with pytest.raises(autopay_pause.PauseError):
        autopay_pause.pause(actor=aw["board"], request=stale, reason="Wrong amount")
    assert not autopay_pause.paused()


@pytest.mark.parametrize("role", [Role.MANAGER, Role.SYSADMIN])
def test_staff_who_are_not_on_the_board_cannot_pause(aw, role):
    user = make_member(roles=[role])
    with pytest.raises((PermissionDenied, autopay_pause.PauseError)):
        autopay_pause.pause(actor=user, request=fresh(user), reason="x")


def test_an_owner_cannot_pause(aw):
    with pytest.raises(PermissionDenied):
        autopay_pause.pause(actor=aw["owner"], request=fresh(aw["owner"]), reason="x")


def test_resuming_waits_for_a_different_board_member(client, aw, second):
    _enrol(client, aw, "card")
    _post_dues(aw)
    autopay_pause.pause(actor=aw["board"], request=fresh(aw["board"]), reason="Check amounts")
    action = autopay_pause.propose_resume(actor=aw["board"], request=fresh(aw["board"]))
    assert autopay_pause.paused()
    with pytest.raises(delayed.DelayedError):
        delayed.agree(action, actor=aw["board"], request=fresh(aw["board"]))
    delayed.agree(action, actor=second, request=fresh(second))
    assert not autopay_pause.paused()
    autopay.run()
    assert len(_intent_posts(aw["fake"])) == 1


def test_resuming_what_is_not_paused_is_refused(aw, second):
    with pytest.raises(autopay_pause.PauseError, match="not paused"):
        autopay_pause.propose_resume(actor=aw["board"], request=fresh(aw["board"]))


def test_owners_on_autopay_see_the_pause_on_my_account(client, aw):
    _enrol(client, aw, "card")
    autopay_pause.pause(actor=aw["board"], request=fresh(aw["board"]), reason="Check amounts")
    client.force_login(aw["owner"])
    page = client.get(reverse("my_account")).content.decode()
    assert 'data-testid="autopay-paused-line"' in page
    assert autopay_pause.OWNER_LINE.split(":")[0] in page


def test_the_online_payments_page_pauses_and_asks_to_resume(client, aw, second):
    client.force_login(aw["board"])
    session = client.session
    session["account_authentication_methods"] = [
        {"method": "mfa", "type": "totp", "at": time.time()}
    ]
    session.save()
    page = client.get(reverse("online_payments")).content.decode()
    assert 'data-testid="autopay-pause-all"' in page
    client.post(reverse("autopay_pause_all"), {"action": "pause", "reason": "Wrong amount"})
    assert autopay_pause.paused()
    client.post(reverse("autopay_pause_all"), {"action": "resume"})
    assert autopay_pause.pending() is not None and autopay_pause.paused()
    page = client.get(reverse("online_payments")).content.decode()
    assert 'data-testid="autopay-resume-waiting"' in page
    assert 'data-testid="autopay-resume-agree"' not in page


def test_homes_without_autopay_see_no_pause_line(client, aw):
    autopay_pause.pause(actor=aw["board"], request=fresh(aw["board"]), reason="Check amounts")
    client.force_login(aw["owner"])
    page = client.get(reverse("my_account")).content.decode()
    assert 'data-testid="autopay-paused-line"' not in page


def test_pausing_with_automatic_payments_off_is_not_found(client, aw):
    from core.models import FeatureSetting

    FeatureSetting.objects.filter(key="autopay").update(enabled=False)
    client.force_login(aw["board"])
    session = client.session
    session["account_authentication_methods"] = [
        {"method": "mfa", "type": "totp", "at": time.time()}
    ]
    session.save()
    response = client.post(reverse("autopay_pause_all"), {"action": "pause", "reason": "x"})
    assert response.status_code == 404 and not autopay_pause.paused()


def test_an_owner_is_refused_the_pause_page(client, aw):
    client.force_login(aw["owner"])
    response = client.post(reverse("autopay_pause_all"), {"action": "pause", "reason": "x"})
    assert response.status_code == 403
    assert not autopay_pause.paused()


def test_no_pay_now_shortfall_box_before_the_first_charge(client, aw):
    # #426 SIR-701: autopay's "Pay $X now" box isn't offered while the portal
    # takes no money (checkout would refuse it).
    from core.policy import SYSTEM
    from ledger import services as ledger

    _enrol(client, aw, "card")
    ledger.post_charge(
        lot=aw["lot"],
        kind="other_charge",
        amount_cents=2500,
        description="A charge (test)",
        actor=SYSTEM,
    )
    client.force_login(aw["owner"])
    assert 'data-testid="autopay-short"' in client.get(reverse("my_account")).content.decode()
    _first_charge(aw, aw["due"] + datetime.timedelta(days=40))
    assert 'data-testid="autopay-short"' not in client.get(reverse("my_account")).content.decode()


def test_the_owner_line_never_promises_nothing_is_needed():
    # Release 0.155 stand-in SIR-503 / review BUG-001: a month whose window
    # closes while paused is the owner's to pay.
    assert "don't need to do anything" not in autopay_pause.OWNER_LINE
    assert "within a week of its due day" in autopay_pause.OWNER_LINE


def test_the_board_card_never_says_owners_need_do_nothing():
    # Release 0.155 stand-in SIR-952.
    from pathlib import Path

    card = (Path(__file__).resolve().parents[2] / "templates/payments/board.html").read_text()
    assert "don't need to do anything" not in card
    assert "within a week of its due day" in card
