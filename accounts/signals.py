"""Audit events for sign-in activity (CLAUDE.md "Audit", decision D7)."""

from __future__ import annotations

from django.contrib.auth.signals import user_logged_in, user_logged_out, user_login_failed
from django.dispatch import receiver

from audit.models import Outcome
from audit.services import hash_identifier, record_event


def _method(request, user) -> str | None:
    try:
        from allauth.account.internal.flows.login import get_authentication_records

        records = get_authentication_records(request, user)
    except Exception:
        return None
    for record in reversed(records):
        if record.get("method") == "mfa" and record.get("passwordless"):
            return "passkey"
        if record.get("method") in ("password", "code"):
            return record["method"]
    return None


def _factor(request, user) -> str | None:
    """The second factor of this sign-in (D164: every method is recorded,
    never a number): totp, webauthn, recovery_codes, phone_sms or phone_call."""
    try:
        from allauth.account.internal.flows.login import get_authentication_records

        records = get_authentication_records(request, user)
    except Exception:
        return None
    for record in reversed(records):
        if record.get("method") == "mfa" and record.get("type"):
            return str(record["type"])[:20]
        if record.get("method") == "phone":
            return "phone_call" if record.get("channel") == "call" else "phone_sms"
    return None


@receiver(user_logged_in, dispatch_uid="audit_login")
def _logged_in(sender, request, user, **kwargs):
    metadata = {"method": _method(request, user)}
    factor = _factor(request, user)
    if factor:
        metadata["factor"] = factor
    if request is not None and getattr(request, "_device_trusted", False):
        metadata["remembered_device"] = True
    if request is not None:
        # Owner 2026-12-21: owners stay signed in; a remembered device rolls on.
        from accounts import owner_session

        owner_session.apply_on_login(request, user)
        from accounts import passkey_nudge

        passkey_nudge.on_login(request, user)
        if getattr(request, "_device_trusted", False):
            request._remember_device_for = user
        else:
            owner_session.mark_remember(request, user)
    record_event(
        "auth.login",
        request=request,
        actor=user,
        target=user,
        metadata=metadata,
    )
    if request is not None:
        # D183 (owner 2026-12-08): a choice reset on becoming an owner is
        # asked once at this sign-in (the dashboard opens the step).
        from community.services import ASK_DELIVERY, delivery_reset_due

        if delivery_reset_due(user) and hasattr(request, "session"):
            request.session[ASK_DELIVERY] = True
    if request is not None and _used_authenticator(request, user):
        # D58: signing in with the existing passkey or app proves the person
        # still has it, so a pending self-service recovery is cancelled.
        from accounts.recovery import cancel_on_sign_in

        cancel_on_sign_in(user, request=request)


def _used_authenticator(request, user) -> bool:
    try:
        from allauth.account.internal.flows.login import get_authentication_records

        records = get_authentication_records(request, user)
    except Exception:
        return False
    return any(r.get("method") == "mfa" for r in records)


@receiver(user_logged_out, dispatch_uid="audit_logout")
def _logged_out(sender, request, user, **kwargs):
    if user is not None:
        record_event("auth.logout", request=request, actor=user, target=user)


@receiver(user_login_failed, dispatch_uid="audit_login_failed")
def _login_failed(sender, credentials, request=None, **kwargs):
    from accounts.auth import axes_username
    from accounts.models import User

    identifier = axes_username(request, credentials)
    account = User.objects.filter(email=identifier).first() if identifier else None
    record_event(
        "auth.login_failed",
        request=request,
        actor=None,
        target=account,
        outcome=Outcome.FAILURE,
        subject_hash=hash_identifier(identifier) if identifier else "",
        metadata=country(request),
    )


def country(request) -> dict:
    """The visitor's country as Cloudflare gives it (two letters; never the address),
    for Sign-in insights (owner 2026-12-21: friction or attacks?)."""
    value = request.META.get("HTTP_CF_IPCOUNTRY", "") if request is not None else ""
    ok = len(value) == 2 and value.isascii() and value.isalpha()
    return {"country": value.upper()} if ok else {}


def _user_saved(sender, instance, update_fields=None, **kwargs):
    """Signing out everywhere (a recovery, an MFA reset, a suspension bumps
    ``session_generation``) ends the login's Claude connections at once, with
    their audit rows (D-CONNECTOR, review SIR-202)."""
    if update_fields is not None and "session_generation" not in update_fields:
        return
    from accounts import connector

    connector.end_for_user(instance, "signed_out", stale_only=True)


def _method_removed(sender, request, user, authenticator, **kwargs):
    """Removing a passkey or an app (a lost phone) also ends the Claude connections it may
    have allowed (D-CONNECTOR, #422)."""
    from accounts import connector

    connector.end_for_user(user, "signed_out", request=request)


