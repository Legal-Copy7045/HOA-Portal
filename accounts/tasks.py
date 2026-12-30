from procrastinate import RetryStrategy
from procrastinate.contrib.django import app

from accounts.services import send_invitation_email
from core import schedule
from core.email import EmailUnavailable

# As comms.tasks: about 25 s, 2 min, 10 min and 52 min later.
EMAIL_RETRY = RetryStrategy(max_attempts=5, exponential_wait=5, retry_exceptions={EmailUnavailable})


@app.task(queue="email", retry=3)
def send_invitation(invitation_id: int, reminder: bool = False) -> bool:
    # Only the ID travels through the job queue; the token is minted here.
    return send_invitation_email(invitation_id, reminder=bool(reminder))


@schedule.local("23 9 * * 1")  # Mondays 09:23 community time
@app.task(queue="maintenance", queueing_lock="rollout_board_nudge")
def rollout_board_nudge(timestamp: int) -> int:
    """Roll-out (0.55): once a week, tell the board how many owners haven't
    signed up some days after their invitation (count only). Goes into the
    board digest for members who chose one."""
    from accounts import rollout

    return rollout.weekly_board_nudge()


@schedule.local("37 10 * * *")  # daily, 10:37 community time
@app.task(queue="maintenance", queueing_lock="invitation_last_days", lock="invitation_last_days")
def invitation_last_days(timestamp: int) -> int:
    """One reminder with a fresh link in the last days of an emailed invitation (#655);
    paused on the test box."""
    from accounts import invite_last_days
    from core import environment

    if environment.paused("invitation_last_days"):
        return 0
    return invite_last_days.send()


@app.task(queue="email", retry=3)
def send_signup_notice(user_id: int) -> bool:
    """ "Your account was activated" with "This wasn't me" (D-OWNER-SETUP): only
    the login id travels; retried if the mail service is down."""
    from accounts import home_signup

    return home_signup.send_set_up_notice_by_id(user_id)


@app.task(queue="email", retry=EMAIL_RETRY)
def send_method_notice(user_id: int, authenticator_id: int, held: bool, at: str) -> None:
    """The email about a new passkey or app, with its "This wasn't me" link, that the
    mail service did not take the first time (#780)."""
    from accounts.new_methods import tell_added_again

    if tell_added_again(user_id, authenticator_id, held, at):
        raise EmailUnavailable("the notice of a new sign-in method was not taken")


@app.task(queue="email", retry=0)
def send_recovery_link(user_id: int) -> str:
    """Account recovery (D58): only a login id (0 for an unknown address)
    travels through the queue; eligibility is decided here, so the page that
    asked answers the same way whatever the address."""
    from accounts.recovery import send_link

    return send_link(user_id)


@app.task(queue="default", retry=0)
def record_setup_link_request(user_id: int) -> str:
    """Can't sign in? "Ask the board" (D62): only a login id (0 for an unknown
    address) travels through the queue; whether the board is told is decided
    here, so the page answers the same way whatever the address."""
    from accounts.setup_requests import record_request

    return record_request(user_id)


@app.periodic(cron="*/5 * * * *")  # every five minutes
@app.task(queue="maintenance", queueing_lock="login_suspension_upkeep")
def login_suspension_upkeep(timestamp: int) -> int:
    """D-SUSPEND: lift every emergency suspension of a board or staff login
    that nobody confirmed within 24 hours, and record the lapse of removal
    proposals older than 7 days (both audited, ids only)."""
    from accounts import suspension

    return suspension.auto_lift_expired() + suspension.lapse_proposals()


@schedule.local("41 10 * * *")  # daily 10:41 community time
@app.task(queue="maintenance", queueing_lock="owner_setup_reminders", lock="owner_setup_reminders")
def owner_setup_reminders(timestamp: int) -> int:
    """The owner setup wizard (D-OWNER-SETUP): one reminder email to each owner
    who stopped partway a week ago or more (never a second one)."""
    from community import owner_setup
    from core import environment

    if environment.paused("owner_setup_reminders"):  # the test box, or after a restore
        return 0
    return owner_setup.remind_stalled()


@schedule.local("52 10 * * *")  # daily 10:52 community time
@app.task(queue="maintenance", queueing_lock="connector_reminders", lock="connector_reminders")
def connector_reminders(timestamp: int) -> int:
    """One email to a board member whose Claude connection, still in use, ends within days
    (D-CONNECTOR, owner 2026-12-29); paused on the test box."""
    from accounts import connector_renew
    from core import environment

    if environment.paused("connector_reminders"):
        return 0
    return connector_renew.send_reminders()
