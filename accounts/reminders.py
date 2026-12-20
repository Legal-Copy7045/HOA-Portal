"""Reminders a homeowner-side login may turn off for itself (0.60.0, owner:
"if a homeowner has one 2FA method, they should be able to dismiss" the
"Add a backup sign-in method" reminder).

A dismissal is a ``ReminderDismissal`` row of the signed-in login only:
nobody else's reminders change, and nobody else ever sees it. Only the keys
in ``KEYS`` exist. Board members, staff (manager, ARC reviewer, auditor) and
sysadmins never dismiss: their access matters more, so for them a stored
dismissal is ignored (a homeowner who later gains such a role sees the
reminder again). Eligibility reads ``policy.held_roles`` (who is appointed),
so neither the elevation guard (D164) nor "View as a person" makes a board
member homeowner-only here.

Turning a reminder off or back on is audited with the key only
(``mfa.reminder_dismissed`` / ``mfa.reminder_restored``): it concerns the
person's sign-in safety.
"""

from __future__ import annotations

import datetime

from django.db import IntegrityError, transaction
from django.utils import timezone

from core import policy

BACKUP_SIGNIN = "backup_signin"
# Encourage stronger sign-in (owner 2026-12-07, accounts.stronger_signin): the
# dashboard notice may be hidden for 30 days, then it returns.
STRONGER_SIGNIN = "stronger_signin"
# The paper mail fee's notice before it starts (owner 2026-12-17, D-PAPERFEE):
# the dashboard warning may be dismissed; My items and My profile keep it.
PAPER_FEE = "paper_fee"
# The reminders a person may turn off (a fixed list; nothing else is stored).
KEYS = frozenset({BACKUP_SIGNIN, STRONGER_SIGNIN, PAPER_FEE})
# Reminders whose dismissal lapses after a while (the rest stay off until the
# person turns them back on).
LAPSE = {STRONGER_SIGNIN: datetime.timedelta(days=30)}


def strong_methods(user) -> int:
    """Passkeys plus one for an authenticator app (phone codes not counted)."""
    from allauth.mfa.models import Authenticator

    types = list(Authenticator.objects.filter(user=user).values_list("type", flat=True))
    passkeys = sum(1 for t in types if t == Authenticator.Type.WEBAUTHN)
    return passkeys + (1 if Authenticator.Type.TOTP in types else 0)


def may_dismiss(user) -> bool:
    """Whether this login may turn reminders off: homeowner-side only.

    The roles the page already holds answer it without a query; only while
    they could hide an appointed role (View as a person, or the elevation
    guard of a phone-code login, D164) are the held roles read."""
    from core import elevation
    from core.preview import current_for

    if not getattr(user, "is_authenticated", False):
        return False
    if getattr(user, "is_staff", False) or getattr(user, "is_superuser", False):
        return False
    if policy.roles_for(user).groups & policy.PRIVILEGED_GROUPS:
        return False
    if current_for(user) is not None or elevation._guarded(user):
        from core import request_cache

        return request_cache.remember(
            f"reminders.eligible.{user.pk}",
            lambda: not (policy.held_roles(user).groups & policy.PRIVILEGED_GROUPS),
        )
    return True


def _stored(user) -> dict[str, datetime.datetime]:
    from accounts.models import ReminderDismissal
    from core import request_cache

    return request_cache.remember(
        f"reminders.dismissed.{user.pk}",
        lambda: dict(
            ReminderDismissal.objects.filter(user=user).values_list("key", "dismissed_at")
        ),
    )


def _lapsed(key: str, at, now=None) -> bool:
    lapse = LAPSE.get(key)
    return lapse is not None and (now or timezone.now()) - at >= lapse


def dismissed(user, key: str, now=None) -> bool:
    """True when this login turned ``key`` off, may still do so, and (for a
    reminder that lapses) did so within its time."""
    if key not in KEYS or not may_dismiss(user):
        return False
    at = _stored(user).get(key)
    return at is not None and not _lapsed(key, at, now)


def dismiss(user, key: str, request=None) -> bool:
    """Turn ``key`` off for this login. True if it was newly stored."""
    from accounts.models import ReminderDismissal
    from audit.services import record_event

    if key not in KEYS:
        raise ValueError("Unknown reminder.")
    if not may_dismiss(user):
        raise PermissionError("Board members and staff keep this reminder.")
    existing = ReminderDismissal.objects.filter(user=user, key=key).first()
    if existing is not None:
        if not _lapsed(key, existing.dismissed_at):
            return False
        # Hidden again after the last time lapsed: a new 30 days from now.
        with transaction.atomic():
            ReminderDismissal.objects.filter(pk=existing.pk).update(dismissed_at=timezone.now())
            record_event(
                "mfa.reminder_dismissed", request=request, target=user, metadata={"key": key}
            )
        _forget(user)
        return True
    try:
        with transaction.atomic():
            ReminderDismissal.objects.create(user=user, key=key)
            record_event(
                "mfa.reminder_dismissed", request=request, target=user, metadata={"key": key}
            )
    except IntegrityError:  # the same button from two tabs at once
        return False
    _forget(user)
    return True


def _forget(user) -> None:
    from core import request_cache

    request_cache.forget(f"reminders.dismissed.{user.pk}")


def restore(user, key: str, request=None) -> bool:
    """Turn ``key`` back on for this login. True if a dismissal was removed."""
    from accounts.models import ReminderDismissal
    from audit.services import record_event

    if key not in KEYS:
        raise ValueError("Unknown reminder.")
    with transaction.atomic():
        removed, _ = ReminderDismissal.objects.filter(user=user, key=key).delete()
        if removed:
            record_event(
                "mfa.reminder_restored", request=request, target=user, metadata={"key": key}
            )
    return bool(removed)
