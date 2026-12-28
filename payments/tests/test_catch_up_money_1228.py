"""Leftover fixes in payments and refunds, each named by the issue it closes. A fake
stands in for api.stripe.com. Fictional data only."""

import datetime
from types import SimpleNamespace

import pytest
import time_machine
from django.core import mail
from django.urls import reverse
from django.utils import timezone

from comms.models import BoardNotice, OutgoingEmail
from community import services as community
from community.models import Account
from community.tests.factories import make_member
from core.models import DelayedAction
from core.policy import SYSTEM
from core.scoping import system_access
from ledger import allocation, disbursements, opening_import
from ledger import services as ledger
from ledger.models import EntryKind, LedgerEntry
from payments import autopay, autopay_review, opening_hold, refund_requests, sync, tasks
from payments import services as payments
from payments.models import AlertKind, AutopayReview, PaymentAlert, StripeReconciliation
from payments.tests.test_autopay import _account, _enrol, _events, _intent_posts, _post_dues
from payments.tests.test_autopay_annual import _enrol as _enrol_yearly
from payments.tests.test_autopay_annual import _limit
from payments.tests.test_autopay_posted_late import LATE, _notices, _told, on  # noqa: F401
from payments.tests.test_bank_taken_back import _alerts, _paid
from payments.tests.test_go_live_autopay import _first_charge
from payments.tests.test_refund_hold import _open, _post_month, approved  # noqa: F401
from payments.tests.test_stripe import _paid as _paid_by_card

pytestmark = pytest.mark.django_db
ANSWER = "Board resolution (test)"


def _refund(w, refund_id: str, cents: int):
    """A refund made at Stripe, seen by the quarter-hour check."""
    w["fake"].refunds[w["payment"].charge_id] = [
        {"id": refund_id, "amount": cents, "status": "succeeded"}
    ]
    sync.poll_recorded()
    with system_access("t"):
        return PaymentAlert.objects.get(kind=AlertKind.REFUND, key=refund_id)


# --- Refunds ------------------------------------------------------------------------------------


def test_a_refund_of_another_amount_is_kept_until_the_board_records_it(approved):  # noqa: F811
    """#744: the money left the association; the next charge took its credit meanwhile."""
    dues = _post_month(approved)
    alert = _refund(approved, "re_test_1228a", 1_000)
    account = approved["payment"].entry.account_id
    assert refund_requests.held_by_account(approved["lot"].pk) == {account: 1_000}
    assert _open(approved) == {dues.pk: 16_000}
    payments.record_refund(alert, actor=approved["board"])
    assert refund_requests.held_by_account(approved["lot"].pk) == {}
    assert _open(approved) == {dues.pk: 16_000}  # the refund took what was kept for it


def test_closing_a_refund_item_with_a_note_frees_its_credit(approved, client):  # noqa: F811
    """#744: the month stayed open although no refund was to come any more."""
    dues = _post_month(approved)
    alert = _refund(approved, "re_test_1228b", 1_000)
    client.force_login(approved["board"])
    client.post(reverse("payment_alert_resolve", args=[alert.pk]), {"note": "Made in error"})
    assert _open(approved) == {dues.pk: 15_000}


def test_a_refund_after_a_reversal_only_asks_to_cancel_the_request(approved):  # noqa: F811
    """#744: the item asked to record a refund the account refuses."""
    ledger.reverse_entry(approved["payment"].entry, reason="Bank", actor=approved["board"])
    alert = _refund(approved, "re_test_1228c", 1_000)
    assert "there is nothing to record" in alert.detail
    assert "Record it on the home's account" not in alert.detail
    assert alert.detail.endswith("Cancel its approved refund request too.")


def test_a_surcharge_given_back_by_itself_leaves_the_request_open(client, w):
    """#796: it counted as a refund of another amount and stopped the approved one."""
    _paid_by_card(client, w, "credit", funding="credit")
    ledger.reverse_entry(w["c1"], reason="Charged in error", actor=w["board"])
    from payments.models import StripePayment

    with system_access("t"):
        payment = StripePayment.objects.select_related("lot", "entry", "checkout").get()
    req = refund_requests.propose(
        payment, account_cents=5_000, reason="Charged in error", actor=w["board"]
    )
    refund_requests.approve(req, actor=make_member(board=True))
    event = SimpleNamespace(stripe_id="re_test_1228d")
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(payments, "refund_portions", lambda _p: [(event, payment.surcharge_cents, 0)])
        got = refund_requests.on_refund_seen(payment, "re_test_1228d", payment.surcharge_cents)
    assert "nothing to record" in got["recorded"]
    assert refund_requests.status(req) == refund_requests.APPROVED
    assert not [s for s in refund_requests.steps(req) if s.kind == "mismatch"]


