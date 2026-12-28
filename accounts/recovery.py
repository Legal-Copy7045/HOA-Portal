"""Self-service account recovery with a waiting period (decision D58).

For someone who lost their phone (or passkey) *and* their recovery codes.
Only ordinary logins may use it: owners, authorized / view-only / tenant
contacts and former owners. Anyone who holds, or held in the last
``STAFF_LOOKBACK_DAYS``, a board seat, an office or a manager, sysadmin,
auditor or ARC reviewer role gets the two-board-member assisted reset
instead (accounts.mfa_reset), and is never told which applies to them.

The flow:

1. Sign-in help → "I've lost my phone and recovery codes" → an email address.
   The page always answers the same way. The worker emails a single-use link
   only to an eligible, active, enrolled login (``send_link``).
2. The link opens a page where the person confirms; that starts the request
   (``start``): it waits ``recovery.wait_hours`` (never under 24). At once the
   person's every email address, their verified text number (if they opted
   in) and the board are told; every notice says how to cancel.
3. Anyone can stop it: the person from a signed-in page or simply by signing
   in with their passkey or app, a board member from My items.
4. After the wait, a fresh emailed link opened in a browser lets the person,
   in that browser session only, finish (``complete``): every old passkey,
   app and recovery code is removed, they are signed out everywhere else,
   and the enrollment window of accounts.enrollment opens in this session.
5. For ``recovery.lock_hours`` afterwards (never under 24) the account
   cannot vote, give proxies, change contact details, notices, statement
   emails or the weekly digest choice (D87), set up
   automatic payments or ask for account changes: services call
   ``refuse_if_locked``.

Email alone never signs anyone in without the waiting period and the alerts
(the owner accepted that trade-off for ordinary accounts, D58).
"""

from __future__ import annotations

import contextlib
import datetime
import hashlib
import hmac
import secrets

from django.conf import settings
from django.db import transaction
from django.urls import reverse
from django.utils import timezone

from accounts.models import (
    AccountRecovery,
    RecoveryCancelledBy,
    RecoveryLink,
    RecoveryLinkPurpose,
    User,
)
from audit.services import record_event
from core.scoping import system_access
from core.site_name import short_name

# Floors and ceilings that hold whatever the board's settings say.
MIN_WAIT_HOURS = 24  # 48 until D-SIMPLER (owner 2026-12-25)
MIN_LOCK_HOURS = 24
# 30 days: the most the approval rule ``accounts.recovery_lock`` accepts
# (owner 2026-12-16, Aikido #45); the wait's own setting still stops at 336.
MAX_HOURS = 30 * 24
# Staff roles ended this recently still rule out self-service recovery.
STAFF_LOOKBACK_DAYS = 30
# At most this many recoveries started per login in 30 days.
MAX_PER_30_DAYS = 3
# Emailed links: short-lived and few.
LINK_TTL = datetime.timedelta(hours=1)
MAX_LINKS_PER_DAY = 5
# "Your recovery is still waiting" notices: at most this many per person a
# day (D87): asking again cannot flood their inboxes.
MAX_WAITING_NOTICES_PER_DAY = 1
# After the wait the person has this long to finish before it expires.
FINISH_WITHIN = datetime.timedelta(days=7)
# The board's My items entry after a completed recovery.
BOARD_REVIEW_DAYS = 7

SESSION_LINK = "account_recovery_link"
SESSION_TOKEN = "account_recovery_token_hash"  # noqa: S105  # nosec B105


class RecoveryError(ValueError):
    """Safe to show."""


class RecoveryLocked(RecoveryError):
    """An action refused during the lock after a recovery."""


# --- Settings ----------------------------------------------------------------------


def _hours(key: str, floor: int) -> int:
    from community.rules import rule

    try:
        value = int(rule(key) or 0)
    except (TypeError, ValueError):
        value = 0
    return min(max(value, floor), MAX_HOURS)


def wait_hours() -> int:
    """The waiting period for a request starting now (rule recovery.wait_hours)."""
    return _hours("recovery.wait_hours", MIN_WAIT_HOURS)


LOCK_RULE = "accounts.recovery_lock"  # its approval rule (D181, core.approval_rules)


def lock_floor() -> int:
    """The least the lock lasts: its approval rule (default 24 hours; the
    owner, 2026-12-08: adjustable with a risk warning, 0 switches it off)."""
    from core import approval_rules

    return approval_rules.wait_hours(LOCK_RULE)


