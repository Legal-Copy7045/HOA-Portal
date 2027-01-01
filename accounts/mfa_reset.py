"""Assisted MFA reset: two board members plus an out-of-band code (D5)."""

from __future__ import annotations

import hashlib
import hmac
import logging
import secrets
from datetime import timedelta

from allauth.mfa.models import Authenticator
from django.conf import settings
from django.db import transaction
from django.utils import timezone

from accounts.models import MfaReset, User, VerificationMethod
from audit.models import Channel, Outcome
from audit.services import record_event
from core.policy import require
from core.scoping import system_access

logger = logging.getLogger(__name__)

# No 0/O or 1/I/L: the code is read aloud or copied by hand.
_ALPHABET = "ABCDEFGHJKMNPQRSTUVWXYZ23456789"


RULE = "accounts.mfa_reset"  # its approval rule (D181, core.approval_rules)
# 0.89.0 (D193): a reset approved by a board member who changed that person's
# email or contact details within the row's window.
CONTACT_RULE = "accounts.mfa_reset_contact"


HOUSEHOLD = (
    "This login belongs to someone in your own household, so another board member resets it."
)


class MfaResetError(ValueError):
    """Safe to show."""


def _hash(code: str) -> str:
    normalised = code.replace("-", "").replace(" ", "").upper()
    return hashlib.sha256(normalised.encode()).hexdigest()


def _new_code() -> str:
    raw = "".join(secrets.choice(_ALPHABET) for _ in range(12))
    return "-".join(raw[i : i + 4] for i in range(0, 12, 4))


def _board_notice(kind: str) -> None:
    from community.tasks import notify_board

    transaction.on_commit(lambda: notify_board.defer(kind=kind))


def _refuse_real_login(user_id) -> None:
    """Demo mode (D97): a persona never resets a real login's sign-in."""
    from core.demo_mode import refuse_real_target

    refuse_real_target(user_id=user_id, error=MfaResetError)


def open_reset_for(user: User) -> MfaReset | None:
    """The reset blocking this user's account, if any: the newest approved one, while
    its code is not used. A newer approved reset replaces the older ones, so once its
    code is used an older, expired or locked code never blocks the account again
    (CodeRabbit sweep signin-security F010)."""
    newest = (
        MfaReset.objects.unscoped("open reset check")
        .filter(subject=user, approved_at__isnull=False, cancelled_at__isnull=True)
        .order_by("-approved_at", "-pk")
        .first()
    )
    if newest is None or newest.code_used_at is not None:
        return None
    return newest


def _require_fresh(request) -> None:
    """Starting and approving a reset of someone's sign-in methods need a
    fresh passkey or authenticator check (D168), asked here so every
    route asks. Its approval rule (D181) may switch it off or shorten it."""
    from core import approval_rules, fresh_mfa

    if approval_rules.fresh_on(RULE):
        fresh_mfa.require(request, error=MfaResetError, seconds=approval_rules.fresh_seconds(RULE))


def changed_contact_recently(actor, subject: User) -> bool:
    """D193: ``actor`` made a staff change to ``subject``'s email, phone or
    mailing address (``contact.staff_change_notice``, ids only) within the
    row's window. Read from the audit trail, never from personal data."""
    from audit.models import AuditEvent
    from community.models import Person
    from core import approval_rules

    days = approval_rules.window_days(CONTACT_RULE)
    if not days or actor is None or not getattr(actor, "pk", None):
        return False
    since = timezone.now() - timedelta(days=days)
    with system_access("mfa reset: recent contact change"):
        person_ids = list(Person.objects.filter(user_id=subject.pk).values_list("pk", flat=True))
        if not person_ids:
            return False
        return (
            AuditEvent.objects.filter(
                action="contact.staff_change_notice",
                actor_id=actor.pk,
                metadata__person_id__in=person_ids,
                occurred_at__gte=since,
            )
            .exclude(metadata__kind="name")
            .exists()
        )


