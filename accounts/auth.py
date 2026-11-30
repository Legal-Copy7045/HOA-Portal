"""Small helpers for the authentication stack."""


def axes_username(request, credentials) -> str | None:
    """The login identifier django-axes counts failures against (normalised)."""
    credentials = credentials or {}
    value = credentials.get("email") or credentials.get("username") or credentials.get("login")
    if not value and request is not None:
        value = request.POST.get("login") if hasattr(request, "POST") else None
    return value.strip().lower() if value else None


def has_strong_authenticator(user) -> bool:
    """TOTP or passkey enrolled (recovery codes alone do not count)."""
    from allauth.mfa.models import Authenticator

    from core import request_cache

    if not getattr(user, "is_authenticated", False):
        return False
    # Asked several times per page (the MFA gate, the sign-in setup, the
    # checklist): read once per page for this login (core.request_cache; any
    # write, e.g. an authenticator removed, reads it again).
    return request_cache.remember(
        f"strong_authenticator.{user.pk}",
        lambda: Authenticator.objects.filter(
            user=user, type__in=[Authenticator.Type.TOTP, Authenticator.Type.WEBAUTHN]
        ).exists(),
    )
