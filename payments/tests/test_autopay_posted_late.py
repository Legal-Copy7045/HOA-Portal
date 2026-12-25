"""A month whose charge was posted after its automatic payment week (D-AUTOPAY-LATE):
the payers are told first, then it is charged once, a few days later. A fake stands in
for api.stripe.com."""

import datetime

import pytest
import time_machine
from django.core import mail
from django.core.mail.backends.base import BaseEmailBackend
from django.utils import timezone

from comms.models import OutgoingEmail
from core.policy import SYSTEM
from core.scoping import system_access
from ledger import services as ledger
from ledger import special_assessments as sa_service
from payments import autopay, autopay_review, opening_hold
from payments.models import AutopayAttempt, AutopayEvent, AutopayEventKind, AutopayReview
from payments.tests.test_autopay import _account, _enrol, _intent_posts, _post_dues
from payments.tests.test_autopay_installments import _levy

pytestmark = [pytest.mark.django_db, pytest.mark.usefixtures("fixed_day")]
LATE = 9  # days after the due day that the month is posted


class Refuses(BaseEmailBackend):
    """A mail service that takes nothing."""

    def send_messages(self, messages):
        raise OSError("refused")


@pytest.fixture
def on(aw, monkeypatch, settings, django_capture_on_commit_callbacks):
    """``on(n)``: the hourly charge run ``n`` days after the due day, its emails sent."""
    settings.EMAIL_BACKEND = "core.email.RedirectingBackend"  # which records each send
    settings.EMAIL_TRANSPORT_BACKEND = "django.core.mail.backends.locmem.EmailBackend"
    monkeypatch.setattr(autopay, "_today", timezone.localdate)

    def run(n: int, do=None):
        day = datetime.datetime.combine(aw["due"], datetime.time(12)) + datetime.timedelta(days=n)
        with (
            time_machine.travel(timezone.make_aware(day), tick=False),
            django_capture_on_commit_callbacks(execute=True),
        ):
            return do() if do else autopay.charge_due()

    return run


def _notices():
    with system_access("t"):
        return list(AutopayEvent.objects.filter(kind=AutopayEventKind.LATE))


def _pay_by_check(aw, cents: int, dues):
    return ledger.record_payment(
        lot=aw["lot"],
        amount_cents=cents,
        method="check",
        received_on=timezone.localdate(),
        reference="101",
        apply_to=[dues.pk],
        actor=aw["board"],
    )


def _told():
    return [m for m in mail.outbox if "is coming up" in m.subject]


def _day(aw, n: int) -> str:
    return autopay._date_text(aw["due"] + datetime.timedelta(days=n))


@pytest.mark.parametrize("method", ["card", "us_bank_account"])
def test_the_payer_is_told_and_then_charged_once(client, aw, on, method):
    _enrol(client, aw, method)
    on(LATE, lambda: _post_dues(aw))
    assert on(LATE) == 0 and not _intent_posts(aw["fake"])
    (message,) = _told()
    assert message.to == [aw["owner"].email]
    assert "$200.00" in message.body and _day(aw, LATE + autopay.NOTICE_DAYS) in message.body
    line = on(LATE + 1, lambda: autopay.status_line(aw["lot"].pk))
    assert autopay._short_date(aw["due"] + datetime.timedelta(days=LATE + 3)) in line["text"]
    for n in range(LATE, LATE + autopay.NOTICE_DAYS):
        assert on(n) == 0
    assert not _intent_posts(aw["fake"])
    assert on(LATE + autopay.NOTICE_DAYS) == 1
    for n in range(LATE + autopay.NOTICE_DAYS, 28):
        on(n)
    assert len(_intent_posts(aw["fake"])) == 1 and len(_told()) == 1
    with system_access("t"):
        assert AutopayAttempt.objects.get().period == aw["period"]


