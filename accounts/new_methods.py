"""New passkeys and authenticator apps added from a phone-code session
(BUG-001, BUG-002; owner decision 2026-12-01, the D164 addendum).

A phone code is the weakest second factor the portal accepts (D164). Whoever
holds a session that signed in with one must not be able to turn it into a
passkey or an app at once: that would let a SIM swap become a strong
factor, switch the owner's own phone codes off (a login with a passkey or app
is asked for it at sign-in) and lift the elevation guard (core/elevation.py).
So a passkey or app added from a session whose second factor was a phone
code (the login has phone codes, the session used one and no active
passkey or app):

* for a board or staff login (a role now or in the last 30 days), waits 24
  hours (``WAIT``) or until a second board member confirms it: meanwhile it
  cannot be used to sign in, does not count for ``has_second_factor`` /
  ``has_strong_authenticator``, for fresh checks (core/fresh_mfa.py) or for
  the elevation guard;
* is told at once by email to every address on file and by text to the
  sign-in phone, with how to cancel it: Sign-in and security -> "New sign-in
  method" (``mfa_new_method``), which a phone-code session can use; a cancel
  deletes it and is audited;
* for everybody else works at once (D-SIMPLER, owner 2026-12-25). The email
  then carries a "This wasn't me" link (:func:`not_me_url`, 7 days, no sign-in
  needed) that removes it, and whatever was added after it, and signs the login
  out everywhere. A login with no email address to tell keeps the wait;
* for anyone holding, or held back from, a privileged role (board seat,
  office, ARC reviewer, manager, auditor, sysadmin), lifts the elevation
  guard only once a second board member (never the person; own-matter
  recusal applies; fresh second factor) has confirmed it on
  ``new_method_confirmations`` (My items lists it for the board).

The one choke point is allauth's ``authenticator_added`` signal, sent by
every add path (TOTP activation, passkey add or sign-up); new recovery codes
are not a new method. Never a secret in the audit: ids and the type only.
"""

from __future__ import annotations

import dataclasses
import datetime
import logging

from django.db import transaction
from django.utils import timezone

from audit.services import record_event
from core.scoping import system_access

logger = logging.getLogger(__name__)

WAIT = datetime.timedelta(hours=24)  # the default of its approval rule
RULE = "accounts.new_method_confirm"  # its approval rule (D181, core.approval_rules)


def wait() -> datetime.timedelta:
    """The wait before a new method counts (its approval rule, default 24 hours)."""
    from core import approval_rules

    return datetime.timedelta(hours=approval_rules.wait_hours(RULE))


def wait_for(user) -> datetime.timedelta:
    """The wait for a method ``user`` adds now: none for an owner's login that
    can be told by email, the rule's for a board or staff one."""
    from accounts.phone_signin import elevated
    from community.services import recovery_contacts

    if elevated(user) or privileged(user) or not recovery_contacts(user)[0]:
        return wait()
    return datetime.timedelta(0)


STRONG_TYPES = ("totp", "webauthn")
NOT_ME_SALT = "accounts.new_methods.not_me"
NOT_ME_DAYS = 7
SESSION_KEY = "account_authentication_methods"


class NewMethodError(Exception):
    """Refused; the message is safe to show."""


def _holds():
    from accounts.models import AuthenticatorHold

    return AuthenticatorHold.objects.unscoped("new sign-in method holds")


def strong_rows(user) -> tuple:
    """The login's passkeys and apps with their hold, if any, as
    (authenticator id, hold id, active_from, confirmed_at): ONE query per
    page (core.request_cache), the same one ``has_strong_authenticator``
    always made, so a login without holds pays nothing extra for them."""
    if user is None or not getattr(user, "pk", None):
        return ()
    from allauth.mfa.models import Authenticator

    from core import request_cache

    def read():
        return tuple(
            Authenticator.objects.filter(user_id=user.pk, type__in=STRONG_TYPES).values_list(
                "pk", "phone_hold__pk", "phone_hold__active_from", "phone_hold__confirmed_at"
            )
        )

    return request_cache.remember(f"new_methods.strong.{user.pk}", read)