def test_a_day_with_an_unread_payment_is_not_called_done(client, w, monkeypatch):
    """#744: the next check looked back only to the day before."""
    _payment, ch_id = _paid(client, w)
    w["fake"].refunds[ch_id] = [{"id": "re_test_1228e", "amount": 1_000, "status": "succeeded"}]
    monkeypatch.setattr(sync, "_watch", lambda _p: 1 / 0)
    with pytest.raises(RuntimeError):
        sync.poll_recent_refunds(strict=True)
    sync.poll_recent_refunds()  # the quarter-hour check goes on as before


def test_one_unread_payment_does_not_stop_the_days_reconciliation(client, w, monkeypatch):
    """Release review SIR-511: every home's reconciliation stopped. The payment is asked about
    until it is read, however many days later and however old it is."""
    _payment, ch_id = _paid(client, w)
    refunded = timezone.now() + datetime.timedelta(days=sync.WATCH_DAYS + 10)
    w["fake"].refunds[ch_id] = [
        {
            "id": "re_test_1228f",
            "amount": 1_000,
            "status": "succeeded",
            "created": int(refunded.timestamp()),
        }
    ]
    days = 12
    with monkeypatch.context() as patch:
        patch.setattr(sync, "_watch", lambda _p: 1 / 0)
        for n in range(1, days):
            at = refunded + datetime.timedelta(days=n)
            with time_machine.travel(at, tick=False), pytest.raises(sync.PaymentsUnread):
                tasks.daily_sync(0)
            assert StripeReconciliation.objects.count() == n
    assert not _alerts(AlertKind.REFUND)
    with time_machine.travel(refunded + datetime.timedelta(days=days), tick=False):
        tasks.daily_sync(0)
    assert len(_alerts(AlertKind.REFUND)) == 1


def test_a_banks_question_answered_for_the_association_closes_its_item(client, w):
    """#744: "Dispute to answer" stayed on My items for good."""
    _payment, ch_id = _paid(client, w)
    w["fake"].take_back(ch_id, status="warning_needs_response")
    sync.poll_recorded()
    assert len(_alerts(AlertKind.DISPUTE, resolved_at=None)) == 1
    w["fake"].disputes[ch_id][0]["status"] = "warning_closed"
    sync.poll_recorded()
    assert _alerts(AlertKind.DISPUTE, resolved_at=None) == []
    assert "the payment stands" in _alerts(AlertKind.DISPUTE)[0].resolution


# --- A month posted late ------------------------------------------------------------------------


@pytest.mark.usefixtures("fixed_day")
def test_an_email_refused_for_a_week_goes_to_the_board(client, aw, on, settings):  # noqa: F811
    """#744: the month was asked for every day and nobody was told it was never paid."""
    _enrol(client, aw)
    on(LATE, lambda: _post_dues(aw))
    works = settings.EMAIL_TRANSPORT_BACKEND
    settings.EMAIL_TRANSPORT_BACKEND = "payments.tests.test_autopay_posted_late.Refuses"
    for n in range(LATE, LATE + autopay.LATE_TRIES + 3):
        assert on(n) == 0
    assert len(_notices()) == autopay.LATE_TRIES
    [alert] = _alerts(AlertKind.AUTOPAY)
    assert "was refused 7 times" in alert.detail and len(alert.detail) < 300
    settings.EMAIL_TRANSPORT_BACKEND = works
    assert on(LATE + 12) == 0 and not _told() and not _intent_posts(aw["fake"])


@pytest.mark.usefixtures("fixed_day")
def test_the_one_who_pays_has_to_be_the_one_told(client, aw, on):  # noqa: F811
    """#744: a co-owner's email counted, though the payer's own was refused."""
    _enrol(client, aw)
    on(LATE, lambda: _post_dues(aw))
    on(LATE)
    [notice] = _notices()
    with system_access("t"):
        assert OutgoingEmail.objects.filter(about__endswith=f":{notice.pk}").exists()
        assert autopay._was_told(notice) and autopay._was_told(notice, aw["owner"])
        assert not autopay._was_told(notice, make_member())


@pytest.mark.usefixtures("fixed_day")
def test_an_approved_month_also_waits_for_the_payers_email(client, aw, on, monkeypatch):  # noqa: F811
    """#744: the board's approval charged it although the email never arrived."""
    _enrol(client, aw)
    monkeypatch.setattr(autopay, "review_cents", lambda: 10_000)
    on(LATE, lambda: _post_dues(aw))
    on(LATE)
    on(LATE + 3)
    with system_access("t"):
        review = AutopayReview.objects.get()
    on(LATE + 3, lambda: autopay_review.approve(make_member(board=True), review.pk))
    with monkeypatch.context() as patch:
        patch.setattr(autopay, "_was_told", lambda *a, **k: False)
        assert on(LATE + 3, autopay.charge_approved) == 0
    assert not _intent_posts(aw["fake"])
    mail.outbox.clear()
    assert on(LATE + 3, autopay.charge_approved) == 0  # told again first
    assert mail.outbox and not any("The board approves" in m.body for m in mail.outbox)
    assert on(LATE + 3 + autopay.NOTICE_DAYS, autopay.charge_approved) == 1


