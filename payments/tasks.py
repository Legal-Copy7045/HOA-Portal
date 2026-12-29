"""Stripe polling (decision D32-payments: pull, never push - no webhook)."""

from procrastinate.contrib.django import app

from core import schedule


def _autopay_on() -> bool:
    from payments.autopay import autopay_enabled

    return autopay_enabled()


@app.periodic(cron="*/15 * * * *")
@app.task(queue="maintenance", queueing_lock="payments_poll_open")
def poll_open_checkouts(timestamp: int) -> int:
    """Checkouts started in the last 24 hours, and one-time bank payments
    still processing (owner, 2026-11-30: owners see a failure within the
    quarter hour Stripe reports it, not the next day)."""
    from payments.autopay import poll_setups
    from payments.saved_bank import poll as poll_saved_bank
    from payments.sync import close_before_first_charge, poll_processing, poll_recent_refunds
    from payments.sync import poll_open_checkouts as run

    # Refunds and disputes made at Stripe show within the quarter hour (owner
    # 2026-12-17); an approved refund request is recorded by itself then.
    count = close_before_first_charge()
    count += run() + poll_processing() + poll_saved_bank() + poll_recent_refunds()
    # After a restore from a backup: are the payments made since it all here?
    from payments import restore_catchup

    restore_catchup.run()
    if _autopay_on():
        count += poll_setups()
    return count


@schedule.local("37 2 * * *")  # daily (community time)
@app.task(queue="maintenance", queueing_lock="payments_daily")
def daily_sync(timestamp: int) -> int:
    """A sold home's automatic payments and saved bank end; refunds,
    disputes and returns on recorded payments; Stripe balance and
    payouts; then the reconciliation. (Bank payments still processing are
    asked about every 15 minutes, ``poll_open_checkouts``.)"""
    from core.failed_work import run_all
    from payments import refund_requests, services, sync

    def balance_refunds_and_reconcile() -> int:
        # One step: the reconciliation reads the balance lines and says how far the next look
        # back goes, so there is none when Stripe gave no balance or no list of refunds and
        # disputes (poll_missed_refunds). One payment that can't be read doesn't stop it for
        # every home: the step still ends as failed, and that payment is asked about again.
        sync.sync_balance()
        count, unread = 0, None
        try:
            count = sync.poll_missed_refunds()
        except sync.PaymentsUnread as exc:
            unread = exc
        sync.reconcile()
        if unread is not None:
            raise unread
        return count

    ended, polled, by_hand, _reminded, refunds = run_all(
        (
            services.end_sold_accounts,
            sync.poll_recorded,
            sync.poll_recorded_by_hand,
            refund_requests.remind,  # approved refunds not made (D-REFUND-REQUEST)
            balance_refunds_and_reconcile,
        )
    )
    return ended + polled + by_hand + refunds


@app.periodic(cron="13 * * * *")  # hourly; charges only on the dues due day
@app.task(queue="maintenance", queueing_lock="payments_autopay")
def autopay(timestamp: int) -> int:
    """Automatic payments (D46): bank payments processing, unanswered
    charges, this month's assessments on the due day, and the one retry. Does
    nothing unless the "autopay" and "online_payments" features are on and
    Stripe is set up."""
    from core import environment
    from payments.autopay import run

    # The test box (D132): no charges unless by hand. Right after a restore the run
    # itself charges nothing new (autopay_pause) and still follows what was sent.
    if environment.is_test() and environment.paused("autopay"):
        return 0
    return run()