def waiting_ids(user, now=None) -> frozenset[int]:
    """Authenticators of ``user`` still in their 24-hour wait."""
    now = now or timezone.now()
    return frozenset(
        pk for pk, hold, active_from, _c in strong_rows(user) if hold and active_from > now
    )


def unconfirmed_ids(user) -> frozenset[int]:
    """Authenticators of ``user`` added from a phone-code session that no
    second board member has confirmed (they never lift the elevation guard)."""
    return frozenset(
        pk for pk, hold, _a, confirmed in strong_rows(user) if hold and confirmed is None
    )


def has_active(user) -> bool:
    """A passkey or app that works now (not in its 24-hour wait)."""
    waiting = waiting_ids(user)
    return any(pk not in waiting for pk, *_rest in strong_rows(user))


def guard_excluded_ids(user) -> frozenset[int]:
    """What never lifts the elevation guard: waiting or unconfirmed."""
    return waiting_ids(user) | unconfirmed_ids(user)


def used_ids(session) -> list:
    """The authenticator ids of the passkey/app uses recorded in a session
    (None for a record without an id)."""
    out = []
    for entry in (session.get(SESSION_KEY) or []) if session is not None else []:
        if (
            isinstance(entry, dict)
            and entry.get("method") == "mfa"
            and entry.get("type") in STRONG_TYPES
        ):
            out.append(entry.get("id"))
    return out


def _used_working_one(session, user) -> bool:
    """A passkey or app that still exists and is not waiting was used in the
    session. One removed since vouches for nothing: whoever added it could
    otherwise add the next one with no hold and no email (SIR-101)."""
    works = {pk for pk, *_rest in strong_rows(user)} - waiting_ids(user)
    return any(i is None or i in works for i in used_ids(session))


def phone_session(request, user) -> bool:
    """The session's second factor was a phone code: the login has phone
    codes, a phone code was recorded, and no active passkey or app was used."""
    from accounts.models import PhoneSignIn

    session = getattr(request, "session", None)
    if session is None:
        return False
    with system_access("new sign-in method check"):
        if not PhoneSignIn.objects.unscoped("new method").filter(user_id=user.pk).exists():
            return False
    records = session.get(SESSION_KEY) or []
    from accounts.owner_session import TRUSTED_KEY

    # A remembered-device sign-in that stood in for a text code (recorded at sign-in,
    # phone_stage._remembered) counts as a phone-code session for the whole session:
    # never stronger, so e-signing is refused too (stand-in SIR-841/852/881/891). One
    # that stood in for a passkey or app doesn't (SIR-861/871).
    phone_record = any(isinstance(r, dict) and r.get("method") == "phone" for r in records)
    remembered_phone = session.get(TRUSTED_KEY) == "phone"
    if not (phone_record or remembered_phone):
        return False
    return not _used_working_one(session, user)


def remembered_session(request, user) -> bool:
    """D-SIGNIN-EASY (stand-in SIR-802, SIR-832, SIR-833): the session signed in on
    an owner's remembered device (the emailed code only) and no active passkey or
    app was used since. A passkey or app added from it waits like one added from a
    phone-code session. :func:`phone_session` (which e-signing reads) also counts it
    when the marker recorded at sign-in is "phone": the step the device stood in for
    was a text code then, whatever the login has now (#416 SIR-914)."""
    from accounts.owner_session import TRUSTED_KEY

    session = getattr(request, "session", None)
    if session is None or not session.get(TRUSTED_KEY):
        return False
    return not _used_working_one(session, user)


def needs_hold(request, user) -> bool:
    return phone_session(request, user) or remembered_session(request, user)


def vouched_by_unconfirmed(request, user, authenticator=None) -> bool:
    """SEC-002 of the 0.132.0 review (option A, 2026-12-18): the login has a
    passkey or app that no second board member has confirmed (added after a
    phone-code start, wait over or not), and the session used no trusted one.
    A method added from such a session would otherwise get no hold and lift
    the elevation guard later, so it inherits the "not confirmed" mark.

    Fails closed (builder review): a session vouched for by a method since
    removed, by an unknown id, by a recovery code or by nothing at all is not
    trusted; only a passkey or app of this login that still exists and is
    neither waiting nor unconfirmed is."""
    unconfirmed = unconfirmed_ids(user)
    if not unconfirmed:
        return False
    session = getattr(request, "session", None)
    new_pk = getattr(authenticator, "pk", None)
    excluded = guard_excluded_ids(user)
    trusted = {pk for pk, *_rest in strong_rows(user)} - excluded - {new_pk}
    used = used_ids(session) if session is not None else []
    return not any(i is not None and i in trusted for i in used)


