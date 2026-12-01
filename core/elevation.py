"""The elevation guard for phone sign-in codes (D-PHONE, owner 2026-12-01).

Phone codes (accounts/phone_signin.py) are an owner-only second factor. When
a person who uses them is given a privileged role (a board seat, an office,
ARC reviewer, manager, auditor or sysadmin), the appointment follows its
normal rules, but the role's powers stay switched off for that person
(``core.policy`` treats them as homeowner-side only) until they have

1. a passkey or an authenticator app, and
2. used it in the current session (signed in, or confirmed it's them, with it).

Until then My items asks them to set one up; once they have one, sign-in asks
for it and the phone method no longer counts for them
(``accounts.phone_stage``). Nobody can switch the guard off for someone
else: it reads only the person's own authenticators and their own session,
and initial setup mode (D112) has no exception (its "one board member alone"
asks ``policy`` whether the person is a board member, which the guard has
already answered).

Outside a request (the worker, management commands), where there is no
session, a guarded person holds the powers only if they have a passkey or
an authenticator app.
"""

from __future__ import annotations

import contextlib
import contextvars

from django.contrib.sessions.backends.base import SessionBase

STRONG_TYPES = frozenset({"webauthn", "totp"})
SESSION_KEY = "account_authentication_methods"

# (user id, whether this session used a passkey or authenticator app)
_session: contextvars.ContextVar[tuple[int, bool] | None] = contextvars.ContextVar(
    "elevation_session", default=None
)


def strong_used(session) -> bool:
    """Whether a passkey or an authenticator app was used in this session
    (sign-in or re-authentication). A recovery code, a password, an emailed
    code or a phone code never counts."""
    if not isinstance(session, SessionBase | dict):
        return False
    for entry in session.get(SESSION_KEY) or []:
        if (
            isinstance(entry, dict)
            and entry.get("method") == "mfa"
            and entry.get("type") in STRONG_TYPES
        ):
            return True
    return False


def uses_phone_codes(user) -> bool:
    """Read once per login object and roles generation (a page asks it for
    the policy and My items; core.policy.invalidate_roles forgets it)."""
    from accounts.models import PhoneSignIn
    from core import policy

    generation = policy._ROLES_GENERATION[0]
    cached = getattr(user, "_uses_phone_codes", None)
    if cached is not None and cached[0] == generation:
        return cached[1]
    found = PhoneSignIn.objects.unscoped("elevation guard").filter(user_id=user.pk).exists()
    with contextlib.suppress(AttributeError):
        user._uses_phone_codes = (generation, found)
    return found


def held_back(user) -> bool:
    """True while ``user``'s privileged roles must stay switched off."""
    if not uses_phone_codes(user):
        return False
    from accounts.auth import has_strong_authenticator

    if not has_strong_authenticator(user):
        return True
    state = _session.get()
    if state is not None and state[0] == user.pk:
        return not state[1]
    return False


def waiting(user) -> str:
    """For My items: "" when nothing waits, "setup" (no passkey or app yet)
    or "use" (one exists but was not used in this session)."""
    from core import policy

    if not getattr(user, "is_authenticated", False) or not uses_phone_codes(user):
        return ""
    if not (policy.held_roles(user).groups & policy.PRIVILEGED_GROUPS):
        return ""
    if not held_back(user):
        return ""
    from accounts.auth import has_strong_authenticator

    return "use" if has_strong_authenticator(user) else "setup"


class ElevationSessionMiddleware:
    """Tells the guard, for this request, whether the signed-in login used a
    passkey or authenticator app in its session. After the authentication
    middleware; nothing else reads the session for it."""

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        user = getattr(request, "user", None)
        session = getattr(request, "session", None)
        state = None
        if user is not None and getattr(user, "is_authenticated", False):
            state = (user.pk, strong_used(session))
        token = _session.set(state)
        try:
            return self.get_response(request)
        finally:
            _session.reset(token)
