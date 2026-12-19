"""Re-checks for a passwordless login that signs in with phone codes only
(D-OWNER-SETUP, owner 2026-12-19: "A fresh text code").

allauth re-checks a signed-in person with their password, passkey or
authenticator app before sensitive account changes. A homeowner who signed
up without a password and chose text codes (D164) has none of those, so the
re-check is a new code sent to their CURRENT sign-in number and typed back
(the same step EXP-003 uses before the sign-in phone or an email changes,
``accounts.phone_views.phone_reconfirm``). Never for board or staff: they
cannot use phone codes at all, and every fresh check on keys, approvals and
other elevated steps still needs a passkey or app (``core.fresh_mfa``).
"""

from __future__ import annotations

from urllib.parse import urlencode

from django.urls import reverse


def phone_only(user):
    """None unless ``user`` is a phone-only login with no password. For one,
    whether this session confirmed it's them with a fresh text code."""
    if not getattr(user, "is_authenticated", False) or user.has_usable_password():
        return None
    from accounts import phone_signin
    from accounts.auth import has_strong_authenticator
    from core.scoping import system_access

    if has_strong_authenticator(user):
        return None
    with system_access("phone re-check"):
        row = phone_signin.method_of(user)
    if row is None or not row.usable_number():
        return None
    from allauth.core import context

    request = getattr(context, "request", None)
    return bool(request is not None and phone_signin.fresh(request))


def phone_flow(user) -> dict | None:
    """allauth's re-check entry for a phone-only login with no password."""
    if not getattr(user, "is_authenticated", False) or user.has_usable_password():
        return None
    from accounts import phone_signin
    from accounts.auth import has_strong_authenticator
    from core.scoping import system_access

    if has_strong_authenticator(user):
        return None
    with system_access("phone re-check"):
        row = phone_signin.method_of(user)
    if row is None or not row.usable_number():
        return None
    return {
        "id": "phone_reconfirm",
        "description": "Text me a code",
        "url": reverse("mfa_phone_reconfirm"),
    }


def phone_reconfirm_url(next_url: str) -> str:
    return f"{reverse('mfa_phone_reconfirm')}?{urlencode({'next': next_url})}"
