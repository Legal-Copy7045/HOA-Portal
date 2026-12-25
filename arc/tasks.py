from procrastinate.contrib.django import app

from arc.services import apply_deemed_approvals
from core import schedule


@schedule.local("7 4 * * *")  # community time
@app.task(queue="maintenance", queueing_lock="arc_deemed_approvals")
def arc_deemed_approvals(timestamp: int) -> int:
    """Deemed approvals, then (owner 2026-12-01) requests sent back and not
    resubmitted in time close as withdrawn, and requests too few people may
    decide go onto the next board meeting's agenda."""
    from arc.services import lapse_unresubmitted, refer_short_requests, settle_returns

    settle_returns()  # owner 2026-12-14: one return vote sends it back (before deemed)
    done = apply_deemed_approvals()
    lapse_unresubmitted()
    refer_short_requests()
    from arc import completion

    completion.auto_complete()  # owner 2026-12-14: 18 months after the approval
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
    from arc import appeals, completion
    from arc.approval_notice import run_reminders
    from core.failed_work import run_all

    return sum(
        run_all(
            (
                lambda: run_reminders()["emailed"],
                # D-APPEAL-CLEAR (owner 2026-12-24): a week before a denial's appeal deadline.
                appeals.run_reminders,
                # Owner 2026-12-14: remind owners to mark an approved project complete.
                completion.run_reminders,
            )
        )
    )