def connect_optional_signals() -> None:
    """Receivers for allauth and axes signals (imported lazily)."""
    from django.contrib.auth import get_user_model
    from django.db.models.signals import post_save

    post_save.connect(
        _user_saved, sender=get_user_model(), weak=False, dispatch_uid="connector_signed_out"
    )
    from allauth.account.signals import password_changed, password_reset, password_set
    from allauth.mfa.signals import authenticator_added, authenticator_removed, authenticator_reset
    from axes.signals import user_locked_out

    def _mfa(action):
        def handler(sender, request, user, authenticator, **kwargs):
            record_event(
                action,
                request=request,
                actor=user,
                target=user,
                metadata={"type": authenticator.type},
            )

        return handler

    authenticator_added.connect(
        _mfa("mfa.authenticator_added"), weak=False, dispatch_uid="audit_mfa_added"
    )
    # BUG-001/002: a passkey or app added from a phone-code session waits
    # 24 hours, the person is told, and the board confirms it for a role.
    from accounts.new_methods import on_authenticator_added

    authenticator_added.connect(on_authenticator_added, weak=False, dispatch_uid="new_method_hold")
    # Review 2026-12-18 M-1: every added or removed passkey or app is told.
    from accounts.new_methods import tell_added, tell_removed

    authenticator_added.connect(tell_added, weak=False, dispatch_uid="new_method_told")
    from accounts.passkey_nudge import on_added

    authenticator_added.connect(on_added, weak=False, dispatch_uid="passkey_nudge_added")
    authenticator_removed.connect(tell_removed, weak=False, dispatch_uid="removed_method_told")
    authenticator_removed.connect(
        _mfa("mfa.authenticator_removed"), weak=False, dispatch_uid="audit_mfa_removed"
    )
    authenticator_removed.connect(
        _method_removed, weak=False, dispatch_uid="connector_method_removed"
    )
    authenticator_reset.connect(
        _mfa("mfa.recovery_codes_regenerated"), weak=False, dispatch_uid="audit_mfa_reset"
    )
    from accounts.new_methods import tell_reset

    authenticator_reset.connect(tell_reset, weak=False, dispatch_uid="recovery_codes_told")

    def _password(action):
        def handler(sender, request, user, **kwargs):
            from accounts import connector

            record_event(action, request=request, actor=user, target=user)
            # A new password signs the login out everywhere, Claude included
            # (D-CONNECTOR, review SIR-201).
            connector.end_for_user(user, "signed_out", request=request)

        return handler

    password_changed.connect(
        _password("password.changed"), weak=False, dispatch_uid="audit_pw_changed"
    )
    password_set.connect(_password("password.changed"), weak=False, dispatch_uid="audit_pw_set")
    password_reset.connect(_password("password.reset"), weak=False, dispatch_uid="audit_pw_reset")

    def _locked(sender, request, username, ip_address, **kwargs):
        from accounts.models import User
        from core.scoping import system_access

        with system_access("lockout: the account"):
            account = User.objects.filter(email__iexact=username).first() if username else None
        record_event(
            "auth.lockout",
            request=request,
            target=account,
            outcome=Outcome.DENIED,
            subject_hash=hash_identifier(username) if username else "",
            metadata=country(request),
        )

    user_locked_out.connect(_locked, weak=False, dispatch_uid="audit_lockout")

    # Owner 2026-12-21 (Sign-in insights): a wrong or expired emailed code, and a
    # wrong app code, recovery code or failed passkey, are recorded like a wrong
    # password (ids and the country only).
    from allauth.account.signals import login_code_rejected
    from allauth.mfa.signals import authentication_failed

    def _code_rejected(sender, request, user, last_attempt=False, **kwargs):
        record_event(
            "auth.code_rejected",
            request=request,
            actor=None,
            target=user,
            outcome=Outcome.FAILURE,
            metadata={**country(request), "last_attempt": bool(last_attempt)},
        )

    def _mfa_failed(sender, request, user, authenticator=None, reauthentication=False, **kwargs):
        if reauthentication:
            return  # a signed-in person's re-check, not a failed sign-in
        kind = str(getattr(authenticator, "type", "") or "")[:20]
        record_event(
            "auth.mfa_failed",
            request=request,
            actor=None,
            target=user,
            outcome=Outcome.FAILURE,
            metadata={**country(request), "type": kind},
        )

    login_code_rejected.connect(_code_rejected, weak=False, dispatch_uid="audit_code_rejected")
    authentication_failed.connect(_mfa_failed, weak=False, dispatch_uid="audit_mfa_failed")
