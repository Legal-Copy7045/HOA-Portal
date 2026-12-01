"""A fresh second factor for the most sensitive steps (owner's decision,
D93): saving or removing a key on Keys and connections, showing a key's last
four characters, and a board member's approval or refusal of a Stripe or
SimpleFIN change.

Fresh means allauth recorded a second-factor use in this session within the
last :func:`window_seconds`: 5 minutes at the High security level
(``WINDOW_SECONDS``), 15 at Medium and Low (D111): a passkey (WebAuthn), or an
authenticator-app code for a login that has no passkey yet. A password alone,
an emailed code (allauth's "code" method) and a recovery code never count.
Every save, approval and reveal checks again, so after the window the person
is asked again. The prompt is allauth's own MFA re-authentication page
(``mfa_reauthenticate_webauthn`` for a passkey, ``mfa_reauthenticate`` for the
app).

Never while demo-switched (D97; review fixes 0.45.0): the session's second
factor is the real user's, not the persona's, so nothing here is fresh while
a board member views the POC as a persona, and :func:`required` refuses
outright instead of asking."""

from __future__ import annotations

import contextlib
import time
from functools import wraps
from urllib.parse import urlencode

from django.contrib import messages
from django.core.exceptions import PermissionDenied
from django.shortcuts import redirect
from django.urls import reverse

WINDOW_SECONDS = 5 * 60  # the High preset, and the cap for sensitive steps (D111)
SENSITIVE_MAX_SECONDS = 5 * 60
MIN_MINUTES, MAX_MINUTES = 1, 30  # code floor and ceiling of the setting
_CACHE_ATTR = "_confirm_window_minutes"


def _minutes(request=None) -> int:
    """The governing rule ``security.confirm_window_minutes`` (preset by the
    security level: High 5, Medium 15, Low 15; the board may record its own),
    held between 1 and 30 whatever is stored, read once per request."""
    # Only a value this module stored (a test double's attributes never count).
    cached = getattr(request, "__dict__", {}).get(_CACHE_ATTR) if request is not None else None
    if cached is not None:
        return cached
    try:
        from community.rules import rule

        value = rule("security.confirm_window_minutes")
    except Exception:  # no database yet (checks at start-up): the strictest
        value = None
    minutes = WINDOW_SECONDS // 60 if value is None else int(value)
    minutes = max(MIN_MINUTES, min(MAX_MINUTES, minutes))
    if request is not None:
        with contextlib.suppress(AttributeError):
            setattr(request, _CACHE_ATTR, minutes)
    return minutes


def window_seconds(request=None, *, sensitive: bool = False) -> int:
    """How long a second-factor check stays fresh. ``sensitive`` steps (Keys
    and connections, restore from a backup, granting sysadmin, changing the
    security level) never get more than 5 minutes, whatever the setting."""
    seconds = _minutes(request) * 60
    return min(seconds, SENSITIVE_MAX_SECONDS) if sensitive else seconds


SESSION_KEY = "account_authentication_methods"
PASSKEY, APP = "webauthn", "totp"


def _waiting(user) -> frozenset:
    """Passkeys and apps still in their 24-hour wait never count (BUG-001)."""
    from accounts.new_methods import waiting_ids

    return waiting_ids(user)


def has_passkey(user) -> bool:
    from allauth.mfa.models import Authenticator

    return (
        Authenticator.objects.filter(user=user, type=Authenticator.Type.WEBAUTHN)
        .exclude(pk__in=list(_waiting(user)))
        .exists()
    )


def accepted_types(user) -> frozenset[str]:
    """A passkey when the login has one (phishing-resistant); otherwise an
    authenticator-app code until a passkey is added."""
    return frozenset({PASSKEY}) if has_passkey(user) else frozenset({PASSKEY, APP})


def last_factor_at(request) -> float | None:
    """When an accepted second factor was last used in this session."""
    user = getattr(request, "user", None)
    if user is None or not user.is_authenticated:
        return None
    wanted = accepted_types(user)
    waiting = _waiting(user)
    best = None
    for entry in request.session.get(SESSION_KEY) or []:
        if not isinstance(entry, dict) or entry.get("method") != "mfa":
            continue
        if entry.get("type") not in wanted or entry.get("id") in waiting:
            continue
        try:
            at = float(entry.get("at"))
        except (TypeError, ValueError):
            continue
        best = at if best is None else max(best, at)
    return best


def _switched(request) -> bool:
    from core import demo_mode

    return demo_mode.switched(request)


def is_fresh(request, now: float | None = None, *, sensitive: bool = False) -> bool:
    if _switched(request):
        return False
    at = last_factor_at(request)
    if at is None:
        return False
    now = time.time() if now is None else now
    return 0 <= now - at < window_seconds(request, sensitive=sensitive)


def fresh_type(request, now: float | None = None) -> str | None:
    """Which accepted second factor was used within the window: ``PASSKEY``
    or ``APP`` (the newest), or None when none is fresh (electronic
    signatures, D121, record the method on each signature)."""
    if not is_fresh(request, now):
        return None
    wanted = accepted_types(request.user)
    waiting = _waiting(request.user)
    best = None
    for entry in request.session.get(SESSION_KEY) or []:
        if not isinstance(entry, dict) or entry.get("method") != "mfa":
            continue
        if entry.get("type") not in wanted or entry.get("id") in waiting:
            continue
        try:
            at = float(entry.get("at"))
        except (TypeError, ValueError):
            continue
        if best is None or at > best[0]:
            best = (at, entry.get("type"))
    return best[1] if best else None


def prompt_url(request, next_url: str) -> str:
    name = "mfa_reauthenticate_webauthn" if has_passkey(request.user) else "mfa_reauthenticate"
    return f"{reverse(name)}?{urlencode({'next': next_url})}"


def required(view):
    """Decorator: GET and POST need a fresh second factor (after the view's
    own permission check, which the caller does first). Used by the
    sensitive pages only (Keys and connections, restore), so the window is
    at most 5 minutes."""

    @wraps(view)
    def wrapper(request, *args, **kwargs):
        if _switched(request):
            from core import demo_mode

            raise PermissionDenied(demo_mode.SWITCHED_MESSAGE)
        if not is_fresh(request, sensitive=True):
            if request.method == "POST":
                messages.info(
                    request,
                    "Confirm it's you again with your "
                    + ("passkey" if has_passkey(request.user) else "authenticator app")
                    + ": nothing was saved. The check lasts "
                    + f"{window_seconds(request, sensitive=True) // 60} minutes.",
                )
            return redirect(prompt_url(request, request.get_full_path()))
        return view(request, *args, **kwargs)

    return wrapper