def approved_reset_pending(actor, user_id) -> bool:
    """C-7 (0.89.0 security review, D193 addendum): ``actor`` approved a reset
    of this login whose code is still usable (not redeemed, canceled, locked
    or expired). While it is, ``actor`` may not change that person's email,
    phone or mailing address: approving alone and then redirecting the
    person's contact details would hide the takeover from them."""
    if actor is None or not getattr(actor, "pk", None) or not user_id:
        return False
    with system_access("mfa reset: the approver's pending code"):
        return MfaReset.objects.filter(
            subject_id=user_id,
            approved_by_id=actor.pk,
            code_used_at__isnull=True,
            cancelled_at__isnull=True,
            code_expires_at__gt=timezone.now(),
            failed_attempts__lt=MfaReset.MAX_CODE_ATTEMPTS,
        ).exists()


def _person_of(login: User):
    from community.models import Person

    with system_access("mfa reset: whose login"):
        return Person.objects.filter(user_id=login.pk).first()


def board_can_reset(subject: User) -> bool:
    """Whether two other board members can sign in and may reset this login (D5), so that the
    break-glass commands aren't needed. A passkey or app still in its 24-hour hold doesn't
    count, as at sign-in, nor does anyone in the subject's household."""
    from accounts.new_methods import has_active
    from community.models import BoardSeat
    from core import conflicts
    from core.scoping import system_access

    with system_access("break-glass: can the board reset this login"):
        person = _person_of(subject)
        seated = (
            BoardSeat.objects.active()
            .exclude(person__user=subject)
            .values_list("person__user_id", flat=True)
        )
        others = User.objects.filter(pk__in=[u for u in seated if u], is_active=True)
        able = [
            u
            for u in others
            if has_active(u) and not conflicts.shares_a_home(u, person, override=False)
        ]
    return len(able) >= 2


def household_bars(actor, subject: User, *, page: bool = False) -> bool:
    """Whether ``subject`` is someone in ``actor``'s own household, whose sign-in another
    board member resets (own matters, D65): whoever approves is shown the code that lets
    a new passkey in. Not for the sole board member (D177). ``page``: for leaving a button
    out, where a sole board member whose sign-in check is old still sees it."""
    from core import conflicts, sole_board

    person = _person_of(subject)
    if person is None or not conflicts.shares_a_home(actor, person):
        return False
    return not (page and sole_board.applies(actor))


def _refuse_household(actor, subject: User, *, action: str, request) -> None:
    """Refuse and audit. Called outside the step's transaction, which would take the audit
    record back with it."""
    from core import conflicts, sole_board

    # The sole board member's fresh check is read from the request this step was given.
    with sole_board.serving(request if sole_board.current_request() is None else None):
        barred = household_bars(actor, subject)
    if barred:
        conflicts.audit_refusal(
            actor, _person_of(subject), area="mfa_reset", action=action, request=request
        )
        raise MfaResetError(HOUSEHOLD)


def _record_household(actor, subject: User, *, action: str, request) -> None:
    """The sole board member's step on their own household, recorded as taken alone (D177)."""
    from core import conflicts

    person = _person_of(subject)
    if person is not None:
        conflicts.record_own_step(
            actor,
            person,
            area="mfa_reset",
            action=action,
            request=request,
            household=True,
            error=MfaResetError,
        )


def start_reset(*, subject: User, verification_method: str, actor, request=None) -> MfaReset:
    require(actor, "mfa_reset.start")
    _refuse_real_login(subject.pk)
    _require_fresh(request)
    if verification_method not in VerificationMethod.values:
        raise MfaResetError("Choose how you confirmed the person's identity.")
    if subject.pk == actor.pk:
        raise MfaResetError("Another board member must start a reset of your own account.")
    _refuse_household(actor, subject, action="start", request=request)
    with transaction.atomic(), system_access("mfa reset"):
        pending = MfaReset.objects.select_for_update().filter(
            subject=subject,
            approved_at__isnull=True,
            cancelled_at__isnull=True,
            request_expires_at__gt=timezone.now(),
        )
        if pending.exists():
            raise MfaResetError("A reset for this account is already waiting for approval.")
        reset = MfaReset.objects.create(
            subject=subject,
            verification_method=verification_method,
            started_by=actor,
            request_expires_at=timezone.now() + timedelta(days=settings.MFA_RESET_REQUEST_TTL_DAYS),
        )
        _record_household(actor, subject, action="start", request=request)
        record_event(
            "mfa_reset.started",
            actor=actor,
            request=request,
            target=subject,
            metadata={"user_id": subject.pk, "verification_method": verification_method},
        )
        _board_notice("mfa_reset_started")
    return reset


