"""Guided sign-in setup after an invitation or an assisted reset (UX review #2).

Three steps: 1. create the account (or enter the reset code), 2. choose how
to sign in (a passkey, an authenticator app or, for homeowners, text codes),
3. save the recovery codes. While they are under way
the sidebar is hidden, so the owner cannot wander off half-done.

This only decides what the pages *show*. Who may enroll, and when, is still
decided by ``accounts.middleware.RequireMFAMiddleware`` and
``accounts.enrollment`` (D5, security review B2); nothing here opens a page.
"""

from __future__ import annotations

from django.urls import Resolver404, resolve

from accounts import enrollment
from accounts.auth import has_second_factor

# Pages that belong to the setup steps. After step 2 the sidebar comes back on
# any other page, so an owner who wanders off is not left without a menu.
SETUP_URL_NAMES = frozenset(
    {
        "mfa_index",
        "mfa_activate_totp",
        "mfa_add_webauthn",
        "mfa_view_recovery_codes",
        "mfa_generate_recovery_codes",
        "mfa_reauthenticate",
        "account_reauthenticate",
        "account_setup_done",
    }
)

# The phone-code pages (D164) during step 2.
PHONE_URL_NAMES = frozenset({"mfa_phone_setup", "mfa_phone_confirm"})

# Every page of the three steps: these show the sign-in page's picture.
FULL_SCREEN_URL_NAMES = SETUP_URL_NAMES | PHONE_URL_NAMES | {"enroll_with_code"}

STEP_LABELS = {
    # Passwordless sign-up (D-OWNER-SETUP, owner 2026-12-19): no password step.
    "invite": ("Activate your account", "Choose how you sign in", "Save recovery codes"),
    "reset": ("Enter your code", "Add a second check", "Save recovery codes"),
    "recovery": ("Confirm recovery", "Add a second check", "Save recovery codes"),
}


def _url_name(request) -> str:
    try:
        return resolve(request.path_info).url_name or ""
    except Resolver404:
        return ""


def state(request) -> dict | None:
    """The setup step this request is on, or None when setup is not under way."""
    user = getattr(request, "user", None)
    if user is None or not user.is_authenticated:
        return None
    if getattr(request, "demo_switch", None) is not None:
        return None  # demo mode (D97): the real user's own login is set up
    name = _url_name(request)
    if name == "enroll_with_code":
        step, via = 1, "reset"
    elif not has_second_factor(user):
        step, via = 2, enrollment.via(request)
    elif enrollment.allowed(request) and name in SETUP_URL_NAMES:
        step, via = 3, enrollment.via(request)
    else:
        return None
    labels = STEP_LABELS[via]
    if name in PHONE_URL_NAMES and step == 2:
        # Codes by phone have no recovery codes: setup ends after step 2.
        labels = labels[:2]
    return {
        "step": step,
        # A passwordless login (D-OWNER-SETUP) is asked how it will sign in,
        # not for "a second check" after a password.
        "passwordless": not user.has_usable_password(),
        "steps": [
            {"number": n, "label": label, "done": n < step, "current": n == step}
            for n, label in enumerate(labels, start=1)
        ],
    }