def lock_hours() -> int:
    """The lock after completion for a request starting now (rule
    recovery.lock_hours, never under the approval rule's hours; none when
    that rule is 0)."""
    floor = lock_floor()
    if not floor:
        return 0
    return _hours("recovery.lock_hours", floor)


def when(value: datetime.datetime) -> str:
    """'Saturday, November 28 at 3:15 PM' in the site's time zone."""
    local = timezone.localtime(value)
    hour = local.strftime("%I").lstrip("0") or "12"
    return f"{local:%A, %B} {local.day} at {hour}:{local:%M %p}"


def _absolute(path: str) -> str:
    return f"{settings.PORTAL_BASE_URL}{path}"


# --- Who may recover themselves -------------------------------------------------------


def _staff_recently(user: User) -> bool:
    """A board seat, an office or any role now, or ended within the lookback."""
    from community.models import BoardSeat, OfficeHolding, Person, RoleAssignment

    cutoff = timezone.localdate() - datetime.timedelta(days=STAFF_LOOKBACK_DAYS)
    with system_access("account recovery eligibility"):
        person = Person.objects.filter(user=user).first()
        if person is None:
            return True
        if (
            BoardSeat.objects.filter(person=person)
            .exclude(ended_on__isnull=False, ended_on__lte=cutoff)
            .exists()
        ):
            return True
        if (
            OfficeHolding.objects.filter(person=person)
            .exclude(end_date__isnull=False, end_date__lte=cutoff)
            .exists()
        ):
            return True
        return (
            RoleAssignment.objects.filter(person=person)
            .exclude(end_date__isnull=False, end_date__lte=cutoff)
            .exists()
        )


def eligible(user: User | None) -> bool:
    """May this login recover itself? Ordinary roles only (D58)."""
    from accounts.auth import has_strong_authenticator
    from accounts.phone_signin import method_of
    from accounts.signin_email import changed_by_board_lately
    from core import policy

    if user is None or not user.is_active or user.is_staff or user.is_superuser:
        return False
    if _staff_recently(user):
        return False
    # D-SIGNIN-EMAIL: just after the board changed where its emails go, a link
    # alone must not open it; another board member resets the sign-in instead.
    if changed_by_board_lately(user):
        return False
    groups = policy.roles_for(user).groups
    if not groups or not groups <= policy.SELF_SERVICE | {policy.COMMITTEE_MEMBER}:
        return False
    # Only an enrolled login recovers; one that never set up a passkey or app
    # (or phone codes, D164) needs a new invitation from the board.
    # Phone codes count even while the board has them switched off: those
    # owners then recover this way.
    return has_strong_authenticator(user) or method_of(user) is not None


# --- Requests -----------------------------------------------------------------------


def open_recovery(user: User) -> AccountRecovery | None:
    """The waiting or ready request of this login, if any."""
    now = timezone.now()
    return (
        AccountRecovery.objects.unscoped("open recovery")
        .filter(
            subject=user,
            cancelled_at__isnull=True,
            completed_at__isnull=True,
            expires_at__gt=now,
        )
        .first()
    )


def _recent_count(user: User) -> int:
    since = timezone.now() - datetime.timedelta(days=30)
    return (
        AccountRecovery.objects.unscoped("recovery limit")
        .filter(subject=user, started_at__gte=since)
        .count()
    )


def _hash(token: str) -> str:
    return hashlib.sha256((token or "").encode()).hexdigest()


def _new_link(user: User, purpose: str, recovery: AccountRecovery | None = None) -> str:
    token = secrets.token_urlsafe(32)
    now = timezone.now()
    RecoveryLink.objects.create(
        subject=user,
        purpose=purpose,
        recovery=recovery,
        token_hash=_hash(token),
        created_at=now,
        expires_at=now + LINK_TTL,
    )
    return token


def _waiting_notices_since(user: User, since) -> int:
    """ "Still waiting" notices emailed to this person since ``since`` (each
    one is the audited refusal with reason "waiting")."""
    from audit.models import AuditEvent

    return AuditEvent.objects.filter(
        action="account_recovery.link_refused",
        target_type=user._meta.label_lower,
        target_id=str(user.pk),
        occurred_at__gte=since,
        metadata__reason="waiting",
    ).count()