def approve_reset(reset: MfaReset, *, actor, request=None) -> str:
    """Approve; returns the enrollment code, which is shown once and never stored."""
    require(actor, "mfa_reset.approve")
    _refuse_real_login(reset.subject_id)
    if actor.pk != reset.subject_id:  # one's own is refused below, in its own words
        _refuse_household(actor, reset.subject, action="approve", request=request)
    with transaction.atomic(), system_access("mfa reset"):
        reset = MfaReset.objects.select_for_update().get(pk=reset.pk)
        if reset.status != "awaiting_approval":
            raise MfaResetError("This reset is not waiting for approval.")
        alone = ""
        if actor.pk == reset.started_by_id:
            # Its approval rule (D181; by default a different board member,
            # alone only in initial setup mode or as the sole board member).
            from core import approval_rules

            alone = approval_rules.alone(RULE, actor, request, started_at=reset.started_at)
            if not alone:
                raise MfaResetError(
                    approval_rules.refusal(
                        RULE, "A different board member must approve a reset you started."
                    )
                )
        if actor.pk == reset.subject_id:
            raise MfaResetError("You cannot approve a reset of your own account.")
        _require_fresh(request)
        subject = User.objects.select_for_update().get(pk=reset.subject_id)
        # D193 (owner 2026-12-09): the approver changed this person's email or
        # contact details lately. The starting value accepts the risk (one
        # board member, recorded as done alone and emailed to the board; the
        # person hears of both steps); "a different board member" refuses.
        from accounts.signin_email import BOARD_DAYS, changed_by_board_lately
        from core import approval_rules

        # D-SIGNIN-EMAIL: whatever the rule says, whoever redirected the sign-in
        # email never also resets the sign-in, except the sole board member (D177).
        if changed_by_board_lately(subject, by=actor) and not approval_rules.fallback(
            CONTACT_RULE, actor, request, setup=False
        ):
            raise MfaResetError(
                f"You changed this person's sign-in email in the last {BOARD_DAYS} days, so a "
                "different board member must approve this reset."
            )
        after_contact = changed_contact_recently(actor, subject)
        contact_basis = approval_rules.BASIS_RULE
        if after_contact and approval_rules.needs_second(CONTACT_RULE):
            # Reviewer Q4: in initial setup mode or as the sole board member
            # (D177) the row's fallbacks let one person finish, recorded and told.
            contact_basis = approval_rules.fallback(
                CONTACT_RULE, actor, request, started_at=reset.started_at
            )
            if not contact_basis:
                days = approval_rules.window_days(CONTACT_RULE)
                raise MfaResetError(
                    f"You changed this person's email or contact details in the last {days} "
                    "days, so a different board member must approve this reset (Approval rules)."
                )
        Authenticator.objects.filter(user=subject).delete()
        from accounts.phone_signin import remove_for_reset

        remove_for_reset(subject, reason="assisted_reset")
        subject.session_generation += 1
        subject.save(update_fields=["session_generation"])
        code = _new_code()
        reset.approved_by = actor
        reset.approved_at = timezone.now()
        reset.code_hash = _hash(code)
        reset.code_expires_at = reset.approved_at + timedelta(
            hours=settings.MFA_RESET_CODE_TTL_HOURS
        )
        reset.save(update_fields=["approved_by", "approved_at", "code_hash", "code_expires_at"])
        if alone:
            approval_rules.record_alone(
                RULE, actor, request, "mfa_reset.approve", reset, basis=alone
            )
        if after_contact:
            approval_rules.record_alone(
                CONTACT_RULE,
                actor,
                request,
                "mfa_reset.approve",
                reset,
                basis=contact_basis,
            )
        _record_household(actor, subject, action="approve", request=request)
        record_event(
            "mfa_reset.approved",
            actor=actor,
            request=request,
            target=subject,
            metadata={"user_id": subject.pk},
        )
        _board_notice("mfa_reset_approved")
        # D177 addendum (owner 2026-12-08, "Allow, tell the person"): the
        # person whose sign-in was reset hears at once, after the commit.
        subject_id = subject.pk
        transaction.on_commit(lambda: tell_subject(subject_id))
    return code


