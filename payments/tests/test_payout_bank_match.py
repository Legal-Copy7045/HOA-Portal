"""Reconciliation check (c): Stripe payouts must reach the bank (bank feed)."""

import datetime

import pytest
from django.utils import timezone

from community.tests.factories import make_member
from ledger.bankfeeds import services as bank
from ledger.models import BankTransaction
from payments.models import StripePayout
from payments.sync import check_payouts_against_bank

pytestmark = pytest.mark.django_db
TODAY = timezone.localdate()


def _payout(pid, cents, days_ago, status="paid"):
    return StripePayout.objects.create(
        payout_id=pid,
        amount_cents=cents,
        gross_cents=cents,
        arrival_date=TODAY - datetime.timedelta(days=days_ago),
        status=status,
    )


def _deposit(conn, n, cents, days_ago):
    BankTransaction.objects.create(
        connection=conn,
        bank_id=f"b{n}",
        posted_on=TODAY - datetime.timedelta(days=days_ago),
        amount_cents=cents,
        source="ofx",
    )


@pytest.fixture
def conn():
    account = bank.add_file_account(display_name="Operating", actor=make_member(board=True))
    _deposit(account, 0, 25, 60)  # the feed goes back further than any payout here
    return account


def test_no_bank_feed_means_nothing_to_compare():
    assert check_payouts_against_bank([_payout("po_1", 5000, 10)]) == []


def test_payouts_match_deposits_of_the_same_net_amount_once_each(conn):
    _deposit(conn, 1, 9700, 9)  # one day after arrival: fine
    _deposit(conn, 2, 4850, 0)  # keeps the feed current
    payouts = [_payout("po_1", 9700, 10), _payout("po_2", 9700, 8)]
    # Only one 97.00 deposit: the second payout is missing from the bank.
    assert check_payouts_against_bank(payouts) == [{"code": "payout_not_in_bank", "id": "po_2"}]


def test_wrong_amount_or_too_far_away_is_a_problem(conn):
    _deposit(conn, 1, 9699, 10)  # a cent short
    _deposit(conn, 2, 5000, 1)  # 9 days after the second payout's arrival
    _deposit(conn, 3, 1, 0)
    problems = check_payouts_against_bank([_payout("po_a", 9700, 10), _payout("po_b", 5000, 10)])
    assert {p["id"] for p in problems} == {"po_a", "po_b"}


def test_only_dates_the_feed_covers_and_paid_payouts_are_judged(conn):
    _deposit(conn, 1, 100, 5)  # the feed only runs to five days ago
    payouts = [
        _payout("po_recent", 9700, 3),  # feed not imported that far: not judged
        _payout("po_failed", 9700, 20, status="failed"),  # never reached the bank
    ]
    assert check_payouts_against_bank(payouts) == []


# --- Negative payouts (Stripe debits the bank) ---------------------------------------------


def _negative(pid, cents, days_ago):
    """A payout whose refunds and disputes exceed its payments: Stripe takes
    ``-cents`` from the bank."""
    return StripePayout.objects.create(
        payout_id=pid,
        amount_cents=cents,
        gross_cents=0,
        refunds_cents=-cents,
        arrival_date=TODAY - datetime.timedelta(days=days_ago),
        status="paid",
    )


def test_a_negative_payout_matches_the_banks_withdrawal_of_its_amount(conn):
    _deposit(conn, 1, -10_635, 9)  # Stripe's debit
    _deposit(conn, 2, 4850, 0)
    assert check_payouts_against_bank([_negative("po_neg", -10_635, 10)]) == []


def test_a_negative_payout_never_matches_a_deposit_of_the_same_size(conn):
    _deposit(conn, 1, 10_635, 9)  # money in, not Stripe's debit
    _deposit(conn, 2, 4850, 0)
    assert check_payouts_against_bank([_negative("po_neg", -10_635, 10)]) == [
        {"code": "payout_not_in_bank", "id": "po_neg"}
    ]


def _match(line, payout):
    from ledger.models import BankMatch

    return BankMatch.objects.create(transaction=line, kind="payout", object_id=payout.pk)


def test_a_payout_matched_to_a_bank_line_is_never_reported_missing(conn):
    # Matched by a person to a debit posted outside the automatic window.
    _deposit(conn, 1, -10_635, 2)
    _deposit(conn, 2, 4850, 0)
    po = _negative("po_neg", -10_635, 10)
    _match(BankTransaction.objects.get(bank_id="b1"), po)
    assert check_payouts_against_bank([po]) == []


def test_a_bank_line_matched_to_another_payout_is_not_counted_twice(conn):
    _deposit(conn, 1, 9700, 9)
    _deposit(conn, 2, 4850, 0)
    first, second = _payout("po_1", 9700, 10), _payout("po_2", 9700, 10)
    _match(BankTransaction.objects.get(bank_id="b1"), second)
    assert check_payouts_against_bank([first, second]) == [
        {"code": "payout_not_in_bank", "id": "po_1"}
    ]


@pytest.fixture
def stripe_on(settings):
    from core.models import FeatureSetting

    settings.PAYMENTS_PROVIDER = "stripe"
    settings.STRIPE_SECRET_KEY = "rk_test_" + "K" * 24
    settings.DEPLOYMENT_STAGE = "poc"
    settings.PORTAL_BASE_URL = "https://portal.example.com"
    FeatureSetting.objects.create(key="online_payments", enabled=True)


def test_daily_check_is_quiet_once_a_negative_payout_is_matched(conn, stripe_on, mailoutbox):
    from payments import sync
    from payments.models import AlertKind, PaymentAlert

    _deposit(conn, 1, -10_635, 9)
    _deposit(conn, 2, 4850, 0)
    po = _negative("po_neg", -10_635, 10)
    _match(BankTransaction.objects.get(bank_id="b1"), po)
    run = sync.reconcile()
    assert run.ok, run.problems
    assert not PaymentAlert.objects.unscoped("test").filter(kind=AlertKind.RECONCILIATION).exists()
    assert not mailoutbox


def test_an_unmatched_negative_payout_raises_one_alert_a_day(conn, stripe_on):
    from payments import sync
    from payments.models import AlertKind, PaymentAlert

    _deposit(conn, 1, 4850, 0)
    _negative("po_neg", -10_635, 10)
    now = timezone.now()
    assert not sync.reconcile(now=now).ok
    assert not sync.reconcile(now=now).ok  # a re-run the same day adds no second item
    assert PaymentAlert.objects.unscoped("test").filter(kind=AlertKind.RECONCILIATION).count() == 1


def test_a_negative_payout_credits_the_bank_and_debits_stripe_clearing():
    from ledger.accounting import journal_rows

    _negative("po_neg", -10_635, 2)
    rows = [r for r in journal_rows(TODAY - datetime.timedelta(days=5), TODAY) if "po_neg" in r[6]]
    clearing = [r for r in rows if "Stripe clearing" in r[3]]
    cash = [r for r in rows if "Stripe clearing" not in r[3]]
    assert [(r[4], r[5]) for r in clearing] == [("106.35", "")]
    assert [(r[4], r[5]) for r in cash] == [("", "106.35")]
