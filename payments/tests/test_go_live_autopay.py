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
from types import SimpleNamespace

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
from payments import autopay, autopay_pause, autopay_review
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
    # The board recorded that no home has an opening balance; until then it waits (#652).
    community.set_rule(
        key="golive.no_opening_balances", value="true", citation=CITE, actor=aw["board"]
    )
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

    def noon(day):
        return timezone.make_aware(datetime.datetime.combine(day, datetime.time(12)))

    def owns(day, made):
        row = SimpleNamespace(
            schedule=autopay.MONTHLY, period=due.strftime("%Y-%m"), created_at=noon(made)
        )
        since = noon(day)
        return autopay._still_owns(autopay.State(autopay.ON, since=since), row)

    between = first - datetime.timedelta(days=1)
    assert not owns(between, due)  # a normal month: the next one is its first
    _first_charge(aw, first)
    assert owns(between, first) and owns(first, first)
    assert not owns(first + datetime.timedelta(days=1), first)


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


def test_a_held_yearly_charge_closed_unsent_leaves_its_months_to_monthly_charges(
    client, aw, monkeypatch
):
    """After a switch to monthly the yearly charge is never sent, and a closed
    one holds none of its months (approved by the board or not)."""
    import dataclasses

    from core.scoping import system_access
    from payments.models import (
        AutopayAttempt,
        AutopayReview,
        AutopayReviewDecision,
        CheckoutState,
        PendingCheckout,
        ReviewOutcome,
    )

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
        # Not due because the payer is on monthly now (SIR-1603), nothing else.
        assert autopay._still_due(yearly, timezone.now())[0] is False
        now_yearly = dataclasses.replace(autopay.state(attempt.account_id), schedule=autopay.ANNUAL)
        yearly.checkout.base_cents = 0
        with monkeypatch.context() as patch:
            patch.setattr(autopay, "state", lambda _account: now_yearly)
            assert autopay._still_due(yearly, timezone.now())[0] is True
        assert autopay._still_due(yearly, timezone.now())[0] is False
        review = AutopayReview.objects.create(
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
        AutopayReviewDecision.objects.create(review=review, outcome=ReviewOutcome.APPROVED)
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


# --- #452: a held charge closed unsent, and the week it may be sent in ---------------------


def _unsent(aw, monkeypatch):
    """The month's automatic payment, never received by Stripe."""
    from core.scoping import system_access
    from payments.models import AutopayAttempt

    with monkeypatch.context() as patch:
        _no_answer(patch)
        autopay.run()
    with system_access("t"):
        return AutopayAttempt.objects.select_related("checkout", "lot").get()


def _yearly(aw, attempt, *, try_number=1, state="open", covers_through=""):
    """A yearly charge beside ``attempt``, in the given checkout state."""
    from core.scoping import system_access
    from payments.models import AutopayAttempt, PendingCheckout

    with system_access("t"):
        checkout = PendingCheckout.objects.get(pk=attempt.checkout_id)
        checkout.pk, checkout.nonce, checkout.payment_intent_id = None, f"{try_number}" * 64, None
        checkout.state = state
        checkout.save(force_insert=True)
        return AutopayAttempt.objects.create(
            schedule=autopay.ANNUAL,
            covers_from=aw["period"],
            covers_through=covers_through or autopay._add(aw["period"], 11),
            lot_id=attempt.lot_id,
            account_id=attempt.account_id,
            period=aw["period"][:4],
            try_number=try_number,
            payment_method_id=attempt.payment_method_id,
            idempotency_key=f"autopay-test-annual-{try_number}",
            checkout=checkout,
        )


def _alerts():
    from payments.models import PaymentAlert

    return list(PaymentAlert.objects.unscoped("t").filter(key__startswith="not-sent-"))


def _owed(attempt, period):
    from core.scoping import system_access

    with system_access("t"):
        return autopay.annual_amount(attempt.lot_id, attempt.account_id, period, period)[1]


def _expire(attempt):
    from payments.models import PendingCheckout

    PendingCheckout.objects.unscoped("t").filter(pk=attempt.checkout_id).update(state="expired")


def test_a_yearly_charge_closed_unsent_tells_the_board_only_the_months_due(client, aw, monkeypatch):
    """SIR-1651: its later months are charged monthly again, so they aren't owed."""
    from core.scoping import system_access

    _enrol(client, aw, "card")
    _post_dues(aw)
    attempt = _unsent(aw, monkeypatch)
    yearly = _yearly(aw, attempt)
    _expire(attempt)
    month = _owed(attempt, aw["period"])
    with system_access("t"):
        whole = autopay.annual_amount(
            attempt.lot_id, attempt.account_id, yearly.covers_from, yearly.covers_through
        )[1]
        after = autopay._window_closes(aw["due"]) + datetime.timedelta(days=1)
        autopay._not_sent(yearly, whole, after)
    (alert,) = _alerts()
    assert 0 < month < whole
    assert alert.amount_cents == month
    assert "yearly automatic payment" in alert.detail and "due so far" in alert.detail
    assert "charged monthly instead" in alert.detail and "ask the owner" in alert.detail


def test_nothing_is_asked_for_while_the_month_is_still_charged_monthly(client, aw, monkeypatch):
    from core.scoping import system_access

    _enrol(client, aw, "card")
    _post_dues(aw)
    attempt = _unsent(aw, monkeypatch)
    yearly = _yearly(aw, attempt)
    _expire(attempt)
    with system_access("t"):
        autopay._not_sent(yearly, 1_000_000, aw["due"])
    assert _alerts() == []


def test_a_second_yearly_try_closed_unsent_frees_the_failed_first_one(client, aw, monkeypatch):
    """SIR-1652: the failed first try held all twelve months for good."""
    import dataclasses

    from core.scoping import system_access

    _enrol(client, aw, "card")
    _post_dues(aw)
    attempt = _unsent(aw, monkeypatch)
    _yearly(aw, attempt, state="failed")
    second_try = _yearly(aw, attempt, try_number=2)
    with system_access("t"):
        st = dataclasses.replace(autopay.state(attempt.account_id), schedule=autopay.ANNUAL)
        later = autopay._add(aw["period"], 3)
        assert autopay.covered_by_annual(attempt.account_id, later, st)
        _expire(second_try)
        assert not autopay.covered_by_annual(attempt.account_id, later, st)


def test_after_a_sale_the_board_is_told_to_ask_the_former_owner(client, aw, monkeypatch):
    """SIR-1653: "the owner" is the buyer by then."""
    from community.tests.factories import PersonFactory

    _enrol(client, aw, "card")
    _post_dues(aw)
    attempt = _unsent(aw, monkeypatch)
    sold = aw["due"] + datetime.timedelta(days=1)  # after the dues: they stay the seller's
    community.transfer_lot(
        aw["lot"], new_owners=[PersonFactory()], transfer_date=sold, actor=SYSTEM
    )
    monkeypatch.setattr("community.models.today", lambda: sold)
    autopay.poll_attempts(timezone.now() + datetime.timedelta(hours=2))
    attempt.checkout.refresh_from_db()
    assert attempt.checkout.state == "expired"
    (alert,) = _alerts()
    assert "ask the former owner" in alert.detail and "on My account" not in alert.detail


def test_a_month_left_to_a_bank_payment_still_processing_is_told(client, aw, monkeypatch):
    """SIR-1654: if that payment fails nothing else charges the month."""
    from core.scoping import system_access
    from payments import checkout as flow
    from payments.models import PendingCheckout

    _enrol(client, aw, "card")
    dues = _post_dues(aw)
    attempt = _unsent(aw, monkeypatch)
    assert flow.start(aw["owner"], aw["lot"], method="bank", charge_ids=[dues.pk])
    with system_access("t"):
        bank = PendingCheckout.objects.order_by("pk").last()
        PendingCheckout.objects.filter(pk=bank.pk).update(state="processing")
    assert bank.pk != attempt.checkout_id
    autopay.poll_attempts(timezone.now() + datetime.timedelta(hours=2))
    (alert,) = _alerts()
    assert "still processing" in alert.detail and "still owed" not in alert.detail
    assert alert.amount_cents == bank.base_cents


def test_the_week_a_held_charge_may_be_sent_counts_from_the_due_day(client, aw, monkeypatch):
    """SIR-1555: made late in the week, it isn't sent after the week owners are told."""
    from core.scoping import system_access

    _enrol(client, aw, "card")
    _post_dues(aw)
    attempt = _unsent(aw, monkeypatch)

    def at(day):
        return timezone.make_aware(datetime.datetime.combine(day, datetime.time(12)))

    closes = autopay._window_closes(aw["due"])
    with system_access("t"):
        attempt.created_at = at(closes - datetime.timedelta(days=1))
        assert autopay._may_still_send(attempt, at(closes))
        assert not autopay._may_still_send(attempt, at(closes + datetime.timedelta(days=1)))
        # One made after the week (the board approved it then) has its own week.
        attempt.created_at = at(closes + datetime.timedelta(days=5))
        assert autopay._may_still_send(attempt, at(closes + datetime.timedelta(days=11)))
        assert not autopay._may_still_send(attempt, at(closes + datetime.timedelta(days=13)))


def test_a_late_first_charge_day_is_still_charged_early_the_next_month(client, aw):
    """#452: the run on the first charge day was missed and the month ended."""
    _enrol(client, aw, "card")
    _post_dues(aw)
    next_month = (aw["due"].replace(day=1) + datetime.timedelta(days=32)).replace(day=1)
    _first_charge(aw, next_month - datetime.timedelta(days=1))
    assert autopay.charge_due(next_month + datetime.timedelta(days=1)) == 1
    assert len(_intent_posts(aw["fake"])) == 1


def test_a_month_before_the_first_charge_never_opens_a_window(aw, monkeypatch):
    monkeypatch.setattr(autopay, "_due_day", lambda at=None: 28)
    _first_charge(aw, datetime.date(2027, 4, 1))
    assert autopay._open_due_days(datetime.date(2027, 4, 1)) == []
    assert autopay._open_due_days(datetime.date(2027, 5, 2)) == [datetime.date(2027, 4, 28)]


def test_pages_opened_before_the_first_charge_day_was_set_are_closed(client, aw):
    from core.scoping import system_access
    from payments import checkout as flow
    from payments import sync
    from payments.models import CheckoutState, PendingCheckout

    dues = _post_dues(aw)
    assert flow.start(aw["owner"], aw["lot"], method="bank", charge_ids=[dues.pk])
    with system_access("t"):
        page = PendingCheckout.objects.get()
        assert sync.close_before_first_charge() == 0
        _first_charge(aw, timezone.localdate() + datetime.timedelta(days=40))
        assert sync.close_before_first_charge() == 1
        page.refresh_from_db()
    assert page.state == CheckoutState.EXPIRED


# --- #457: a sale ahead, a changed method, the board's pause ---------------------------------


def _sale_in(aw, days):
    account = _account(aw["lot"])
    _sale_in_place(account, days)
    return account


def test_a_sale_recorded_ahead_keeps_automatic_payments_until_its_day(client, aw):
    """BUG-009: the seller's months are still charged; the day ends it."""
    from payments import services as payment_services

    _enrol(client, aw, "card")
    account = _sale_in(aw, 40)
    assert payment_services.ownership_changed(aw["lot"].pk) == 0
    assert payment_services.end_sold_accounts() == 0
    assert autopay.state(account.pk).status == autopay.ON
    _post_dues(aw)
    autopay.run()
    assert len(_intent_posts(aw["fake"])) == 1
    _sale_in_place(account, 0)
    assert payment_services.end_sold_accounts() >= 1
    assert autopay.state(account.pk).status == autopay.OFF
    assert payment_services.end_sold_accounts() == 0  # once


def _sale_in_place(account, days):
    from community.models import Account

    account.closed_on = timezone.localdate() + datetime.timedelta(days=days)
    Account.objects.unscoped("t").filter(pk=account.pk).update(closed_on=account.closed_on)


def test_a_yearly_payer_with_a_sale_ahead_pays_month_by_month(client, aw, monkeypatch):
    import dataclasses

    _enrol(client, aw, "card")
    real = autopay.state

    def yearly(account_id):
        st = real(account_id)
        return dataclasses.replace(st, schedule=autopay.ANNUAL, annual_month=aw["due"].month)

    monkeypatch.setattr(autopay, "state", yearly)
    account = _sale_in(aw, 40)
    _post_dues(aw)
    assert autopay.next_annual_date(account, yearly(account.pk)) is None
    autopay.run()
    from core.scoping import system_access
    from payments.models import AutopayAttempt

    with system_access("t"):
        (attempt,) = AutopayAttempt.objects.all()
    assert attempt.schedule == autopay.MONTHLY and attempt.period == aw["period"]
    # Nothing is announced for a day after the sale.
    _sale_in_place(account, 1)
    assert autopay.next_charge_kind(account) is None


def test_a_year_tried_again_on_a_new_method_holds_its_months(client, aw, monkeypatch):
    """BUG-002: the same run charged one month beside the yearly retry."""
    from core.scoping import system_access

    _enrol(client, aw, "card")
    _post_dues(aw)
    attempt = _unsent(aw, monkeypatch)
    _enrol(client, aw, "card")  # the payer changes the method
    since = autopay.state(attempt.account_id).method.created_at
    yearly = _yearly(aw, attempt)
    later = since + datetime.timedelta(hours=1)  # as if made before the change
    autopay._failed(yearly, "not_sent")
    with system_access("t"):
        held = autopay._annual_attempts(attempt.account_id, since=later)
        assert [a.pk for a in held] == [yearly.pk]
    done = timezone.now() + datetime.timedelta(days=30)
    with monkeypatch.context() as patch, system_access("t"):
        patch.setattr(autopay.timezone, "now", lambda: done)
        assert not autopay._annual_attempts(attempt.account_id, since=later).exists()


def test_a_year_declined_for_now_holds_its_months_on_a_new_method(client, aw, monkeypatch):
    """#468 SIR-651: the month was charged on its own, then the rest of the year."""
    from core.scoping import system_access

    _enrol(client, aw, "card")
    _post_dues(aw)
    attempt = _unsent(aw, monkeypatch)
    yearly = _yearly(aw, attempt)
    autopay._failed(yearly, "insufficient_funds")
    later = yearly.created_at + datetime.timedelta(hours=1)  # a new method since

    def held(**kw):
        found = autopay._annual_attempts(attempt.account_id, since=later, **kw)
        return [a.pk for a in found]

    with system_access("t"):
        assert held() == [yearly.pk]
        # Turned off and on again since: no second try is made, so nothing is held.
        assert held(on_since=later) == []
        # The second try was made and failed too, on the old method: nothing more to come.
        _yearly(aw, attempt, try_number=2, state="failed")
        assert held() == []


def _declined_year(client, aw, monkeypatch):
    """(a yearly payer's state, the first try of the year, declined for now)."""
    import dataclasses

    _enrol(client, aw, "card")
    _post_dues(aw)
    yearly = _yearly(aw, _unsent(aw, monkeypatch))
    autopay._failed(yearly, "insufficient_funds")
    st = dataclasses.replace(autopay.state(yearly.account_id), schedule=autopay.ANNUAL)
    monkeypatch.setattr(autopay, "state", lambda _account: st)
    return st, yearly


def _second_try_review(yearly, *, outcome="", decided_at=None):
    from payments.models import AutopayReview, AutopayReviewDecision

    review = AutopayReview.objects.create(
        lot_id=yearly.lot_id,
        account_id=yearly.account_id,
        schedule=autopay.ANNUAL,
        period=yearly.period,
        covers_from=yearly.covers_from,
        covers_through=yearly.covers_through,
        method="credit",
        base_cents=100,
        surcharge_cents=3,
        total_cents=103,
        limit_cents=0,
        expires_at=timezone.now() + datetime.timedelta(days=14),
    )
    if outcome:
        AutopayReviewDecision.objects.create(
            review=review, outcome=outcome, created_at=decided_at or timezone.now()
        )
    return review


def _at(monkeypatch, moment):
    monkeypatch.setattr(autopay.timezone, "now", lambda: moment)


def test_a_year_that_cannot_be_tried_again_goes_back_to_monthly_and_is_told_once(
    client, aw, monkeypatch, django_capture_on_commit_callbacks
):
    """#468 SIR-5302, SIR-5303: the second try was never made (the board's pause, or it
    cost more than approved) and all twelve months stayed held, with nobody told."""
    from django.core import mail

    from core.scoping import system_access

    st, yearly = _declined_year(client, aw, monkeypatch)
    account, month = yearly.account_id, aw["period"]
    asked = []
    emails = autopay.payer_emails

    def payers(account_id, *args, **kwargs):
        asked.append(kwargs.get("still_pays"))
        return emails(account_id, *args, **kwargs)

    monkeypatch.setattr(autopay, "payer_emails", payers)
    now = timezone.now()
    with system_access("t"):
        assert autopay.covered_by_annual(account, month, st)
        _at(monkeypatch, now + datetime.timedelta(days=9))
        assert autopay.covered_by_annual(account, month, st)
        autopay._tell_lapsed(now + datetime.timedelta(days=9))
        assert _alerts_named("year-not-retried-") == []
        later = now + datetime.timedelta(days=11)
        _at(monkeypatch, later)
        assert not autopay.covered_by_annual(account, month, st)
        mail.outbox.clear()
        with django_capture_on_commit_callbacks(execute=True):
            autopay._tell_lapsed(later)
            autopay._tell_lapsed(later)
    (alert,) = _alerts_named("year-not-retried-")
    assert "charged on its own" in alert.detail
    (sent,) = [m for m in mail.outbox if "yearly automatic payment was not made" in m.subject]
    assert "Each month is now charged on its own" in sent.body
    assert asked == [True]  # never someone who no longer pays for the home (0.166 review)


def _alerts_named(prefix):
    from payments.models import PaymentAlert

    return list(PaymentAlert.objects.unscoped("t").filter(key__startswith=prefix))


@pytest.mark.parametrize("outcome", ["", "declined", "expired"])
def test_a_second_try_at_the_board_holds_its_months(client, aw, monkeypatch, outcome):
    """#468 SIR-652: waiting, declined or expired there, and nobody is told twice."""
    from core.scoping import system_access

    st, yearly = _declined_year(client, aw, monkeypatch)
    later = timezone.now() + datetime.timedelta(days=12)
    with system_access("t"):
        _second_try_review(yearly, outcome=outcome)
        _at(monkeypatch, later)
        assert autopay.covered_by_annual(yearly.account_id, aw["period"], st)
        autopay._tell_lapsed(later)
    assert _alerts_named("year-not-retried-") == []


def test_a_second_try_the_board_approves_late_is_still_made(client, aw, monkeypatch):
    """#468 SIR-5302: reviews may take 14 days, the second try had only ten."""
    from core.scoping import system_access

    st, yearly = _declined_year(client, aw, monkeypatch)
    now = timezone.now()
    tried = []
    monkeypatch.setattr(autopay, "_charge", lambda *a, **kw: tried.append(kw["try_number"]))
    with system_access("t"):
        decided = now + datetime.timedelta(days=12)
        _second_try_review(yearly, outcome="approved", decided_at=decided)
        _at(monkeypatch, decided)
        autopay.retry_due(decided + datetime.timedelta(hours=1))
        assert tried == [2]
        # A week after the approval it is over: the months are charged on their own.
        over = decided + datetime.timedelta(days=8)
        _at(monkeypatch, over)
        autopay.retry_due(over)
        assert tried == [2]
        assert not autopay.covered_by_annual(yearly.account_id, aw["period"], st)


def test_a_year_paid_by_hand_after_the_decline_is_not_called_unpaid(client, aw, monkeypatch):
    """#468 SIR-5402: ten days on, the payer was told the year was not paid."""
    from core.scoping import system_access

    _declined_year(client, aw, monkeypatch)
    monkeypatch.setattr(autopay, "annual_amount", lambda *a, **kw: ([], 0))
    with system_access("t"):
        autopay._tell_lapsed(timezone.now() + datetime.timedelta(days=11))
    assert _alerts_named("year-not-") == []


def test_an_approved_year_declined_for_good_goes_monthly_on_a_new_method(client, aw, monkeypatch):
    """#468 SIR-5452: the approval held all twelve months and nothing was charged."""
    import dataclasses

    from core.scoping import system_access

    _enrol(client, aw, "card")
    _post_dues(aw)
    yearly = _yearly(aw, _unsent(aw, monkeypatch))
    account, month = yearly.account_id, aw["period"]
    with system_access("t"):
        _second_try_review(yearly, outcome="approved")
        autopay._failed(yearly, "expired_card")
        st = dataclasses.replace(autopay.state(account), schedule=autopay.ANNUAL)
        # Paused on the failed card: nothing else is charged.
        assert autopay.covered_by_annual(account, month, st)
        _enrol(client, aw, "card")
        st = dataclasses.replace(autopay.state(account), schedule=autopay.ANNUAL)
        assert not autopay.covered_by_annual(account, month, st)


def test_an_approved_year_never_charged_goes_monthly_and_is_told(client, aw, monkeypatch):
    """#468 SIR-5401: approved, then its total grew or everything was paused for a month."""
    import dataclasses
    from types import SimpleNamespace

    from core.scoping import system_access

    _enrol(client, aw, "card")
    account = _account(aw["lot"])
    year = SimpleNamespace(
        lot_id=account.lot_id,
        account_id=account.pk,
        period=aw["period"],
        covers_from=aw["period"],
        covers_through=autopay._add(aw["period"], 11),
    )
    st = dataclasses.replace(autopay.state(account.pk), schedule=autopay.ANNUAL)
    monkeypatch.setattr(autopay, "state", lambda _account: st)
    now = timezone.now()
    with system_access("t"):
        review = _second_try_review(year, outcome="approved")
        assert autopay.covered_by_annual(account.pk, aw["period"], st)
        assert [r.pk for r in autopay_review.approved_uncharged(now)] == [review.pk]
        later = now + datetime.timedelta(days=31)
        _at(monkeypatch, later)
        assert autopay_review.approved_uncharged(later) == []
        assert not autopay.covered_by_annual(account.pk, aw["period"], st)
        autopay._tell_lapsed(later)
        autopay._tell_lapsed(later)
    (alert,) = _alerts_named("year-not-charged-")
    assert "approved by the board" in alert.detail


def test_no_retry_date_is_promised_while_the_board_has_the_second_try(client, aw, monkeypatch):
    """#468 SIR-5403."""
    from core.scoping import system_access

    st, yearly = _declined_year(client, aw, monkeypatch)
    failure = autopay.AutopayEvent.objects.unscoped("t").get(attempt=yearly, kind="failed")
    import dataclasses

    st = dataclasses.replace(st, last_failure=failure)
    monkeypatch.setattr(autopay, "review_cents", lambda: 1_000_000)  # the year needs none
    with system_access("t"):
        # Never a date already past: the fixture's day is later than the decline.
        due = timezone.localdate(failure.created_at) + datetime.timedelta(days=3)
        assert autopay._retry_on(st) == max(due, autopay._today())
        _second_try_review(yearly)
        assert autopay._retry_on(st) is None


def test_no_retry_is_promised_once_it_is_paid_by_hand(client, aw, monkeypatch):
    """Stand-in SIR-5953."""
    from core.scoping import system_access

    _enrol(client, aw, "card")
    _post_dues(aw)
    attempt = _unsent(aw, monkeypatch)
    autopay._failed(attempt, "insufficient_funds")
    with system_access("t"):
        st = autopay.state(attempt.account_id)
        assert autopay._retry_on(st) is not None
        monkeypatch.setattr(autopay, "_still_to_pay", lambda _attempt, _st: 0)
        assert autopay._retry_on(st) is None


def test_no_retry_is_promised_for_a_month_a_yearly_payment_holds(client, aw, monkeypatch):
    """Release 0.166 review SIR-502: ``retry_due`` leaves it to the yearly payment."""
    from core.scoping import system_access

    _enrol(client, aw, "card")
    _post_dues(aw)
    attempt = _unsent(aw, monkeypatch)
    autopay._failed(attempt, "insufficient_funds")
    with system_access("t"):
        st = autopay.state(attempt.account_id)
        assert autopay._retry_on(st) is not None
        monkeypatch.setattr(autopay, "covered_by_annual", lambda *_args: True)
        assert autopay._retry_on(st) is None


def test_the_decline_email_promises_no_try_for_a_month_a_year_holds(
    client, aw, monkeypatch, django_capture_on_commit_callbacks
):
    """Release 0.166 review SIR-511: the email said "We will try once more on" a day."""
    from django.core import mail

    _enrol(client, aw, "card")
    _post_dues(aw)
    attempt = _unsent(aw, monkeypatch)
    monkeypatch.setattr(autopay, "covered_by_annual", lambda *_args: True)
    mail.outbox.clear()
    with django_capture_on_commit_callbacks(execute=True):
        autopay._failed(attempt, "insufficient_funds")
    assert mail.outbox and not any("try once more" in m.body for m in mail.outbox)


@pytest.mark.parametrize(("outcome", "promised"), [("approved", True), ("declined", False)])
def test_only_an_approved_amount_counts_as_approved(client, aw, monkeypatch, outcome, promised):
    """Release 0.166 review SIR-512: a declined review promised a date."""
    from core.scoping import system_access
    from payments import autopay_review
    from payments.models import AutopayReview

    _enrol(client, aw, "card")
    _post_dues(aw)
    attempt = _unsent(aw, monkeypatch)
    with system_access("t"):
        AutopayReview.objects.create(
            lot_id=attempt.lot_id,
            account_id=attempt.account_id,
            period=attempt.period,
            schedule=attempt.schedule,
            method="card",
            base_cents=10_000_000,
            total_cents=10_000_000,
            limit_cents=0,
            expires_at=timezone.now() + datetime.timedelta(days=14),
        )
    autopay._failed(attempt, "insufficient_funds")
    monkeypatch.setattr(autopay, "review_cents", lambda: 0)
    monkeypatch.setattr(autopay_review, "status", lambda _review: outcome)
    with system_access("t"):
        assert (autopay._retry_on(autopay.state(attempt.account_id)) is not None) is promised


def test_no_retry_is_promised_when_its_fee_takes_it_to_the_board(client, aw, monkeypatch):
    """Release 0.166 review SIR-503: over the limit on the new method, with no review yet."""
    from core.scoping import system_access

    _enrol(client, aw, "card")
    _post_dues(aw)
    attempt = _unsent(aw, monkeypatch)
    autopay._failed(attempt, "insufficient_funds")
    with system_access("t"):
        st = autopay.state(attempt.account_id)
        base = autopay._still_to_pay(attempt, st)
        monkeypatch.setattr(autopay, "review_cents", lambda: base)
        monkeypatch.setattr(autopay.fees, "surcharge", lambda _base, _method: 0)
        assert autopay._retry_on(st) is not None
        monkeypatch.setattr(autopay.fees, "surcharge", lambda _base, _method: 1)
        assert autopay._retry_on(st) is None


def test_a_cheaper_method_after_the_boards_approval_keeps_the_retry_date(client, aw, monkeypatch):
    """Stand-in SIR-5954: only more than the board approved goes back to it."""
    import dataclasses

    from core.scoping import system_access
    from payments.models import AutopayReview

    st, yearly = _declined_year(client, aw, monkeypatch)
    failure = autopay.AutopayEvent.objects.unscoped("t").get(attempt=yearly, kind="failed")
    st = dataclasses.replace(st, last_failure=failure)
    monkeypatch.setattr(autopay, "review_cents", lambda: 0)
    with system_access("t"):
        review = _second_try_review(yearly, outcome="approved")
        rows = AutopayReview.objects.filter(pk=review.pk)
        assert rows.get().created_at > failure.created_at
        monkeypatch.setattr(autopay, "_still_to_pay", lambda _attempt, _st: 1_000)
        # The decline as it stands when it came after the board's approval.
        after = SimpleNamespace(
            attempt=failure.attempt,
            code=failure.code,
            account_id=failure.account_id,
            created_at=review.created_at + datetime.timedelta(seconds=1),
        )
        earlier = dataclasses.replace(st, last_failure=after)
        assert autopay._retry_on(earlier) is None  # $10.00, and the board approved $1.03
        monkeypatch.setattr(autopay, "_still_to_pay", lambda _attempt, _st: 100)
        monkeypatch.setattr(autopay.fees, "surcharge", lambda base, method: 0)
        assert autopay._retry_on(earlier) is not None


def test_a_new_method_still_shows_the_second_try(client, aw, monkeypatch):
    """#468 SIR-5304: My account named next year's payment instead."""
    from core.scoping import system_access

    _enrol(client, aw, "card")
    _post_dues(aw)
    attempt = _unsent(aw, monkeypatch)
    autopay._failed(attempt, "insufficient_funds")
    with system_access("t"):
        before = autopay._retry_on(autopay.state(attempt.account_id))
    _enrol(client, aw, "card")
    with system_access("t"):
        st = autopay.state(attempt.account_id)
        assert st.last_failure is None and before is not None
        assert autopay._retry_on(st) == before


def test_a_changed_method_waits_out_the_boards_pause(client, aw, second, monkeypatch):
    """BUG-003: no failed try, and no retry promised, while paused."""
    _enrol(client, aw, "card")
    _post_dues(aw)
    attempt = _unsent(aw, monkeypatch)
    _enrol(client, aw, "card")
    later = timezone.now() + datetime.timedelta(hours=2)
    autopay_pause.pause(actor=aw["board"], request=fresh(aw["board"]), reason="Wrong amount")
    autopay.poll_attempts(later)
    attempt.checkout.refresh_from_db()
    assert attempt.checkout.state == "open"
    action = autopay_pause.propose_resume(actor=aw["board"], request=fresh(aw["board"]))
    delayed.agree(action, actor=second, request=fresh(second))
    autopay.poll_attempts(later)
    attempt.checkout.refresh_from_db()
    assert attempt.checkout.state == "failed"


def test_with_a_sale_ahead_only_monthly_payments_can_be_set_up(client, aw):
    """SIR-1506, SIR-1507: a declined card can be replaced until the sale."""
    _enrol(client, aw, "card")
    account = _sale_in(aw, 40)
    _enrol(client, aw, "card")
    assert autopay.state(account.pk).status == autopay.ON
    with pytest.raises(autopay.AutopayError, match="yearly payment can't be set up"):
        autopay.change_schedule(aw["owner"], aw["lot"], schedule=autopay.ANNUAL, annual_month=6)
    assert autopay.state(account.pk).schedule == autopay.MONTHLY


def test_getting_started_knows_autopay_is_on_with_a_sale_ahead(client, aw):
    """SIR-1505: it looked at the buyer's next account."""
    from community import checklist
    from community.models import Account
    from core import policy
    from core.scoping import system_access

    _enrol(client, aw, "card")
    account = _sale_in(aw, 40)
    with system_access("t"):
        Account.objects.create(lot=aw["lot"], number="NEXT-1", opened_on=account.closed_on)
    lots, on = checklist._autopay_offer(aw["owner"], policy.roles_for(aw["owner"]), None)
    assert lots == [aw["lot"].pk] and on


def _yearly_review(account):
    from core.scoping import system_access
    from payments import autopay_review

    with system_access("t"):
        return autopay_review.hold(
            account,
            schedule=autopay.ANNUAL,
            period="2027",
            covers_from="2027-01",
            covers_through="2027-12",
            method="credit",
            base=240000,
            surcharge=7200,
            limit=50000,
        )


def _waiting_yearly(client, aw):
    from core.scoping import system_access

    _enrol(client, aw, "card")
    with system_access("t"):
        autopay.change_schedule(aw["owner"], aw["lot"], schedule=autopay.ANNUAL, annual_month=6)
    return _yearly_review(_account(aw["lot"]))


def test_a_yearly_payment_waiting_for_the_board_is_closed_by_a_sale(
    client, aw, django_capture_on_commit_callbacks
):
    """SIR-1503: it could still be approved, and nothing was ever charged."""
    from django.core import mail

    from payments import autopay_review
    from payments import services as payment_services

    review = _waiting_yearly(client, aw)
    _sale_in(aw, 40)
    mail.outbox.clear()
    with django_capture_on_commit_callbacks(execute=True):
        payment_services.ownership_changed(aw["lot"].pk)
        payment_services.ownership_changed(aw["lot"].pk)
    assert autopay_review.status(review) == autopay_review.CLOSED
    (sent,) = mail.outbox
    assert "yearly payment will not be charged" in sent.subject
    assert "A sale of" in sent.body and "stay set up once a year" not in sent.body
    assert "paid automatically instead" in sent.body
    # When the sale falls through, that year is still not made (SIR-1755).
    assert autopay_review.stopped_years(review.account_id) == {"2027"}


def test_a_sale_today_tells_the_seller_never_the_buyer(
    client, aw, django_capture_on_commit_callbacks
):
    """SIR-1101/SIR-1601: the buyers were the home's owners by then."""
    from django.core import mail

    from core.scoping import system_access
    from payments import autopay_review

    review = _waiting_yearly(client, aw)
    buyer = make_member()
    with system_access("t"):
        person = buyer.person
    mail.outbox.clear()
    with django_capture_on_commit_callbacks(execute=True):
        community.transfer_lot(
            aw["lot"], new_owners=[person], transfer_date=timezone.localdate(), actor=SYSTEM
        )
    assert autopay_review.status(review) == autopay_review.CLOSED
    told = [m for m in mail.outbox if "yearly payment will not be charged" in m.subject]
    assert {a for m in told for a in m.to + m.bcc} == {aw["owner"].email}
    assert all("please ask the board" in m.body for m in told)
    assert not any("paid automatically instead" in m.body for m in told)


def _approved_yearly(client, aw):
    """A payer who pays yearly, with this year's payment approved, not made."""
    from core.scoping import system_access
    from payments import autopay_review

    review = _waiting_yearly(client, aw)
    with system_access("t"):
        autopay_review._decide(review, autopay_review.APPROVED, user=aw["board"])
    return review


def test_an_approved_yearly_payment_not_made_yet_is_told_too(
    client, aw, django_capture_on_commit_callbacks
):
    """SIR-1104/SIR-1603: approved during the pause, then dropped in silence.
    SIR-1703: once told, it isn't made after all when the sale falls through."""
    from django.core import mail

    from community.models import Account
    from core.scoping import system_access
    from payments import autopay_review
    from payments import services as payment_services
    from payments.models import PaymentAlert

    review = _approved_yearly(client, aw)
    with system_access("t"):
        assert autopay.covered_by_annual(review.account_id, "2027-03")
    _sale_in(aw, 40)
    mail.outbox.clear()
    with django_capture_on_commit_callbacks(execute=True):
        payment_services.ownership_changed(aw["lot"].pk)
        payment_services.ownership_changed(aw["lot"].pk)
    assert len([m for m in mail.outbox if "yearly payment" in m.subject]) == 1
    alerts = PaymentAlert.objects.unscoped("t").filter(key=f"sale-review-{review.pk}")
    assert alerts.count() == 1
    Account.objects.unscoped("t").filter(pk=review.account_id).update(closed_on=None)
    assert autopay_review.status(review) == autopay_review.CLOSED
    assert autopay_review.stopped_years(review.account_id) == {"2027"}
    assert autopay_review.approved_uncharged() == []
    assert autopay.charge_approved() == 0
    with system_access("t"):  # its months are paid one by one
        assert not autopay.covered_by_annual(review.account_id, "2027-03")


def test_a_sale_says_nothing_about_a_year_the_payer_dropped_before(
    client, aw, django_capture_on_commit_callbacks
):
    """SIR-1705: they pay monthly by then."""
    from django.core import mail

    from core.scoping import system_access
    from payments import services as payment_services
    from payments.models import PaymentAlert

    review = _approved_yearly(client, aw)
    with system_access("t"):
        autopay.change_schedule(aw["owner"], aw["lot"], schedule=autopay.MONTHLY)
    _sale_in(aw, 40)
    mail.outbox.clear()
    with django_capture_on_commit_callbacks(execute=True):
        payment_services.ownership_changed(aw["lot"].pk)
    assert not [m for m in mail.outbox if "yearly payment" in m.subject]
    alerts = PaymentAlert.objects.unscoped("t").filter(key=f"sale-review-{review.pk}")
    assert not alerts.exists()


def test_a_sale_closes_a_waiting_year_after_automatic_payments_were_turned_off(
    client, aw, django_capture_on_commit_callbacks
):
    """SIR-1201/SIR-1701: it stayed waiting and its end was told to the buyer."""
    from django.core import mail

    from payments import autopay_review
    from payments import services as payment_services

    review = _waiting_yearly(client, aw)
    client.post(reverse("autopay_cancel", args=[aw["lot"].pk]))
    _sale_in(aw, 40)
    mail.outbox.clear()
    with django_capture_on_commit_callbacks(execute=True):
        payment_services.ownership_changed(aw["lot"].pk)
    assert autopay_review.status(review) == autopay_review.CLOSED
    assert not [m for m in mail.outbox if "yearly payment" in m.subject]


def test_the_sale_email_promises_nothing_while_the_board_paused_all(
    client, aw, monkeypatch, django_capture_on_commit_callbacks
):
    """SIR-1205."""
    from django.core import mail

    from payments import autopay_pause
    from payments import services as payment_services

    _waiting_yearly(client, aw)
    _sale_in(aw, 40)
    monkeypatch.setattr(autopay_pause, "paused_now", lambda: True)
    mail.outbox.clear()
    with django_capture_on_commit_callbacks(execute=True):
        payment_services.ownership_changed(aw["lot"].pk)
    (sent,) = [m for m in mail.outbox if "yearly payment" in m.subject]
    assert "paid automatically instead" not in sent.body
    assert "Please pay each month" in sent.body


def test_a_sale_says_nothing_to_a_payer_who_started_over_monthly(
    client, aw, django_capture_on_commit_callbacks
):
    """SIR-1255/SIR-1756, SIR-1254: the yearly review is the old set-up's."""
    from django.core import mail

    from core.scoping import system_access
    from payments import autopay_review
    from payments import services as payment_services

    review = _waiting_yearly(client, aw)
    client.post(reverse("autopay_cancel", args=[aw["lot"].pk]))
    _enrol(client, aw, "card")
    import dataclasses

    yearly_again = dataclasses.replace(
        autopay.state(review.account_id), schedule=autopay.ANNUAL, annual_month=6
    )
    with system_access("t"):  # nor does it hold the new set-up's months
        assert not autopay.covered_by_annual(review.account_id, "2027-03", yearly_again)
    _sale_in(aw, 40)
    mail.outbox.clear()
    with django_capture_on_commit_callbacks(execute=True):
        payment_services.ownership_changed(aw["lot"].pk)
    assert autopay_review.status(review) == autopay_review.CLOSED
    assert not [m for m in mail.outbox if "yearly payment" in m.subject]


def test_a_year_a_sale_stopped_is_not_made_when_it_now_costs_less(client, aw, monkeypatch):
    """SIR-1252/SIR-1754: under the review limit nobody would have looked."""
    from core.scoping import system_access

    _enrol(client, aw, "card")
    _post_dues(aw)
    account = _account(aw["lot"])
    st = autopay.state(account.pk)
    year = aw["period"][:4]
    covers = {"covers_from": aw["period"], "covers_through": autopay._add(aw["period"], 11)}
    from payments import autopay_review

    monkeypatch.setattr(autopay_review, "stopped_years", lambda pk: {year})
    monkeypatch.setattr(autopay, "review_cents", lambda: 10_000_000)
    with system_access("t"):
        assert (
            autopay._charge(account, st, year, try_number=1, schedule=autopay.ANNUAL, **covers)
            is None
        )
    assert _intent_posts(aw["fake"]) == []


def test_a_co_owner_who_left_earlier_or_starts_later_is_not_emailed(aw):
    """SIR-1202/SIR-1702, SIR-1251/SIR-1752: they have a sign-in, not a share."""
    from community.models import Ownership
    from core.scoping import system_access

    account = _account(aw["lot"])
    former, seller = make_member(), make_member()
    today = timezone.localdate()
    with system_access("t"):
        for user, end in ((former, today - datetime.timedelta(days=700)), (seller, today)):
            Ownership.objects.create(
                person=user.person,
                lot=aw["lot"],
                account=account,
                start_date=today - datetime.timedelta(days=900),
                end_date=end,
            )
        Ownership.objects.create(
            person=make_member().person,
            lot=aw["lot"],
            account=account,
            start_date=today + datetime.timedelta(days=30),
        )
    assert autopay.payer_emails(account.pk) == {aw["owner"].email}
    _sale_in(aw, 0)
    assert autopay.payer_emails(account.pk) == {aw["owner"].email, seller.email}


def test_a_payment_that_fails_after_the_sale_is_told_to_the_seller(
    client, aw, monkeypatch, django_capture_on_commit_callbacks
):
    """SIR-1704: the buyer was told the seller's amount and to pay it."""
    from django.core import mail

    from core.scoping import system_access
    from payments.models import PaymentAlert

    _enrol(client, aw, "card")
    _post_dues(aw)
    attempt = _unsent(aw, monkeypatch)
    buyer = make_member()
    with system_access("t"):
        person = buyer.person
    community.transfer_lot(
        aw["lot"], new_owners=[person], transfer_date=timezone.localdate(), actor=SYSTEM
    )
    mail.outbox.clear()
    with django_capture_on_commit_callbacks(execute=True):
        autopay._failed(attempt, "insufficient_funds")
    (sent,) = [m for m in mail.outbox if "didn't go through" in m.subject]
    assert set(sent.to + sent.bcc) == {aw["owner"].email}
    # No second try is promised, and the board knows (SIR-1751).
    assert "once more" not in sent.body and "ask the board" in sent.body
    key = f"failed-after-sale-{attempt.pk}"
    assert PaymentAlert.objects.unscoped("t").filter(key=key).exists()


def test_a_yearly_set_up_finished_after_the_sale_is_recorded_starts_nothing(
    client, aw, django_capture_on_commit_callbacks
):
    """SIR-1604: it would have charged monthly, which nobody agreed to.
    SIR-1707: the payer is told, and what they can do instead."""
    from django.core import mail

    from payments.models import AutopaySetup, SetupState
    from payments.tests.test_autopay import _start

    setup = _start(client, aw, "card")
    AutopaySetup.objects.unscoped("t").filter(pk=setup.pk).update(
        schedule=autopay.ANNUAL, annual_month=6
    )
    account = _sale_in(aw, 40)
    aw["fake"].complete_setup(setup.session_id)
    mail.outbox.clear()
    with django_capture_on_commit_callbacks(execute=True):
        page = client.get(
            reverse("autopay_return", args=[setup.pk]),
            {"session_id": setup.session_id},
            follow=True,
        )
    assert "so a yearly payment can&#x27;t be set up" in page.content.decode()
    (sent,) = [m for m in mail.outbox if "were not set up" in m.subject]
    assert sent.to + sent.bcc == [aw["owner"].email] and "until the sale" in sent.body
    assert autopay.state(account.pk).status == autopay.OFF
    assert AutopaySetup.objects.unscoped("t").get(pk=setup.pk).state != SetupState.DONE


def test_a_year_that_failed_holds_nothing_once_the_payer_pays_monthly(client, aw, monkeypatch):
    """SIR-1002, SIR-1602: also on the same card, declined only for now."""
    import dataclasses

    from core.scoping import system_access

    _enrol(client, aw, "card")
    _post_dues(aw)
    attempt = _unsent(aw, monkeypatch)
    yearly = _yearly(aw, attempt)
    autopay._failed(yearly, "not_sent")
    monthly = autopay.state(attempt.account_id)
    yearly_payer = dataclasses.replace(monthly, schedule=autopay.ANNUAL)
    with system_access("t"):
        assert autopay.covered_by_annual(attempt.account_id, aw["period"], yearly_payer)
        assert not autopay.covered_by_annual(attempt.account_id, aw["period"], monthly)


def test_no_new_try_is_promised_for_a_year_that_is_no_longer_paid(
    client, aw, monkeypatch, django_capture_on_commit_callbacks
):
    """SIR-1102, SIR-1706: the page and the email still named a day after the
    switch to monthly. The months go on."""
    import dataclasses

    from django.core import mail

    from core.scoping import system_access

    _enrol(client, aw, "card")
    _post_dues(aw)
    yearly = _yearly(aw, _unsent(aw, monkeypatch))
    mail.outbox.clear()
    with django_capture_on_commit_callbacks(execute=True):
        autopay._failed(yearly, "insufficient_funds")
    (sent,) = [m for m in mail.outbox if "didn't go through" in m.subject]
    assert "once more" not in sent.body and "paused" not in sent.body
    assert "Please pay now" not in sent.body and "each month" in sent.body  # SIR-1753
    monthly = autopay.state(yearly.account_id)
    assert monthly.status == autopay.ON
    monkeypatch.setattr(autopay, "review_cents", lambda: 1_000_000)  # the year needs none
    with system_access("t"):
        assert autopay._retry_on(dataclasses.replace(monthly, schedule=autopay.ANNUAL))
        assert autopay._retry_on(dataclasses.replace(monthly, schedule=autopay.MONTHLY)) is None


def test_the_next_payment_is_last_months_while_its_week_is_open(client, aw, monkeypatch):
    """SIR-1508."""
    import dataclasses

    from core.scoping import system_access

    _enrol(client, aw, "card")
    account = _account(aw["lot"])
    old = timezone.now() - datetime.timedelta(days=400)
    real = autopay.state
    monkeypatch.setattr(
        autopay, "state", lambda pk: dataclasses.replace(real(pk), since=old, schedule_since=old)
    )
    january = datetime.date(2028, 1, 2)
    monkeypatch.setattr(autopay, "_due_day", lambda at=None: 28)
    monkeypatch.setattr(autopay, "_from_day", lambda: january)
    st = dataclasses.replace(autopay.state(account.pk), schedule=autopay.ANNUAL, annual_month=12)
    with system_access("t"):
        assert autopay.next_annual_date(account, st) == january
    monkeypatch.setattr(autopay, "_from_day", lambda: datetime.date(2028, 1, 10))
    with system_access("t"):
        assert autopay.next_annual_date(account, st) == datetime.date(2028, 12, 28)
    monkeypatch.setattr(autopay, "_from_day", lambda: january)
    monkeypatch.setattr(autopay, "amount_for", lambda lot, acct, period: (None, 0))
    monkeypatch.setattr(autopay, "_posted", lambda acct, period: False)
    monkeypatch.setattr(autopay, "_monthly_after_credit", lambda acct, cents: 20000)
    with system_access("t"):
        when, _base, _fee, due_on = autopay._next_monthly(account, autopay.state(account.pk))
        assert (when, due_on) == (january, datetime.date(2027, 12, 28))
        # The year shown is the one charged: from December (SIR-1605).
        seen = []
        monkeypatch.setattr(
            autopay, "annual_window", lambda acct, period: seen.append(period) or (period, period)
        )
        autopay._next_annual(account, st)
        assert seen == ["2027-12"]


def test_a_month_not_due_yet_is_never_asked_for(client, aw, monkeypatch):
    """SIR-1509: with automatic payments off the current month was counted."""
    from core.scoping import system_access

    _enrol(client, aw, "card")
    _post_dues(aw)
    attempt = _unsent(aw, monkeypatch)
    yearly = _yearly(aw, attempt)
    _expire(attempt)
    client.post(reverse("autopay_cancel", args=[aw["lot"].pk]))
    monkeypatch.setattr(autopay, "_due_day", lambda at=None: 28)
    with system_access("t"):
        assert autopay._owed_now(yearly, 1, aw["due"].replace(day=5)) == 0
        assert autopay._owed_now(yearly, 1, aw["due"].replace(day=28)) > 0


def test_a_seller_never_pays_an_installment_due_after_the_sale(client, aw, monkeypatch):
    """0.161 review BUG-001: it posts to the buyers' account."""
    from core.scoping import system_access
    from ledger import services as ledger

    account = _account(aw["lot"])
    asked = []

    def upcoming(lot_id, account_id, end, since):
        asked.append(end)
        return 5000

    monkeypatch.setattr(ledger, "special_installments_not_posted", upcoming)
    today = timezone.localdate()
    monkeypatch.setattr(autopay, "_today", lambda: today)
    period = f"{today:%Y-%m}"
    with system_access("t"):
        assert autopay.installment_amount(aw["lot"].pk, account.pk, period)[1] == 5000
        assert asked == [autopay._month_end(period)]
        _sale_in_place(account, 0)
        assert autopay.installment_amount(aw["lot"].pk, account.pk, period)[1] == 0
        later = autopay._add(period, 2)
        _sale_in_place(account, 20)
        autopay.installment_amount(aw["lot"].pk, account.pk, later)
    assert asked[-1] == today + datetime.timedelta(days=19)


def test_a_returned_yearly_bank_payment_holds_no_months(client, aw, monkeypatch):
    """0.161 review BUG-002: its checkout still says paid, so none of the twelve
    months was ever charged again."""
    from core.scoping import system_access

    _enrol(client, aw, "card")
    _post_dues(aw)
    attempt = _unsent(aw, monkeypatch)
    yearly = _yearly(aw, attempt, state="paid")
    with system_access("t"):
        monthly = autopay.state(attempt.account_id)
        assert autopay.covered_by_annual(attempt.account_id, aw["period"], monthly)
        autopay._failed(yearly, "returned")
        assert not autopay.covered_by_annual(attempt.account_id, aw["period"], monthly)
        assert autopay.annual_coverage_end(attempt.account_id) == ""


def test_a_failed_year_promises_no_months_once_automatic_payments_are_off(
    client, aw, monkeypatch, django_capture_on_commit_callbacks
):
    """0.161 review BUG-004: the email said each month was paid on its own."""
    from django.core import mail

    _enrol(client, aw, "card")
    _post_dues(aw)
    yearly = _yearly(aw, _unsent(aw, monkeypatch))
    client.post(reverse("autopay_cancel", args=[aw["lot"].pk]))
    mail.outbox.clear()
    with django_capture_on_commit_callbacks(execute=True):
        autopay._failed(yearly, "insufficient_funds")
    (sent,) = [m for m in mail.outbox if "didn't go through" in m.subject]
    assert "each month is paid" not in sent.body and "Please pay now" in sent.body


def test_someone_removed_from_the_home_is_not_told_about_its_sale(aw):
    """0.161 review EXP-001."""
    account = _account(aw["lot"])
    casey = make_member()
    assert casey.email in autopay.payer_emails(account.pk, casey)
    assert casey.email not in autopay.payer_emails(account.pk, casey, still_pays=True)
    assert aw["owner"].email in autopay.payer_emails(account.pk, aw["owner"], still_pays=True)


# (Declined for now, the second try holds them on: test_a_year_declined_for_now_holds_...)
@pytest.mark.parametrize(("state", "code"), [("paid", "returned"), ("failed", "expired_card")])
def test_a_returned_yearly_payment_the_board_approved_holds_no_months(
    client, aw, monkeypatch, state, code
):
    """0.161 review SIR-502, SIR-551: its approval held them, for a payer who stays yearly."""
    import dataclasses
    from types import SimpleNamespace

    from core.scoping import system_access
    from payments.models import AutopayReview, AutopayReviewDecision

    _enrol(client, aw, "card")
    _post_dues(aw)
    attempt = _unsent(aw, monkeypatch)
    paid = _yearly(aw, attempt, state=state)
    with system_access("t"):
        review = AutopayReview.objects.create(
            lot_id=paid.lot_id,
            account_id=paid.account_id,
            schedule=autopay.ANNUAL,
            period=paid.period,
            covers_from=paid.covers_from,
            covers_through=paid.covers_through,
            method="card",
            base_cents=1,
            surcharge_cents=0,
            total_cents=1,
            limit_cents=0,
            expires_at=timezone.now() + datetime.timedelta(days=1),
        )
        AutopayReviewDecision.objects.create(review=review, outcome="approved")
        yearly = dataclasses.replace(autopay.state(paid.account_id), schedule=autopay.ANNUAL)
        assert autopay.covered_by_annual(paid.account_id, aw["period"], yearly)
        autopay._failed(paid, code)
        # The payer sets up a new method, still once a year.
        newer = SimpleNamespace(created_at=timezone.now(), user=aw["owner"])
        yearly = dataclasses.replace(yearly, method=newer)
        assert not autopay.covered_by_annual(paid.account_id, aw["period"], yearly)


def test_a_contact_whose_access_ends_with_the_sale_hears_of_it(aw):
    """0.161 review SIR-505: they paid until that day; one removed before did not."""
    from community.models import AccountContact, ContactKind, Person
    from core.scoping import system_access

    account = _account(aw["lot"])
    casey = make_member()
    today = timezone.localdate()
    with system_access("t"):
        person = Person.objects.filter(user=casey).first() or Person.objects.create(
            user=casey, full_name="Casey Hill"
        )
        contact = AccountContact.objects.create(
            account=account,
            person=person,
            kind=ContactKind.AUTHORIZED,
            start_date=today - datetime.timedelta(days=30),
            end_date=today,
        )
    _sale_in_place(account, 0)
    assert casey.email in autopay.payer_emails(account.pk, casey, still_pays=True)
    with system_access("t"):
        AccountContact.objects.filter(pk=contact.pk).update(
            end_date=today - datetime.timedelta(days=5)
        )
    assert casey.email not in autopay.payer_emails(account.pk, casey, still_pays=True)


def test_the_retry_date_is_shown_again_once_the_board_approved_it(client, aw, monkeypatch):
    """#510: the review of the second try hid the date for good."""
    import dataclasses

    from core.scoping import system_access

    st, yearly = _declined_year(client, aw, monkeypatch)
    failure = autopay.AutopayEvent.objects.unscoped("t").get(attempt=yearly, kind="failed")
    st = dataclasses.replace(st, last_failure=failure)
    monkeypatch.setattr(autopay, "_still_to_pay", lambda _attempt, _st: 100)
    monkeypatch.setattr(autopay.fees, "surcharge", lambda base, method: 0)
    with system_access("t"):
        _second_try_review(yearly, outcome="approved")
        assert autopay._retry_on(st) is not None


def test_a_lapsed_notice_is_sent_again_only_to_those_it_never_reached(
    client, aw, monkeypatch, django_capture_on_commit_callbacks, settings
):
    """#535: a co-owner who joined later got it too; and a server that stopped between the
    board's alert and an owner's email left nothing that said it hadn't gone."""
    from django.core import mail

    from comms.bounces import address_hash
    from comms.models import EmailSendFailure, HeldMessage
    from community.models import Ownership
    from core.scoping import system_access

    settings.EMAIL_BACKEND = "core.email.RedirectingBackend"
    settings.EMAIL_TRANSPORT_BACKEND = "django.core.mail.backends.locmem.EmailBackend"
    _declined_year(client, aw, monkeypatch)
    later = timezone.now() + datetime.timedelta(days=11)
    monkeypatch.setattr(autopay, "LAPSED_EMAIL_DAYS", 30)
    account, owner = _account(aw["lot"]), aw["owner"]
    second, joined = make_member(), make_member()

    def owns(user, at, starts=0):
        Ownership.objects.create(
            person=user.person,
            lot=aw["lot"],
            account=account,
            ownership_type="joint",
            start_date=timezone.localdate() + datetime.timedelta(days=starts),
            created_at=at,
        )

    with system_access("t"):
        owns(second, timezone.now())
        buyer = make_member()
        owns(buyer, timezone.now(), starts=5)  # recorded ahead: not an owner yet (#547)
    contact = make_member()  # pays for the home since, with no ownership of it
    payers = {owner.email, second.email, joined.email, contact.email, buyer.email}
    monkeypatch.setattr(autopay, "payer_emails", lambda *_a, **_kw: set(payers))

    def told(hours, *, stops=False):
        mail.outbox.clear()
        _at(monkeypatch, later + datetime.timedelta(hours=hours))
        with system_access("t"), django_capture_on_commit_callbacks(execute=not stops):
            autopay._tell_lapsed(later)
        found = [m.to[0] for m in mail.outbox if "yearly automatic payment was not" in m.subject]
        return sorted(found)

    assert told(0, stops=True) == []  # the server stopped right after the alert
    (alert,) = _alerts_named("year-not-retried-")
    with system_access("t"):
        owns(joined, alert.created_at + datetime.timedelta(hours=1))
    # Kept by the message hold: it waits there.
    held = HeldMessage.objects.create(channel="email", area="autopay_lapsed")
    assert told(26) == []
    HeldMessage.objects.filter(pk=held.pk).delete()
    # The owner's failed at an address corrected since; the second one's was never tried.
    with system_access("t"):
        EmailSendFailure.objects.create(
            ref="old-address",
            provider="smtp",
            mail_kind="account",
            about=f"{autopay.LAPSED_ABOUT}:{alert.pk}",
            person=owner.person,
            address_hashes=address_hash("before@example.com"),
            failed_at=later,
        )
    assert told(27) == sorted([owner.email, second.email])
    assert told(60) == []


def test_only_whom_the_hold_kept_a_notice_back_for_is_left_out(aw):
    """#547: another home's held notice stopped the retry for everybody."""
    from comms.models import HeldMessage, HeldPayload
    from core.scoping import system_access

    since, about = timezone.now() - datetime.timedelta(hours=1), f"{autopay.LAPSED_ABOUT}:7"
    owner = aw["owner"].person

    def held(source, person):
        row = HeldMessage.objects.create(channel="email", area=autopay.LAPSED_ABOUT)
        return HeldPayload.objects.create(held=row, source=source, person=person)

    with system_access("t"):
        assert autopay._held_for(about, since) == set()
        held(f"{autopay.LAPSED_ABOUT}:8", owner)
        assert autopay._held_for(about, since) == set()
        row = held(about, owner)
        assert autopay._held_for(about, since) == {owner.pk}
        row.delete()  # the board has decided: whose it was is gone
        assert autopay._held_for(about, since) is None


def test_owners_whose_email_failed_are_emailed_again(
    client, aw, monkeypatch, django_capture_on_commit_callbacks, settings
):
    """#510: the board's alert counted as proof that the owners were emailed."""
    from django.core import mail

    from core.scoping import system_access

    settings.EMAIL_BACKEND = "core.email.RedirectingBackend"  # which records each send
    locmem = "django.core.mail.backends.locmem.EmailBackend"
    settings.EMAIL_TRANSPORT_BACKEND = locmem
    _declined_year(client, aw, monkeypatch)
    later = timezone.now() + datetime.timedelta(days=11)
    monkeypatch.setattr(autopay, "LAPSED_EMAIL_DAYS", 30)  # the alert is dated by the real clock
    payers = {"first@example.com"}
    monkeypatch.setattr(autopay, "payer_emails", lambda *_a, **_kw: set(payers))

    def told(hours, *, down=False):
        mail.outbox.clear()
        _at(monkeypatch, later + datetime.timedelta(hours=hours))
        settings.EMAIL_TRANSPORT_BACKEND = (
            "accounts.tests.test_login_polish.BrokenTransport" if down else locmem
        )
        with system_access("t"), django_capture_on_commit_callbacks(execute=True):
            autopay._tell_lapsed(later)
        return [m.to for m in mail.outbox if "yearly automatic payment was not" in m.subject]

    # The one owner's email fails, and again a day later; never every hour.
    assert told(0, down=True) == []
    assert _alerts_named("year-not-retried-")
    assert told(1) == []
    assert told(25, down=True) == [] and told(26) == []
    payers.add("second@example.com")  # was never due one: only a failed email is sent again
    on = autopay.state(None)
    with monkeypatch.context() as off:
        import dataclasses

        stopped = dataclasses.replace(on, status=autopay.OFF)
        off.setattr(autopay, "state", lambda _account: stopped)
        assert told(50) == []  # automatic payments were switched off since
    assert told(51) == [["first@example.com"]]
    assert told(80) == []  # it went
    # An address corrected after its email failed is written to in its place.
    payers.clear()
    payers.add("third@example.com")
    assert told(110) == [["third@example.com"]]