def _refuse(user: User, reason: str) -> None:
    record_event(
        "account_recovery.link_refused",
        target=user,
        metadata={"user_id": user.pk, "reason": reason},
    )


def _mail(emails, subject: str, body: str, board: bool = False) -> None:
    from comms.notify import send_now
    from core.email import signin_mail

    # Recovery links and notices are sign-in mail (EXP-005); the board's copy is not.
    with signin_mail(not board):
        send_now(
            emails, subject=f"[{short_name()}] {subject}", body=body, board=board, urgent=board
        )


def _status_url() -> str:
    return _absolute(reverse("account_recovery_status"))


def send_link(user_id: int) -> str:
    """Worker: what the "lost my phone and recovery codes" form leads to.

    Returns what happened ("sent_start", "sent_finish", "waiting", or why
    nothing was sent) for tests and the audit; the page never shows it."""
    if not user_id:
        return "unknown"
    with transaction.atomic(), system_access("account recovery link"):
        user = User.objects.select_for_update().filter(pk=user_id).first()
        if user is None:
            return "unknown"
        if not eligible(user):
            _refuse(user, "ineligible")
            return "ineligible"
        since = timezone.now() - datetime.timedelta(days=1)
        if (
            RecoveryLink.objects.filter(subject=user, created_at__gte=since).count()
            >= MAX_LINKS_PER_DAY
        ):
            _refuse(user, "link_limit")
            return "link_limit"
        current = open_recovery(user)
        emails, _number = _contacts(user)
        if current is not None and current.status == "waiting":
            if _waiting_notices_since(user, since) >= MAX_WAITING_NOTICES_PER_DAY:
                _refuse(user, "waiting_limit")
                return "waiting_limit"
            _mail(
                emails,
                "Your account recovery is still waiting",
                f"Someone asked again to recover the sign-in for this address.\n\n"
                f"A recovery is already waiting. You can finish it from "
                f"{when(current.effective_ready_at)}; ask for a new link on the sign-in help "
                f"page then.\n\nIf this wasn't you, cancel it now: sign in as usual with your "
                f"passkey or authenticator app (that cancels it), or open\n"
                f"{_status_url()}\nor call the board.\n\n-- \n{settings.SITE_NAME}",
            )
            _refuse(user, "waiting")
            return "waiting"
        if current is not None:  # ready: a link to finish it
            token = _new_link(user, RecoveryLinkPurpose.FINISH, current)
            purpose, subject = "finish", "Finish recovering your sign-in"
            text = (
                "The waiting period for your account recovery is over. To replace your old "
                "passkeys and authenticator app with new ones, open this link within "
                f"an hour, on the phone or computer you will use:\n\n{_link_url(token)}\n\n"
                "The link works once."
            )
        else:
            if _recent_count(user) >= MAX_PER_30_DAYS:
                _refuse(user, "limit")
                return "limit"
            token = _new_link(user, RecoveryLinkPurpose.START)
            purpose, subject = "start", "Recover your sign-in"
            text = (
                "Someone (we hope you) asked to recover the sign-in for this address because "
                "the phone or passkey and the recovery codes are lost.\n\n"
                f"To start, open this link within an hour:\n\n{_link_url(token)}\n\n"
                f"For your security, a recovery waits {wait_hours()} hours before it can be "
                "finished. You, the board and every address we have for you are told. If you "
                "still have your passkey, authenticator app or a recovery code, you don't need "
                "this: sign in as usual."
            )
        _mail(
            [user.email],
            subject,
            f"{text}\n\nIf this wasn't you, ignore this email: nothing changes unless the "
            f"link is used.\n\n-- \n{settings.SITE_NAME}",
        )
        record_event(
            "account_recovery.link_sent",
            target=user,
            metadata={"user_id": user.pk, "purpose": purpose},
        )
    return f"sent_{purpose}"


def _link_url(token: str) -> str:
    return _absolute(reverse("recovery_link", args=[token]))


def _contacts(user: User) -> tuple[list[str], str]:
    from community.services import recovery_contacts

    return recovery_contacts(user)


def find_link(token: str) -> RecoveryLink | None:
    """An unused, unexpired link for this token (or None)."""
    if not token or len(token) > 100:
        return None
    link = (
        RecoveryLink.objects.unscoped("recovery link")
        .select_related("subject", "recovery")
        .filter(token_hash=_hash(token))
        .first()
    )
    return link if link is not None and link.usable else None


