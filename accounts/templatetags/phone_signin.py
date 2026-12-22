"""``{% phone_signin_state as phone %}`` for Sign-in and security (D164):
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
        refusal = phone_signin.enrol_refusal(user)
        offered = not refusal or (row is not None and phone_signin.feature_on(request))
    on = phone_signin.feature_on(request)
    # D173 (owner 2026-12-08): on production while the pre-launch message hold
    # is on, a code for this person would be held: shown as "available
    # after go-live", not a link.
    golive = on and refusal == "golive"
    return {
        "offered": offered and on and not golive,
        # Changing the number is refused to a login that now holds a board or
        # staff role: no button that leads to "not found".
        "can_change": offered and on and not golive and refusal != "not_eligible",
        "not_for_role": refusal == "not_eligible",
        "role_words": phone_signin.WORDS["not_eligible"],
        "golive": golive,
        "golive_words": phone_signin.WORDS["golive"],
        "row": row,
        "can_remove": row is not None and has_strong_authenticator(user),
    }
