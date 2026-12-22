"""The backup email service (D-EMAIL-BACKUP, owner 2026-12-22): when Amazon
SES cannot take an email the portal sends it through SMTP2Go instead, by
itself, so sign-in codes above all still arrive.

It is on whenever Amazon SES is the sending method and an SMTP2Go key is
saved (Keys and connections); there is nothing to switch on. ``core.email``
hands every message here after the test-system redirect and the pre-launch
message hold, so both apply whichever service carries it.

**Never the same email twice.** A refusal, or a connection that was never
made, is certain: nothing went, so the backup sends it. A timeout after the
request was handed over, or a server error, is not: SES may have taken the
message. Then only sign-in mail goes to the backup (a second copy of the same
code does no harm, a missing one locks the person out); any other email fails
as it always did, for its own task to try again. A refusal of the message
itself (its content or size) is never the service's fault and is not passed
on. SES asking to slow down passes on sign-in mail only.

**The next emails do not wait for SES.** After a failure the portal goes to
the backup first for ``REST``, then tries SES again with the next email; the
worker also asks SES for its account state every five minutes meanwhile
(``probe``), so it is used again soon after it answers.

**The allowance is kept for sign-in mail.** SMTP2Go's free plan is 200 emails
a day and 1,000 a month. Email that can wait uses at most ``OTHER_DAY`` and
``OTHER_MONTH`` of them; the rest is for sign-in codes and links, which are
always tried. Invitations can wait: a roll-out sends many at once. Counted
over the last 24 hours and 31 days, whatever day SMTP2Go's month starts.

The state is in the cache (``KEY``): when SES began failing and a short code.
No address, subject or text is kept or logged here.
"""

from __future__ import annotations

import contextlib
import datetime
import logging
from contextvars import ContextVar

from django.utils import timezone

from comms.email_api import EmailApiError

logger = logging.getLogger("comms.email_backup")

KEY = "email:ses_down"
KEEP_SECONDS = 24 * 3600
REST = datetime.timedelta(minutes=15)
# SES must answer this long without a new failure before the problem is over.
SETTLED = datetime.timedelta(minutes=30)

PLAN_DAY, PLAN_MONTH = 200, 1000  # SMTP2Go's free plan
OTHER_DAY, OTHER_MONTH = 100, 700  # of those, what email that can wait may use
DAY, MONTH = datetime.timedelta(hours=24), datetime.timedelta(days=31)

# The message itself was refused: another service would be sent the same.
MESSAGE_FAULTS = frozenset({"rejected", "too_large"})

_chosen_only: ContextVar[bool] = ContextVar("portal_mail_chosen_only", default=False)


@contextlib.contextmanager
def chosen_only():
    """Send with the chosen service only: a test of it must not pass because
    the backup carried the email."""
    token = _chosen_only.set(True)
    try:
        yield
    finally:
        _chosen_only.reset(token)


def ready() -> bool:
    """Amazon SES is the sending method and SMTP2Go has a usable key."""
    from comms import ses, smtp2go

    return ses.selected() and smtp2go.config().configured


# --- Whether SES is failing ---------------------------------------------------------------


def current() -> dict | None:
    """{"since", "code", "retry_at", "answered_at"} while SES is failing."""
    from django.core.cache import cache

    try:
        state = cache.get(KEY)
    except Exception as exc:  # unreadable: SES is simply tried first
        logger.warning("email_backup.state_unreadable", extra={"exc_type": type(exc).__name__})
        return None
    return state if isinstance(state, dict) else None


def _save(state: dict | None) -> None:
    from django.core.cache import cache

    try:
        if state is None:
            cache.delete(KEY)
        else:
            cache.set(KEY, state, KEEP_SECONDS)
    except Exception as exc:  # never the send's own failure
        logger.warning("email_backup.state_not_saved", extra={"exc_type": type(exc).__name__})


def clear() -> None:
    """Forget the failure: a sysadmin's Clear, or Amazon SES works again."""
    _save(None)


def _failed(code: str) -> None:
    now = timezone.now()
    before = current()
    _save(
        {
            "since": before["since"] if before else now,
            "code": code,
            "retry_at": now + REST,
            "answered_at": None,
        }
    )
    if before is None:
        logger.warning("email_backup.in_use", extra={"code": code})


def probe() -> str:
    """The worker, every five minutes while SES is failing: ask for its
    account state (nothing is sent). Only for an outage: a refusal (keys,
    quota, a paused account) says nothing here and ends with a send that
    works. Returns what it found."""
    from comms import ses

    state = current()
    if state is None or state["code"] not in EmailApiError.UNCLEAR:
        return "off"
    now = timezone.now()
    try:
        answers = ses.account()["sending"]
    except EmailApiError:
        answers = False
    if not answers:
        _save({**state, "retry_at": now + REST, "answered_at": None})
        return "down"
    answered = state["answered_at"] or now
    if now - answered >= SETTLED:
        clear()
        return "recovered"
    _save({**state, "retry_at": now, "answered_at": answered})
    return "answering"


# --- The allowance --------------------------------------------------------------------------


