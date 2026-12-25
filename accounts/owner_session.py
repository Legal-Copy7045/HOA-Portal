"""Fewer sign-in steps for owners (owner 2026-12-21: "as frictionless as possible,
balanced with security ... it's a HOA portal, not a nuclear facility"; owners sign
in about once a month to pay).

* **Staying signed in**: an owner's session lasts ``security.owner_session_days``
  (default 90) from the last time they used the portal; it rolls forward at most
  every 15 minutes of use (``touch``), when a new role is noticed too. Board,
  office and staff logins (``phone_signin.elevated``:
  now or in the last 30 days, or a staff flag) keep the server's
  ``SESSION_COOKIE_AGE`` (12 hours).
* **Remembering a device**: after an owner signs in with the emailed code *and*
  their app or text code, that browser is remembered for
  ``security.owner_device_days`` (default 365; 0 = off), so next time the emailed
  code is enough. Only after an emailed code: a password never signs anyone in
  alone. The cookie is signed and holds a fingerprint of the login's sign-in
  setup (allauth's ``create_config_fingerprint``: the password hash and every
  passkey, app and recovery code; plus the login's ``session_generation`` and its
  phone number), so any change to them forgets every device. A passkey or app
  added from a remembered-device sign-in works at once and is emailed with a
  "This wasn't me" link (``new_methods``, D-SIMPLER).
  Board and staff are always asked. ``MFA_TRUST_ENABLED`` stays off: this is the
  only remembered-device path.
"""

from __future__ import annotations

import time

from django.conf import settings
from django.core import signing

DAY = 24 * 60 * 60
OWNER_KEY = "owner_session"
TOUCH_KEY = "owner_session_checked"
RECHECK_SECONDS = 15 * 60  # a new board or staff role ends the long session this soon
TRUSTED_KEY = "device_trusted_signin"
COOKIE = "hoa_device"
SALT = "accounts.owner_session.device"
REMEMBER_FIELD = "remember_device"


def _rule(key: str, default: int, low: int, high: int) -> int:
    try:
        from community.rules import rule

        value = rule(key)
    except Exception:  # no database yet: the default
        value = None
    value = default if value is None else int(value)
    return max(low, min(high, value))


def session_days() -> int:
    return _rule("security.owner_session_days", 90, 1, 365)


def device_days() -> int:
    return _rule("security.owner_device_days", 365, 0, 365)


def is_owner_login(user) -> bool:
    """No board seat, office or staff role now or in the last 30 days (D164's rule)."""
    from accounts.phone_signin import elevated

    return user is not None and user.is_authenticated and not elevated(user)


# --- Staying signed in ---------------------------------------------------------------


def apply_on_login(request, user) -> None:
    session = getattr(request, "session", None)
    if session is None:
        return
    if is_owner_login(user):
        session.set_expiry(session_days() * DAY)
        session[OWNER_KEY] = True
        session[TOUCH_KEY] = int(time.time())
    else:
        session.pop(OWNER_KEY, None)
        session.set_expiry(settings.SESSION_COOKIE_AGE)


def touch(request) -> None:
    """Every few minutes: roll an owner's session forward, or end the long session
    of a login that has since become board or staff (at once when a remembered device
    stood in for their second step)."""
    session = getattr(request, "session", None)
    user = getattr(request, "user", None)
    if session is None or not session.get(OWNER_KEY) or not getattr(user, "is_authenticated", 0):
        return
    now = int(time.time())
    due = now - int(session.get(TOUCH_KEY) or 0) >= RECHECK_SECONDS
    # A remembered device's session is looked at on every page: no minutes with board
    # powers on an emailed code alone (release 0.166 review SEC-002).
    if not due and not session.get(TRUSTED_KEY):
        return
    if is_owner_login(user):
        if not due:
            return
        session.set_expiry(session_days() * DAY)
    elif session.get(TRUSTED_KEY):
        # Signed in with an emailed code on a remembered device: board and staff are always
        # asked for their second step, so they sign in again (catch-up #431 BUG-001).
        from django.contrib.auth import logout

        logout(request)
        return
    else:
        session.pop(OWNER_KEY, None)
        session.set_expiry(settings.SESSION_COOKIE_AGE)
    session[TOUCH_KEY] = now