@pytest.mark.usefixtures("fixed_day")
@pytest.mark.parametrize("why", ["balance to load", "setup mode", "grown"])
def test_no_day_is_promised_for_an_approved_month_that_is_not_charged(
    client,
    aw,
    on,  # noqa: F811
    monkeypatch,
    why,
):
    """Release review SIR-510: "it will be charged on March 9", and it wasn't."""
    _enrol(client, aw)
    monkeypatch.setattr(autopay, "review_cents", lambda: 10_000)
    on(LATE, lambda: _post_dues(aw))
    on(LATE)
    on(LATE + 3)
    with system_access("t"):
        review = AutopayReview.objects.get()
    on(LATE + 3, lambda: autopay_review.approve(make_member(board=True), review.pk))
    monkeypatch.setattr(autopay, "_was_told", lambda *a, **k: False)
    if why == "balance to load":
        monkeypatch.setattr(opening_hold, "waiting_lot_ids", lambda: {aw["lot"].pk})
    elif why == "setup mode":
        monkeypatch.setattr(autopay, "_no_real_money", lambda: True)
    else:
        monkeypatch.setattr(autopay, "_late_cost", lambda *a: (30_000, 0))
    told = len(_notices())
    assert on(LATE + 3, autopay.charge_approved) == 0
    assert len(_notices()) == told and not _intent_posts(aw["fake"])
    alerts = [a.detail for a in _alerts(AlertKind.AUTOPAY) if "it is now $300.00" in a.detail]
    assert len(alerts) == (why == "grown")


@pytest.mark.usefixtures("fixed_day")
def test_the_next_charge_shown_is_the_first_one(client, aw, monkeypatch):
    """#744: with two months posted late, the older one's day was shown."""
    _enrol(client, aw)
    today = autopay._from_day()
    days = {"2027-01": 5, "2027-02": 2}
    monkeypatch.setattr(autopay, "_posted_late", lambda *a: [(p, today) for p in days])
    monkeypatch.setattr(autopay, "_late_cost", lambda *a: (20_000, 0))
    monkeypatch.setattr(
        autopay,
        "_late_notice",
        lambda _account, period: type(
            "Notice",
            (),
            {
                "charge_on": today + datetime.timedelta(days=days[period]),
                "created_at": timezone.now() + datetime.timedelta(days=1),
                "amount_cents": 20_000,
            },
        )(),
    )
    monkeypatch.setattr(autopay, "_next_usual", lambda *a: None)
    monkeypatch.setattr(autopay, "_was_told", lambda *a, **k: True)
    account = _account(aw["lot"])
    with system_access("t"):
        first = autopay._next_monthly(account, autopay.state(account.pk))
    assert first[0] == today + datetime.timedelta(days=2)


# --- Opening balances ---------------------------------------------------------------------------


def _none_to_load(w):
    community.set_rule(key=opening_hold.NONE_RULE, value="true", citation=ANSWER, actor=w["board"])


def test_none_to_load_is_refused_while_a_file_waits(aw):
    """#744: one board member could overrule the file two members were agreeing on."""
    action = DelayedAction.objects.create(kind=opening_import.KIND, delay_hours=0, payload={})
    assert opening_import.pending() == action
    with pytest.raises(community.CommunityError, match="waiting for a second board member"):
        _none_to_load(aw)
    community.set_rule(
        key=opening_hold.NONE_RULE, value="false", citation=ANSWER, actor=aw["board"]
    )


def test_the_board_hears_that_there_are_none_to_load(aw):
    _none_to_load(aw)
    _none_to_load(aw)  # saved again unchanged: no second email
    told = BoardNotice.objects.filter(subject__contains="no opening balances to load")
    assert told.count() == 1


def test_the_board_reads_why_every_home_waits_again(aw):
    """#744: with every balance reversed, automatic payments stop without a word why."""
    _first_charge(aw, timezone.localdate())
    entry = ledger.post_credit(
        lot=aw["lot"],
        amount_cents=100,
        description=opening_import.WORDS,
        actor=SYSTEM,
        posted_on=timezone.localdate(),
        reference=f"{opening_import.REF_PREFIX}1",
    )
    assert opening_hold.board_words() == ""
    ledger.reverse_entry(entry, reason="Wrong file", actor=SYSTEM)
    assert opening_hold.board_words().startswith("Every opening balance loaded before was reversed")


# --- Recorded by hand after a restore -----------------------------------------------------------


