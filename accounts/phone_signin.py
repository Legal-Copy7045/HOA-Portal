"""Phone sign-in codes for owners (D164, owner 2026-12-01).

An owner-approved exception to "strong authentication for everyone": owners
who struggle with passkeys and authenticator apps may use a one-time code
sent by Twilio Verify, by text or by voice call, as their second factor
after the password (or the emailed sign-in code, which stays a first factor
only).

* WHO: any login without an elevated role (``policy.ELEVATED``: board
  seat, manager, ARC reviewer, auditor, sysadmin; an office; the staff
  flags) now or in the last 30 days: owners, contacts, tenants, committee
  members, former owners, and a login with no home yet (owner 2026-12-08).
  Board members, officers, ARC reviewers, the manager, the auditor and the sysadmin never enrol, a
  board member who owns a home included. An emailed code is never a second
  factor.
* OFF by default: the board switches the ``phone_signin`` feature on in the
  setup wizard (People and access). Opt-in per person on Sign-in and
  security, after the passkey and the authenticator app.
* Only while the login has no passkey or authenticator app: once it has
  one, sign-in asks for that (``accounts.phone_stage``).
* Limits per person and per client address (``LIMITS``), a 60-second wait
  between sends and a community-wide daily cap, because each text costs
  money and repeated taps must not run up texts. When the number changes,
  the code to the new number skips that wait once: right after the code to
  the current number was typed back correctly (owner 2026-12-22).
* Twilio's line check (Lookup) before every code: VoIP, a recent SIM change
  or a reassigned number is refused.
* A new or changed number is usable only after 24 hours when the login
  already had a way to sign in (the old number keeps working meanwhile); a
  first number set up in the session that opened the setup window (an
  invitation, an assisted reset, a finished recovery) is usable at once,
  as a passkey set up there would be.
* A notice to the person's email (and the old number by text, when urgent
  texts are set up) when their phone, email or payment details change.
* The elevation guard (core/elevation.py) for anyone later appointed.

Never logged or audited: a number or a code. The audit carries ids, the
channel and short reason words; the board sees only how many people use
phone codes (``count_users``).
"""

from __future__ import annotations

import contextlib
import datetime
from dataclasses import dataclass

from django.conf import settings
from django.db import transaction
from django.urls import reverse
from django.utils import timezone

from accounts.models import PhoneCodeEvent, PhoneCodeEventKind, PhoneSignIn, User
from accounts.twilio_verify import CALL, CHANNELS, SMS, VerifyError
from audit.services import record_event
from core.scoping import system_access

FEATURE = "phone_signin"
NEW_NUMBER_WAIT = datetime.timedelta(hours=24)
SEND_COOLDOWN_SECONDS = 60
PENDING_KEY = "phone_signin_pending"  # enrolment in progress: {"number", "at"}
PENDING_TTL_SECONDS = 10 * 60
# A number typed to replace the current one, kept while the person confirms
# it's them, so they never type it twice: {"number", "channel", "at"}.
CHANGE_KEY = "phone_signin_change"
# The re-check's code was really sent: {"channel", "at"}.
RECONFIRM_SENT_KEY = "phone_reconfirm_sent"
# The send (its PhoneCodeEvent id) whose code was last typed back correctly in
# the re-check. The next send makes a newer one, so it skips one wait at most.
ANSWERED_KEY = "phone_reconfirm_answered"
CODE_LENGTHS = (4, 10)  # Twilio Verify codes are 4 to 10 digits


@dataclass(frozen=True)
class Limit:
    kind: str  # sent / check_failed
    by: str  # person / ip / everyone
    count: int
    seconds: int


LIMITS = (
    # Texts and calls cost money: a few per person, a few more per address.
    Limit(PhoneCodeEventKind.SENT, "person", 3, 3600),
    Limit(PhoneCodeEventKind.SENT, "person", 8, 86400),
    Limit(PhoneCodeEventKind.SENT, "ip", 10, 3600),
    Limit(PhoneCodeEventKind.SENT, "ip", 30, 86400),
    # Every person of a 44-home community signing in twice would stay under it.
    Limit(PhoneCodeEventKind.SENT, "everyone", 200, 86400),
    # Wrong codes: Twilio allows 5 tries per code; the portal stops sooner
    # across codes too.
    Limit(PhoneCodeEventKind.CHECK_FAILED, "person", 5, 3600),
    Limit(PhoneCodeEventKind.CHECK_FAILED, "ip", 20, 3600),
    # Numbers the line check refused (each Lookup costs money too).
    Limit(PhoneCodeEventKind.REFUSED, "person", 5, 3600),
    Limit(PhoneCodeEventKind.REFUSED, "ip", 10, 3600),
)
KEEP_EVENTS = datetime.timedelta(days=2)

