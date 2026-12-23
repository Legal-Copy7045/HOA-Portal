"""The backup email service (D-EMAIL-BACKUP, owner 2026-12-22): when Amazon
SES cannot take an email the portal sends it through SMTP2Go instead, by
itself, so sign-in codes above all still arrive.

It is on whenever Amazon SES is the sending method and an SMTP2Go key is
saved (Keys and connections); there is nothing to switch on. ``core.email``
hands every message here after the test-system redirect and the pre-launch
message hold, so both apply whichever service carries it.

**The backup never sends what SES may have sent.** A refusal, or a connection that was never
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
over the last 24 hours and 31 days, whatever day SMTP2Go's month starts. Emails
sent at the same moment by several processes can go over the share by one each
(#551): the part kept for sign-in mail is far larger, so nothing is reserved.

The state is in the cache (``KEY``): when SES began failing and a short code.
The cache is a database table: inside a transaction the state is written once
that has committed, so nobody waits on its row while the backup is asked. This
process remembers it meanwhile, also when the transaction is undone, until SES
is due to be tried.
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
# An account state that does not answer keeps SES resting this long after the
# last failed email at most: sending may work again when that question does not.
LONGEST_REST = datetime.timedelta(hours=1)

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

_here: dict = {}  # this process's own copy, for a send whose transaction is undone


def current() -> dict | None:
    """{"since", "code", "failed_at", "retry_at", "answered_at"} while SES is failing."""
    from django.core.cache import cache

    try:
        state = cache.get(KEY)
    except Exception as exc:  # unreadable: SES is simply tried first
        logger.warning("email_backup.state_unreadable", extra={"exc_type": type(exc).__name__})
        state = None
    state = state if isinstance(state, dict) else None
    mine = _here.get("state")
    # An undone transaction puts an older state back, or none.
    newer = mine and (state is None or state["retry_at"] < mine["retry_at"])
    return mine if newer and timezone.now() < mine["retry_at"] else state


def _save(state: dict | None) -> None:
    from django.core.cache import cache

    try:
        if state is None:
            cache.delete(KEY)
        else:
            cache.set(KEY, state, KEEP_SECONDS)
    except Exception as exc:  # never the send's own failure
        logger.warning("email_backup.state_not_saved", extra={"exc_type": type(exc).__name__})


def _when_committed(write) -> None:
    from django.db import connection, transaction

    if connection.in_atomic_block:
        transaction.on_commit(write, robust=True)
    else:
        write()


def _stored() -> dict | None:
    from django.core.cache import cache

    try:
        return cache.get(KEY)
    except Exception:
        return None


@contextlib.contextmanager
def _one_at_a_time():
    """Between looking at the stored state and writing it: another process's newer
    failure is never written over (catch-up #551)."""
    from django.db import transaction

    from core.locks import lock

    with transaction.atomic():
        lock("comms.email_backup", KEY)
        yield


def _in_turn(write) -> None:
    """``write`` under the lock, or without it when the lock can't be had: this is called
    right after a send, and its fault is never the send's own."""
    from django.db import DatabaseError

    try:
        with _one_at_a_time():
            write()
    except DatabaseError as exc:
        logger.warning("email_backup.no_lock", extra={"exc_type": type(exc).__name__})
        write()


def _share(state: dict) -> None:
    """Write a failure for every process, unless a newer one is there."""

    def write():
        there = _stored()
        if there is None or there["retry_at"] <= state["retry_at"]:
            _save(state)

    _in_turn(write)


def _over(state: dict) -> None:
    """SES took an email after ``state``: forget it, but not a newer failure."""

    def write():
        there = _stored()
        if there is not None and there["failed_at"] <= state["failed_at"]:
            _save(None)

    _in_turn(write)


def clear() -> None:
    """Forget the failure: a sysadmin's Clear, or Amazon SES works again."""
    _here.clear()
    _save(None)


def _failed(code: str) -> None:
    from django.db import connection, transaction

    now = timezone.now()
    before = current()
    state = {
        "since": before["since"] if before else now,
        "code": code,
        "failed_at": now,
        "retry_at": now + REST,
        "answered_at": None,
    }
    if connection.in_atomic_block:
        _here["state"] = state
    _when_committed(lambda: _share(state))
    if connection.in_atomic_block:
        # Only for a rollback: once committed, the shared state is the one that counts.
        transaction.on_commit(_here.clear)
    if before is None:
        logger.warning("email_backup.in_use", extra={"code": code})


def probe() -> str:
    """The worker, every five minutes while SES is failing: ask for its
    account state (nothing is sent). Only for an outage: a refusal (keys,
    quota, a paused account) says nothing here and ends with a send that
    works. Returns what it found."""
    from comms import ses

    state = current()
    if state is None:
        return "off"
    if not ready():  # another method, or no backup: nothing to come back from
        clear()
        return "off"
    if state["code"] not in EmailApiError.UNCLEAR:
        return "off"
    try:
        ses.account()
        answers = True
    except EmailApiError as exc:
        answers = exc.code not in EmailApiError.UNCLEAR  # a refusal is an answer
    with _one_at_a_time():
        if current() != state:  # an email found out more meanwhile
            return "changed"
        now = timezone.now()
        if not answers:
            rest = max(state["retry_at"], min(now + REST, state["failed_at"] + LONGEST_REST))
            _save({**state, "retry_at": rest, "answered_at": None})
            return "down"
        answered = state["answered_at"] or now
        if now - answered >= SETTLED:
            clear()
            return "recovered"
        _here.clear()
        _save({**state, "retry_at": now, "answered_at": answered})
        return "answering"


# --- The allowance --------------------------------------------------------------------------


# Emails the backup took inside a transaction still open, (when, recipients, portal_ref): their
# record goes with it when it is undone, but the email went and counts (catch-up #551). Kept by
# this process, which sent them.
_unsettled: list[tuple] = []


def _count_if_undone(message) -> None:
    from django.db import connection

    ref = getattr(message, "portal_ref", "")
    if ref and connection.in_atomic_block:
        _unsettled.append((timezone.now(), len(message.recipients()), ref[:64]))


def _undone(now) -> dict:
    """What ``_unsettled`` adds: the emails with no record. Looked up, never left to a hook
    after the commit: an earlier hook's fault would skip it."""
    from django.db import connection

    from comms.models import OutgoingEmail

    waiting = [e for e in _unsettled if e[0] >= now - MONTH]
    refs = [ref for _at, _n, ref in waiting]
    kept = (
        set(OutgoingEmail.objects.filter(ref__in=refs).values_list("ref", flat=True))
        if refs
        else set()
    )
    gone = [e for e in waiting if e[2] not in kept]
    # A record of the transaction still open here can be undone yet.
    _unsettled[:] = waiting if connection.in_atomic_block else gone
    return {
        "day": sum(n for at, n, _ref in gone if at >= now - DAY),
        "month": sum(n for _at, n, _ref in gone),
    }


def used(now=None) -> dict:
    """{"day", "month"}: recipients of email SMTP2Go took in the last 24
    hours and 31 days."""
    from django.db.models import Q, Sum

    from comms import smtp2go
    from comms.models import OutgoingEmail
    from core.scoping import system_access

    now = now or timezone.now()
    today = Q(sent_at__gte=now - DAY)
    with system_access("email usage counts"):
        found = OutgoingEmail.objects.filter(
            provider=smtp2go.PROVIDER, sent_at__gte=now - MONTH
        ).aggregate(month=Sum("recipients"), day=Sum("recipients", filter=today))
        more = _undone(now)
    return {
        "day": int(found["day"] or 0) + more["day"],
        "month": int(found["month"] or 0) + more["month"],
    }


def cannot_wait(message) -> bool:
    """Sign-in mail (codes, links, notices about a login), except what the
    sender marked ``portal_can_wait`` (invitations)."""
    from core.email import ACCOUNT, is_signin_mail

    if getattr(message, "portal_can_wait", False):
        return False
    return is_signin_mail() or getattr(message, "portal_kind", "") == ACCOUNT


def _has_room(message) -> bool:
    """Whether email that can wait still has a share of the allowance for it."""
    count = used()
    left = min(OTHER_DAY - count["day"], OTHER_MONTH - count["month"])
    return len(message.recipients()) <= left


# --- Sending --------------------------------------------------------------------------------


def _pass_on(exc: EmailApiError, *, from_ses: bool, urgent: bool) -> bool:
    """Whether the other service may send what this one did not take."""
    if from_ses and exc.code in MESSAGE_FAULTS:
        return False
    if from_ses and exc.code == "rate_limited":
        return urgent
    return urgent or exc.nothing_went


def _send_one(message) -> None:
    from comms import ses, smtp2go

    urgent = cannot_wait(message)
    state = current()
    order = [ses, smtp2go]
    if _chosen_only.get():
        order = [ses]
    elif state is not None and timezone.now() < state["retry_at"]:
        order = [smtp2go, ses]
    problem = None
    for service in order:
        from_ses = service is ses
        if not from_ses and not urgent and not _has_room(message):
            continue
        try:
            message.provider_message_id = service.send(message)
        except EmailApiError as exc:
            if from_ses and exc.code not in MESSAGE_FAULTS and exc.code != "rate_limited":
                _failed(exc.code)
            if problem is None or from_ses:  # the chosen service's reason is the one shown
                problem = exc
                message.refused_by = service.PROVIDER
            if _pass_on(exc, from_ses=from_ses, urgent=urgent):
                continue
            break
        message.provider = service.PROVIDER
        if from_ses and state is not None:
            _here.clear()
            _when_committed(lambda: _over(state))
            logger.warning("email_backup.no_longer_needed")
        # At once, not after the batch: the next one counts what is left.
        _record_sent(message)
        if not from_ses:
            _count_if_undone(message)
        return
    raise problem


def send(messages, *, fail_silently: bool = False) -> int:
    """Send each message with SES, or the backup, and record who took it.
    Raises the first failure, as the services' own backends do."""
    sent = 0
    messages = [m for m in messages if m.recipients()]
    for at, message in enumerate(messages):
        try:
            _send_one(message)
        except Exception as exc:
            code = getattr(exc, "code", "") or type(exc).__name__
            if fail_silently and isinstance(exc, EmailApiError):
                _record_failed([message], code)
                continue
            _record_failed(messages[at:], code)  # the rest of the batch is not tried
            raise
        sent += 1
    return sent


def _record_sent(message) -> None:
    """Which service took it. Never fails a send: the email went."""
    from comms import delivery

    try:
        delivery.record_sent([message], all_sent=True, provider=message.provider)
    except Exception as exc:
        logger.warning("email_backup.not_recorded", extra={"exc_type": type(exc).__name__})


def _record_failed(messages, reason: str) -> None:
    from comms import delivery, ses

    try:
        for message in messages:
            by = getattr(message, "refused_by", "") or ses.PROVIDER
            delivery.record_failed([message], provider=by, reason=reason)
    except Exception as exc:  # the record is missing; the failure is still raised
        logger.warning("email_backup.not_recorded", extra={"exc_type": type(exc).__name__})


# --- System administration, health and the set-up wizard -----------------------------------------


def _reason(code: str) -> str:
    from comms import ses

    return ses.FAILURE_WORDS.get(code, "the request to Amazon SES failed")


def overview(now=None) -> dict | None:
    """The Email card's backup line; None unless Amazon SES is chosen."""
    from comms import delivery, ses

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
        "reports_problem": delivery.backup_reports_problem(),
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
    count = used()
    if count["day"] >= OTHER_DAY or count["month"] >= OTHER_MONTH:
        other = "only: the share for other email is used up"
    else:
        other = f"and other email, up to {OTHER_DAY} a day and {OTHER_MONTH} a month"
    return (
        f"Amazon SES is not taking all email since {since} UTC: {_reason(state['code'])}. "
        f"SMTP2Go, the backup, sends sign-in email {other}"
    )
