from django.utils import timezone
from procrastinate import RetryStrategy
from procrastinate.contrib.django import app

from community.rules import rule
from core import environment, schedule
from core.policy import SYSTEM
from ledger.services import LedgerError, post_monthly_assessments


@schedule.local("23 5 1 * *")  # 05:23 on the 1st of each month (community time)
@app.task(queue="maintenance", queueing_lock="monthly_assessments")
def monthly_assessments(timestamp: int) -> int:
    """Only if the board turned on dues.auto_post; otherwise they post by button."""
    if not rule("dues.auto_post"):
        return 0
    from ledger import autopost
    from ledger.models import PostingFailure

    today = timezone.localdate()
    period = f"{today:%Y-%m}"
    from ledger import go_live

    if go_live.period_before_first_charge(today.year, today.month):
        return 0  # G3: before the portal's first charge; never a missed posting
    if go_live.awaiting_first_charge_date(today.replace(day=1)):
        return 0  # D-FIRST-CHARGE-WAITS: My items asks the board for the date
    try:
        return post_monthly_assessments(year=today.year, month=today.month, actor=SYSTEM)
    except LedgerError:
        # Say why without personal data, for the board's alert (D48).
        from ledger.dues import amount_for

        amount = amount_for(today.year, today.month)
        reason = PostingFailure.ERROR if amount else PostingFailure.NO_AMOUNT
        autopost.record_failure(period, reason)
        return 0
    except Exception:
        autopost.record_failure(period, PostingFailure.ERROR)
        raise
    finally:
        autopost.check_and_alert()


@schedule.local("15 7 * * *")  # daily, 07:15 community time
@app.task(queue="maintenance", queueing_lock="monthly_assessments_check")
def monthly_assessments_check(timestamp: int) -> bool:
    """Post the month when the 1st's run never happened (the server was off or
    restarting at that minute), then tell the board (once a month) when
    automatic posting still missed a month (D48)."""
    from ledger import autopost

    try:
        autopost.catch_up()
    except Exception:
        autopost.check_and_alert()  # the board still hears about the month
        raise
    return autopost.check_and_alert()


@schedule.local("35 7 * * *")  # each morning; one email a month (community time)
@app.task(queue="email", queueing_lock="learned_rules")
def learned_rules(timestamp: int) -> int:
    """Tell the board which bank line rules the portal started last month
    (D-LEARN-RULES); nothing in a month without one."""
    from core import environment
    from ledger.books import learned_rules as rules

    if environment.paused(rules.JOB):  # the test box (D132)
        return 0
    return rules.send_summary()


@schedule.local("40 5 * * *")  # each morning (community time)
@app.task(queue="maintenance", queueing_lock="draft_next_budget")
def draft_next_budget(timestamp: int) -> bool:
    """Draft next year's budget on its day, once the board turned it on (D-AUTO-BUDGET)."""
    from ledger import auto_budget

    return auto_budget.run() is not None


@schedule.local("33 4 * * *")  # daily, 04:33 community time
@app.task(queue="maintenance", queueing_lock="own_era_check")
def own_era_check(timestamp: int) -> int:
    """Take off every owner's account what is dated before their ownership
    (D-OWN-ERA, owner 2026-12-15): nothing once older releases' placements
    are moved; returns how many entries moved."""
    from community.models import Account
    from core.scoping import system_access
    from ledger.services import detach_before_ownership

    with system_access("own era check"):
        lots = sorted(set(Account.objects.values_list("lot_id", flat=True)))
    return sum(len(detach_before_ownership(lot, actor=SYSTEM)) for lot in lots)


@schedule.local("31 11 * * *")  # daily, after the bank feed (community time)
@app.task(queue="maintenance", queueing_lock="late_fees")
def late_fees(timestamp: int) -> int:
    """Only while the board's standing approval is in force (D-LATE-FEE-AUTO)."""
    from core import restored
    from ledger import late_fee_auto

    if restored.holding():  # after a restore: not until the payments made since are known
        return 0
    return late_fee_auto.run()