def link_from_session(request) -> RecoveryLink | None:
    """The link this browser session opened, if still usable and current."""
    link_id = request.session.get(SESSION_LINK)
    token_hash = request.session.get(SESSION_TOKEN) or ""
    if not link_id or not token_hash:
        return None
    link = (
        RecoveryLink.objects.unscoped("recovery link from session")
        .select_related("subject", "recovery")
        .filter(pk=link_id)
        .first()
    )
    if link is None or not hmac.compare_digest(link.token_hash, token_hash) or not link.usable:
        return None
    return link


def forget_session(request) -> None:
    request.session.pop(SESSION_LINK, None)
    request.session.pop(SESSION_TOKEN, None)


def _use(link: RecoveryLink) -> RecoveryLink:
    """Mark the link used (under a lock); refuses one already used."""
    locked = RecoveryLink.objects.unscoped("use recovery link").select_for_update().get(pk=link.pk)
    if not locked.usable:
        raise RecoveryError("This link has already been used or has expired.")
    locked.used_at = timezone.now()
    locked.save(update_fields=["used_at"])
    return locked


def start(link: RecoveryLink, *, request=None) -> AccountRecovery:
    """The person confirmed on the page: start the waiting period and tell
    everyone at once."""
    if link.purpose != RecoveryLinkPurpose.START:
        raise RecoveryError("This link is not for starting a recovery.")
    with transaction.atomic(), system_access("start account recovery"):
        user = User.objects.select_for_update().get(pk=link.subject_id)
        _use(link)
        if not eligible(user):
            _refuse(user, "ineligible")
            raise RecoveryError(INELIGIBLE)
        if open_recovery(user) is not None:
            raise RecoveryError("A recovery for this account is already under way.")
        if _recent_count(user) >= MAX_PER_30_DAYS:
            _refuse(user, "limit")
            raise RecoveryError(
                "Too many recoveries were started for this account recently. Please ask "
                "the board for an assisted reset."
            )
        now = timezone.now()
        wait, lock = wait_hours(), lock_hours()
        recovery = AccountRecovery.objects.create(
            subject=user,
            started_at=now,
            wait_hours=wait,
            lock_hours=lock,
            ready_at=now + datetime.timedelta(hours=wait),
            expires_at=now + datetime.timedelta(hours=wait) + FINISH_WITHIN,
        )
        emails, number, board = _notify_started(user, recovery)
        record_event(
            "account_recovery.started",
            request=request,
            target=user,
            metadata={
                "recovery_id": recovery.pk,
                "user_id": user.pk,
                "wait_hours": wait,
                "lock_hours": lock,
                "emails": emails,
                "sms": number,
                "board": board,
            },
        )
    return recovery


INELIGIBLE = "This account can't be recovered this way. Please ask the board for an assisted reset."


def _notify_started(user: User, recovery: AccountRecovery) -> tuple[int, bool, int]:
    """Every email on file, the verified text number, and the board. The emails are kept
    until they have gone (``comms.after_commit``): a recovery nobody could be told about
    is never finished (``alerted``; CodeRabbit sweep signin-security F012). Returns
    counts (for the audit) only."""
    from comms import after_commit
    from comms.models import AfterCommitSend
    from community.services import board_emails

    emails, number = _contacts(user)
    after_commit.record(AfterCommitSend.RECOVERY_STARTED, target=recovery)
    return len(emails), bool(number) and _text(number), len(board_emails())


NOT_ALERTED = (
    "The portal couldn't email the notice of this recovery to you and the board, so it can't "
    "be finished this way. Please ask the board for an assisted reset."
)
ALERT_WAITS = (
    "The portal is still trying to email the notice of this recovery to you and the board. "
    "Please ask for a new link in an hour. If you are in a hurry, ask the board for an "
    "assisted reset."
)


def _alert_still_tried(recovery: AccountRecovery) -> bool:
    from comms import after_commit
    from comms.models import AfterCommitSend

    return (
        after_commit.still_trying()
        .filter(
            kind=AfterCommitSend.RECOVERY_STARTED,
            target_type=recovery._meta.label_lower,
            target_id=recovery.pk,
        )
        .exists()
    )


