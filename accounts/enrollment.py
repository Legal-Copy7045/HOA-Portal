"""Where a login with no passkey or authenticator app may enroll one.

Only in the browser session that just accepted an invitation, redeemed an
assisted-reset code or finished a self-service recovery after its waiting
period (D58), and only for a short while (security review 2026-11,
finding B2). Otherwise anyone who learned the password, or could read the
mailbox and reset it, could sign in and enroll *their* authenticator: email
would effectively be the only factor, which D5 forbids.
"""

from __future__ import annotations

import time

from django.conf import settings

SESSION_KEY = "mfa_enrollment_until"
# How the window was opened ("invite", "reset" or "recovery", D58): only changes the wording of
# the first step in the guided setup. Grants nothing by itself.
VIA_KEY = "mfa_enrollment_via"
# Passwordless sign-up (D-OWNER-SETUP, owner 2026-12-19): this session accepted
# an invitation without choosing a password. The emailed link (or the letter's
# code and the emailed check code) is what let it in, so while the setup
# window lasts allauth's "confirm it's you" is not asked before the first
# sign-in method is added (there is nothing to confirm with yet).
PASSWORDLESS_KEY = "mfa_enrollment_passwordless"


# Who was just signed out for having no way to sign in (they had proved the mailbox or
# password a moment before): the "setup link expired" page can then send the link to them
# without the address being typed again. Grants nothing.
WHO_KEY = "mfa_enrollment_who"
WHO_SECONDS = 3600


def remember_who(request, user_id: int) -> None:
    request.session[WHO_KEY] = [user_id, int(time.time()) + WHO_SECONDS]


def remembered(request) -> int:
    """The login id ``remember_who`` kept in this browser session, else 0."""
    try:
        user_id, until = request.session.get(WHO_KEY) or (0, 0)
        return int(user_id) if until > time.time() else 0
    except (TypeError, ValueError):
        return 0


def grant(request, via: str = "invite") -> None:
    request.session[SESSION_KEY] = int(time.time()) + settings.MFA_ENROLLMENT_WINDOW_SECONDS
    request.session[VIA_KEY] = via if via in ("reset", "recovery") else "invite"


def allowed(request) -> bool:
    try:
        until = int(request.session.get(SESSION_KEY) or 0)
    except (TypeError, ValueError):
        return False
    return until > time.time()


def via(request) -> str:
    return request.session.get(VIA_KEY) or "invite"


def mark_passwordless(request) -> None:
    request.session[PASSWORDLESS_KEY] = True


def passwordless_setup(request) -> bool:
    """A passwordless sign-up's own setup window is open in this session."""
    return bool(request.session.get(PASSWORDLESS_KEY)) and allowed(request)


def clear(request) -> None:
    request.session.pop(SESSION_KEY, None)
    request.session.pop(VIA_KEY, None)
    request.session.pop(PASSWORDLESS_KEY, None)
