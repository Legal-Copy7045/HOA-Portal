"""Small helpers for the sign-in pages (UX review: who to contact, how long to wait)."""

from __future__ import annotations

import datetime
import re

from django import template

register = template.Library()


@register.simple_tag
def signin_contact() -> str:
    """Who to contact about sign-in trouble, from Community settings ('' if unset)."""
    from community.models import CommunityProfile

    profile = CommunityProfile.objects.filter(pk=1).only("signin_help_contact").first()
    return profile.signin_help_contact if profile else ""


@register.simple_tag
def email_trouble() -> bool:
    """The portal's email failed in the last half hour: said to everyone (#407)."""
    from accounts import later_mail

    return later_mail.trouble()


def _plural(n: int, word: str) -> str:
    return f"{n} {word}" if n == 1 else f"{n} {word}s"


def duration_words(span: datetime.timedelta | None) -> str:
    if not span:
        return "a while"
    minutes = max(1, round(span.total_seconds() / 60))
    if minutes < 60:
        return _plural(minutes, "minute")
    hours, rest = divmod(minutes, 60)
    if rest == 0:
        return _plural(hours, "hour")
    return f"{_plural(hours, 'hour')} {_plural(rest, 'minute')}"


@register.simple_tag
def lockout_wait(cooloff=None) -> str:
    """The sign-in pause in words, from the axes setting (e.g. "30 minutes")."""
    if not isinstance(cooloff, datetime.timedelta):
        from axes.helpers import get_cool_off

        cooloff = get_cool_off()
    return duration_words(cooloff)


@register.simple_tag
def enrollment_window() -> str:
    """How long a new or reset login has to add a passkey or app (e.g. "1 hour")."""
    from django.conf import settings

    return duration_words(datetime.timedelta(seconds=settings.MFA_ENROLLMENT_WINDOW_SECONDS))


def login_pauses() -> dict:
    """The sign-in pauses in plain words, from the settings in effect (D62).

    ``wait``: the django-axes pause after ``AXES_FAILURE_LIMIT`` wrong
    passwords for one email from one connection (``AXES_COOLOFF_HOURS``).
    ``others``: allauth's ``login_failed`` limits, per connection and per
    email address (``ACCOUNT_RATE_LIMITS``). ``code_attempts``: wrong
    emailed sign-in codes before a new one is needed.
    """
    from allauth.account import app_settings as allauth_settings
    from allauth.core.internal.ratelimit import parse_rates
    from axes.helpers import get_cool_off
    from django.conf import settings

    try:
        rates = parse_rates(allauth_settings.RATE_LIMITS.get("login_failed"))
    except ValueError:
        rates = []
    others = []
    for rate in rates:
        span = duration_words(datetime.timedelta(seconds=rate.duration))
        if rate.per == "ip":
            others.append(
                f"{rate.amount} failed sign-ins from one phone or computer within {span} "
                f"pause it for up to {span}."
            )
        elif rate.per == "key":
            others.append(
                f"{rate.amount} failed sign-ins for one email address within {span} "
                f"pause that address for up to {span}."
            )
    return {
        "limit": settings.AXES_FAILURE_LIMIT,
        "wait": duration_words(get_cool_off()),
        "others": others,
        "code_attempts": settings.ACCOUNT_LOGIN_BY_CODE_MAX_ATTEMPTS,
    }


@register.simple_tag(takes_context=True)
def backup_reminder_state(context) -> dict:
    """For Sign-in and security (0.60.0): whether the signed-in login has
    exactly one passkey or authenticator app (the gentle note, counted
    nowhere), and whether it may turn the backup reminder off or back on."""
    from accounts import reminders

    request = context.get("request")
    user = getattr(request, "user", None)
    if user is None or not user.is_authenticated:
        return {"one_method": False}
    key = reminders.BACKUP_SIGNIN
    return {
        "one_method": reminders.strong_methods(user) == 1,
        "key": key,
        "may_dismiss": reminders.may_dismiss(user),
        "off": reminders.dismissed(user, key),
    }


