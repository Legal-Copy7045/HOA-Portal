"""The elevation guard for phone sign-in codes (D164, owner 2026-12-01).

Phone codes (accounts/phone_signin.py) are an owner-only second factor. When
a person who uses them is given a privileged role (a board seat, an office,
ARC reviewer, manager, auditor or sysadmin), the appointment follows its
normal rules, but the role's powers stay switched off for that person
(``core.policy`` treats them as homeowner-side only) until they have

1. a passkey or an authenticator app, and
2. used it in the current session (signed in, or confirmed it's them, with it).

Until then My items asks them to set one up; once they have one, sign-in asks
for it and the phone method no longer counts for them
(``accounts.phone_stage``). Nobody can switch the guard off for someone
else: it reads only the person's own authenticators and their own session,
and initial setup mode (D112) has no exception (its "one board member alone"
asks ``policy`` whether the person is a board member, which the guard has
already answered).

Outside a request (the worker, management commands), where there is no
session, a guarded person holds the powers only if they have a passkey or
an authenticator app.
"""

from __future__ import annotations

import contextlib
import contextvars

from django.contrib.sessions.backends.base import SessionBase

STRONG_TYPES = frozenset({"webauthn", "totp"})
SESSION_KEY = "account_authentication_methods"

# (user id, whether this session used a passkey or authenticator app)
_session: contextvars.ContextVar[tuple | None] = contextvars.ContextVar(
    "elevation_session", default=None
)


def strong_used(session, user=None) -> bool:
    """Whether a passkey or an authenticator app was used in this session
    (sign-in or re-authentication). A recovery code, a password, an emailed
    code or a phone code never counts; nor (``user`` given) a passkey or app
    added from a phone-code session that is still waiting or that no second
    board member has confirmed (BUG-001)."""
    if not isinstance(session, SessionBase | dict):
        return False
    excluded = current = None
    for entry in session.get(SESSION_KEY) or []:
        if (
            isinstance(entry, dict)
            and entry.get("method") == "mfa"
            and entry.get("type") in STRONG_TYPES
        ):
            if user is None:
                return True
            if excluded is None:
                excluded = _excluded(user)
                current = _current(user)
            # 0.108 review EXP-003: a passkey or app since removed no longer counts.
            if entry.get("id") not in excluded and ("id" not in entry or entry["id"] in current):
                return True
    return False


def _current(user) -> frozenset:
    """The passkeys and apps the login has now."""
    from allauth.mfa.models import Authenticator

    return frozenset(
        Authenticator.objects.filter(
            user_id=user.pk, type__in=[Authenticator.Type.TOTP, Authenticator.Type.WEBAUTHN]
        ).values_list("pk", flat=True)
    )


def _excluded(user) -> frozenset:
    from accounts.new_methods import guard_excluded_ids

    return guard_excluded_ids(user)


def lifting_authenticator(user) -> bool:
    """A passkey or app that may lift the guard: not one added from a
    phone-code session unless its wait is over and a second board member
    confirmed it (BUG-001)."""
    from allauth.mfa.models import Authenticator

    return (
        Authenticator.objects.filter(
            user_id=user.pk, type__in=[Authenticator.Type.TOTP, Authenticator.Type.WEBAUTHN]
        )
        .exclude(pk__in=list(_excluded(user)))
        .exists()
    )


def _guarded(user) -> bool:
    """The guard applies to logins with phone codes, and to logins with a
    passkey or app added from a phone-code session that a board member has
    not confirmed (removing the phone codes never lifts it)."""
    if uses_phone_codes(user):
        return True
    from accounts.new_methods import unconfirmed_ids

    return bool(unconfirmed_ids(user))


def uses_phone_codes(user) -> bool:
    """Read once per login object and roles generation (a page asks it for
    the policy and My items; core.policy.invalidate_roles forgets it)."""
    from accounts.models import PhoneSignIn
    from core import policy

    generation = policy._ROLES_GENERATION[0]
    cached = getattr(user, "_uses_phone_codes", None)
    if cached is not None and cached[0] == generation:
        return cached[1]
    found = PhoneSignIn.objects.unscoped("elevation guard").filter(user_id=user.pk).exists()
    with contextlib.suppress(AttributeError):
        user._uses_phone_codes = (generation, found)
    return found


