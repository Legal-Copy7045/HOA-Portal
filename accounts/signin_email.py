"""Changing the address someone signs in with (D-SIGNIN-EMAIL).

The person does it themselves from My profile: a fresh check that it's them
(their passkey or app, or a new code to their current phone), then a 6-digit
code emailed to the new address. The code only proves the mailbox works and is
theirs to read; it is never a second factor. Every address on file hears of it,
the earlier one included. The passkey, app or phone codes stay as they are.
The change waits in the person's own session until the code is typed.

Someone who lost both the mailbox and their way in asks the board: a board
member changes it on the person's page (``community.services.
set_signin_email_by_board``). For ``BOARD_DAYS`` after that the emailed account
recovery and new setup links are off for that login, and that board member can't be the one who
resets its passkey or app: one person never both redirects a sign-in and opens
it."""

from __future__ import annotations

import datetime
import hashlib
import hmac
import logging
import secrets

from allauth.account.models import EmailAddress
from django.conf import settings
from django.db import IntegrityError, transaction
from django.urls import reverse
from django.utils import timezone

from accounts import phone_signin
from accounts.models import RecoveryLink, User
from audit.services import record_event
from core.scoping import system_access

logger = logging.getLogger(__name__)

SESSION_KEY = "signin_email_change"
MINUTES, TRIES, SENDS = 15, 5, 3  # as the printed letter's emailed code
BOARD_DAYS = 7
BY_BOARD = "signin_email.changed_by_board"


class SigninEmailError(Exception):
    """A refusal in words the person can act on."""


class FreshNeeded(SigninEmailError):
    """The person confirms it's them first; nothing was changed."""


def _hash(code: str) -> str:
    return hmac.new(settings.SECRET_KEY.encode(), code.encode(), hashlib.sha256).hexdigest()


def _guard(request) -> None:
    """Who may change it now: the login itself, with a fresh check, never a
    read-only or just-recovered one, and never while viewing as a persona."""
    from accounts.recovery import refuse_if_locked
    from community.services import refuse_read_only
    from core import demo_mode

    demo_mode.refuse_switched(request, error=SigninEmailError)
    refuse_read_only(request.user)
    refuse_if_locked(request.user, "sign-in email", SigninEmailError)
    if not phone_signin.fresh(request):
        raise FreshNeeded(phone_signin.WORDS["not_fresh"])


def _state(request) -> dict:
    state = request.session.get(SESSION_KEY) or {}
    return state if state.get("user") == request.user.pk else {"user": request.user.pk}


def waiting_for(request) -> str:
    """The new address whose code this session is waiting for, "" if none."""
    state = _state(request)
    return state.get("email", "") if state.get("code") else ""


def forget(request) -> None:
    """Start again, keeping count of the codes sent in the last hour."""
    state = _state(request)
    request.session[SESSION_KEY] = {"user": state["user"], "sends": state.get("sends", [])}


def send_code(request, email: str) -> None:
    """Email a code to the new address. The page answers the same when the
    address is someone else's: that mailbox gets a notice instead of a code."""
    from community.services import CommunityError, clean_email, email_in_use, person_id_of
    from core.email import signin_mail

    _guard(request)
    user = request.user
    try:
        email = clean_email(email)
    except CommunityError as exc:
        raise SigninEmailError(str(exc)) from exc
    if email == user.email:
        raise SigninEmailError("You already sign in with that address.")
    now = timezone.now().timestamp()
    state = _state(request)
    sent = [at for at in state.get("sends", []) if at > now - 3600]
    if len(sent) >= SENDS or _too_many(user):
        raise SigninEmailError("Too many codes were sent. Wait an hour, then try again.")
    taken = email_in_use(email, person_id=person_id_of(user))
    code = f"{secrets.randbelow(10**6):06d}"
    if taken:
        subject = "Someone tried to sign in with this address"
        body = (
            "Someone asked to use this email address to sign in to their own account. It "
            "already belongs to a person in the portal, so nothing was changed and no code "
            "was sent. If it was you, ask the board for help. If it wasn't, you can ignore "
            "this email."
        )
    else:
        subject = "Your email check code"
        body = (
            f"Your code to confirm this email address is {code}.\n\n"
            f"It works for {MINUTES} minutes. Type it on the page where you asked to change "
            "your sign-in email. It is not a password and never a way to sign in. If you "
            "didn't ask for it, ignore this email."
        )
    from django.core.mail import send_mail

    try:
        with signin_mail():
            send_mail(subject=subject, message=body, from_email=None, recipient_list=[email])
    except Exception as exc:  # the relay's error is not the person's
        logger.warning("signin_email.code_failed", extra={"exc_type": type(exc).__name__})
        raise SigninEmailError(
            "The email could not be sent just now. Try again in a few minutes."
        ) from exc
    request.session[SESSION_KEY] = {
        "user": user.pk,
        "email": email,
        # Someone else's address gets a code nobody was told: it never matches.
        "code": _hash(secrets.token_hex(16) if taken else code),
        "expires": now + MINUTES * 60,
        "tries": 0,
        "sends": [*sent, now],
    }
    record_event("signin_email.code_sent", actor=user, request=request, target=user)