def subject_message(subject):
    """The email to the person whose sign-in was reset: no code, no link to
    it, no approver's name (D177 addendum)."""
    from django.core.mail import EmailMultiAlternatives

    from accounts.invite_email import _details
    from core.email import ACCOUNT, KIND_HEADER

    d = _details()
    contact = d["contact"]
    reach = contact if contact else "the board"
    body = (
        f"Your sign-in for {d['association']}'s portal was reset by the board so you can set "
        "up a new passkey or app.\n\n"
        "If you asked for this, there's nothing to do.\n\n"
        f"If you didn't, contact {reach} right away.\n\n"
        f"-- \n{settings.SITE_NAME}"
    )
    return EmailMultiAlternatives(
        subject=f"Your {settings.SITE_NAME} sign-in was reset",
        body=body,
        from_email=None,
        to=[subject.email],
        headers={KIND_HEADER: ACCOUNT},
    )


def tell_subject(subject_id: int) -> bool:
    """Email the reset person at their own login email (sign-in mail,
    EXP-005); audited with ids only. A failed send is logged, never raised:
    the reset stands."""
    from core.email import signin_mail

    with system_access("mfa reset: tell the person"):
        subject = User.objects.filter(pk=subject_id).first()
    if subject is None or not subject.email:
        return False
    try:
        with signin_mail():
            subject_message(subject).send()
    except Exception as exc:  # the reset stands; only the notice failed
        logger.warning("mfa_reset.subject_not_told", extra={"exc_type": type(exc).__name__})
        return False
    record_event(
        "mfa_reset.subject_told",
        target=subject,
        channel=Channel.WORKER,
        metadata={"user_id": subject_id},
    )
    return True


def cancel_reset(reset: MfaReset, *, actor, request=None) -> MfaReset:
    require(actor, "mfa_reset.start")
    _refuse_real_login(reset.subject_id)
    with transaction.atomic(), system_access("mfa reset"):
        reset = MfaReset.objects.select_for_update().get(pk=reset.pk)
        if reset.status != "awaiting_approval":
            raise MfaResetError("Only a reset waiting for approval can be canceled.")
        reset.cancelled_at = timezone.now()
        reset.cancelled_by = actor
        reset.save(update_fields=["cancelled_at", "cancelled_by"])
        record_event(
            "mfa_reset.cancelled",
            actor=actor,
            request=request,
            target=reset.subject,
            metadata={"user_id": reset.subject_id},
        )
    return reset


def redeem_code(*, user: User, code: str, request=None) -> bool:
    with transaction.atomic(), system_access("mfa reset"):
        reset = open_reset_for(user)
        if reset is None:
            return False
        reset = MfaReset.objects.select_for_update().get(pk=reset.pk)
        if reset.status != "awaiting_code":
            return False
        if hmac.compare_digest(reset.code_hash, _hash(code or "")):
            reset.code_used_at = timezone.now()
            reset.code_hash = ""
            reset.save(update_fields=["code_used_at", "code_hash"])
            record_event(
                "mfa_reset.code_redeemed",
                actor=user,
                request=request,
                target=user,
                metadata={"user_id": user.pk},
            )
            return True
        reset.failed_attempts += 1
        reset.save(update_fields=["failed_attempts"])
        record_event(
            "mfa_reset.code_failed",
            actor=user,
            request=request,
            target=user,
            outcome=Outcome.FAILURE,
            metadata={"user_id": user.pk, "attempts": reset.failed_attempts},
        )
        if reset.failed_attempts == reset.MAX_CODE_ATTEMPTS:
            # Someone may be guessing (review B4): tell the board, who can
            # start a new reset once they have spoken to the owner.
            _board_notice("mfa_reset_code_locked")
    return False