@schedule.local("47 11 * * 1-5")  # working days, after the bank feed (community time)
@app.task(queue="maintenance", queueing_lock="collection_notices")
def collection_notices(timestamp: int) -> str | int:
    """The reminder email and the first two notices, only while the board's
    standing approval is in force (D-COLLECT-AUTO)."""
    if environment.paused("collection_notices"):  # the test box (D132)
        return 0
    from ledger import collection_auto

    return collection_auto.run()


@schedule.local("17 9 * * *")  # daily; does nothing unless the board set the day (community time)
@app.task(queue="maintenance", queueing_lock="courtesy_reminders")
def courtesy_reminders(timestamp: int) -> int:
    if environment.paused("courtesy_reminders"):  # the test box (D132)
        return 0
    from ledger.accounting import send_courtesy_reminders

    return send_courtesy_reminders()


@schedule.local("53 10 * * *")  # daily; only with the "bank_feeds" feature on (community time)
@app.task(queue="maintenance", queueing_lock="bank_feed_sync")
def bank_feed_sync(timestamp: int) -> int:
    from ledger.bankfeeds.services import sync_all

    return sync_all()


@app.task(queue="maintenance", retry=0)
def bank_feed_run(action: str, actor_id: int, feed_id: int, connection_id: int | None = None):
    """The board's Refresh or Sync now, asked for on the bank pages (D-KEYS,
    2026-12-02): only the worker opens a bank connection's key. Arguments are
    ids and a word, never a secret; the result is kept for the page."""
    from ledger.bankfeeds import jobs

    return jobs.run(action, actor_id, feed_id, connection_id)


@app.task(queue="email")
def send_statement_emails(year: int, month: int) -> int:
    """Queued when the month's charge is posted (D42); each account's
    statement goes out at most once a month, so re-runs are harmless."""
    from core import restored

    if environment.paused("send_statement_emails"):  # the test box (D132)
        return 0
    # On a test portal only a person's press gets this far.
    if not environment.is_test() and restored.may_have_gone(year, month):
        send_statements_after_restore.defer(year=year, month=month)
        return 0
    return _send_statements(year, month)


def _send_statements(year: int, month: int) -> int:
    from ledger.statement_email import send_monthly_statements

    result = send_monthly_statements(year=year, month=month)
    if result["failed"]:
        # Ends as failed, so it is run again and sends only what is missing (D-FAILED-WORK).
        raise RuntimeError(f"{result['failed']} part(s) of the month's statements failed")
    return result["emails"]


@app.task(queue="email", pass_context=True)
def send_statements_after_restore(context, year: int, month: int) -> int:
    """A month's statements that may have gone out before the portal was restored from a
    backup (#808): it ends as failed until a board member, who can look, presses Run it again
    on Failed work, or Dealt with when the owners have them."""
    from core import failed_work

    if environment.paused("send_statement_emails"):
        return 0
    row = failed_work.of_job("send_statements_after_restore", context.job.id)
    if row and row.state == row.State.CLOSED:  # Dealt with, though pressed before
        return 0
    if row is None or not row.pressed_at:
        raise WaitsForPerson("the month's statements may have gone before the restore")
    return _send_statements(year, month)


class WaitsForPerson(RuntimeError):
    """Not a fault: a person decides on the Failed work page."""


@schedule.local("26 8,11,14,17,20 * * *")  # in the daytime (community time)
@app.task(queue="email", queueing_lock="statements_again", lock="statements_again")
def statements_again(timestamp: int) -> int:
    """The month's statement emails the mail service refused, for six days (D-REACH)."""
    if environment.paused("send_statement_emails"):  # the test box (D132)
        return 0
    from ledger import statement_again

    return statement_again.run()


