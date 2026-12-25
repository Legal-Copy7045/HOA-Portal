"""Who has a password, and removing passwords (D-SIGNIN-EASY, owner
2026-12-21): "can we also see who has passwords set (not what they are) and
have a purge button?"

Nobody is offered a password at sign-up any more; people who set one earlier
keep it until a sysadmin removes it here. The list shows whether a login has a
password (never the password or its hash) and its other ways in. A sysadmin
sees no homeowner data, so board and staff logins are listed by name and
homeowner logins as a count; "Remove all passwords" covers both.

A password is removed only where another way in remains: a passkey, or an
authenticator app or working text codes after the emailed sign-in code (every
login has an email address). Anyone else is skipped and listed, so nobody is
locked out, the acting sysadmin included. Each removal needs a fresh passkey
or app check, is audited (ids only) and emailed to the person.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from django.conf import settings
from django.contrib.auth import update_session_auth_hash
from django.contrib.auth.hashers import UNUSABLE_PASSWORD_PREFIX
from django.core.exceptions import PermissionDenied
from django.db import transaction
from django.db.models import Q

from accounts.models import User
from audit.services import record_event
from core import fresh_mfa, policy
from core.scoping import system_access

PERMISSION = "system.password_purge"
HOMEOWNER = "A homeowner"


def with_password():
    """Active logins with a usable password (Django marks an unusable one with "!")."""
    with system_access("password list"):
        unusable = Q(password__startswith=UNUSABLE_PASSWORD_PREFIX) | Q(password="")  # nosec B106 (empty = none)
        return User.objects.filter(is_active=True).exclude(unusable)


@dataclass
class Overview:
    staff: list[dict] = field(default_factory=list)  # name, methods, removable
    owners: int = 0
    owners_removable: int = 0

    @property
    def total(self) -> int:
        return len(self.staff) + self.owners

    @property
    def removable(self) -> int:
        return sum(1 for r in self.staff if r["removable"]) + self.owners_removable


def other_way_in(user_ids) -> set[int]:
    """Of these logins, those that can still sign in without a password: a
    passkey, or an app or working text codes after the emailed code."""
    from allauth.mfa.models import Authenticator

    from accounts import new_methods, phone_signin
    from comms import mailhold

    ids = set(user_ids)
    with system_access("password removal: other ways in"):
        with_email = set(
            User.objects.filter(pk__in=ids).exclude(email="").values_list("pk", flat=True)
        )
        kinds: dict[int, set[str]] = {}
        rows = Authenticator.objects.filter(
            user_id__in=ids, type__in=[Authenticator.Type.WEBAUTHN, Authenticator.Type.TOTP]
        ).values_list("pk", "user_id", "type")
        users = {u.pk: u for u in User.objects.filter(pk__in={r[1] for r in rows})}
        waiting: dict[int, frozenset] = {}
        for pk, uid, kind in rows:
            # One added from a phone-code or remembered-device session counts only
            # after its 24-hour wait (stand-in SIR-804).
            if uid not in waiting:
                waiting[uid] = new_methods.waiting_ids(users[uid])
            if pk not in waiting[uid]:
                kinds.setdefault(uid, set()).add(kind)
        # An emailed code that the pre-launch hold keeps back is no way in (#431 EXP-003).
        if codes_held():
            with_email &= mailhold.allowed_user_ids()
    phones = phone_signin.working_user_ids(ids)
    out = set()
    for uid in ids:
        has = kinds.get(uid, set())
        passkey = Authenticator.Type.WEBAUTHN in has
        after_code = uid in with_email and (Authenticator.Type.TOTP in has or uid in phones)
        if passkey or after_code:
            out.add(uid)
    return out


def codes_held() -> bool:
    """Emailed sign-in codes don't reach homeowners now (the pre-launch hold)."""
    from comms import mailhold

    return mailhold.active() and not mailhold.signups_open()


def overview(viewer) -> Overview:
    from accounts import signin_methods, suspension

    staff = {u.pk: name for u, name in suspension.staff_logins()}
    ids = list(with_password().values_list("pk", flat=True))
    ok = other_way_in(ids)
    methods = signin_methods.methods_for(viewer, [i for i in ids if i in staff])
    out = Overview()
    for uid in ids:
        if uid in staff:
            out.staff.append(
                {
                    "pk": uid,
                    "name": staff[uid],
                    "methods": methods.get(uid, signin_methods.Methods()),
                    "removable": uid in ok,
                }
            )
        else:
            out.owners += 1
            out.owners_removable += uid in ok
    out.staff.sort(key=lambda r: r["name"].lower())
    return out


@dataclass
class Result:
    removed: int = 0
    skipped: list[str] = field(default_factory=list)  # board/staff names or HOMEOWNER


def remove(*, actor, request, user_ids=None) -> Result:
    """Remove the passwords of these logins (all with one, when None), only
    where another way in remains."""
    policy.require(actor, PERMISSION)
    fresh_mfa.require(request)
    from accounts import connector, suspension

    staff = {u.pk: name for u, name in suspension.staff_logins()}
    candidates = with_password()
    if user_ids is not None:
        candidates = candidates.filter(pk__in=list(user_ids))
    ids = list(candidates.values_list("pk", flat=True))
    ok = other_way_in(ids)
    result = Result()
    for uid in ids:
        if uid not in ok:
            result.skipped.append(staff.get(uid, HOMEOWNER))
            continue
        with transaction.atomic(), system_access("password removal"):
            user = User.objects.select_for_update().get(pk=uid)
            if not user.has_usable_password():
                continue
            user.set_unusable_password()
            user.save(update_fields=["password"])
            record_event(
                "password.removed",
                request=request,
                actor=actor,
                target=user,
                metadata={"bulk": user_ids is None},
            )
            # Like a password change: Claude is signed out with the browsers.
            connector.end_for_user(user, "signed_out", request=request)
            transaction.on_commit(lambda uid=uid: _tell(uid))
        if uid == actor.pk and request is not None:
            # Keep the sysadmin's own session (Django ties it to the password).
            actor.refresh_from_db(fields=["password"])
            update_session_auth_hash(request, actor)
        result.removed += 1
    if user_ids is not None and not ids:
        raise PermissionDenied("That login has no password.")
    return result


def _tell(user_id: int) -> None:
    from comms import mailhold
    from comms.notify import send_now
    from community.services import recovery_contacts
    from core.site_name import short_name

    with system_access("password removed notice"):
        user = User.objects.get(pk=user_id)
    emails, _number = recovery_contacts(user)
    with mailhold.security_notice():
        send_now(
            emails,
            subject=f"[{short_name()}] Your password was removed",
            body=(
                "The portal no longer uses passwords, so the one on your account was removed. "
                "Sign in with your passkey, or ask for an emailed sign-in code and then use your "
                f"authenticator app or text code, at {settings.PORTAL_BASE_URL}/.\n\n"
                "You may need to sign in again on your devices. If you didn't expect this, "
                "call the board.\n\n"
                f"-- \n{settings.SITE_NAME}"
            ),
        )