def alerted(recovery: AccountRecovery) -> bool:
    """The start alerts went out (a recovery from before they were kept has no send)."""
    from comms.models import AfterCommitSend

    sends = AfterCommitSend.objects.filter(
        kind=AfterCommitSend.RECOVERY_STARTED,
        target_type=recovery._meta.label_lower,
        target_id=recovery.pk,
    )
    return not sends.exists() or sends.filter(attempts__done=True).exists()


def deliver_started(send) -> None:
    """The start alerts, tried until they go (``comms.after_commit``): an exception means
    "try again". Each address is tried; the person and the board each count as told once
    one of their addresses was accepted, and a side told is not told again by a later try."""
    from community.services import board_emails, person_and_homes

    with system_access("recovery start alerts"):
        recovery = AccountRecovery.objects.select_related("subject").get(pk=send.target_id)
        if not recovery.is_open:
            return  # canceled since: that has its own email
        user = recovery.subject
        emails, _number = _contacts(user)
        name, homes = person_and_homes(user)
        board = board_emails()
    ready = when(recovery.ready_at)
    told = _told(recovery, "person") or _send_each(
        emails,
        "Someone asked to recover your sign-in",
        "Someone asked to recover the sign-in to your account, saying the phone or passkey "
        f"and the recovery codes were lost.\n\nIf it was you: you can finish it from {ready}. "
        "Ask for a new link on the sign-in help page then.\n\n"
        "If this wasn't you, cancel it now: sign in as usual with your passkey or "
        f"authenticator app (that cancels it at once), or open\n{_status_url()}\nor call "
        f"the board. Nothing changes before {ready}.\n\n-- \n{settings.SITE_NAME}",
    )
    where = f" ({', '.join(homes)})" if homes else ""
    if told:
        _told(recovery, "person", now=True)
    board_told = _told(recovery, "board") or _send_each(
        board,
        "Account recovery requested",
        f"{name}{where} asked to recover their sign-in (lost phone and recovery codes). "
        f"They can finish it from {ready}.\n\nIf this looks wrong, cancel it from My items: "
        f"{_absolute(reverse('recovery_board', args=[recovery.pk]))}\n\n"
        f"-- \n{settings.SITE_NAME}",
        board=True,
        told=emails,
    )
    if board_told:
        _told(recovery, "board", now=True)
    if not told or not board_told:
        raise RecoveryError("The recovery alerts did not go out.")


def _told(recovery, side: str, *, now: bool = False) -> bool:
    """Whether an earlier try told this side (``now``: it has just been). Kept
    in the cache: lost, they get the email twice."""
    from django.core.cache import cache

    key = f"recovery-alert:{recovery.pk}:{side}"
    if now:
        cache.set(key, True, 3 * 24 * 60 * 60)
    return bool(cache.get(key))


def _send_each(emails, subject: str, body: str, *, board: bool = False, told=()) -> bool:
    """Send now to each address; whether any was accepted (or there is none).
    Board mail to someone who has yet to use a passkey or app goes out as "Sign
    in to see your work", which tells the board nothing (#522): it counts only
    where the person recovering, already told, reads that address (``told``)."""
    from django.core.mail import send_mail

    from comms.notify import board_subject
    from core import elevation
    from core.email import EmailUnavailable, mail_audience, signin_mail

    subject = f"[{short_name()}] {subject}"
    swapped = set(elevation.held_mail_addresses()) - {e.lower() for e in told} if board else set()
    emails = sorted({e for e in emails if e})
    accepted = 0
    # Recovery links and notices are sign-in mail (EXP-005); the board's copy is not.
    # Every board member's list shows the alert as sent to them (D-SENT-LIST).
    with signin_mail(not board), mail_audience(emails if board else ()):
        for email in emails:
            try:
                # 0 when the message hold or the elevation guard kept it: not told.
                went = send_mail(board_subject(subject) if board else subject, body, None, [email])
                accepted += went if email.strip().lower() not in swapped else 0
            except EmailUnavailable:
                continue  # noted by the mail backend; the others are still tried
    return bool(accepted) or not emails


def _text(number: str, what: str = "someone asked to recover your sign-in") -> bool:
    """One short text, only while the text-alert feature is on and set up.
    The text carries no names or account details."""
    from comms import sms

    if not sms.available() or not sms.can_send():
        return False
    body = (
        f"{settings.SITE_NAME}: {what}. If this wasn't you, cancel: {_status_url()} {sms.STOP_NOTE}"
    )

    def go():
        with contextlib.suppress(sms.SmsError):
            sms.provider().send(number, body)

    transaction.on_commit(go)
    return True