# --- Remembering a device ------------------------------------------------------------


def _fingerprint(user) -> str:
    """allauth's fingerprint (password hash, passkeys, apps, recovery codes) plus
    the login's ``session_generation`` (bumped by a reset, recovery, suspension or
    the console link) and its phone codes (number, previous number and when the
    number became usable; never the last code's time, so one browser's text code
    does not forget the others), so any
    change to how the login signs in forgets every remembered device."""
    import hashlib

    from allauth.mfa.internal.flows.trust import create_config_fingerprint

    from accounts.phone_signin import method_of

    phone = method_of(user)
    extra = (
        f"{phone.number}:{phone.previous_number}:{phone.usable_from}" if phone is not None else "-"
    )
    raw = f"{create_config_fingerprint(user)}|{user.session_generation}|{extra}"
    return hashlib.sha256(raw.encode()).hexdigest()


def _entries(request) -> list[list]:
    value = request.COOKIES.get(COOKIE)
    if not value:
        return []
    try:
        data = signing.Signer(salt=SALT).unsign_object(value)
    except (signing.BadSignature, ValueError, TypeError):
        return []
    if not isinstance(data, list):
        return []
    return [e for e in data if isinstance(e, list) and len(e) == 2]


def first_factor_was_code(request, user) -> bool:
    try:
        from allauth.account.internal.flows.login import get_authentication_records

        records = get_authentication_records(request, user)
    except Exception:
        return False
    return bool(records) and records[-1].get("method") == "code"


def trusted(request, user) -> bool:
    """This browser may skip the second step for this owner, right after an emailed code."""
    days = device_days()
    if not days or not is_owner_login(user) or not first_factor_was_code(request, user):
        return False
    fingerprint = _fingerprint(user)
    oldest = time.time() - days * DAY
    return any(fp == fingerprint and at > oldest for fp, at in _entries(request))


def mark_remember(request, user) -> None:
    """Called at sign-in: the response remembers this browser (``OwnerSessionMiddleware``)."""
    if not device_days() or not is_owner_login(user):
        return
    if request.method == "POST" and request.POST.get(REMEMBER_FIELD) == "on":
        request._remember_device_for = user


def remember(request, response) -> None:
    user = getattr(request, "_remember_device_for", None)
    if user is None:
        return
    days = device_days()
    fingerprint = _fingerprint(user)
    oldest = time.time() - days * DAY
    keep = [e for e in _entries(request) if e[1] > oldest and e[0] != fingerprint][-4:]
    keep.append([fingerprint, int(time.time())])
    response.set_cookie(
        COOKIE,
        signing.Signer(salt=SALT).sign_object(keep),
        max_age=days * DAY,
        secure=settings.SESSION_COOKIE_SECURE,
        httponly=True,
        samesite="Lax",
    )


class OwnerSessionMiddleware:
    """Rolls an owner's session (every 15 minutes at most) and sets the remembered-device cookie."""

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        touch(request)
        response = self.get_response(request)
        remember(request, response)
        return response


def offer(request) -> int:
    """Days to offer "Remember this device" on the second-step page, or 0: only for an
    owner who just used an emailed code (the login is not signed in yet, so it is read
    from allauth's record of this sign-in)."""
    days = device_days()
    if not days or request is None:
        return 0
    from accounts.models import User
    from core.scoping import system_access

    user_id = request.session.get("account_authentication_methods_user")
    if not user_id:
        return 0
    with system_access("remember device offer"):
        user = User.objects.filter(pk=user_id).first()
    if user is None or not is_owner_login(user) or not first_factor_was_code(request, user):
        return 0
    return days
