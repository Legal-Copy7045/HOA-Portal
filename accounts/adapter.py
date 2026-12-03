from allauth.account.adapter import DefaultAccountAdapter
from django.conf import settings
from django.http import HttpRequest

from core.net import client_ip


class AccountAdapter(DefaultAccountAdapter):
    def is_open_for_signup(self, request: HttpRequest) -> bool:
        # Invite-only (CLAUDE.md). Invitations create accounts through
        # accounts.services, never through allauth's signup.
        return False

    def send_mail(self, template_prefix: str, email: str, context: dict) -> None:
        from core.email import signin_mail

        context = {**context, "site_name": settings.SITE_NAME}
        # Every allauth email is sign-in mail (codes, reset and confirmation
        # links): on a test system only its own addressee or the fallback (EXP-005).
        with signin_mail():
            super().send_mail(template_prefix, email, context)

    def get_client_ip(self, request: HttpRequest) -> str:
        # Rate limits must key on the real client, as established by
        # TrustedProxyMiddleware, not on the tunnel's address (security
        # review 2026-11: otherwise one client could lock out everyone).
        return client_ip(request) or "unknown"

    def authenticate(self, request: HttpRequest, **credentials):
        """A suspended or removed login (D-SUSPEND) fails like a wrong
        password: allauth would otherwise send a correct password straight
        to its "account inactive" page, telling a visitor who has only the
        password that the login exists and is switched off."""
        user = super().authenticate(request, **credentials)
        if user is not None and not user.is_active:
            # allauth rolled back this attempt's rate-limit use because the
            # password was right; count it again, as for a wrong password.
            self.pre_authenticate(request, **credentials)
            self.authentication_failed(request, **credentials)
            return None
        return user

    def get_login_stages(self) -> list[str]:
        # D164: the phone-code step right after allauth's MFA step.
        from accounts.phone_stage import stages_with_phone

        return stages_with_phone(super().get_login_stages())

    def is_reauthentication_required(self, *, app: str, **kwargs) -> bool:
        """Demo mode (D97): while a board member views as a demo persona, the
        re-authentication before a vote is the real user's own; their recent
        password or second-factor check counts, a persona never has one."""
        required = super().is_reauthentication_required(app=app, **kwargs)
        if not required:
            return False
        from allauth.core import context

        from core.demo_mode import real_user_recently_reauthenticated

        recent = real_user_recently_reauthenticated(getattr(context, "request", None))
        return required if recent is None else not recent