WORDS = {
    "off": "Sign-in codes by phone are switched off for this community.",
    "not_configured": "Sign-in codes by phone are not set up yet. Please ask the board.",
    "not_eligible": (
        "Codes by phone are not for board members, officers or staff (now or in the last "
        "30 days). Use a passkey or an authenticator app."
    ),
    "golive": "Codes by text or phone call: available once owner accounts open.",
    "has_strong": "You have a passkey or an authenticator app: sign in with that instead.",
    "cooldown": "A code was just sent. Wait a minute before asking for another one.",
    "limit": (
        'Too many codes were asked for. Please wait an hour, or use "Can\'t sign in?" on '
        "the sign-in page."
    ),
    "check_limit": (
        'Too many wrong codes. Please wait an hour, or use "Can\'t sign in?" on the sign-in page.'
    ),
    "voip": "That number is an internet phone service. Use a cell or home phone number.",
    "sim_swap": (
        "Your phone company reports a recent SIM card change on this number, so no code "
        "was sent. If you changed phones, wait a few days or ask the board for help."
    ),
    "reassigned": (
        "Your phone company reports this number may now belong to someone else, so no "
        "code was sent. Please ask the board for help."
    ),
    "invalid": "That doesn't look like a phone number that can get calls or texts.",
    # Aikido #1 (owner 2026-12-16): no code unless every line check answered.
    "checks_missing": (
        "The phone company's safety checks on this number could not be completed, so no "
        "code was sent. Please try again later, or sign in another way."
    ),
    "unavailable": "The phone service could not be reached. Please try again in a few minutes.",
    "unreachable": "The phone service could not be reached. Please try again in a few minutes.",
    "refused": "The phone service did not accept the request. Please try again later.",
    "test_number_missing": (
        "This is not the live portal, and no test phone is set, so no code was sent."
    ),
    "held": (
        "The portal is not open to the community yet, so no code was sent. Please ask the "
        "board, or sign in another way."
    ),
    "channel": "Choose a text or a call.",
    "landline": 'That number takes calls only: choose "Call me".',
    "no_number": "No phone number is set up for codes.",
    "waiting": "Your new number can be used from {when}.",
    "pending_missing": "Start again: enter your phone number.",
    "wrong_code": "That code didn't work. Check it and try again.",
    "not_fresh": "Confirm it's you first: nothing was changed.",
    "last_method": (
        "This is your only way to sign in, so it can't be removed. Add a passkey or an "
        "authenticator app first."
    ),
}


class PhoneSignInError(Exception):
    """Refused; ``code`` for the audit, the message safe to show."""

    def __init__(self, code: str, message: str | None = None):
        super().__init__(message or WORDS.get(code, WORDS["refused"]))
        self.code = code


# --- Who and whether --------------------------------------------------------------------


def feature_on(request=None) -> bool:
    from core import features

    return features.enabled(FEATURE, request)


def provider():
    from accounts import twilio_verify

    return twilio_verify.provider()


def _for(user):
    """The login a code is for (a tester's own phone on a test system, D163)."""
    from accounts import twilio_verify

    return twilio_verify.for_user(user)


def _lookup(user, number, last_verified):
    with _for(user):
        return provider().lookup(number, last_verified=last_verified)


ELEVATED_LOOKBACK = datetime.timedelta(days=30)


def elevated_person(person) -> bool:
    """A board seat, an office or an elevated role (``policy.ELEVATED``) now,
    or one that ended within ``ELEVATED_LOOKBACK``. From the records, before
    the elevation guard."""
    return person.pk in _elevated_ids([person.pk])


def elevated(user) -> bool:
    """The login holds an elevated role, now or in the last 30 days, or a
    staff or superuser flag (D164 addendum 2026-12-08)."""
    from community.models import Person

    if user.is_staff or user.is_superuser:
        return True
    with system_access("phone sign-in eligibility"):
        person = Person.objects.filter(user=user).first()
    return person is not None and elevated_person(person)


def eligible(user) -> bool:
    """Owner 2026-12-08 (D164 addendum): anyone without an elevated role,
    now or in the last 30 days: owners, contacts, tenants, committee
    members, former owners, and a login with no home or role yet. The
    elevation guard (core/elevation.py) still holds back any role given
    later until a passkey or app is set up and used."""
    if user is None or not getattr(user, "is_active", False):
        return False
    return not elevated(user)


def method_of(user) -> PhoneSignIn | None:
    if user is None or not getattr(user, "pk", None):
        return None
    return PhoneSignIn.objects.unscoped("phone sign-in of this login").filter(user=user).first()


def has_phone_factor(user) -> bool:
    """For the MFA gate: a phone method while the board has the feature on.
    (Whether a code can be sent right now is the sign-in step's question.)"""
    return method_of(user) is not None and feature_on()


