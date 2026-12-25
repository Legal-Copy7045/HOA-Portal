"""Ask once to add a passkey on this device (owner 2026-12-21: "Sign in faster on this
computer next time? Add a passkey").

After any sign-in that did not use a passkey (an emailed code with an app or text
code, a password, a remembered device; never where a new passkey would wait), the
signed-in pages show one line with
**Add a passkey** and **Not now**. "Not now" is remembered on this browser for a
year (a cookie, ``COOKIE``), so it never nags; adding a passkey ends it too.
It never shows on Sign-in and security (/accounts/2fa/, which has its own Add a
passkey), and a login that already has a passkey reads that it may be on another
device (owner 2026-12-22: "it's prompting me for a passkey, but I have a passkey set").

Board and staff logins with only one passkey or app also see **Add a backup** (a
second passkey, or an app) until they have two: an elevated login with one method
cannot get back in without the two-board-member reset. Owners are never nagged
about a backup (owner 2026-12-21: don't let the backup prompt nag owners).
"""

from __future__ import annotations

import datetime

from django.conf import settings
from django.utils import timezone

OFFER_KEY = "offer_passkey"
COOKIE = "hoa_passkey_later"
YEAR = 365 * 24 * 60 * 60


def _records(request, user) -> list:
    try:
        from allauth.account.internal.flows.login import get_authentication_records

        return get_authentication_records(request, user) or []
    except Exception:
        return []


def _used_passkey(request, user) -> bool:
    records = _records(request, user)
    return any(r.get("method") == "mfa" and r.get("type") == "webauthn" for r in records)


def on_login(request, user) -> None:
    session = getattr(request, "session", None)
    if session is None or request.COOKIES.get(COOKIE):
        return
    if not _records(request, user):
        return  # not a sign-in by a person (a test's force_login, a script)
    from accounts.new_methods import wait_for
    from accounts.owner_session import TRUSTED_KEY

    if session.get(TRUSTED_KEY) and wait_for(user):
        return  # a passkey added now would wait (stand-in SIR-853)
    if _used_passkey(request, user):
        session.pop(OFFER_KEY, None)
        return
    session[OFFER_KEY] = True


def on_security_pages(request) -> bool:
    """Sign-in and security and the pages opened from it (/accounts/2fa/... and the
    phone-code pages, release stand-in SIR-1052)."""
    from django.urls import reverse

    path = getattr(request, "path", "") or ""
    return path.startswith((reverse("mfa_index"), reverse("mfa_phone_setup")))


def has_passkey(user) -> bool:
    from allauth.mfa.models import Authenticator

    if user is None or not getattr(user, "is_authenticated", False):
        return False
    return Authenticator.objects.filter(user=user, type=Authenticator.Type.WEBAUTHN).exists()


def offered(request) -> bool:
    session = getattr(request, "session", None)
    return bool(session and session.get(OFFER_KEY)) and not request.COOKIES.get(COOKIE)


def needs_backup(user) -> bool:
    """A board or staff login (a role held now) with exactly one passkey or app."""
    from allauth.mfa.models import Authenticator

    from accounts import reminders

    if user is None or not user.is_authenticated:
        return False
    # Runs on every page: the roles the page already holds answer "board or
    # staff" without a query (reminders.may_dismiss), so a homeowner pays nothing.
    if reminders.may_dismiss(user):
        return False
    count = Authenticator.objects.filter(
        user=user, type__in=[Authenticator.Type.TOTP, Authenticator.Type.WEBAUTHN]
    ).count()
    return count == 1


def backup_reminded(user) -> bool:
    """After its first day the backup question is one line (issue 695): on a
    phone the whole sentence took a third of every page until a backup was added."""
    from core import policy

    if timezone.now() - user.date_joined <= datetime.timedelta(days=1):
        return False
    # A long-time owner new to the board reads the whole sentence first, too.
    began = policy.roles_for(user).volunteer_since
    return began is None or timezone.localdate() > began + datetime.timedelta(days=1)


def on_added(sender, request, user, authenticator, **kwargs) -> None:
    session = getattr(request, "session", None)
    if session is not None and authenticator.type == "webauthn":
        session.pop(OFFER_KEY, None)


def later(request, response) -> None:
    request.session.pop(OFFER_KEY, None)
    response.set_cookie(
        COOKIE,
        "1",
        max_age=YEAR,
        secure=settings.SESSION_COOKIE_SECURE,
        httponly=True,
        samesite="Lax",
    )
