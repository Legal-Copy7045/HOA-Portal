"""Which people have MFA enrolled (TOTP or passkey), for the coverage check."""


def people_with_mfa() -> set[int] | None:
    """People with a passkey or an authenticator app, read once per page
    (core.request_cache; a form sent always reads them)."""
    from core import request_cache

    found = request_cache.remember("policy.people_with_mfa", _read_people_with_mfa)
    return None if found is None else set(found)


def _read_people_with_mfa() -> set[int] | None:
    from allauth.mfa.models import Authenticator

    from community.models import Person
    from core.scoping import system_access

    user_ids = Authenticator.objects.filter(
        type__in=[Authenticator.Type.TOTP, Authenticator.Type.WEBAUTHN]
    ).values("user_id")
    with system_access("coverage: people with MFA"):
        return set(Person.objects.filter(user_id__in=user_ids).values_list("pk", flat=True))