@register.simple_tag
def signup_links() -> dict:
    """The sign-in page's ways in besides signing in (D-OWNER-SETUP):
    "Have an activation code?" while printed invitation letters are on."""
    from core import features

    try:
        letters = features.enabled("paper_invitations")
    except Exception:  # the sign-in page never fails on a switch
        letters = False
    from payments import pay_codes

    # D-PAY-CODE: the "Pay here" link while statement pay codes work.
    return {"invite_code": letters, "pay_code": pay_codes.enabled()}


_BARE_EMAIL = re.compile(r"[^@\s<>\"']+@[^@\s<>\"']+\.[^@\s<>\"']+")


@register.filter
def is_bare_email(value) -> bool:
    """The help contact is just an address (so a mailto link fits); a contact such
    as "board@example.org or (555) 010-0142" stays plain text (stand-in SIR-510)."""
    return bool(_BARE_EMAIL.fullmatch(str(value or "").strip()))


@register.simple_tag(takes_context=True)
def signin_ways(context) -> dict:
    """The ways this login can take the second sign-in step now (catch-up #657): a page
    that asked for "your authenticator app" stopped owners who only ever made a passkey.
    Read only once the first step (the emailed code or the password) was passed."""
    from allauth.mfa.models import Authenticator

    from accounts.new_methods import waiting_ids

    stage = getattr(context.get("view"), "stage", None)
    user = getattr(getattr(stage, "login", None), "user", None)
    if user is None:
        return {"app": True, "passkey": True, "codes": True}
    waiting = waiting_ids(user)
    rows = [a for a in Authenticator.objects.filter(user_id=user.pk) if a.pk not in waiting]
    codes = next((a for a in rows if a.type == Authenticator.Type.RECOVERY_CODES), None)
    return {
        "app": any(a.type == Authenticator.Type.TOTP for a in rows),
        "passkey": any(a.type == Authenticator.Type.WEBAUTHN for a in rows),
        "codes": bool(codes is not None and codes.wrap().get_unused_codes()),
    }


@register.simple_tag(takes_context=True)
def remember_device_days(context) -> int:
    """Owner 2026-12-21: days to offer remembering this device (0: no offer)."""
    from accounts import owner_session

    return owner_session.offer(context.get("request"))


@register.simple_tag(takes_context=True)
def passkey_prompt(context) -> str:
    """ "passkey" to ask to add a passkey on this device, "passkey_backup" for that with the
    backup question as the fallback where the device can't make a passkey, "backup" to ask
    a board or staff login for a second method, or "" (accounts.passkey_nudge)."""
    from accounts import passkey_nudge

    request = context.get("request")
    if request is None or not getattr(request.user, "is_authenticated", False):
        return ""
    if passkey_nudge.on_security_pages(request):
        # Owner 2026-12-22: never on Sign-in and security, which has its own
        # Add a passkey (and lists the passkeys the login has).
        return ""
    if passkey_nudge.offered(request):
        # The passkey question shows only where the device can make one
        # (static/js/passkey-ask.js); elsewhere a login that needs a backup sees that.
        return "passkey_backup" if passkey_nudge.needs_backup(request.user) else "passkey"
    if passkey_nudge.needs_backup(request.user):
        return "backup"
    return ""


@register.simple_tag(takes_context=True)
def backup_one_line(context) -> bool:
    """Whether the backup question is down to its one line (after the first day)."""
    from accounts import passkey_nudge

    request = context.get("request")
    return bool(request is not None and passkey_nudge.backup_reminded(request.user))


@register.simple_tag(takes_context=True)
def has_passkey(context) -> bool:
    """Whether the signed-in login already has a passkey (read only while the
    passkey question shows): it then says the passkey may be on another device."""
    from accounts import passkey_nudge

    request = context.get("request")
    return bool(request is not None and passkey_nudge.has_passkey(request.user))