def cancel(recovery: AccountRecovery, *, actor, by: str, request=None) -> AccountRecovery:
    """Stop a waiting or ready recovery: the person, a board member, or the
    person signing in with their existing passkey or app."""
    from core import policy

    if by == RecoveryCancelledBy.BOARD:
        policy.require(actor, "account_recovery.cancel")
    elif actor is None or actor.pk != recovery.subject_id:
        raise RecoveryError("Only the person or the board can cancel this.")
    with transaction.atomic(), system_access("cancel account recovery"):
        row = AccountRecovery.objects.select_for_update().get(pk=recovery.pk)
        if not row.is_open:
            raise RecoveryError("This recovery is not waiting any more.")
        row.cancelled_at = timezone.now()
        row.cancelled_by = actor
        row.cancel_reason = by
        row.save(update_fields=["cancelled_at", "cancelled_by", "cancel_reason"])
        RecoveryLink.objects.filter(recovery=row, used_at__isnull=True).update(
            used_at=row.cancelled_at
        )
        record_event(
            "account_recovery.cancelled",
            actor=actor,
            request=request,
            target=row.subject,
            metadata={"recovery_id": row.pk, "user_id": row.subject_id, "by": by},
        )
        emails, _number = _contacts(row.subject)
        who = {
            RecoveryCancelledBy.BOARD: "A board member canceled",
            RecoveryCancelledBy.PERSON: "You canceled",
            RecoveryCancelledBy.SIGNED_IN: "You signed in with your passkey or app, which "
            "cancelled",
        }[by]
        _mail(
            emails,
            "Account recovery canceled",
            f"{who} the request to recover the sign-in to your account. Nothing was "
            f"changed.\n\n-- \n{settings.SITE_NAME}",
        )
    return row


def cancel_on_sign_in(user: User, request=None) -> AccountRecovery | None:
    """Called after a sign-in that used an existing passkey or app."""
    current = open_recovery(user)
    if current is None:
        return None
    return cancel(current, actor=user, by=RecoveryCancelledBy.SIGNED_IN, request=request)


def complete(link: RecoveryLink, *, request) -> User:
    """After the wait, in the browser session that opened the finish link:
    remove the old authenticators, sign out everywhere else, sign in here and
    open the enrollment window (accounts.enrollment) for this session only."""
    from allauth.account.internal.flows.login import record_authentication
    from allauth.mfa.models import Authenticator
    from django.contrib.auth import login

    from accounts import enrollment

    if link.purpose != RecoveryLinkPurpose.FINISH or link.recovery_id is None:
        raise RecoveryError("This link is not for finishing a recovery.")
    with transaction.atomic(), system_access("complete account recovery"):
        user = User.objects.select_for_update().get(pk=link.subject_id)
        _use(link)
        recovery = AccountRecovery.objects.select_for_update().get(pk=link.recovery_id)
        if recovery.status == "waiting":
            raise RecoveryError(
                "The waiting period is not over yet: come back on "
                f"{when(recovery.effective_ready_at)}."
            )
        if recovery.status != "ready":
            raise RecoveryError("This recovery is not open any more.")
        if not alerted(recovery):
            raise RecoveryError(ALERT_WAITS if _alert_still_tried(recovery) else NOT_ALERTED)
        if not eligible(user):
            _refuse(user, "ineligible")
            raise RecoveryError(INELIGIBLE)
        removed, _ = Authenticator.objects.filter(user=user).delete()
        # D164: phone sign-in codes go too (a lost phone is why many recover).
        from accounts.phone_signin import remove_for_reset

        remove_for_reset(user, reason="recovery")
        user.session_generation += 1
        user.save(update_fields=["session_generation"])
        recovery.completed_at = timezone.now()
        recovery.save(update_fields=["completed_at"])
        record_event(
            "account_recovery.completed",
            request=request,
            actor=user,
            target=user,
            metadata={
                "recovery_id": recovery.pk,
                "user_id": user.pk,
                "removed": removed,
                "lock_hours": recovery.lock_hours,
                "shortened": recovery.shortened,
            },
        )
        emails, _number = _contacts(user)
        until = when(recovery.lock_until)
        _mail(
            emails,
            "Your sign-in was recovered",
            "Your old passkeys, authenticator app and recovery codes were removed, and you "
            "are setting up new ones. For your security, voting, proxies, contact "
            f"details and automatic payments are on hold until {until}.\n\nIf this wasn't "
            f"you, call the board right away.\n\n-- \n{settings.SITE_NAME}",
        )
        from community.services import board_emails, person_and_homes

        name, homes = person_and_homes(user)
        where = f" ({', '.join(homes)})" if homes else ""
        _mail(
            board_emails(),
            "Account recovery completed",
            f"{name}{where} recovered their sign-in after the "
            f"{'shortened waiting period' if recovery.shortened else 'waiting period'}. "
            "Review it if "
            f"you did not expect it: {_absolute(reverse('recovery_board', args=[recovery.pk]))}"
            f"\n\n-- \n{settings.SITE_NAME}",
            board=True,
        )
    request.session.cycle_key()
    forget_session(request)
    record_authentication(
        request, user, method="password", reauthenticated=True, via="account_recovery"
    )
    login(request, user, backend="allauth.account.auth_backends.AuthenticationBackend")
    enrollment.grant(request, via="recovery")
    return user