def working_user_ids(user_ids) -> set[int]:
    """Of these logins, those that can sign in with codes by phone now, as a
    homeowner-side second factor: the board has the feature on, Twilio Verify
    is connected, the pre-launch hold doesn't hold their codes, the login is
    active, has a number usable now, no staff flag and no elevated role now
    or in the last 30 days (D164). Board and staff logins never count, so a
    "no passkey or app" warning about them stays. A few queries, whatever
    the number of logins."""
    from comms import mailhold
    from community.models import Person

    ids = {pk for pk in user_ids if pk}
    if not ids or not feature_on() or not provider().available:
        return set()
    now = timezone.now()
    with system_access("phone sign-in in use"):
        rows = (
            PhoneSignIn.objects.unscoped("phone sign-in in use")
            .filter(
                user_id__in=ids,
                user__is_active=True,
                user__is_staff=False,
                user__is_superuser=False,
            )
            .only(
                "user_id",
                "number",
                "usable_from",
                "previous_number",
                "last_verified_at",
                "previous_verified_at",
            )
        )
        # 0.128.0 review low: a number counts as working only once a code to it
        # was approved (every code passes the line check first) and the line check
        # has not refused this person since; a number set up some other way, or
        # refused lately, leaves the board's warning in place.
        verified = {}
        for row in rows:
            number = row.usable_number(now)
            when = getattr(row, row.verified_field(number)) if number else None
            if when is not None:
                verified[row.user_id] = when
        refused = {}
        for user_id, at in (
            PhoneCodeEvent.objects.unscoped("phone sign-in in use: refusals")
            .filter(user_id__in=verified, kind=PhoneCodeEventKind.REFUSED)
            .values_list("user_id", "at")
        ):
            refused[user_id] = max(at, refused.get(user_id, at))
        usable = {
            uid for uid, when in verified.items() if uid not in refused or refused[uid] < when
        }
        people = dict(Person.objects.filter(user_id__in=usable).values_list("pk", "user_id"))
    if not usable:
        return set()
    elevated_users = {people[pk] for pk in _elevated_ids(list(people))}
    usable -= elevated_users
    if usable and mailhold.active() and not mailhold.signups_open():
        usable &= set(mailhold.allowed_user_ids())
    return usable


def works_for(user) -> bool:
    """One login: ``working_user_ids`` for it alone."""
    pk = getattr(user, "pk", None)
    return bool(pk) and pk in working_user_ids([pk])


def count_users() -> int:
    """How many logins use phone codes: all the board ever sees."""
    return PhoneSignIn.objects.unscoped("phone sign-in count").count()


def _has_strong(user) -> bool:
    from accounts.auth import has_strong_authenticator

    return has_strong_authenticator(user)


def signin_refusal(user, row: PhoneSignIn | None = None) -> str:
    """Why a sign-in code cannot be used now ("" when it can). A guarded
    board member or staff member without a passkey or app may still sign in
    with it, as homeowner-side only (core/elevation.py)."""
    if not feature_on():
        return "off"
    row = row if row is not None else method_of(user)
    if row is None or not row.usable_number():
        return "no_number"
    if _has_strong(user):
        return "has_strong"
    if not provider().available:
        return "not_configured"
    return ""


# --- Limits -----------------------------------------------------------------------------


def _ip_hash(request) -> str:
    from audit.services import hash_identifier
    from core.net import client_ip, network_of

    ip = client_ip(request) if request is not None else ""
    if not ip:
        return ""
    with contextlib.suppress(Exception):
        return hash_identifier(f"ip:{network_of(ip)}")
    return ""


def _events():
    return PhoneCodeEvent.objects.unscoped("phone code limits")


def _over(kind: str, user, ip_hash: str, now) -> bool:
    for limit in LIMITS:
        if limit.kind != kind:
            continue
        since = now - datetime.timedelta(seconds=limit.seconds)
        rows = _events().filter(kind=kind, at__gte=since)
        if limit.by == "person":
            rows = rows.filter(user=user)
        elif limit.by == "ip":
            if not ip_hash:
                continue
            rows = rows.filter(ip_hash=ip_hash)
        if rows.count() >= limit.count:
            return True
    return False


def _note(kind: str, user, ip_hash: str) -> None:
    from django.db.models import Max

    now = timezone.now()
    old = _events().filter(at__lt=now - KEEP_EVENTS)
    # Catch-up Aikido low: each person's latest line-check refusal outlives the two days
    # (with its address hash blanked), so the board's warnings keep counting that number
    # as not working until a later code to it is approved (working_user_ids).
    latest = (
        _events()
        .filter(kind=PhoneCodeEventKind.REFUSED)
        .values("user_id")
        .annotate(last=Max("pk"))
        .values("last")
    )
    old.exclude(pk__in=latest).delete()
    old.filter(kind=PhoneCodeEventKind.REFUSED).exclude(ip_hash="").update(ip_hash="")
    PhoneCodeEvent.objects.create(user=user, kind=kind, ip_hash=ip_hash, at=now)


