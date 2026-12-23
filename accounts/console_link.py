"""A one-time sign-in link made on the server console (owner 2026-12-21: the first
sysadmin signs up without a password, so "lost every method" needs a way back in
that does not depend on email).

Whoever runs ``manage.py breakglass_signin_link`` on the server
already controls everything the portal holds; the command is a convenience for
them, never a portal page (D117). It removes the login's passkeys, apps,
recovery codes and phone codes (as the assisted reset does), ends every other
session, and prints a link that works once, for an hour, in one browser. Opening
it signs the person in with the setup window open, so they add a new passkey or
app and save new recovery codes. The person and the board are emailed; the
step is audited (channel ``cli``).

The token is signed (``TimestampSigner``) and carries the login's
``session_generation`` after the wipe: using it bumps the generation, so it
works once, and any later sign-in change also kills it. No token is stored.
"""

from __future__ import annotations

from django.conf import settings
from django.core import signing
from django.db import transaction

from accounts.models import User
from audit.models import Channel
from audit.services import record_event
from core.scoping import system_access

SALT = "accounts.console_link"
MAX_AGE = 60 * 60  # one hour


class ConsoleLinkError(ValueError):
    """Safe to show."""


def issue(email: str, *, board_skipped: bool = False, named: str = "") -> str:
    """Wipe the login's sign-in methods and return the link's path (for the console).
    ``board_skipped``: two other board members had methods of their own and were said to
    be locked out too; the record and the board's email say so. ``named``: the sysadmin the
    person at the console gave, for the board's email (typed there, never proved)."""
    from allauth.mfa.models import Authenticator

    from accounts.phone_signin import remove_for_reset

    with transaction.atomic(), system_access("console sign-in link"):
        user = User.objects.select_for_update().filter(email__iexact=email.strip()).first()
        if user is None:
            raise ConsoleLinkError("No login has that email address.")
        if not user.is_active:
            raise ConsoleLinkError("That login is switched off: lift that first.")
        removed, _ = Authenticator.objects.filter(user=user).delete()
        _cancel_open_resets(user)
        remove_for_reset(user, reason="console_link")
        user.session_generation += 1
        user.save(update_fields=["session_generation"])
        token = signing.TimestampSigner(salt=SALT).sign_object(
            {"u": user.pk, "g": user.session_generation}
        )
        record_event(
            "signin.console_link_issued",
            channel=Channel.CLI,
            target=user,
            metadata={"user_id": user.pk, "removed": removed, "board_skipped": board_skipped},
        )
        user_id = user.pk
        transaction.on_commit(lambda: _tell(user_id, board_skipped, named))
    from django.urls import reverse

    return reverse("console_signin", args=[token])


def _cancel_open_resets(user) -> None:
    """An approved, unused assisted reset would send every page to its code
    (RequireMFAMiddleware); the console link replaces it (stand-in SIR-813). A reset
    still waiting for its second board member is left alone; each one canceled is
    audited (SIR-822/834)."""
    from django.utils import timezone

    from accounts.models import MfaReset

    blocking = MfaReset.objects.unscoped("console sign-in link: open resets").filter(
        subject=user,
        approved_at__isnull=False,
        code_used_at__isnull=True,
        cancelled_at__isnull=True,
    )
    for reset in blocking.select_for_update():
        reset.cancelled_at = timezone.now()
        reset.save(update_fields=["cancelled_at"])
        record_event(
            "mfa_reset.cancelled",
            channel=Channel.CLI,
            target=user,
            metadata={"user_id": user.pk},
        )


def check(token: str) -> User:
    """The login a valid, unused, unexpired token is for."""
    try:
        data = signing.TimestampSigner(salt=SALT).unsign_object(token, max_age=MAX_AGE)
    except signing.SignatureExpired as exc:
        raise ConsoleLinkError("This link has expired. Ask for a new one.") from exc
    except signing.BadSignature as exc:
        raise ConsoleLinkError("This link is not valid.") from exc
    with system_access("console sign-in link"):
        user = User.objects.filter(pk=data.get("u")).first()
    if user is None or not user.is_active or user.session_generation != data.get("g"):
        raise ConsoleLinkError("This link was already used or is no longer valid.")
    return user


def use(token: str, *, request) -> User:
    """Sign in here, once, with the setup window open."""
    from allauth.account.internal.flows.login import record_authentication
    from django.contrib.auth import login

    from accounts import enrollment

    with transaction.atomic(), system_access("console sign-in link"):
        user = check(token)
        user = User.objects.select_for_update().get(pk=user.pk)
        if user.session_generation != signing.TimestampSigner(salt=SALT).unsign_object(token)["g"]:
            raise ConsoleLinkError("This link was already used or is no longer valid.")
        user.session_generation += 1  # the link works once
        user.save(update_fields=["session_generation"])
        record_event(
            "signin.console_link_used",
            request=request,
            actor=user,
            target=user,
            metadata={"user_id": user.pk},
        )
    request.session.cycle_key()
    record_authentication(request, user, method="password", reauthenticated=True, via="console")
    login(request, user, backend="allauth.account.auth_backends.AuthenticationBackend")
    enrollment.grant(request, via="reset")
    enrollment.mark_passwordless(request)
    return user


def _tell(user_id: int, board_skipped: bool = False, named: str = "") -> None:
    from accounts.recovery import _contacts, _mail
    from community.services import board_emails, person_and_homes

    with system_access("console sign-in link notice"):
        user = User.objects.get(pk=user_id)
    emails, _number = _contacts(user)
    _mail(
        emails,
        "Your sign-in was reset from the server",
        "Whoever runs the portal's server made a one-time sign-in link for you. Your old "
        "passkeys, authenticator apps and recovery codes were removed; the link lets you add "
        "new ones.\n\nIf you didn't ask for this, call the board right away."
        f"\n\n-- \n{settings.SITE_NAME}",
    )
    name, _homes = person_and_homes(user)
    skipped = (
        "Two board members would normally approve this in the portal. Whoever ran it said that "
        "the other board members can't sign in or be reached. If you can sign in, tell the rest "
        "of the board now.\n\n"
        if board_skipped
        else ""
    )
    by = (
        f"The command was run in the name of {named}. That name is typed, not checked, so ask "
        "them.\n\n"
        if named
        else ""
    )
    _mail(
        board_emails(),
        "A sign-in was reset from the server",
        f"{name}'s passkeys, apps and recovery codes were removed from the server console "
        f"and a one-time sign-in link was made for them.\n\n{by}{skipped}If you did not expect "
        f"this, check with them and with whoever runs the server.\n\n-- \n{settings.SITE_NAME}",
        board=True,
    )