def used(now=None) -> dict:
    """{"day", "month"}: recipients of email SMTP2Go took in the last 24
    hours and 31 days."""
    from django.db.models import Q, Sum

    from comms import smtp2go
    from comms.models import OutgoingEmail
    from core.scoping import system_access

    now = now or timezone.now()
    with system_access("email usage counts"):
        found = OutgoingEmail.objects.filter(
            provider=smtp2go.PROVIDER, sent_at__gte=now - MONTH
        ).aggregate(
            month=Sum("recipients"), day=Sum("recipients", filter=Q(sent_at__gte=now - DAY))
        )
    return {"day": int(found["day"] or 0), "month": int(found["month"] or 0)}


def cannot_wait(message) -> bool:
    """Sign-in mail (codes, links, notices about a login), except what the
    sender marked ``portal_can_wait`` (invitations)."""
    from core.email import ACCOUNT, is_signin_mail

    if getattr(message, "portal_can_wait", False):
        return False
    return is_signin_mail() or getattr(message, "portal_kind", "") == ACCOUNT


class _Room:
    """What is left on the backup for email that can wait, read once a batch."""

    def __init__(self):
        self.left: int | None = None

    def allows(self, message) -> bool:
        if self.left is None:
            count = used()
            self.left = min(OTHER_DAY - count["day"], OTHER_MONTH - count["month"])
        return len(message.recipients()) <= self.left

    def take(self, message) -> None:
        if self.left is not None:
            self.left -= len(message.recipients())


# --- Sending --------------------------------------------------------------------------------


def _pass_on(exc: EmailApiError, *, from_ses: bool, urgent: bool) -> bool:
    """Whether the other service may send what this one did not take."""
    if from_ses and exc.code in MESSAGE_FAULTS:
        return False
    if from_ses and exc.code == "rate_limited":
        return urgent
    return urgent or exc.nothing_went


def _send_one(message, room: _Room) -> None:
    from comms import ses, smtp2go

    urgent = cannot_wait(message)
    state = current()
    order = [ses]
    if not _chosen_only.get() and (urgent or room.allows(message)):
        resting = state is not None and timezone.now() < state["retry_at"]
        order = [smtp2go, ses] if resting else [ses, smtp2go]
    problem = None
    for service in order:
        from_ses = service is ses
        try:
            message.provider_message_id = service.send(message)
        except EmailApiError as exc:
            if from_ses and exc.code not in MESSAGE_FAULTS and exc.code != "rate_limited":
                _failed(exc.code)
            if problem is None or from_ses:  # the chosen service's reason is the one shown
                problem = exc
            if _pass_on(exc, from_ses=from_ses, urgent=urgent):
                continue
            break
        message.provider = service.PROVIDER
        if not from_ses:
            room.take(message)
        elif state is not None:
            clear()
            logger.warning("email_backup.no_longer_needed")
        return
    raise problem


def send(messages, *, fail_silently: bool = False) -> int:
    """Send each message with SES, or the backup, and record who took it.
    Raises the first failure, as the services' own backends do."""
    room, sent = _Room(), 0
    messages = [m for m in messages if m.recipients()]
    try:
        for message in messages:
            try:
                _send_one(message, room)
            except EmailApiError as exc:
                if not fail_silently:
                    raise
                message.send_refused = exc.code or "refused"
                continue
            sent += 1
    except Exception as exc:
        _record(messages, failure=getattr(exc, "code", "") or type(exc).__name__)
        raise
    _record(messages)
    return sent


def _record(messages, failure: str = "") -> None:
    """Which service took each message, and the ones neither took. Never
    fails a send: the email went, only its record would be missing."""
    from comms import delivery, ses, smtp2go

    try:
        for service in (ses, smtp2go):
            took = [m for m in messages if getattr(m, "provider", "") == service.PROVIDER]
            if took:
                delivery.record_sent(took, all_sent=True, provider=service.PROVIDER)
        for message in messages:
            if not getattr(message, "provider", ""):
                reason = getattr(message, "send_refused", "") or failure
                delivery.record_failed([message], provider=ses.PROVIDER, reason=reason)
    except Exception as exc:
        logger.warning("email_backup.not_recorded", extra={"exc_type": type(exc).__name__})


# --- System administration, health and the set-up wizard -----------------------------------------


def _reason(code: str) -> str:
    from comms import ses

    return ses.FAILURE_WORDS.get(code, "the request to Amazon SES failed")


def overview(now=None) -> dict | None:
    """The Email card's backup line; None unless Amazon SES is chosen."""
    from comms import ses

    if not ses.selected():
        return None
    if not ready():
        return {"ready": False}
    state = current()
    count = used(now)
    return {
        "ready": True,
        "since": state["since"] if state else None,
        "problem": _reason(state["code"]) if state else "",
        "day": count["day"],
        "month": count["month"],
        "plan_day": PLAN_DAY,
        "plan_month": PLAN_MONTH,
        "other_day": OTHER_DAY,
        "other_month": OTHER_MONTH,
    }


def health_problem() -> str:
    """For core.health "Outgoing email": "" while SES takes the email."""
    state = current() if ready() else None
    if state is None:
        return ""
    since = state["since"].strftime("%Y-%m-%d %H:%M")
    return (
        f"Amazon SES is not taking all email since {since} UTC: {_reason(state['code'])}. "
        "SMTP2Go, the backup, sends sign-in email, and other email up to "
        f"{OTHER_DAY} a day"
    )