def _refuse(user, request, code: str, purpose: str) -> PhoneSignInError:
    record_event(
        "phone_signin.refused",
        request=request,
        actor=user if getattr(user, "is_authenticated", False) else None,
        target=user,
        metadata={"reason": code, "purpose": purpose},
    )
    return PhoneSignInError(code)


def _lock(user):
    """Serialise one person's sends and checks (the limits count rows)."""
    return User.objects.select_for_update().filter(pk=user.pk).first()


# --- Sending and checking ---------------------------------------------------------------


def _last_sent():
    return _events().filter(kind=PhoneCodeEventKind.SENT).order_by("-at", "-pk")


def _send(
    user, number: str, channel: str, *, row, request, purpose: str, answered: int | None = None
) -> None:
    """Limits, the line check, then one Verify send. Raises PhoneSignInError.
    A refusal is counted and audited after the locked block, so it stays.
    ``answered``: the send whose code the person has just typed back; while it
    is still their latest send, the wait between two codes does not apply
    (every other limit does)."""
    if channel not in CHANNELS:
        raise PhoneSignInError("channel")
    ip_hash = _ip_hash(request)
    now = timezone.now()
    refused = ""
    checks_off = ""
    with transaction.atomic(), system_access("phone code send"):
        _lock(user)
        last = _last_sent().filter(user=user).first()
        if (
            last is not None
            and last.pk != answered
            and (now - last.at).total_seconds() < SEND_COOLDOWN_SECONDS
        ):
            refused = "cooldown"
        elif any(
            _over(kind, user, ip_hash, now)
            for kind in (
                PhoneCodeEventKind.SENT,
                PhoneCodeEventKind.CHECK_FAILED,
                PhoneCodeEventKind.REFUSED,
            )
        ):
            refused = "limit"
        else:
            verified_at = getattr(row, row.verified_field(number)) if row else None
            last_verified = timezone.localdate(verified_at) if verified_at else None
            try:
                check = _lookup(user, number, last_verified)
            except VerifyError as exc:
                # BUG-003: the line check could not be reached: the usual
                # "try again" words, audited and counted like any refusal.
                check = None
                refused = exc.code or "unreachable"
                _note(PhoneCodeEventKind.REFUSED, user, ip_hash)
            if check is None:
                pass
            elif not check.ok:
                refused = check.code
                _note(PhoneCodeEventKind.REFUSED, user, ip_hash)
            elif check.landline and channel == SMS:
                # BUG-004: counted too, so paid Lookups cannot repeat without limit.
                refused = "landline"
                _note(PhoneCodeEventKind.REFUSED, user, ip_hash)
            else:
                # Counted before the call, so a failing provider cannot be
                # hammered either.
                _note(PhoneCodeEventKind.SENT, user, ip_hash)
                # D164 addendum (owner 2026-12-22): checks Twilio has not
                # approved for this account are skipped and named here.
                checks_off = ",".join(check.off)
    if refused:
        raise _refuse(user, request, refused, purpose)
    try:
        with _for(user):
            provider().start(number, channel)
    except VerifyError as exc:
        raise _refuse(user, request, exc.code, purpose) from None
    record_event(
        "phone_signin.code_sent",
        request=request,
        actor=user if getattr(user, "is_authenticated", False) else None,
        target=user,
        metadata={"channel": channel, "purpose": purpose, "checks_off": checks_off},
    )


def last_code_was_a_text(row: PhoneSignIn) -> bool:
    """Whether the code that last confirmed this number went out by text, not by a call."""
    from audit.models import AuditEvent

    if row.last_verified_at is None:
        return False
    sent = AuditEvent.objects.filter(
        action="phone_signin.code_sent",
        target_type=User._meta.label_lower,
        target_id=str(row.user_id),
        occurred_at__lte=row.last_verified_at,
    ).order_by("-occurred_at", "-pk")
    event = sent.first()
    if event is None:
        return False
    # The record doesn't say which number each code went to: a call in the minutes before the
    # last one may have been the code that was typed, so it counts as a call (#756).
    near = sent.filter(occurred_at__gte=event.occurred_at - datetime.timedelta(minutes=10))
    return all(e.metadata.get("channel") == SMS for e in near)