def test_nothing_is_charged_unless_the_email_went_out(client, aw, on, settings):
    _enrol(client, aw)
    on(LATE, lambda: _post_dues(aw))
    settings.EMAIL_TRANSPORT_BACKEND = f"{__name__}.Refuses"
    for n in range(LATE, LATE + 5):
        assert on(n) == 0
    assert not _told() and not _intent_posts(aw["fake"])
    settings.EMAIL_TRANSPORT_BACKEND = "django.core.mail.backends.locmem.EmailBackend"
    on(LATE + 5)
    assert _day(aw, LATE + 8) in _told()[0].body  # a new day, not the first one
    assert on(LATE + 7) == 0
    assert on(LATE + 8) == 1


def test_one_held_back_is_not_a_notice(client, aw, on):
    _enrol(client, aw)
    on(LATE, lambda: _post_dues(aw))
    on(LATE)
    with system_access("t"):
        (notice,) = AutopayEvent.objects.filter(kind=AutopayEventKind.LATE)
        assert autopay._was_told(notice)
        held = AutopayEvent.objects.create(
            lot=notice.lot, account=notice.account, kind=AutopayEventKind.LATE, code="2020-01"
        )
        OutgoingEmail.objects.create(
            ref="t-held",
            provider="held",
            mail_kind="notice",
            about=f"{autopay.POSTED_LATE_ABOUT}:{held.pk}",
        )
        assert not autopay._was_told(held)


def test_paid_by_hand_first_it_is_not_charged(client, aw, on):
    _enrol(client, aw)
    dues = on(LATE, lambda: _post_dues(aw))
    on(LATE)
    _pay_by_check(aw, 20_000, dues)
    for n in range(LATE + 1, LATE + 12):
        assert on(n) == 0
    assert not _intent_posts(aw["fake"]) and len(_told()) == 1


def test_turned_off_first_it_is_not_charged(client, aw, on):
    _enrol(client, aw)
    on(LATE, lambda: _post_dues(aw))
    on(LATE)
    on(LATE + 1, lambda: autopay.cancel(aw["owner"], aw["lot"]))
    for n in range(LATE + 1, LATE + 12):
        assert on(n) == 0
    assert not _intent_posts(aw["fake"])


def test_a_larger_amount_is_told_again(client, aw, on):
    _enrol(client, aw)
    dues = on(LATE, lambda: _post_dues(aw))
    part = _pay_by_check(aw, 5_000, dues)
    on(LATE)
    assert "$150.00" in _told()[0].body
    ledger.reverse_entry(part, reason="Bounced", actor=aw["board"])
    assert on(LATE + 3) == 0  # its day, but not for that amount
    assert "$200.00" in _told()[1].body
    assert on(LATE + 6) == 1


def test_a_week_missed_is_told_again(client, aw, on):
    """Automatic payments were paused by the board meanwhile, say."""
    _enrol(client, aw)
    on(LATE, lambda: _post_dues(aw))
    on(LATE)
    assert on(LATE + 11) == 0 and len(_told()) == 2
    assert on(LATE + 14) == 1


def test_posted_in_its_week_it_is_charged_as_usual(client, aw, on):
    _enrol(client, aw)
    on(5, lambda: _post_dues(aw))
    assert on(5) == 1 and not _told()


def test_posted_after_the_last_run_of_its_week(client, aw, on):
    _enrol(client, aw)
    on(autopay.CHARGE_WINDOW_DAYS, lambda: _post_dues(aw))
    assert on(autopay.CHARGE_WINDOW_DAYS + 1) == 0 and len(_told()) == 1
    assert on(autopay.CHARGE_WINDOW_DAYS + 4) == 1


def test_set_up_after_the_due_day_it_starts_with_the_next_month(client, aw, on):
    on(3, lambda: _enrol(client, aw))
    on(LATE, lambda: _post_dues(aw))
    for n in range(LATE, 28):
        assert on(n) == 0
    assert not _told()


def test_a_month_missed_long_ago_is_left_alone(client, aw, on):
    _enrol(client, aw)
    on(LATE, lambda: _post_dues(aw))
    assert on(LATE + autopay.POSTED_LATE_DAYS + 1) == 0 and not _told()


