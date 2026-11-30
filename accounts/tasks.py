from procrastinate.contrib.django import app

from accounts.services import send_invitation_email
from core import schedule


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