def _check(
    user, number: str, code: str, *, request, purpose: str, answered: list | None = None
) -> bool:
    """Whether Verify accepts the code. ``answered`` collects the send the code
    came with, read under the same lock: a send made a moment later from another
    device is never taken for it (#474)."""
    code = "".join((code or "").split())
    ip_hash = _ip_hash(request)
    now = timezone.now()
    refused = ""
    ok = False
    # Aikido #63: one check at a time per person and per address (the
    # person's row lock as sends take, and an advisory lock on the address),
    # so parallel guesses cannot all pass the count before any is noted. A
    # refusal is raised after the block, so its own record stays.
    with transaction.atomic(), system_access("phone code check"):
        _lock(user)
        if ip_hash:
            from core.locks import lock

            lock("accounts_phone_check_ip", ip_hash)
        if _over(PhoneCodeEventKind.CHECK_FAILED, user, ip_hash, now):
            refused = "check_limit"
        else:
            if code.isdigit() and CODE_LENGTHS[0] <= len(code) <= CODE_LENGTHS[1]:
                try:
                    with _for(user):
                        ok = provider().check(number, code)
                except VerifyError as exc:
                    refused = exc.code or "unreachable"
            # 0.118 review EXP-002: a check Twilio refused counts toward
            # the limit too; Twilio being down or not set up doesn't, so an
            # outage never locks people out.
            if refused in ("", "refused"):
                _note(
                    PhoneCodeEventKind.CHECK_OK
                    if ok and not refused
                    else PhoneCodeEventKind.CHECK_FAILED,
                    user,
                    ip_hash,
                )
            if ok and not refused and answered is not None:
                answered.extend(_last_sent().filter(user=user)[:1])
    if refused:
        raise _refuse(user, request, refused, purpose)
    if not ok:
        record_event(
            "phone_signin.code_failed",
            request=request,
            actor=user if getattr(user, "is_authenticated", False) else None,
            target=user,
            metadata={"purpose": purpose},
        )
    return ok


def send_signin_code(user, channel: str, *, request) -> None:
    """At the sign-in step (after the password or emailed code)."""
    with system_access("phone sign-in"):
        row = method_of(user)
        reason = signin_refusal(user, row)
        if reason:
            raise _refuse(user, request, reason, "signin")
        _send(user, row.usable_number(), channel, row=row, request=request, purpose="signin")


def check_signin_code(user, code: str, *, request) -> bool:
    with system_access("phone sign-in"):
        row = method_of(user)
        reason = signin_refusal(user, row)
        if reason:
            raise _refuse(user, request, reason, "signin")
        number = row.usable_number()
        ok = _check(user, number, code, request=request, purpose="signin")
        if ok:
            PhoneSignIn.objects.unscoped("phone sign-in verified").filter(pk=row.pk).update(
                **{row.verified_field(number): timezone.now()}
            )
    return ok


# --- A fresh check before sign-in material changes (EXP-003, 0.57.0 review) ------------

RECONFIRM_KEY = "phone_signin_reconfirmed_at"


def _window(request) -> int:
    from core import fresh_mfa

    return fresh_mfa.window_seconds(request)


def fresh(request) -> bool:
    """Whether this session may change the person's sign-in phone or emails
    now: a passkey or app used within the confirm window (when the login has
    one), else a code sent to the CURRENT sign-in number and typed back
    within the window, else (no way to sign in yet) the session that opened
    the setup window. A phone code from the sign-in itself never counts."""
    import time

    from accounts import enrollment
    from core import fresh_mfa

    user = getattr(request, "user", None)
    if user is None or not getattr(user, "is_authenticated", False):
        return False
    if fresh_mfa.is_fresh(request):
        return True
    if _has_strong(user):
        return False
    with system_access("phone sign-in fresh check"):
        row = method_of(user)
    if row is not None and row.usable_number():
        try:
            at = float(request.session.get(RECONFIRM_KEY) or 0)
        except (TypeError, ValueError):
            at = 0
        return 0 <= time.time() - at < _window(request)
    return enrollment.allowed(request)


def reconfirm_url(request, next_url: str) -> str:
    """Where to send a session that must confirm it's them first."""
    from urllib.parse import urlencode

    from core import fresh_mfa

    if _has_strong(request.user):
        return fresh_mfa.prompt_url(request, next_url)
    return f"{reverse('mfa_phone_reconfirm')}?{urlencode({'next': next_url})}"


def needs_fresh_for_email(request, person_user_id) -> bool:
    """Changing the emails of a login that uses phone codes, from that
    login's own session, needs a fresh check (EXP-003)."""
    user = getattr(request, "user", None) if request is not None else None
    if user is None or not getattr(user, "is_authenticated", False):
        return False
    if person_user_id != user.pk:
        return False
    with system_access("phone sign-in fresh check"):
        if method_of(user) is None:
            return False
    return not fresh(request)


def send_reconfirm_code(user, channel: str, *, request) -> None:
    """A code to the number codes go to now (never a new one)."""
    with system_access("phone sign-in check"):
        row = method_of(user)
        reason = signin_refusal(user, row)
        if reason:
            raise _refuse(user, request, reason, "reconfirm")
        _send(user, row.usable_number(), channel, row=row, request=request, purpose="reconfirm")