def test_a_yearly_payers_month_before_the_year_is_covered(client, aw, on):
    _enrol(client, aw)
    month = (aw["due"].month + 5) % 12 + 1
    autopay.change_schedule(aw["owner"], aw["lot"], schedule="annual", annual_month=month)
    on(LATE, lambda: _post_dues(aw))
    assert on(LATE) == 0 and len(_told()) == 1
    assert on(LATE + 3) == 1


def test_above_the_boards_limit_it_still_waits_for_the_board(client, aw, on, monkeypatch):
    _enrol(client, aw)
    monkeypatch.setattr(autopay, "review_cents", lambda: 10_000)
    on(LATE, lambda: _post_dues(aw))
    on(LATE)
    assert "The board approves" in _told()[0].body
    for n in range(LATE + 1, LATE + 9):
        assert on(n) == 0
    assert not _intent_posts(aw["fake"]) and len(_told()) == 1
    with system_access("t"):
        assert autopay_review.status(AutopayReview.objects.get()) == autopay_review.WAITING


def test_the_notice_changes_nothing_about_automatic_payments(client, aw, on):
    _enrol(client, aw)
    before = autopay.state(_account(aw["lot"]).pk)
    on(LATE, lambda: _post_dues(aw))
    on(LATE)
    assert len(_notices()) == 1 and autopay.state(_account(aw["lot"]).pk) == before


def test_one_told_near_the_limit_is_still_charged(client, aw, on):
    _enrol(client, aw)
    on(LATE, lambda: _post_dues(aw))
    last = LATE + autopay.POSTED_LATE_DAYS
    assert on(last) == 0 and len(_told()) == 1
    assert on(last + autopay.NOTICE_DAYS) == 1


def test_installments_wait_for_the_next_months_charge(client, aw, on):
    """Sent close together, the two charges would otherwise both pay the installment."""
    _enrol(client, aw, "us_bank_account")
    _levy(aw, aw["due"])
    autopay.set_installments(aw["owner"], aw["lot"], include=True)
    on(LATE, lambda: _post_dues(aw))
    on(LATE)
    assert "$200.00" in _told()[0].body
    assert on(LATE + autopay.NOTICE_DAYS) == 1
    with system_access("t"):
        attempt = AutopayAttempt.objects.select_related("checkout").get()
        assert attempt.checkout.base_cents == 20_000
        assert "installments" not in aw["fake"].posts()[-1]["body"]["description"]


def test_no_day_is_promised_while_the_homes_opening_balance_waits(client, aw, on, monkeypatch):
    _enrol(client, aw)
    on(LATE, lambda: _post_dues(aw))
    waiting = {aw["lot"].pk}
    monkeypatch.setattr(opening_hold, "waiting_lot_ids", lambda: waiting)
    assert on(LATE) == 0 and not _told()
    waiting.clear()
    assert on(LATE + 1) == 0 and len(_told()) == 1


def test_a_card_set_up_after_the_email_is_told_first(client, aw, on):
    _enrol(client, aw)
    on(LATE, lambda: _post_dues(aw))
    on(LATE)
    on(LATE + 1, lambda: _enrol(client, aw, "us_bank_account"))
    assert on(LATE + 3) == 0 and not _intent_posts(aw["fake"])
    assert len(_told()) == 2
    last = max(e.charge_on for e in _notices())
    assert on((last - aw["due"]).days) == 1


def test_one_never_sent_is_not_sent_again_once_paid_by_hand(client, aw, on, monkeypatch):
    """An open installment never makes the paid month look owed."""
    _enrol(client, aw)
    _levy(aw, aw["due"])
    autopay.set_installments(aw["owner"], aw["lot"], include=True)
    monkeypatch.setattr(autopay, "_submit", lambda *a, **kw: None)
    dues = on(LATE, lambda: _post_dues(aw))
    on(LATE)
    on(LATE + 3)
    with system_access("t"):
        attempt = AutopayAttempt.objects.select_related("checkout", "account", "lot").get()
    assert on(LATE + 3, lambda: autopay._still_due(attempt, timezone.now()))[0]
    monkeypatch.setattr(autopay, "month_amount", _with_more_installments(autopay.month_amount))
    on(LATE + 3, lambda: _pay_by_check(aw, 20_000, dues))
    assert not on(LATE + 3, lambda: autopay._still_due(attempt, timezone.now()))[0]


