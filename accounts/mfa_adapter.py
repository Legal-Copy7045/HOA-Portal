"""allauth MFA adapter: an account always keeps at least one strong authenticator.

Re-audit of the 2026-11 security review: with enrollment limited to the
session that accepted an invitation, removing your only passkey or app would
lock you out until two board members reset it. Add the new one first, then
remove the old.
"""

from allauth.mfa.adapter import DefaultMFAAdapter
from allauth.mfa.models import Authenticator

STRONG = (Authenticator.Type.TOTP, Authenticator.Type.WEBAUTHN)


class MFAAdapter(DefaultMFAAdapter):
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
