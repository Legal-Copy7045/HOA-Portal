"""Small helpers for the authentication stack."""


def axes_username(request, credentials) -> str | None:
    """The login identifier django-axes counts failures against (normalised)."""
    credentials = credentials or {}
    value = credentials.get("email") or credentials.get("username") or credentials.get("login")
    if not value and request is not None:
        value = request.POST.get("login") if hasattr(request, "POST") else None
    return value.strip().lower() if value else None


def has_strong_authenticator(user) -> bool:
    """TOTP or passkey enrolled (recovery codes alone do not count). One
    added from a phone-code session counts only after its 24-hour wait
    (accounts/new_methods.py, BUG-001)."""
    from allauth.mfa.models import Authenticator

    from core import request_cache

    if not getattr(user, "is_authenticated", False):
        return False
    # Asked several times per page (the MFA gate, the sign-in setup, the
    # checklist): read once per page for this login (core.request_cache; any
    # write, e.g. an authenticator removed, reads it again).
    return request_cache.remember(
        f"strong_authenticator.{user.pk}",
        lambda: (
            Authenticator.objects.filter(
                user=user, type__in=[Authenticator.Type.TOTP, Authenticator.Type.WEBAUTHN]
            )
            .exclude(pk__in=_waiting(user))
            .exists()
        ),
    )


def has_second_factor(user) -> bool:
    """A passkey or authenticator app, or (D164) phone sign-in codes while
    the board has them on. What the MFA gate asks; everything that needs a
    passkey or app itself (fresh checks, signatures, keys) keeps asking
    ``has_strong_authenticator``."""
    if has_strong_authenticator(user):
        return True
    if not getattr(user, "is_authenticated", False):
        return False
    from accounts import phone_signin

    return phone_signin.has_phone_factor(user)


def _waiting(user):
    from accounts.new_methods import waiting_ids

    return list(waiting_ids(user))
