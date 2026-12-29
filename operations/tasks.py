"""Operations background jobs."""

from procrastinate import RetryStrategy
from procrastinate.contrib.django import app

from core import schedule


class MailNotSent(RuntimeError):
    """The mail service failed: the task tries again. Raised once all else was done, so
    the later tries add no second digest line (``mail_tried(again=True)``)."""


# An email the mail service failed on is tried again for about three hours. Any other
# error is not: the next day's run does the whole work again.
MAIL_RETRY = RetryStrategy(max_attempts=7, wait=1800, retry_exceptions={MailNotSent})


def _again(context) -> bool:
    """A later try of the same job; no context when a person runs it by hand."""
    return context is not None and bool(context.job.attempts)


@schedule.local("29 8 * * *")  # community time
@app.task(queue="email", queueing_lock="compliance_reminders", retry=MAIL_RETRY, pass_context=True)
def compliance_reminders(context=None, timestamp: int = 0) -> int:
    from core import environment
    from operations.services import send_compliance_reminders

    if environment.paused("compliance_reminders"):  # the test box (D132)
        return 0

    return send_compliance_reminders(again=_again(context))


# --- Volunteering (D-VOLUNTEER) ---------------------------------------------------------------


@schedule.local("7 8 * * *")  # community time
@app.task(queue="email", queueing_lock="volunteer_reminders", retry=MAIL_RETRY, pass_context=True)
def volunteer_reminders(context=None, timestamp: int = 0) -> int:
    """Turn reminders, open-turn and not-done alerts to the committee, the
    board's safety net, and swap requests that ran out. Nothing while the
    feature is off."""
    from core import environment, features
    from operations.volunteering import send_reminders

    if environment.paused("volunteer_reminders"):  # the test box (D132)
        return 0
    if not features.enabled("volunteering"):
        return 0
    return send_reminders(again=_again(context))


# Someone may still set out: tried again within minutes, for about two hours.
REPLACED_RETRY = RetryStrategy(max_attempts=5, linear_wait=720, retry_exceptions={MailNotSent})


@app.task(queue="email", retry=REPLACED_RETRY, pass_context=True)
def send_volunteer_replaced(context, kind: str, record_id: int, person_id: int) -> None:
    """Tell a volunteer whose login is on hold that someone else has their place."""
    from core.email import mail_tried
    from operations import volunteer_calls, volunteer_shifts
    from operations.volunteering_models import VolunteerCall, VolunteerShift

    module, model = {
        "call": (volunteer_calls, VolunteerCall),
        "shift": (volunteer_shifts, VolunteerShift),
    }[kind]
    record = model.objects.select_related("activity").get(pk=record_id)
    with mail_tried(again=_again(context)) as tried:
        module._tell_replaced(record, person_id)
    if tried.lost:
        raise MailNotSent("a replaced volunteer could not be emailed")


@schedule.local("33 8 * * *")  # community time
@app.task(queue="email", queueing_lock="inspection_reminders")
def inspection_reminders(timestamp: int) -> int:
    """D-INSPECT: inspection rounds coming due, due today or overdue."""
    from core import environment, features
    from operations.inspections import send_owed_alerts, send_reminders

    if environment.paused("inspection_reminders"):  # the test box (D132)
        return 0
    if not features.enabled("inspections"):  # release 0.144 review SIR-004
        return 0
    return send_owed_alerts() + send_reminders()


@schedule.local("10 7,19 * * *")  # community time
@app.task(queue="email", queueing_lock="rain_watch")
def rain_watch(timestamp: int) -> int:
    """D-INSPECT: the day's rain at the community (Pirate Weather); after-storm inspections."""
    from core import environment, features
    from operations import rain_watch as watch
    from operations.inspections import send_owed_alerts

    if environment.paused("rain_watch"):  # the test box (D132)
        return 0
    if not features.enabled("inspections"):  # release 0.144 review SIR-004
        return 0
    send_owed_alerts()
    try:
        return watch.check()
    except watch.RainWatchRefused:
        raise  # nothing is read until someone acts: System status lists the failed job
    except watch.RainWatchError:
        return 0  # the next read (in twelve hours) covers the same two days


# --- Vendor onboarding (D79) -------------------------------------------------------------


# A few tries over half an hour; then the page says the email could not be sent
# (operations.vendor_onboarding.EMAIL_GIVEN_UP).
LINK_RETRY = RetryStrategy(max_attempts=5, linear_wait=180)


@app.task(queue="email", retry=LINK_RETRY)
def send_vendor_onboarding_link(link_id: int) -> bool:
    """Only the link's id travels through the queue; the token is minted here."""
    from operations.vendor_onboarding import send_link_email

    return send_link_email(link_id)


@schedule.local("52 4 * * *")  # community time
@app.task(queue="maintenance", queueing_lock="vendor_disposals")
def vendor_disposals(timestamp: int) -> int:
    """Remove disposed vendor documents the file store failed to delete."""
    from operations.vendor_onboarding import finish_disposals

    return finish_disposals()


@schedule.local("5 7-19 * * *")  # in the day (community time), so the email comes then too
@app.task(queue="maintenance", queueing_lock="automations_start")
def automations_start(timestamp: int) -> int:
    """Turn on the automations that are on from the start and can work by now
    (D-SIMPLER, ``operations.standing_start``)."""
    from operations import standing_start

    return len(standing_start.run())


@schedule.local("40 8 * * 1-5")  # working mornings (community time)
@app.task(queue="email", queueing_lock="vendor_reminders")
def vendor_reminders(timestamp: int) -> int:
    """Ask vendors for an insurance certificate or W-9 and remind them, once the
    board turned it on (D-VENDOR-CHASE)."""
    from core import environment
    from operations import vendor_chase

    if environment.paused("vendor_reminders"):  # the test box (D132)
        return 0
    done = vendor_chase.run()
    return done["asked"] + done["reminded"]


@app.task(queue="maintenance", retry=LINK_RETRY)
def read_vendor_certificate(submission_id: int) -> str:
    """Read a vendor's new certificate; only the submission's id is in the queue."""
    from operations import certificate_reader

    return certificate_reader.process(submission_id)


@app.task(queue="maintenance")
def rescan_vendor_file(file_id: int) -> str:
    """Scan a vendor document again after the scanner gave no answer."""
    from operations.vendor_onboarding import rescan

    return rescan(file_id)