@schedule.local("37 6 * * *")  # daily, 06:37 community time
@app.task(queue="maintenance", queueing_lock="books_auto_close")
def books_auto_close(timestamp: int) -> int:
    """Code new bank lines by the rules, confirm unambiguous matches, and
    close every due month (and fiscal year) whose checks pass (D70, D71)."""
    from ledger.books.close import run
    from ledger.books.filing import file_missing

    closed = len(run()["closed"])
    file_missing()
    return closed


@schedule.local("47 7 * * *")  # daily; only with "overdue_interest" on (D80) (community time)
@app.task(queue="maintenance", queueing_lock="overdue_interest")
def overdue_interest(timestamp: int) -> int:
    """From the day after the posting day, post the month's interest (once per account)."""
    from core import restored
    from ledger.interest import run_monthly

    if restored.holding():  # after a restore: payments made since may be missing
        return 0
    return run_monthly()


# --- Finance gaps (D75, D76) --------------------------------------------------------------


@schedule.local("29 5 * * *")  # daily, 05:29 community time
@app.task(queue="maintenance", queueing_lock="special_assessments")
def special_assessments(timestamp: int) -> int:
    """Post special assessment installments due today (or missed earlier);
    once per home and installment, so re-runs are harmless (D75). Their late
    fees go with the others (``late_fees``)."""
    from ledger import special_assessments as sa

    return sa.post_due()


@schedule.local("37 6 * * *")  # daily, 06:37 community time
@app.task(queue="maintenance", queueing_lock="payment_plans")
def payment_plans(timestamp: int) -> dict:
    """Complete paid payment plans; default plans past their default date (D76)."""
    from core import restored
    from ledger.payment_plans import check_plans

    if restored.holding():  # after a restore: until the payments since the backup are known
        return {}
    return check_plans()


# --- Release 0.49.0 (D105, D106, D115) ------------------------------------------------------


# Tried again after about a minute, 5 minutes and half an hour (the virus scanner restarts);
# after that the daily close files it (``filing.file_missing``).
FILE_RETRY = RetryStrategy(max_attempts=4, wait=60, exponential_wait=6)


@app.task(queue="maintenance", lock="file_month_statements", retry=FILE_RETRY)
def file_month_statements(period: str) -> int:
    """File a closed month's financial statements in Documents (owner
    2026-12-12); queued by the month's close."""
    from ledger.books import filing

    return int(filing.file_month(period) is not None)


@app.task(queue="maintenance", lock="audit_export")
def build_audit_export(export_id: int) -> int:
    """Build one requested audit export (D105); never twice. One job per
    request, run one at a time (``lock``): a second request while the first
    is queued is queued too, never refused (BUG-011; a queueing lock made
    its defer fail and left the export "being built" forever)."""
    from ledger.books import audit_export
    from ledger.models import AuditExport

    export = AuditExport.objects.filter(pk=export_id).first()
    if export is None:
        return 0
    if not audit_export.build(export).ok:
        raise RuntimeError("The audit export was not built")  # told by D-FAILED-WORK
    return 1


@schedule.local("13 4 * * *")  # daily, 04:13 community time
@app.task(queue="maintenance", queueing_lock="anomaly_checks")
def anomaly_checks(timestamp: int) -> int:
    """The financial anomaly checks (D106): new findings, one board email."""
    from ledger.anomalies import run

    found = run()
    return found.found if found else 0


@schedule.local("7 10 * * *")  # daily; acts once a fiscal year (D115) (community time)
@app.task(queue="maintenance", queueing_lock="reserve_year_end")
def reserve_year_end(timestamp: int) -> int:
    """After a fiscal year ends: record the reserve above the board's minimum."""
    from ledger import budget_versions, year_end

    budget_versions.sync_reserve_plan()  # 0.48.0 BUG-013
    # 0.48.0: the year-end figure once the year is closed (BUG-006), the
    # sweep and credit proposals on the board agenda, expected transfers.
    out = year_end.run()
    return out["excess"] + out["sweep"] + out["credit"] + out["matched"]
