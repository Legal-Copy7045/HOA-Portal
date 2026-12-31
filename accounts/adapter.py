import html

from allauth.account.adapter import DefaultAccountAdapter
from django.conf import settings
from django.contrib.sites.shortcuts import get_current_site
from django.http import HttpRequest
from django.template import TemplateDoesNotExist
from django.template.loader import render_to_string

from accounts import setup
from core.net import client_ip, network_of

# Not said during the guided sign-in setup (AccountAdapter.add_message).
SETUP_SILENT = frozenset({"mfa/messages/webauthn_added.txt", "mfa/messages/totp_activated.txt"})


class AccountAdapter(DefaultAccountAdapter):
    def is_open_for_signup(self, request: HttpRequest) -> bool:
        # Invite-only (CLAUDE.md). Invitations create accounts through
        # accounts.services, never through allauth's signup.
        return False

    def send_mail(self, template_prefix: str, email: str, context: dict) -> None:
        from core.email import signin_mail

        # portal_url: the sign-in email's "continue" link (D-OWNER-SETUP).
        context = {
            **context,
            "site_name": settings.SITE_NAME,
            "portal_url": settings.PORTAL_BASE_URL,
        }
        # Every allauth email is sign-in mail (codes, reset and confirmation
        # links): on a test system only its own addressee or the fallback (EXP-005).
        from allauth.core import context as allauth_context

        from accounts import later_mail

        request = context.get("request") or allauth_context.request
        if template_prefix in later_mail.PREFIXES and not (
            request is not None and request.user.is_authenticated
        ):
            # Sent after the answer, so the wait says nothing about the address (#407).
            message = self.render_mail(
                template_prefix,
                email,
                {"email": email, "current_site": get_current_site(request), **context},
            )
            later_mail.send(message)
            return
        with signin_mail():
            super().send_mail(template_prefix, email, context)

    def add_message(
        self,
        request: HttpRequest,
        level: int,
        message_template: str | None = None,
        message_context: dict | None = None,
        extra_tags: str = "",
        message: str | None = None,
    ) -> None:
        """allauth's messages ("Successfully signed in", "Password changed")
        are rendered without the request (0.87.0). allauth renders them with a
        RequestContext, which ran every context processor, the whole sidebar's
        My items counts included, on each sign-in just to make one line (the
        portal's own "signed in" message is empty, so it was all thrown away).
        Every value these templates use comes from the message context, so
        the text is the same; adding the message is left to allauth.

        Nothing is said about a passkey or app just added during the guided
        sign-in setup: its step bar ticks the step off (owner 2026-12-30)."""
        if message is None and message_template:
            if message_template in SETUP_SILENT and setup.state(request) is not None:
                return
            try:
                text = render_to_string(message_template, message_context or {}).strip()
            except TemplateDoesNotExist:
                return
            if not text:
                return
            message = html.unescape(text)
        super().add_message(request, level, extra_tags=extra_tags, message=message)

    def get_client_ip(self, request: HttpRequest) -> str:
        # Rate limits must key on the real client, as established by
        # TrustedProxyMiddleware, not on the tunnel's address (security
        # review 2026-11: otherwise one client could lock out everyone).
        # An IPv6 connection counts once, whatever address of its /64 it uses.
        return network_of(client_ip(request) or "unknown")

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

        request = getattr(context, "request", None)
        if request is not None and getattr(request, "user", None) is not None:
            from accounts import enrollment, reauth

            # Passwordless sign-up (D-OWNER-SETUP): the session that just
            # accepted its invitation adds its first sign-in method without a
            # re-check (the emailed link let it in; nothing else exists yet).
            # Sign-in method pages only (passkey, app, text codes), and only
            # until the first one is in; then the recovery codes made with it
            # may be shown once. An email or password change, a second method
            # and new recovery codes need the usual re-check.
            match = getattr(request, "resolver_match", None)
            url_name = getattr(match, "url_name", "") or ""
            # The same for a login with no password after an assisted reset or
            # a self-service recovery (D58) removed its methods: its window is
            # the proof, and there is nothing else to re-check with.
            if (
                url_name.startswith("mfa_")
                and (
                    enrollment.passwordless_setup(request)
                    or (
                        enrollment.allowed(request)
                        and enrollment.via(request) in ("reset", "recovery")
                        and not request.user.has_usable_password()
                    )
                )
                and reauth.first_method_pending(request, url_name)
            ):
                return False
            # A login with only phone codes and no password: allauth has no way
            # to re-check it, so a fresh text code is the re-check (owner
            # 2026-12-19, "A fresh text code").
            phone_only = reauth.phone_only(request.user)
            if phone_only is not None:
                return not phone_only

        from core.demo_mode import real_user_recently_reauthenticated

        recent = real_user_recently_reauthenticated(request)
        return required if recent is None else not recent

    def get_reauthentication_methods(self, user) -> list[dict]:
        """A phone-only login with no password is re-checked with a fresh text
        code (``accounts.reauth``); everyone else keeps allauth's own list
        (password, passkey or authenticator app; never an emailed code)."""
        from accounts import reauth

        flow = reauth.phone_flow(user)
        if flow is not None:
            return [flow]
        return super().get_reauthentication_methods(user)