def check_reconfirm_code(user, code: str, *, request) -> bool:
    import time

    with system_access("phone sign-in check"):
        row = method_of(user)
        reason = signin_refusal(user, row)
        if reason:
            raise _refuse(user, request, reason, "reconfirm")
        answered: list = []
        ok = _check(
            user,
            row.usable_number(),
            code,
            request=request,
            purpose="reconfirm",
            answered=answered,
        )
    if ok:
        request.session[RECONFIRM_KEY] = time.time()
        request.session[ANSWERED_KEY] = answered[0].pk if answered else None
        record_event(
            "phone_signin.reconfirmed", request=request, actor=user, target=user, metadata={}
        )
    return ok


# --- Setting it up ----------------------------------------------------------------------


def held_until_golive(user) -> bool:
    """D173: on the production stage while the pre-launch message hold is on, a
    code for this login (not a board seat, not a sysadmin) would be held, so
    none is offered (nothing is counted here). With owner sign-ups open
    (D-GOLIVE-SIGNUP) phone codes pass the hold, so they are offered."""
    from comms import mailhold

    return mailhold.active() and not mailhold.signups_open() and not mailhold.user_allowed(user)


def enrol_refusal(user) -> str:
    if not feature_on():
        return "off"
    if not eligible(user):
        return "not_eligible"
    if not provider().available:
        return "not_configured"
    if held_until_golive(user):
        return "golive"
    return ""


# Why codes by phone are not offered to a person, for the board (owner
# 2026-12-08). Plain words; never a number, never a script or command (D117).
BOARD_REASONS = {
    "off": "Sign-in codes by phone are switched off for the community.",
    "not_configured": "The text-message service (Twilio Verify) is not connected yet.",
    "elevated": (
        "They have a board seat, an office or a staff role, now or within the last "
        "30 days: they use a passkey or an authenticator app."
    ),
    "golive": (
        "The pre-launch message hold is on: codes by phone are held until the board opens "
        "sign-ups or go-live, so the option shows as available once the board "
        "opens sign-ups, or after go-live."
    ),
}


def _elevated_ids(person_ids) -> set[int]:
    """Of these people, those with an elevated role now or within 30 days
    (three queries, whatever the number of people)."""
    from community.models import BoardSeat, OfficeHolding, RoleAssignment
    from core import policy

    ids = [pk for pk in person_ids if pk]
    if not ids:
        return set()
    cutoff = timezone.localdate() - ELEVATED_LOOKBACK
    roles = [r for r in policy.ELEVATED if r != policy.BOARD]
    found: set[int] = set()
    with system_access("phone sign-in eligibility"):
        for qs, end in (
            (BoardSeat.objects.filter(person_id__in=ids), "ended_on"),
            (OfficeHolding.objects.filter(person_id__in=ids), "end_date"),
            (RoleAssignment.objects.filter(person_id__in=ids, role__in=roles), "end_date"),
        ):
            found.update(
                qs.exclude(**{f"{end}__isnull": False, f"{end}__lte": cutoff}).values_list(
                    "person_id", flat=True
                )
            )
    return found


def community_reasons() -> list[str]:
    """The reasons that apply to everyone without an elevated role: the
    feature, the Twilio Verify connection and the pre-launch message hold."""
    from comms import mailhold

    reasons = []
    if not feature_on():
        reasons.append("off")
    if not provider().available:
        reasons.append("not_configured")
    if mailhold.active() and not mailhold.signups_open():
        reasons.append("golive")
    return reasons


def board_reasons_for(people) -> dict[int, list[str]]:
    """{person id: each reason codes by phone would not be offered to them
    now (keys of ``BOARD_REASONS``)}; an empty list when they would be."""
    from comms import mailhold

    people = list(people)
    common = []
    if not feature_on():
        common.append("off")
    if not provider().available:
        common.append("not_configured")
    elevated_ids = _elevated_ids([p.pk for p in people])
    hold = mailhold.active() and not mailhold.signups_open()
    allowed = mailhold.allowed_user_ids() if hold else set()
    out = {}
    for person in people:
        reasons = list(common)
        user = person.user if person.user_id else None
        if person.pk in elevated_ids or (user is not None and (user.is_staff or user.is_superuser)):
            reasons.append("elevated")
        elif hold and person.user_id not in allowed:
            reasons.append("golive")
        out[person.pk] = reasons
    return out


def board_reasons(person) -> list[str]:
    return board_reasons_for([person])[person.pk]


def board_note(person) -> list[str]:
    """The reasons in plain words, for the person's page."""
    return [BOARD_REASONS[r] for r in board_reasons(person)]


def _first_number_or_fresh(user, request) -> bool:
    """Owner 2026-12-02 (D164 addendum): a FIRST sign-in phone needs no fresh
    check (the code sent to it, the 24-hour wait when the login could already
    sign in, and the notices protect it); changing an existing number does."""
    with system_access("phone sign-in setup check"):
        if method_of(user) is None:
            return True
    return fresh(request)