def _with_more_installments(real):
    def amount(*args, installments=False):
        views, cents = real(*args, installments=installments)
        return views, cents + (20_000 if installments else 0)

    return amount


def test_the_next_month_posted_too_is_not_called_unpaid(client, aw, on):
    _enrol(client, aw)
    following = aw["due"] + datetime.timedelta(days=32)

    def post():
        _post_dues(aw)
        before = autopay.shortfall(aw["lot"].pk)["left_cents"]
        ledger.post_monthly_assessments(year=following.year, month=following.month, actor=SYSTEM)
        return before, autopay.shortfall(aw["lot"].pk)["left_cents"]

    before, after = on(LATE, post)
    assert before == after == 15_000  # only the charges automatic payments never pay


def test_an_installment_the_next_month_takes_is_not_called_unpaid(client, aw, on):
    _enrol(client, aw)
    _levy(aw, aw["due"])
    autopay.set_installments(aw["owner"], aw["lot"], include=True)

    on(LATE, lambda: (_post_dues(aw), sa_service.post_due(today=timezone.localdate())))
    on(LATE)  # tells the payer: the month is then charged alone
    short = on(LATE + 1, lambda: autopay.shortfall(aw["lot"].pk))
    assert short["left_cents"] == 15_000  # only the charges automatic payments never pay


def test_a_friendly_reminder_leaves_out_the_month_about_to_be_charged(client, aw, on):
    """D-PRACTICE-YEAR: the payer was just told it is charged in a few days."""
    _enrol(client, aw)
    dues = on(LATE, lambda: _post_dues(aw))
    on(LATE)
    owed = {dues.pk: dues.amount_cents}
    assert on(LATE + 1, lambda: autopay.posted_late_pays(aw["lot"].pk, owed)) == dues.amount_cents
    assert on(LATE + 1, lambda: autopay.posted_late_pays(aw["lot"].pk, {})) == 0
    on(LATE + 1, lambda: _pay_by_check(aw, dues.amount_cents, dues))
    assert on(LATE + 2, lambda: autopay.posted_late_pays(aw["lot"].pk, {})) == 0


def test_without_an_automatic_payment_nothing_is_left_out(client, aw, on):
    dues = on(LATE, lambda: _post_dues(aw))
    owed = {dues.pk: dues.amount_cents}
    assert on(LATE + 1, lambda: autopay.posted_late_pays(aw["lot"].pk, owed)) == 0


def test_money_already_on_its_way_for_that_month_is_not_counted_twice(client, aw, on, monkeypatch):
    _enrol(client, aw)
    dues = on(LATE, lambda: _post_dues(aw))
    owed = {dues.pk: dues.amount_cents}
    monkeypatch.setattr(autopay, "_credit_and_on_the_way", lambda *a: 1500)
    left = on(LATE + 1, lambda: autopay.posted_late_pays(aw["lot"].pk, owed))
    assert left == dues.amount_cents - 1500
    monkeypatch.setattr(autopay, "_credit_and_on_the_way", lambda *a: dues.amount_cents)
    assert on(LATE + 1, lambda: autopay.posted_late_cents(aw["lot"].pk)) == {}


@pytest.mark.parametrize("why", ["setup", "opening", "paused"])
def test_a_month_that_is_not_charged_now_is_asked_for(client, aw, on, monkeypatch, why):
    _enrol(client, aw)
    on(LATE, lambda: _post_dues(aw))
    assert on(LATE + 1, lambda: autopay.posted_late_cents(aw["lot"].pk))
    if why == "setup":
        monkeypatch.setattr(autopay, "_no_real_money", lambda: True)
    elif why == "paused":
        monkeypatch.setattr("payments.autopay_pause.paused", lambda: True)
    else:
        monkeypatch.setattr(opening_hold, "waiting_lot_ids", lambda: {aw["lot"].pk})
    assert on(LATE + 1, lambda: autopay.posted_late_cents(aw["lot"].pk)) == {}
