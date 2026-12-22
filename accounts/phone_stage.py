"""The sign-in step for phone codes (D164): after the password (or the
emailed sign-in code, a first factor only) and after allauth's own MFA
step. It applies only to a login that has phone codes and no passkey or
authenticator app (a login with one is asked for it by allauth's step, and
the phone no longer counts). When the phone cannot be used now (the board
switched codes off, the keys are missing), sign-in stops here with a
message: a password never signs anyone in alone."""

from __future__ import annotations

from allauth.account.stages import LoginStage
from allauth.core.internal.httpkit import headed_redirect_response
from allauth.mfa.stages import AuthenticateStage as AllauthAuthenticateStage
from django.contrib import messages

STAGE_KEY = "phone_code"
ALLAUTH_MFA = "allauth.mfa.stages.AuthenticateStage"
AFTER = "accounts.phone_stage.AuthenticateStage"
PATH = "accounts.phone_stage.PhoneCodeStage"
HELD_WORDS = (
    "That passkey or authenticator app was added recently and can't be used to sign in "
    "yet. Sign in the way you did before."
)


class AuthenticateStage(AllauthAuthenticateStage):
    """allauth's MFA step, asked only when the login has a passkey or app
    that works now: one added from a phone-code session waits 24 hours
    (accounts/new_methods.py, BUG-001), and until then the phone step asks."""

    def _should_handle(self, request) -> bool:
        if not super()._should_handle(request):
            return False
        from accounts.auth import has_strong_authenticator

        if not has_strong_authenticator(self.login.user):
            return False
        return not _remembered(request, self.login.user)


class PhoneCodeStage(LoginStage):
    key = STAGE_KEY
    urlname = "mfa_phone_authenticate"

    def handle(self):
        from accounts import phone_signin
        from accounts.auth import has_strong_authenticator
        from core.scoping import system_access

        user = self.login.user
        if user is not None and _used_a_waiting_method(self.request, user):
            # A passkey still in its 24-hour wait (passwordless sign-in) never
            # signs anyone in (BUG-001).
            from audit.services import record_event

            record_event(
                "mfa.new_method_refused", actor=None, target=user, metadata={"step": "signin"}
            )
            messages.error(self.request, HELD_WORDS)
            return headed_redirect_response("account_login"), False
        if user is None or has_strong_authenticator(user):
            return None, True
        if _remembered(self.request, user):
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


def _used_a_waiting_method(request, user) -> bool:
    from accounts.new_methods import used_ids, waiting_ids

    used = used_ids(getattr(request, "session", None))
    return bool(used) and bool(set(used) & waiting_ids(user))


def stages_with_phone(stages: list[str]) -> list[str]:
    out = [AFTER if s == ALLAUTH_MFA else s for s in stages]
    if PATH in out:
        return out
    at = out.index(AFTER) + 1 if AFTER in out else len(out)
    out.insert(at, PATH)
    return out


def _remembered(request, user) -> bool:
    """An owner's remembered device skips the second step after an emailed code
    (owner 2026-12-21, accounts.owner_session); never board or staff, never after a
    password."""
    from accounts import owner_session
    from accounts.auth import has_strong_authenticator
    from accounts.phone_signin import signin_refusal

    if not owner_session.trusted(request, user):
        return False
    # Only while the login could still pass its second step now (stand-in SIR-807,
    # SIR-836): a passkey or app, or phone codes the phone step would accept.
    if not (has_strong_authenticator(user) or signin_refusal(user) == ""):
        return False
    request._device_trusted = True
    # Which second step the remembered device stood in for, fixed at sign-in
    # (stand-in SIR-881/891): "phone" when it would have been a text code.
    request.session[owner_session.TRUSTED_KEY] = (
        "strong" if has_strong_authenticator(user) else "phone"
    )
    return True
