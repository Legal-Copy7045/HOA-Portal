"""allauth MFA adapter: an account always keeps at least one strong authenticator.

Re-audit of the 2026-11 security review: with enrollment limited to the
session that accepted an invitation, removing your only passkey or app would
lock you out until two board members reset it. Add the new one first, then
remove the old.
"""

from allauth.core import context
from allauth.mfa.adapter import DefaultMFAAdapter
from allauth.mfa.models import Authenticator

STRONG = (Authenticator.Type.TOTP, Authenticator.Type.WEBAUTHN)


# What the passkey is kept on, from the browser's own words: (in the User-Agent, name).
_DEVICES = (
    ("iPhone", "iPhone"),
    ("iPad", "iPad"),
    ("Android", "Android device"),
    ("CrOS", "Chromebook"),
    ("Macintosh", "Mac"),
    ("Windows", "Windows computer"),
    ("Linux", "Linux computer"),
)


def device_name(user_agent: str) -> str:
    """ "iPhone", "Windows computer" ... (the kind of device only), or "Passkey"."""
    agent = user_agent or ""
    # Safari on an iPad says it is a Mac; Chrome and Firefox name themselves on a real one.
    if "Macintosh" in agent and not ("Chrome/" in agent or "Firefox/" in agent):
        return "Mac or iPad"
    return next((name for sign, name in _DEVICES if sign in (user_agent or "")), "Passkey")


class MFAAdapter(DefaultMFAAdapter):
    def generate_authenticator_name(self, user, type) -> str:
        """A new passkey is named after the device it is made on, never "Master key"."""
        if type != Authenticator.Type.WEBAUTHN:
            return super().generate_authenticator_name(user, type)
        request = context.request
        name = device_name(request.headers.get("User-Agent", "") if request else "")
        taken = {
            a.wrap().name
            for a in Authenticator.objects.filter(user_id=user.pk, type=Authenticator.Type.WEBAUTHN)
        }
        if name not in taken:
            return name
        return next(f"{name} {n}" for n in range(2, len(taken) + 3) if f"{name} {n}" not in taken)

    def can_delete_authenticator(self, authenticator: Authenticator) -> bool:
        if authenticator.type not in STRONG:
            return True
        from accounts.new_methods import waiting_ids

        # Only a method that works now counts as the one left (CodeRabbit sweep
        # signin-security F009): one still in its 24-hour wait can't sign in yet. Removing
        # a method that is itself still waiting never takes away a working one.
        waiting = waiting_ids(authenticator.user)
        if authenticator.pk in waiting:
            return True
        others = (
            Authenticator.objects.filter(user_id=authenticator.user_id, type__in=STRONG)
            .exclude(pk=authenticator.pk)
            .exclude(pk__in=waiting)
            .exists()
        )
        return others