def held_back(user) -> bool:
    """True while ``user``'s privileged roles must stay switched off."""
    if not _guarded(user):
        return False
    if not lifting_authenticator(user):
        return True
    state = _session.get()
    if state is not None and state[0] == user.pk:
        if state[1] and len(state) > 2:
            return not strong_used(state[2], user)
        return not state[1]
    return held_back_outside_session(user)


def held_back_outside_session(user) -> bool:
    """The same with no session of theirs (the worker, the server's console,
    another person's request): only a passkey or app they have actually used
    lifts it."""
    if not _guarded(user):
        return False
    return not (lifting_authenticator(user) and strong_used_ever(user))


def strong_used_ever(user) -> bool:
    """A passkey or authenticator app of this login has been used at least
    once (allauth records each use on the authenticator)."""
    from allauth.mfa.models import Authenticator

    return (
        Authenticator.objects.filter(
            user_id=user.pk,
            type__in=[Authenticator.Type.TOTP, Authenticator.Type.WEBAUTHN],
            last_used_at__isnull=False,
        )
        .exclude(pk__in=list(_excluded(user)))
        .exists()
    )


# --- Role mail (D164, coordinator 2026-12-01) ------------------------------------------
# While the guard holds someone's powers off, every email sent to them because
# of a privileged role (board and staff mail: the "[Board] " subject or the
# board mail kind, the board digest included) is replaced by one content-free
# notice, at most once a day. The single choke point is the email backend
# (core.email.RedirectingBackend), which every outgoing message passes;
# homeowner-side mail to them is unchanged.

ROLE_NOTICE_SUBJECT = "Sign in to see your work"
ROLE_NOTICE_TEXT = (
    "You have new work waiting for you in your new role. To see it, sign in with your "
    "passkey or authenticator app."
)
ROLE_NOTICE_EVERY = 24 * 3600


def mail_held(user) -> bool:
    """Role mail to ``user`` is replaced by the notice: they use phone codes,
    the records give them a privileged role, and no passkey or app of theirs
    has been used yet. Durable facts only (an email has no session)."""
    from core import policy

    if not _guarded(user):
        return False
    if not (policy.held_roles(user).groups & policy.PRIVILEGED_GROUPS):
        return False
    return not strong_used_ever(user)


def role_could(user, action: str) -> bool:
    """For role mail recipient lists: the records would let ``user`` do
    ``action`` but the guard holds it off (their mail becomes the notice)."""
    from core import policy

    if not _guarded(user):
        return False
    return bool(policy.PERMISSIONS[action] & policy.held_roles(user).groups) and mail_held(user)


def held_mail_addresses() -> dict[str, object]:
    """address (lower case) -> User, for every login whose role mail is held:
    the login email, the register email and every extra email on file."""
    from accounts.models import PhoneSignIn, User
    from community.models import ContactMethod, ContactMethodKind, Person
    from core.scoping import system_access

    with system_access("role mail guard"):
        from accounts.models import AuthenticatorHold

        ids = list(
            PhoneSignIn.objects.unscoped("role mail guard").values_list("user_id", flat=True)
        ) + list(
            AuthenticatorHold.objects.unscoped("role mail guard")
            .filter(confirmed_at__isnull=True)
            .values_list("user_id", flat=True)
        )
        if not ids:
            return {}
        out: dict[str, object] = {}
        for user in User.objects.filter(pk__in=ids, is_active=True):
            if not mail_held(user):
                continue
            addresses = {user.email}
            person = Person.objects.filter(user=user).first()
            if person is not None:
                addresses.add(person.email or "")
                addresses.update(
                    ContactMethod.objects.filter(
                        person=person, kind=ContactMethodKind.EMAIL
                    ).values_list("value", flat=True)
                )
            for address in addresses:
                if address:
                    out[address.strip().lower()] = user
    return out


