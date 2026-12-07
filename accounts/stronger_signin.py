"""Encourage stronger sign-in (owner 2026-12-07): "a feature that can be
turned on/off for those using SMS to encourage them to use more secure
options (authenticator / passkeys)".

While the optional feature ``stronger_signin`` is on, a login whose only
second factor is a phone code (D164: homeowner-side logins only) sees a
short notice on the dashboard after signing in, and a My items entry, both
pointing to Sign-in and security to add a passkey or authenticator app. The
notice can be hidden for 30 days (``accounts.reminders``, key
``stronger_signin``); it then returns. Nothing is ever blocked, and phone
codes may stay as a backup. As soon as the login has a passkey or app both
disappear (they are worked out on each page, never stored).

People (the board) shows how many logins use phone codes only and, while the
feature is on, how many have added a passkey or app since it was switched on
(counts only).
"""

from __future__ import annotations

import datetime

from core import features

FEATURE = "stronger_signin"
WHY = (
    "A code sent by text can be stolen if someone talks your phone company into moving "
    "your number to their phone, or reaches you after you give your number up. A passkey "
    "(your phone's or computer's fingerprint, face or PIN) or an authenticator app stays "
    "on your own device, so nobody else can use it. You can keep your text codes as a "
    "backup."
)


def _phone_only(user) -> bool:
    from accounts import reminders
    from accounts.models import PhoneSignIn
    from core import request_cache

    def read():
        if reminders.strong_methods(user):
            return False
        return PhoneSignIn.objects.unscoped("own sign-in methods").filter(user=user).exists()

    return request_cache.remember(f"stronger_signin.phone_only.{user.pk}", read)


def applies(user, request=None) -> bool:
    """The feature is on and this homeowner-side login signs in with phone
    codes only (board members and staff never have phone codes, D164)."""
    from accounts import reminders

    if not getattr(user, "is_authenticated", False) or not features.enabled(FEATURE, request):
        return False
    if not reminders.may_dismiss(user):
        return False
    return _phone_only(user)


def notice_due(user, request=None) -> bool:
    """The dashboard notice: applies and not hidden in the last 30 days."""
    from accounts import reminders

    return applies(user, request) and not reminders.dismissed(user, reminders.STRONGER_SIGNIN)


def switched_on_at():
    """When the feature was last switched on (None while off)."""
    from core.models import FeatureSetting

    row = FeatureSetting.objects.filter(key=FEATURE, enabled=True).first()
    return row.updated_at if row else None


def counts(viewer) -> dict:
    """For People: logins (in the viewer's scope) with phone codes and no
    passkey or app, and, while the feature is on, those with phone codes
    whose first passkey or app was added since it was switched on."""
    from allauth.mfa.models import Authenticator
    from django.db.models import Min

    from accounts.models import PhoneSignIn

    phone_users = set(PhoneSignIn.objects.for_user(viewer).values_list("user_id", flat=True))
    first_strong = dict(
        Authenticator.objects.filter(
            user_id__in=phone_users,
            type__in=[Authenticator.Type.WEBAUTHN, Authenticator.Type.TOTP],
        )
        .values("user_id")
        .annotate(first=Min("created_at"))
        .values_list("user_id", "first")
    )
    out = {
        "phone_only": len(phone_users - set(first_strong)),
        "on": features.enabled(FEATURE),
        "since": None,
        "moved": 0,
    }
    if out["on"]:
        since = switched_on_at()
        out["since"] = since
        if since is not None:
            out["moved"] = sum(1 for first in first_strong.values() if first >= since)
    return out


HIDE_DAYS = 30
HIDE_FOR = datetime.timedelta(days=HIDE_DAYS)