def _typed_number(raw_number: str) -> str:
    from core import phones

    try:
        number = phones.normalize(raw_number, what="phone number")
    except phones.PhoneError as exc:
        raise PhoneSignInError("format", str(exc)) from None
    if not number:
        raise PhoneSignInError("format", "Enter your phone number.")
    return number


def _recent(request, key: str) -> dict:
    """What this session kept under ``key`` in the last ten minutes."""
    data = request.session.get(key)
    if not isinstance(data, dict):
        return {}
    try:
        age = timezone.now().timestamp() - float(data.get("at") or 0)
    except (TypeError, ValueError):
        return {}
    return data if 0 <= age < PENDING_TTL_SECONDS else {}


def keep_change(request, raw_number: str, channel: str) -> None:
    """Keep the new number while the person confirms it's them. Nothing is
    sent to it and nothing changes until then."""
    request.session[CHANGE_KEY] = {
        "number": _typed_number(raw_number),
        "channel": channel,
        "at": timezone.now().timestamp(),
    }


def kept_change(request) -> dict:
    return _recent(request, CHANGE_KEY)


def note_reconfirm_sent(request, channel: str) -> None:
    at = timezone.now().timestamp()
    request.session[RECONFIRM_SENT_KEY] = {"channel": channel, "at": at}
    # The new number is kept as long as the newest code works.
    kept = kept_change(request)
    if kept:
        request.session[CHANGE_KEY] = {**kept, "at": at}


def reconfirm_sent(request) -> str:
    """The channel of the re-check code sent in the last ten minutes, or ""."""
    return str(_recent(request, RECONFIRM_SENT_KEY).get("channel") or "")


def goes_to_test_phone(user, number: str) -> bool:
    """Off the live portal a code goes to the test phone, not to ``number``
    (the pages say so; never which phone)."""
    from accounts import twilio_verify

    with _for(user):
        return twilio_verify.target(number) not in ("", number)


def start_enrolment(user, raw_number: str, channel: str, *, request) -> str:
    """Check the typed number and send it a code; the number waits in the
    session until the code comes back. Returns the E.164 number."""
    reason = enrol_refusal(user)
    if reason:
        raise _refuse(user, request, reason, "setup")
    if not _first_number_or_fresh(user, request):
        raise _refuse(user, request, "not_fresh", "setup")
    number = _typed_number(raw_number)
    with system_access("phone sign-in setup"):
        _send(
            user,
            number,
            channel,
            row=None,
            request=request,
            purpose="setup",
            answered=request.session.get(ANSWERED_KEY),
        )
    request.session[PENDING_KEY] = {
        "number": number,
        "channel": channel,
        "at": timezone.now().timestamp(),
    }
    request.session.pop(CHANGE_KEY, None)
    return number


def pending(request) -> dict:
    """The number a set-up code was sent to in the last ten minutes."""
    return _recent(request, PENDING_KEY)


def pending_number(request) -> str:
    return str(pending(request).get("number") or "")


def _save_number(user, row, number: str, now, *, request) -> tuple[PhoneSignIn, str]:
    """Save the checked number: (its row, the number that worked until now or "")."""
    from accounts import enrollment

    first_in_window = row is None and not _has_strong(user) and enrollment.allowed(request)
    usable_from = now if first_in_window else now + NEW_NUMBER_WAIT
    old = row.usable_number(now) if row is not None else ""
    if row is None:
        row = PhoneSignIn.objects.create(
            user=user, number=number, usable_from=usable_from, last_verified_at=now
        )
    else:
        old_verified = getattr(row, row.verified_field(old))
        row.previous_number = old if old != number else ""
        row.previous_verified_at = old_verified if old != number else None
        row.number = number
        row.usable_from = now if old == number else usable_from
        row.last_verified_at = now
        row.updated_at = now
        row.save()
    record_event(
        "phone_signin.number_set",
        request=request,
        actor=user,
        target=user,
        metadata={
            "replaced": bool(old),
            "wait_hours": 0 if row.usable_from <= now else 24,
        },
    )
    return row, old


def confirm_enrolment(user, code: str, *, request) -> PhoneSignIn:
    """The code came back: save the number. A login that already had a way
    to sign in waits 24 hours before the new number works."""
    reason = enrol_refusal(user)
    if reason:
        raise _refuse(user, request, reason, "setup")
    if not _first_number_or_fresh(user, request):
        raise _refuse(user, request, "not_fresh", "setup")
    number = pending_number(request)
    if not number:
        raise PhoneSignInError("pending_missing")
    if not _check(user, number, code, request=request, purpose="setup"):
        raise PhoneSignInError("wrong_code")
    request.session.pop(PENDING_KEY, None)
    now = timezone.now()
    refused = False
    with transaction.atomic(), system_access("phone sign-in setup"):
        locked = _lock(user)
        row = method_of(user)
        # Signed out everywhere while this waited ("This wasn't me"): save nothing (#780).
        # Decided again under the lock (0.60.1 review SEC-001): a number saved
        # meanwhile by another session makes this a change, which needs the
        # fresh check like any other.
        if (
            locked is None
            or locked.session_generation != user.session_generation
            or (row is not None and not fresh(request))
        ):
            refused = True  # said after the block, so its audit record stays
        else:
            row, old = _save_number(user, row, number, now, request=request)
    if refused:
        raise _refuse(user, request, "not_fresh", "setup")
    if old and old != number:
        notify_change(user, "phone", old_number=old)
    elif not old:
        notify_change(user, "phone_added")
    return row