def notice_due(user) -> bool:
    """At most one notice a day per person; recorded when it is due."""
    import datetime

    from django.utils import timezone

    from accounts.models import PhoneCodeEvent, PhoneCodeEventKind

    since = timezone.now() - datetime.timedelta(seconds=ROLE_NOTICE_EVERY)
    rows = PhoneCodeEvent.objects.unscoped("role mail notice")
    if rows.filter(user=user, kind=PhoneCodeEventKind.ROLE_NOTICE, at__gte=since).exists():
        return False
    rows.filter(
        kind=PhoneCodeEventKind.ROLE_NOTICE, at__lt=since - datetime.timedelta(days=1)
    ).delete()
    PhoneCodeEvent.objects.create(user=user, kind=PhoneCodeEventKind.ROLE_NOTICE)
    return True


def is_role_mail(message, kind: str) -> bool:
    from comms.notify import BOARD_PREFIX
    from core.email import BOARD

    return kind == BOARD or str(getattr(message, "subject", "")).startswith(BOARD_PREFIX)


def guard_messages(messages, kind_of) -> list:
    """The backend's step: role mail loses every held recipient, and each of
    them gets the notice instead (once a day). Other mail passes untouched.
    ``kind_of(message)`` gives a message's mail kind. Never fails a send: an
    error here holds every role message back rather than leak it."""
    role = [m for m in messages if is_role_mail(m, kind_of(m))]
    if not role:
        return list(messages)
    try:
        held = held_mail_addresses()
    except Exception:  # fail closed: no role mail this time, the rest goes
        import logging

        logging.getLogger(__name__).warning("elevation.mail_guard_failed")
        return [m for m in messages if m not in role]
    if not held:
        return list(messages)
    out, notify = [], {}
    for message in messages:
        if message not in role:
            out.append(message)
            continue
        kept = {}
        for field in ("to", "cc", "bcc"):
            values = list(getattr(message, field, None) or [])
            kept[field] = [a for a in values if a.strip().lower() not in held]
            for a in values:
                user = held.get(a.strip().lower())
                if user is not None:
                    notify[user.pk] = user
        if any(kept.values()):
            import copy

            trimmed = copy.copy(message)
            trimmed.to, trimmed.cc, trimmed.bcc = kept["to"], kept["cc"], kept["bcc"]
            out.append(trimmed)
    for user in notify.values():
        if notice_due(user):
            out.append(_notice(user))
    return out


def _notice(user):
    from django.conf import settings
    from django.core.mail import EmailMessage

    from core.email import ACCOUNT, KIND_HEADER
    from core.site_name import short_name

    return EmailMessage(
        subject=f"[{short_name()}] {ROLE_NOTICE_SUBJECT}",
        body=f"{ROLE_NOTICE_TEXT}\n\n{settings.PORTAL_BASE_URL}/\n\n-- \n{settings.SITE_NAME}",
        to=[user.email],
        headers={KIND_HEADER: ACCOUNT},
    )


def waiting(user) -> str:
    """For My items: "" when nothing waits, "setup" (no passkey or app yet)
    or "use" (one exists but was not used in this session)."""
    from core import policy

    if not getattr(user, "is_authenticated", False) or not _guarded(user):
        return ""
    if not (policy.held_roles(user).groups & policy.PRIVILEGED_GROUPS):
        return ""
    if not held_back(user):
        return ""
    if lifting_authenticator(user):
        return "use"
    from accounts.new_methods import guard_excluded_ids

    # BUG-001: a second board member confirms a new one (which ends its 24-hour wait).
    return "confirm" if guard_excluded_ids(user) else "setup"


class ElevationSessionMiddleware:
    """Tells the guard, for this request, whether the signed-in login used a
    passkey or authenticator app in its session. After the authentication
    middleware; nothing else reads the session for it."""

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        user = getattr(request, "user", None)
        session = getattr(request, "session", None)
        state = None
        if user is not None and getattr(user, "is_authenticated", False):
            # The session itself rides along: the guard checks which passkey
            # or app was used only for the few people it applies to.
            state = (user.pk, strong_used(session), session)
        token = _session.set(state)
        try:
            return self.get_response(request)
        finally:
            _session.reset(token)