def _too_many(user) -> bool:
    """Per login across its sessions, so signing in again starts no new count."""
    from core import rate_limit

    return rate_limit.over(f"signin-email:{user.pk}", SENDS * 2)


def confirm(request, typed: str) -> str:
    """The emailed code was typed: change the address. Returns the new one."""
    _guard(request)
    state = _state(request)
    if not state.get("code"):
        raise SigninEmailError("Send a code to your new address first.")
    if state.get("expires", 0) < timezone.now().timestamp() or state.get("tries", 0) >= TRIES:
        forget(request)
        raise SigninEmailError("That code has expired. Send a new one.")
    digits = "".join(ch for ch in str(typed)[:20] if ch in "0123456789")
    if len(digits) != 6 or not hmac.compare_digest(_hash(digits), state["code"]):
        state["tries"] = state.get("tries", 0) + 1
        request.session[SESSION_KEY] = state
        if state["tries"] >= TRIES:
            forget(request)
            raise SigninEmailError("Too many wrong tries. Send a new code.")
        raise SigninEmailError("That code is not right.")
    new = state["email"]
    earlier = _write(request.user.pk, new, actor=request.user, request=request)
    request.session.pop(SESSION_KEY, None)
    request.user.refresh_from_db(fields=["email"])
    _tell(request.user, earlier)
    return new


def write_by_board(user_id: int, new: str, *, actor, request, person_id: int) -> set[str]:
    """The board's change; ``community.services.set_signin_email_by_board`` has
    checked who may make it and tells everyone."""
    return _write(user_id, new, actor=actor, request=request, person_id=person_id)


def changed_by_board_lately(user, by=None) -> bool:
    """Whether a board member (``by``: this one) changed this login's sign-in
    email in the last ``BOARD_DAYS`` days. From the audit trail (ids only)."""
    from audit.models import AuditEvent

    since = timezone.now() - datetime.timedelta(days=BOARD_DAYS)
    with system_access("sign-in email: changed by the board lately"):
        rows = AuditEvent.objects.filter(
            action=BY_BOARD, metadata__user_id=user.pk, occurred_at__gte=since
        )
        if by is not None:
            rows = rows.filter(actor_id=by.pk)
        return rows.exists()


def _write(user_id: int, new: str, *, actor, request, person_id: int | None = None) -> set[str]:
    """The login, allauth's own address and the person's record, together.
    Returns the addresses that were on them before."""
    from community.services import EMAIL_TAKEN, CommunityError, record_signin_email

    try:
        with transaction.atomic(), system_access("sign-in email: the login changes its own"):
            user = User.objects.select_for_update().get(pk=user_id)
            earlier = {user.email}
            earlier |= record_signin_email(user, new)  # refuses an address in use
            User.objects.filter(pk=user.pk).update(email=new)
            EmailAddress.objects.filter(user=user).delete()
            EmailAddress.objects.create(user=user, email=new, verified=True, primary=True)
            # Links already in the earlier mailbox stop working.
            RecoveryLink.objects.filter(subject=user, used_at__isnull=True).update(
                used_at=timezone.now()
            )
            if person_id is None:
                record_event("signin_email.changed", actor=actor, request=request, target=user)
            else:
                record_event(
                    BY_BOARD,
                    actor=actor,
                    request=request,
                    target=user,
                    metadata={"person_id": person_id, "user_id": user.pk},
                )
    except CommunityError as exc:
        raise SigninEmailError(str(exc)) from exc
    except IntegrityError as exc:  # two people took it at the same moment
        raise SigninEmailError(EMAIL_TAKEN) from exc
    return {e for e in earlier if e and e != new}


def _tell(user, earlier: set[str]) -> None:
    """Every address on file, the earlier one included, and the sign-in phone.
    Trouble sending never undoes the change."""
    from comms import mailhold
    from comms.notify import send_now
    from community.services import recovery_contacts
    from core.site_name import short_name

    emails, _text = recovery_contacts(user)
    when = timezone.localtime().strftime("%B %-d, %Y at %-I:%M %p")
    words = "the email address you sign in with was changed"
    try:
        with mailhold.security_notice():
            send_now(
                sorted(set(emails) | earlier),
                subject=f"[{short_name()}] Your sign-in email was changed",
                body=(
                    f"On {when}, {words}. Your passkey, app or phone codes stay the same.\n\n"
                    "If this was you, there is nothing to do.\n\n"
                    "If it wasn't you, contact the board right away.\n\n"
                    f"{settings.PORTAL_BASE_URL}{reverse('mfa_index')}\n\n"
                    f"-- \n{settings.SITE_NAME}"
                ),
            )
        with system_access("sign-in email: the sign-in phone"):
            row = phone_signin.method_of(user)
            number = row.usable_number() if row is not None else ""
        if number:
            phone_signin.text_notice(number, words)
    except Exception as exc:
        logger.warning("signin_email.notice_failed", extra={"exc_type": type(exc).__name__})