def remove(user, *, request) -> None:
    """The person removes their phone codes; only with a passkey or app in
    place, so nobody locks themselves out, and only after a fresh check."""
    if not fresh(request):
        raise _refuse(user, request, "not_fresh", "remove")
    with transaction.atomic(), system_access("phone sign-in removal"):
        _lock(user)
        row = method_of(user)
        if row is None:
            return
        if not _has_strong(user):
            raise PhoneSignInError("last_method")
        old = row.usable_number()
        row.delete()
        record_event("phone_signin.removed", request=request, actor=user, target=user, metadata={})
    notify_change(user, "phone_removed", old_number=old)


def remove_for_reset(user, *, reason: str) -> bool:
    """An assisted reset or a finished recovery removes every way to sign in,
    phone codes included."""
    with system_access("phone sign-in reset"):
        deleted, _ = PhoneSignIn.objects.unscoped("reset").filter(user=user).delete()
    if deleted:
        record_event(
            "phone_signin.removed", actor=None, target=user, metadata={"reason": reason[:20]}
        )
    return bool(deleted)


# --- Notices when contact or payment details change --------------------------------------

CHANGE_WORDS = {
    "phone": "the phone number your sign-in codes go to was changed",
    "phone_added": "a phone number was set up for your sign-in codes",
    "phone_removed": "sign-in codes by phone were turned off",
    "email": "an email address on your profile was added or removed",
    "contact_phone": "a phone number on your profile was added or removed",
    "payment": "the bank account or card for your automatic payments was changed",
    "authenticator": "a passkey or authenticator app was added to your sign-in",
}


def notify_change(
    user,
    what: str,
    *,
    old_number: str = "",
    also_emails=(),
    extra_text: str = "",
    what_words: str = "",
) -> bool:
    """For people who use phone codes (their phone is easier to take over
    than a passkey): tell them by email, and by text to the old number and
    the sign-in number when urgent texts are set up, that their contact or
    payment details changed. Every email on file gets it, plus
    ``also_emails`` (an address as it was before the change, EXP-003). The
    message carries no number, address or amount. Returns whether a notice
    went."""
    if user is None or not getattr(user, "pk", None):
        return False
    with system_access("contact change notice"):
        row = method_of(user)
        if what not in ("phone_removed",) and row is None:
            return False
        signin_number = row.usable_number() if row is not None else ""
    from comms import mailhold
    from comms.notify import send_now
    from community.services import recovery_contacts
    from core.site_name import short_name

    emails, _texts = recovery_contacts(user)
    emails = sorted(set(emails) | {e.strip().lower() for e in also_emails if e and "@" in e})
    words = what_words or CHANGE_WORDS.get(what, "your details were changed")
    link = f"{settings.PORTAL_BASE_URL}{reverse('mfa_index')}"
    texted = False
    with mailhold.security_notice():
        if emails:
            send_now(
                emails,
                subject=f"[{short_name()}] Your account details changed",
                body=(
                    f"On {timezone.localtime().strftime('%B %-d, %Y at %-I:%M %p')}, {words}.\n\n"
                    f"{extra_text}"
                    "If this was you, there is nothing to do.\n\n"
                    "If it wasn't you, contact the board right away, then check your sign-in "
                    "settings here:\n"
                    f"{link}\n\n-- \n{settings.SITE_NAME}"
                ),
            )
        for number in dict.fromkeys(n for n in (old_number, signin_number) if n):
            texted = _text_old_number(number, words) or texted
    record_event(
        "phone_signin.change_notice",
        actor=None,
        target=user,
        metadata={"what": what, "emails": len(emails), "text": texted},
    )
    return bool(emails) or texted


def _text_old_number(number: str, words: str) -> bool:
    from comms import mailhold, sms

    if not sms.available() or not sms.can_send():
        return False
    body = f"{settings.SITE_NAME}: {words}. If this wasn't you, contact the board now."

    def go():
        with mailhold.security_notice(), contextlib.suppress(sms.SmsError):
            sms.provider().send(number, body)

    transaction.on_commit(go)
    return True


def channel_label(channel: str) -> str:
    return {SMS: "text", CALL: "call"}.get(channel, "")
