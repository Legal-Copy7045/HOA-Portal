"""Operations background jobs."""

from procrastinate.contrib.django import app

from core import schedule


@schedule.local("29 8 * * *")  # community time
@app.task(queue="email", queueing_lock="compliance_reminders")
def compliance_reminders(timestamp: int) -> int:
    from core import environment
    from operations.services import send_compliance_reminders

    if environment.paused("compliance_reminders"):  # the test box (D132)
        return 0

    return send_compliance_reminders()


# --- Volunteering (D-VOLUNTEER) ---------------------------------------------------------------


@schedule.local("7 8 * * *")  # community time
@app.task(queue="email", queueing_lock="volunteer_reminders")
def volunteer_reminders(timestamp: int) -> int:
    """Turn reminders, open-turn and not-done alerts to the committee, the
    board's safety net, and swap requests that ran out. Nothing while the
    feature is off."""
    from core import environment, features
    from operations.volunteering import send_reminders

    if environment.paused("volunteer_reminders"):  # the test box (D132)
        return 0
    if not features.enabled("volunteering"):
        return 0
    return send_reminders()


@schedule.local("33 8 * * *")  # community time
@app.task(queue="email", queueing_lock="inspection_reminders")
def inspection_reminders(timestamp: int) -> int:
    """D-INSPECT: inspection rounds coming due, due today or overdue."""
    from core import environment, features
    from operations.inspections import send_reminders

    if environment.paused("inspection_reminders"):  # the test box (D132)
        return 0
    if not features.enabled("inspections"):  # release 0.144 review SIR-004
        return 0
    return send_reminders()


@schedule.local("10 7,19 * * *")  # community time
@app.task(queue="email", queueing_lock="rain_watch")
def rain_watch(timestamp: int) -> int:
    """D-INSPECT: the day's rain at the community (Pirate Weather); after-storm inspections."""
    from core import environment, features
    from operations import rain_watch as watch

    if environment.paused("rain_watch"):  # the test box (D132)
        return 0
    if not features.enabled("inspections"):  # release 0.144 review SIR-004
        return 0
    try:
        return watch.check()
    except watch.RainWatchError:
        return 0  # the next read (in twelve hours) covers the same two days


# --- Vendor onboarding (D79) -------------------------------------------------------------


@app.task(queue="email", retry=3)
def send_vendor_onboarding_link(link_id: int) -> bool:
    """Only the link's id travels through the queue; the token is minted here."""
    from operations.vendor_onboarding import send_link_email

    return send_link_email(link_id)


@app.task(queue="maintenance")
def rescan_vendor_file(file_id: int) -> str:
    """Scan a vendor document again after the scanner gave no answer."""
    from operations.vendor_onboarding import rescan

    return rescan(file_id)
