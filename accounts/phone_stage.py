"""The sign-in step for phone codes (D-PHONE): after the password (or the
emailed sign-in code, a first factor only) and after allauth's own MFA
step. It applies only to a login that has phone codes and no passkey or
authenticator app (a login with one is asked for it by allauth's step, and
the phone no longer counts). When the phone cannot be used now (the board
switched codes off, the keys are missing), sign-in stops here with a
message: a password never signs anyone in alone."""

from __future__ import annotations

from allauth.account.stages import LoginStage
from allauth.core.internal.httpkit import headed_redirect_response
from django.contrib import messages

STAGE_KEY = "phone_code"
AFTER = "allauth.mfa.stages.AuthenticateStage"
PATH = "accounts.phone_stage.PhoneCodeStage"


class PhoneCodeStage(LoginStage):
    key = STAGE_KEY
    urlname = "mfa_phone_authenticate"

    def handle(self):
        from accounts import phone_signin
        from accounts.auth import has_strong_authenticator
        from core.scoping import system_access

        user = self.login.user
        if user is None or has_strong_authenticator(user):
            return None, True
        with system_access("phone sign-in step"):
            row = phone_signin.method_of(user)
            if row is None:
                return None, True
            reason = phone_signin.signin_refusal(user, row)
        if reason:
            words = phone_signin.WORDS
            messages.error(self.request, words.get(reason, words["refused"]))
            return headed_redirect_response("account_login"), False
        self.state["required"] = True
        return headed_redirect_response("mfa_phone_authenticate"), True


def stages_with_phone(stages: list[str]) -> list[str]:
    out = list(stages)
    if PATH in out:
        return out
    at = out.index(AFTER) + 1 if AFTER in out else len(out)
    out.insert(at, PATH)
    return out