# --- The choke point ---------------------------------------------------------------------


def on_authenticator_added(sender, request, user, authenticator, **kwargs) -> None:
    """allauth's ``authenticator_added``: hold a passkey or app added from a
    phone-code session. Fails closed: if the hold cannot be recorded the new
    authenticator is removed again."""
    if authenticator.type not in STRONG_TYPES or request is None or user is None:
        return
    try:
        if needs_hold(request, user):
            hold(user, authenticator, request=request)
        elif vouched_by_unconfirmed(request, user, authenticator):
            inherit(user, authenticator, request=request)
    except Exception:
        logger.warning("new_methods.hold_failed")
        from allauth.mfa.models import Authenticator

        Authenticator.objects.filter(pk=authenticator.pk).delete()
        raise


def tell_added(sender, request, user, authenticator, **kwargs) -> None:
    """Whole-codebase review 2026-12-18 M-1: every passkey or app added beside
    one the login already had is told to every email on file, whatever the
    session's own second factor (a phone-code session is told by its hold,
    :func:`notify`). The first one, set up when the login is made, is not."""
    if authenticator.type not in STRONG_TYPES or user is None or not getattr(user, "pk", None):
        return
    if request is not None and phone_session(request, user):
        return  # held and told by ``hold`` (its phone notice)
    if request is not None and remembered_session(request, user):
        from accounts.models import PhoneSignIn

        with system_access("new sign-in method: phone notice sent"):
            told = PhoneSignIn.objects.unscoped("new method").filter(user_id=user.pk).exists()
        if not told:  # the hold's notice goes only to logins with phone codes (SIR-882/892)
            _tell(user, authenticator, "added to", held=True)  # SIR-872: say it waits
        return
    if len(strong_rows(user)) < 2:
        from core import request_cache

        request_cache.forget_all()
        if len(strong_rows(user)) < 2:
            return
    _tell(user, authenticator, "added to")


def tell_removed(sender, request, user, authenticator, **kwargs) -> None:
    """Every passkey or app removed is told to every email on file."""
    if authenticator.type not in STRONG_TYPES or user is None or not getattr(user, "pk", None):
        return
    _tell(user, authenticator, "removed from")


def tell_reset(sender, request, user, **kwargs) -> None:
    """Release 0.132.0 review SEC-001: new recovery codes are told to every
    email on file, like a passkey or app added."""
    if user is None or not getattr(user, "pk", None):
        return
    _tell(user, None, "made for")


def hours_words(wait: datetime.timedelta) -> str:
    """ "24 hours", "1 hour"."""
    n = max(1, round(wait.total_seconds() / 3600))
    return f"{n} hour{'s' if n != 1 else ''}"


def _tell(user, authenticator, words: str, *, held: bool = False) -> None:
    """After the commit. One added whose email the mail service did not take is told by
    the worker later: without it nobody has the "This wasn't me" link (#780)."""
    at = timezone.now()

    def send() -> bool:
        return _mail_change(user, authenticator, words, held=held, at=at)

    if "added" in words:
        _or_later(send, user, authenticator, held=held, at=at)
    else:
        transaction.on_commit(send)


def _or_later(send, user, authenticator, *, held: bool, at) -> None:
    """``send`` after the commit; the worker tries again when it says nobody got it."""

    def go():
        from accounts.tasks import send_method_notice

        if send():
            send_method_notice.configure(schedule_in={"minutes": 5}).defer(
                user_id=user.pk, authenticator_id=authenticator.pk, held=held, at=at.isoformat()
            )

    transaction.on_commit(go)


def tell_added_again(user_id: int, authenticator_id: int, held: bool, at: str) -> bool:
    """The worker's try of a notice nobody got. Returns whether it failed again."""
    from allauth.mfa.models import Authenticator

    from accounts.models import User

    user = User.objects.filter(pk=user_id, is_active=True).first()
    authenticator = Authenticator.objects.filter(pk=authenticator_id, user_id=user_id).first()
    if user is None or authenticator is None:  # removed since: told of by its own notice
        return False
    when = datetime.datetime.fromisoformat(at)
    return _mail_change(user, authenticator, "added to", held=held, at=when)


