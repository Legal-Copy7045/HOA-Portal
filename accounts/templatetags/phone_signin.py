"""``{% phone_signin_state as phone %}`` for Sign-in and security (D-PHONE):
whether codes by phone are offered to the signed-in person, and theirs."""

from django import template

register = template.Library()


@register.simple_tag(takes_context=True)
def phone_signin_state(context) -> dict:
    from accounts import phone_signin
    from accounts.auth import has_strong_authenticator
    from core.scoping import system_access

    request = context.get("request")
    user = getattr(request, "user", None)
    if user is None or not user.is_authenticated:
        return {"offered": False, "row": None}
    with system_access("sign-in and security page"):
        row = phone_signin.method_of(user)
        offered = not phone_signin.enrol_refusal(user) or (
            row is not None and phone_signin.feature_on(request)
        )
    return {
        "offered": offered and phone_signin.feature_on(request),
        "row": row,
        "can_remove": row is not None and has_strong_authenticator(user),
    }
