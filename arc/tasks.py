from procrastinate.contrib.django import app

from arc.services import apply_deemed_approvals
from core import schedule


@schedule.local("7 4 * * *")  # community time
@app.task(queue="maintenance", queueing_lock="arc_deemed_approvals")
def arc_deemed_approvals(timestamp: int) -> int:
    """Deemed approvals, then (owner 2026-12-01) requests sent back and not
    resubmitted in time close as withdrawn, and requests too few people may
    decide go onto the next board meeting's agenda."""
    from arc import completion
    from arc.services import (
        close_sold_requests,
        lapse_unresubmitted,
        refer_short_requests,
        settle_decisions,
        settle_returns,
    )
    from core.job_parts import Parts

    # Each part on its own: one request that raises in one of them never keeps
    # the others from running, today or on any later day.
    parts = Parts("arc_deemed_approvals")
    # Review 12-25 (#706): a sold home's open requests close, never approve.
    parts.run("sold", close_sold_requests)
    from compliance.services import home_sold

    parts.run("sold_notices", home_sold)  # the same for an open violation notice
    from community.services import close_sold_account_requests

    parts.run("sold_accounts", close_sold_account_requests)  # and what they had asked for
    # Owner 2026-12-14: one return vote sends it back (before deemed).
    parts.run("returns", settle_returns)
    # Votes that already agree decide it, never the clock (#684).
    parts.run("decisions", settle_decisions)
    done = parts.run("deemed", apply_deemed_approvals)
    parts.run("lapse", lapse_unresubmitted)
    parts.run("refer", refer_short_requests)
    parts.run("complete", completion.auto_complete)  # 18 months after the approval
    parts.finish()
    return done


@app.periodic(cron="*/15 * * * *")  # every fifteen minutes
@app.task(queue="maintenance", queueing_lock="arc_check_in")
def check_in(timestamp: int) -> int:
    """Start the review of submitted requests that have everything, once the board
    turned it on (D-ARC-CHECK-IN)."""
    from arc import check_in as job

    return job.run()


@app.task(queue="default", retry=1)
def read_signed_form(reading_id: int) -> int:
    """Read an uploaded signed sign-off form with Gemini (arc.signoffs)."""
    from arc.models import ScanReading
    from arc.signoffs import run_reading

    reading = ScanReading.objects.filter(pk=reading_id, state="queued").first()
    return run_reading(reading) if reading else 0


@schedule.local("17 8 * * *")  # daily, 08:17 community time
@app.task(queue="maintenance", queueing_lock="arc_signoff_deadlines")
def signoff_deadlines(timestamp: int) -> dict:
    """0.48.0: remind neighbors who have not answered, and at the deadline
    send the request on to the committee (rule arc.signoff_on_no_response)."""
    from arc.signoffs import run_deadlines

    return run_deadlines()


@schedule.local("23 9 * * *")  # daily, 09:23 community time
@app.task(queue="maintenance", queueing_lock="arc_approval_reminders")
def arc_approval_reminders(timestamp: int) -> int:
    """D-ARC-ACK (owner 2026-12-04): remind the owners who have not
    acknowledged an ARC approval, every few days (the decision letter
    attached). Paused on the test box (D132)."""
    from core import environment

    if environment.paused("arc_approval_reminders"):
        return 0
    from arc import appeals, completion, review_emails
    from arc.approval_notice import run_reminders
    from core.failed_work import run_all

    return sum(
        run_all(
            (
                lambda: run_reminders()["emailed"],
                # D-APPEAL-CLEAR (owner 2026-12-24): a week before a denial's appeal deadline.
                appeals.run_reminders,
                # #655: reviewers who have not voted, before the review deadline.
                review_emails.run_reminders,
                # Owner 2026-12-14: remind owners to mark an approved project complete.
                completion.run_reminders,
            )
        )
    )