def _by_hand(w, pi_id="pi_test1228", status="processing", livemode=False, home=""):
    w["fake"].intents[pi_id] = {
        "id": pi_id,
        "status": status,
        "livemode": livemode,
        "amount": 5_000,
        "metadata": {"lot_id": home or str(w["lot"].pk)},
        "latest_charge": None,
    }
    ledger.record_payment(
        lot=w["lot"],
        amount_cents=5_000,
        method="ach",
        received_on=timezone.localdate(),
        reference=pi_id,
        actor=w["board"],
    )
    return ledger.balance(w["lot"].pk)


def test_a_bank_payment_recorded_by_hand_that_fails_comes_off_the_account(client, w):
    """#808: after a restore the home stayed credited and nobody was told."""
    before = _by_hand(w)
    assert sync.poll_recorded_by_hand() == 0  # still on its way
    assert ledger.balance(w["lot"].pk) == before
    w["fake"].intents["pi_test1228"]["status"] = "requires_payment_method"
    assert sync.poll_recorded_by_hand() == 1 and sync.poll_recorded_by_hand() == 0
    assert ledger.balance(w["lot"].pk) == before + 5_000
    [alert] = _alerts(AlertKind.RETURNED)
    assert "did not go through; the payment was reversed" in alert.detail
    with system_access("t"):
        assert LedgerEntry.objects.filter(reverses__kind=EntryKind.PAYMENT).count() == 1


def test_every_entry_with_one_reference_has_its_own_item(client, w):
    """Release review SIR-512: the second one was reversed without telling the board."""
    _by_hand(w, status="canceled")
    assert sync.poll_recorded_by_hand() == 1
    _by_hand(w, status="canceled")  # recorded once more by mistake
    assert sync.poll_recorded_by_hand() == 1
    assert len(_alerts(AlertKind.RETURNED)) == 2


@pytest.mark.parametrize("case", ["paid", "test mode", "not Stripe's", "another home's"])
def test_nothing_else_recorded_by_hand_is_touched(client, w, case):
    before = _by_hand(
        w,
        status="succeeded" if case == "paid" else "canceled",
        livemode=case == "test mode",
        home="999999" if case == "another home's" else "",
    )
    if case == "not Stripe's":
        w["fake"].intents.clear()
    assert sync.poll_recorded_by_hand() == 0
    assert ledger.balance(w["lot"].pk) == before and not _alerts(AlertKind.RETURNED)


# --- What the books make of them ----------------------------------------------------------------


def test_credit_kept_for_a_refund_pays_nothing_in_a_look_back(approved):  # noqa: F811
    """#744: a month could look covered by a bank payment while part of it stays open."""
    dues = _post_month(approved)
    account = dues.account_id
    left = allocation.open_after(
        approved["lot"].pk, dues.posted_on, [(14_000, [])], account=account
    )
    assert left[dues.pk] == 6_000  # $10.00 due, and the $50.00 going back
    assert allocation.covered_by(dues, dues.posted_on, [(15_000, [])], account=account)


def test_a_moved_bank_payment_is_still_one_that_may_come_back(client, w):
    """#744: the refund page's note left it out once the board had moved it."""
    payment, _ch = _paid(client, w)
    lot = payment.lot
    community.transfer_lot(
        lot,
        new_owners=[make_member().person],
        transfer_date=timezone.localdate(),
        actor=SYSTEM,
    )
    with system_access("t"):
        entry = ledger.live_copy(payment.entry)
        other = Account.objects.filter(lot=lot).exclude(pk=entry.account_id).get()
    moved = ledger.reassign_entry(
        entry, account_id=other.pk, reason="The buyer's check", actor=w["board"]
    )
    with system_access("t"):
        assert [e.pk for e in disbursements.recent_returnable([other.pk])] == [moved.pk]


def test_a_yearly_payments_second_try_waits_for_the_first_charge_date_too(client, aw, monkeypatch):
    """#822: only its first try did, so a reversed month and a soft decline took a year."""
    aw["fake"].outcomes.clear()
    _limit(aw, 1_000_000)
    _enrol_yearly(client, aw)
    pm = _events()[0].payment_method_id
    aw["fake"].outcomes[pm] = ["decline:insufficient_funds"]
    autopay.run()
    sent = len(_intent_posts(aw["fake"]))
    assert sent == 1
    later = timezone.now() + datetime.timedelta(days=4)
    monkeypatch.setattr("ledger.go_live.awaiting_first_charge_date", lambda month: True)
    assert autopay.retry_due(later) == 0 and len(_intent_posts(aw["fake"])) == sent
    monkeypatch.setattr("ledger.go_live.awaiting_first_charge_date", lambda month: False)
    assert autopay.retry_due(later) == 1 and len(_intent_posts(aw["fake"])) == sent + 1