# --- The lock after a recovery --------------------------------------------------------


def locked_until(user) -> datetime.datetime | None:
    """While the lock after a completed recovery lasts: when it ends."""
    if user is None or not getattr(user, "is_authenticated", False) or not user.pk:
        return None
    now = timezone.now()
    rows = (
        AccountRecovery.objects.unscoped("recovery lock")
        .filter(
            subject_id=user.pk,
            completed_at__gte=now - datetime.timedelta(hours=MAX_HOURS),
        )
        .values_list("completed_at", "lock_hours")
    )
    until = None
    for completed_at, hours in rows:
        end = completed_at + datetime.timedelta(hours=hours)
        if end > now and (until is None or end > until):
            until = end
    return until


def for_every_page(user) -> tuple[datetime.datetime | None, bool]:
    """(``locked_until``, whether a recovery of this login is waiting or ready), in one
    query: an owner still signed in learns of a recovery they didn't start (D-RECOVERY-SEEN)."""
    from django.db.models import Q

    now = timezone.now()
    rows = list(
        AccountRecovery.objects.unscoped("recovery banner")
        .filter(subject_id=user.pk)
        .filter(
            Q(completed_at__gte=now - datetime.timedelta(hours=MAX_HOURS))
            | Q(cancelled_at__isnull=True, completed_at__isnull=True, expires_at__gt=now)
        )
        .values_list("completed_at", "lock_hours")
    )
    ends = [at + datetime.timedelta(hours=hours) for at, hours in rows if at is not None]
    return max((e for e in ends if e > now), default=None), any(at is None for at, _h in rows)


def lock_message(until: datetime.datetime) -> str:
    return (
        f"For your security, this is available again on {when(until)} because your "
        "sign-in was recently recovered."
    )


def refuse_if_locked(actor, what: str, error: type[Exception] = RecoveryLocked) -> None:
    """Every service in the lock list calls this first (D58). ``error`` is the
    calling service's own error class, so its views show the message on the
    form like any other refusal. ``what`` names the action, for readers."""
    from core.policy import SYSTEM

    if actor is SYSTEM or actor is None:
        return
    if not lock_floor():
        return  # the approval rule switched the lock off (D181)
    until = locked_until(actor)
    if until is not None:
        raise error(lock_message(until))


# --- Board review -------------------------------------------------------------------


def board_items_queryset():
    """Requests the board should see: open ones, and completed in the last week."""
    from django.db.models import Q

    now = timezone.now()
    return (
        AccountRecovery.objects.unscoped("board recovery items")
        .filter(
            Q(cancelled_at__isnull=True, completed_at__isnull=True, expires_at__gt=now)
            | Q(completed_at__gte=now - datetime.timedelta(days=BOARD_REVIEW_DAYS))
        )
        .select_related("subject")
        .order_by("started_at")
    )


def has_recovery_on_record(user) -> bool:
    """Any self-service recovery ever started for this login (open, finished,
    cancelled or expired). Counts as "a reset on record" for other sign-in
    repair paths (e.g. a board "send a new setup link"), so they never overlap."""
    return AccountRecovery.objects.unscoped("recovery on record").filter(subject=user).exists()