def _mail_change(user, authenticator, words: str, *, held: bool, at) -> bool:
    """Email every address on file. Returns whether nobody got it."""
    from django.conf import settings
    from django.urls import reverse

    from comms import mailhold
    from comms.notify import send_now
    from community.services import recovery_contacts
    from core.email import mail_tried
    from core.site_name import short_name

    pk = getattr(authenticator, "pk", None)  # none once it is removed
    row = _holds().filter(authenticator_id=pk).first() if pk else None
    waits = held and (row.active_from > timezone.now() if row is not None else bool(wait_for(user)))
    left = row.active_from - timezone.now() if row is not None else wait_for(user)
    if authenticator is None:
        kind = "A new set of recovery codes"
    else:
        kind = "An authenticator app" if authenticator.type == "totp" else "A passkey"
    emails, _number = recovery_contacts(user)
    if not emails:
        return False
    link = f"{settings.PORTAL_BASE_URL}{reverse('mfa_index')}"
    with mailhold.security_notice(), mail_tried() as counts:
        send_now(
            emails,
            subject=f"[{short_name()}] A sign-in method changed",
            body=(
                f"On {timezone.localtime(at).strftime('%B %-d, %Y at %-I:%M %p')}, "
                f"{kind[0].lower()}{kind[1:]} was {words} your sign-in"
                f"{' (the old codes no longer work)' if authenticator is None else ''}.\n\n"
                + (
                    "It was added right after a sign-in with only an emailed or texted code, so "
                    f"it starts working in {hours_words(left)}. Until then, "
                    "sign in as before. To cancel it, open: "
                    f"{settings.PORTAL_BASE_URL}{reverse('mfa_new_method')}\n\n"
                    if waits  # no wait: nothing to wait for or cancel (SIR-901)
                    else ""
                )
                + (not_me_words(row) if row is not None and not waits and "added" in words else "")
                + "If this was you, there is nothing to do.\n\n"
                "If it wasn't you, contact the board right away, then check your sign-in "
                f"methods here:\n{link}\n"
            ),
            urgent=True,
        )
    return counts.lost


