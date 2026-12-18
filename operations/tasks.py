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


@schedule.local("33 8 * * *")  # community time
@app.task(queue="email", queueing_lock="inspection_reminders")
def inspection_reminders(timestamp: int) -> int:
    """D-INSPECT: inspection rounds coming due, due today or overdue."""
    from core import environment
    from operations.inspections import send_reminders

    if environment.paused("inspection_reminders"):  # the test box (D132)
        return 0
    return send_reminders()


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