def hold(user, authenticator, *, request=None):
    from accounts.models import AuthenticatorHold
    from core import request_cache

    now = timezone.now()
    waits = wait_for(user)
    with transaction.atomic(), system_access("new sign-in method"):
        row, _ = AuthenticatorHold.objects.unscoped("new method").get_or_create(
            authenticator_id=authenticator.pk,
            defaults={
                "user_id": user.pk,
                "kind": str(authenticator.type)[:20],
                "created_at": now,
                "active_from": now + waits,
            },
        )
        record_event(
            "mfa.new_method_held",
            request=request,
            actor=user,
            target=user,
            metadata={
                "type": row.kind,
                "hold_id": row.pk,
                "wait_hours": int(waits.total_seconds() // 3600),
            },
        )
    request_cache.forget_all()

    def send() -> bool:
        from core.email import mail_tried

        with mail_tried() as counts:
            notify(user, row)
        return counts.lost

    _or_later(send, user, authenticator, held=True, at=now)
    return row


def inherit(user, authenticator, *, request=None):
    """Option A (SEC-002, coordinator 2026-12-18): a passkey or app added from
    a session vouched for only by an unconfirmed method is unconfirmed too,
    with no wait: it signs in and counts as a second factor at once (a
    homeowner sees no change), but it never lifts the elevation guard until
    a second board member confirms it, like the method that vouched for it.
    No hold notice: the usual "a sign-in method changed" email goes out."""
    from accounts.models import AuthenticatorHold
    from core import request_cache

    now = timezone.now()
    with transaction.atomic(), system_access("new sign-in method"):
        row, _ = AuthenticatorHold.objects.unscoped(
            "a method vouched for by an unconfirmed one inherits its mark"
        ).get_or_create(
            authenticator_id=authenticator.pk,
            defaults={
                "user_id": user.pk,
                "kind": str(authenticator.type)[:20],
                "created_at": now,
                "active_from": now,
            },
        )
        record_event(
            "mfa.new_method_inherited",
            request=request,
            actor=user,
            target=user,
            metadata={"type": row.kind, "hold_id": row.pk},
        )
    request_cache.forget_all()
    return row


def when_words(at) -> str:
    return timezone.localtime(at).strftime("%B %-d at %-I:%M %p")


def notify(user, row) -> None:
    """At once: every email on file and a text to the sign-in phone."""
    from django.conf import settings
    from django.urls import reverse

    from accounts.phone_signin import notify_change

    kind = "an authenticator app" if row.kind == "totp" else "a passkey"
    # The wait this method really got (the approval rule may be changed later; SIR-911).
    held_for = max(row.active_from - row.created_at, datetime.timedelta(0))
    link = f"{settings.PORTAL_BASE_URL}{reverse('mfa_new_method')}"
    notify_change(
        user,
        "authenticator",
        extra_text=(
            f"It can be used from {when_words(row.active_from)}"
            + (", or as soon as another board member confirms it" if privileged(user) else "")
            + ". Until then it does nothing.\n\n"
            f"If it wasn't you, cancel it now: sign in the way you do now and open\n{link}\n"
            "(Sign-in and security, New sign-in method, Cancel it), then contact the board.\n\n"
            if held_for
            else f"It works from now on.\n\n{not_me_words(row)}"
        ),
        what_words=(
            f"{kind} was added to your sign-in (it works after {hours_words(held_for)}; if it "
            "wasn't you, cancel it on Sign-in and security, New sign-in method)"
            if held_for
            else f"{kind} was added to your sign-in"
        ),
    )


# --- "This wasn't me" (D-SIMPLER) --------------------------------------------------------


@dataclasses.dataclass(frozen=True)
class NotMe:
    """What a "This wasn't me" link is about: whose login, and since when."""

    hold_id: int
    user_id: int
    since: datetime.datetime
    kind: str


def not_me_url(row) -> str:
    from django.conf import settings
    from django.core import signing
    from django.urls import reverse

    # Everything the link needs, not only the hold: whoever added the method may
    # remove it again, which deletes its hold, and leave another one behind.
    since = int(row.created_at.timestamp())
    token = signing.TimestampSigner(salt=NOT_ME_SALT).sign(
        f"{row.pk}.{row.user_id}.{row.user.session_generation}.{since}.{row.kind}"
    )
    return settings.PORTAL_BASE_URL + reverse("mfa_new_method_not_me", args=[token])


def not_me_words(row) -> str:
    return (
        "If it wasn't you, open this link to remove it at once and sign everyone out of your "
        f"account (it works for {NOT_ME_DAYS} days, without signing in):\n{not_me_url(row)}\n\n"
    )


def _since(found: NotMe):
    """The login's unconfirmed new methods from the link's own one on."""
    return _holds().filter(
        user_id=found.user_id, created_at__gte=found.since, confirmed_at__isnull=True
    )


def for_not_me(token: str) -> NotMe | None:
    """What a "This wasn't me" link undoes, or None: a bad or old link, a method
    the board confirmed since, or nothing left (it is gone, nothing was added after
    it, and the login was signed out everywhere since)."""
    from django.core import signing

    from accounts.models import User
    from audit.models import AuditEvent

    try:
        value = signing.TimestampSigner(salt=NOT_ME_SALT).unsign(
            token[:300], max_age=datetime.timedelta(days=NOT_ME_DAYS)
        )
        pk, user_id, generation, since, kind = value.split(".", 4)
        found = NotMe(
            int(pk), int(user_id), datetime.datetime.fromtimestamp(int(since), datetime.UTC), kind
        )
    except (signing.BadSignature, ValueError):
        return None
    row = _holds().filter(pk=found.hold_id).first()
    if row is not None:  # still there: also when a later method's link was used first
        return found if row.confirmed_at is None else None
    if AuditEvent.objects.filter(
        action="mfa.new_method_not_me",
        target_type="accounts.user",
        target_id=str(found.user_id),
        occurred_at__gte=found.since,
    ).exists():
        return None  # used: what the owner adds afterwards is their own (SIR-102)
    if _since(found).exists():
        return found
    from accounts.home_signup import not_me_good

    user = User.objects.filter(pk=found.user_id).first()
    good = user is not None and not_me_good(user, int(generation), since=found.since)
    return found if good else None


def _undo_phone(user, since) -> bool:
    """A sign-in phone number set since then, back to the one before it. Changed
    more than once, or none before: codes by phone are removed."""
    from accounts.models import PhoneSignIn
    from audit.models import AuditEvent

    row = PhoneSignIn.objects.unscoped("this wasn't me").filter(user=user).first()
    if row is None or max(row.created_at, row.updated_at) < since:
        return False
    times = AuditEvent.objects.filter(
        action="phone_signin.number_set",
        target_type="accounts.user",
        target_id=str(user.pk),
        occurred_at__gte=since,
    ).count()
    if row.created_at < since and times < 2:
        if not row.previous_number and row.usable_from <= row.updated_at:
            return False  # the same number typed again
        if not row.previous_number:  # it replaced one that never worked yet (SIR-103)
            row.delete()
            return True
        row.number, row.usable_from = row.previous_number, timezone.now()
        row.last_verified_at = row.previous_verified_at
        row.previous_number, row.previous_verified_at = "", None
        row.updated_at = timezone.now()
        row.save()
    else:
        row.delete()
    return True


def remove_not_me(token: str, *, request=None) -> bool:
    """ "This wasn't me": remove the method, everything added to the login
    after it (whoever added it may have used it to add more, new recovery codes
    and another sign-in phone included), sign the login out everywhere (its
    remembered devices too) and tell the board. Only ever takes a way in away.
    False: the link is spent."""
    from allauth.mfa.base.internal.flows import delete_dangling_recovery_codes
    from allauth.mfa.models import Authenticator
    from django.db.models import Q
    from django.urls import reverse

    from accounts.models import User
    from community.models import ContactMethod, ContactMethodKind, Person
    from core import request_cache
    from core.delayed import tell_board

    found = for_not_me(token)
    if found is None:
        return False
    with transaction.atomic(), system_access("new sign-in method: this wasn't me"):
        user = User.objects.select_for_update().get(pk=found.user_id)
        if for_not_me(token) is None:  # again under the lock: two clicks remove once
            return False
        gone = Authenticator.objects.filter(user=user).filter(
            Q(pk__in=_since(found).values("authenticator_id"))
            | Q(
                type__in=(*STRONG_TYPES, Authenticator.Type.RECOVERY_CODES),
                created_at__gte=found.since,
                phone_hold__confirmed_at__isnull=True,
            )
        )
        count = len(set(gone.values_list("pk", flat=True)))
        gone.delete()
        delete_dangling_recovery_codes(user)
        phone = _undo_phone(user, found.since)
        user.session_generation += 1
        user.save(update_fields=["session_generation"])
        record_event(
            "mfa.new_method_not_me",
            request=request,
            target=user,
            metadata={
                "type": found.kind,
                "hold_id": found.hold_id,
                "removed": count,
                "phone_undone": phone,
            },
        )
        person = Person.objects.filter(user=user).first()
        emails = (
            ContactMethod.objects.filter(
                person=person, kind=ContactMethodKind.EMAIL, created_at__gte=found.since
            ).count()
            if person
            else 0
        )
        tell_board(
            "Someone said a new sign-in method wasn't theirs",
            "A passkey or authenticator app was added to a login after a code by phone or on a "
            'remembered device, and the email about it was answered with "This wasn\'t me". It '
            "was removed and the login was signed out everywhere."
            + (" A change to its sign-in phone since then was undone." if phone else "")
            + " Please call the person: someone else may have their phone number or their email."
            + (
                f" {emails} email address{'es were' if emails != 1 else ' was'} added to their "
                "record since then: ask whether they know it."
                if emails
                else ""
            ),
            reverse("person_detail", args=[person.pk]) if person else "",
        )
    request_cache.forget_all()
    return True


# --- The person's own page: cancel -------------------------------------------------------


def pending_for(user) -> list:
    """The person's own held methods still waiting (newest first)."""
    if not waiting_ids(user):  # no query for the many logins without one
        return []
    return list(
        _holds()
        .filter(user_id=user.pk, active_from__gt=timezone.now())
        .select_related("authenticator")
        .order_by("-created_at")
    )


def cancel(user, hold_id: int, *, request=None) -> None:
    """The person cancels a method still in its wait: it is deleted."""
    from allauth.mfa.base.internal.flows import delete_dangling_recovery_codes
    from allauth.mfa.models import Authenticator

    from accounts.models import AuthenticatorHold
    from core import request_cache

    with transaction.atomic(), system_access("cancel new sign-in method"):
        row = (
            AuthenticatorHold.objects.unscoped("cancel new sign-in method")
            .select_for_update()
            .filter(pk=hold_id, user_id=user.pk, active_from__gt=timezone.now())
            .first()
        )
        if row is None:
            raise NewMethodError("There is no new sign-in method waiting to cancel.")
        kind = row.kind
        Authenticator.objects.filter(pk=row.authenticator_id, user_id=user.pk).delete()
        delete_dangling_recovery_codes(user)
        record_event(
            "mfa.new_method_cancelled",
            request=request,
            actor=user,
            target=user,
            metadata={"type": kind, "hold_id": hold_id},
        )
    request_cache.forget_all()


# --- A second board member confirms (privileged roles) -----------------------------------


def privileged(user) -> bool:
    from core import policy

    return bool(policy.held_roles(user).groups & policy.PRIVILEGED_GROUPS)


def to_confirm(actor) -> list:
    """Holds a board member may confirm: unconfirmed, of someone with a
    privileged role (appointed, held back or not), never their own."""
    from core import conflicts, policy

    if not policy.can(actor, "new_method.confirm"):
        return []
    out = []
    for row in (
        _holds()
        .filter(confirmed_at__isnull=True)
        .exclude(user_id=actor.pk)
        .select_related("user")
        .order_by("created_at")
    ):
        if privileged(row.user) and not conflicts.own_matter(actor, row):
            out.append(row)
    return out


def confirm(actor, hold_id: int, *, request) -> None:
    """A second board member (not the person, not their own matter, with a
    fresh passkey or app) confirms the person really added this method."""
    from accounts.models import AuthenticatorHold
    from core import approval_rules, conflicts, fresh_mfa, policy, request_cache

    policy.require(actor, "new_method.confirm")
    if approval_rules.fresh_on(RULE) and not fresh_mfa.is_fresh(
        request, seconds=approval_rules.fresh_seconds(RULE)
    ):
        raise NewMethodError(
            fresh_mfa.refusal(
                request,
                "Confirm it's you with your passkey or authenticator app first: nothing was saved.",
                seconds=approval_rules.fresh_seconds(RULE),
            )
        )
    row = _holds().filter(pk=hold_id).select_related("user").first()
    if row is None:
        raise NewMethodError("That sign-in method is gone.")
    if row.user_id == actor.pk:
        raise NewMethodError("Another board member must confirm your own sign-in method.")
    conflicts.refuse(
        actor,
        row,
        area="new sign-in method",
        action="confirm",
        request=request,
        error=NewMethodError,
    )
    with transaction.atomic(), system_access("confirm new sign-in method"):
        locked = (
            AuthenticatorHold.objects.unscoped("confirm new sign-in method")
            .select_for_update()
            .get(pk=row.pk)
        )
        if locked.confirmed_at is not None:
            raise NewMethodError("Another board member has already confirmed it.")
        if not privileged(row.user):
            # The same test as the list (Aikido #4): only a hold of someone
            # with a privileged role is confirmed by the board.
            raise NewMethodError("That sign-in method does not need the board's confirmation.")
        locked.confirmed_by = actor
        locked.confirmed_at = timezone.now()
        # Confirmed by someone who knows them: nothing left to wait for (Steve,
        # 2026-12-25, D-SIMPLER).
        locked.active_from = min(locked.active_from, locked.confirmed_at)
        locked.save(update_fields=["confirmed_by", "confirmed_at", "active_from"])
        record_event(
            "mfa.new_method_confirmed",
            request=request,
            actor=actor,
            target=row.user,
            metadata={"type": locked.kind, "hold_id": locked.pk},
        )
    request_cache.forget_all()
    policy.invalidate_roles()
