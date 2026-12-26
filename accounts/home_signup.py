"""One letter and code per home, the co-owner invitation and the "This wasn't
me" lock (D-OWNER-SETUP, owner 2026-12-19).

* **One code per home.** A printed invitation letter covers every owner of
  the home who can get one (no login; no email, or one that bounces). Each
  has a paper ``Invitation`` with the same code (``letter_lot`` names the
  home). The owner who types the code picks their name ("Which owner are
  you?", owners on record only); when they finish signing up, the other
  owners' invitations from that letter close, and the wizard offers to invite
  them by email.
* **Co-owner invitations by email only.** An owner on the deed may invite
  another owner of the same home who has no login. When the board has an
  email on record for that owner, the invitation goes there, as the board's
  would (an invitation can never be pointed elsewhere, security review A1).
  When there is none, the owner types one (owner's deliberate exception to
  "only the board invites", 2026-12-19): the invitee proves the mailbox by
  opening the emailed link, and the board is told when it is used. Limited
  per owner and per day. A co-owner the board has not recorded is a request
  to the board, never an invitation.
* **"Your account was activated".** Each new login is emailed a notice with a
  "This wasn't me" link that locks it at once (a suspension the board lifts;
  ``accounts.suspension``), and the board is told.

Audited with ids only; no names, emails or addresses in the audit or logs.
"""

from __future__ import annotations

import datetime
import logging
import time

from django.conf import settings
from django.core import signing
from django.db import transaction
from django.db.models import Q
from django.urls import reverse
from django.utils import timezone

from accounts import services
from accounts.models import Invitation, InvitationChannel, User, normalize_email_address
from audit.services import record_event
from core.locks import lock
from core.scoping import system_access

logger = logging.getLogger(__name__)

COOWNER_INVITES_PER_DAY = 5
# Every try counts here, refused ones too, so the invite form can't be used to
# test many addresses (catch-up #294 SIR-002).
COOWNER_TRIES_PER_DAY = 10
# "Tell the board" from the wizard (catch-up #294 SIR-003, #295 SEC-003).
ASK_BOARD_PER_DAY = 3
DAY_SECONDS = 24 * 3600
# "Someone tried to invite this address" emails to one address a day, from every owner.
TAKEN_NOTICES_PER_ADDRESS = 2
# Only for the inviter's own address: nothing is said about anyone else's (#668).
OWN_ADDRESS = (
    "That's your own email. Each owner needs their own email address. A co-owner without one "
    "keeps getting paper mail."
)
NOT_ME_SALT = "accounts.home_signup.not_me"
NOT_ME_DAYS = 30


class HomeSignupError(ValueError):
    pass


# --- One code per home ------------------------------------------------------------------


def open_for_hash(code_hash: str) -> list[Invitation]:
    """The open printed invitations sharing one letter's code, oldest first,
    still good for a first sign-up (the person has no login)."""
    if not code_hash:
        return []
    with system_access("home letter: owners"):
        rows = list(
            Invitation.objects.pending()
            .filter(token_hash=code_hash, channel=InvitationChannel.PAPER)
            .select_related("person")
            .order_by("created_at", "pk")
        )
    return [inv for inv in rows if services.matches_record(inv)]


def pickable(invitations) -> list[Invitation]:
    """The owners "Which owner are you?" may offer on a letter shared by more
    than one owner: never one with a seat, office or role (release 0.142 review
    EXP-001), whom another holder of the letter could otherwise sign up as;
    the board invites them itself."""
    return [inv for inv in invitations if not _not_from_a_shared_letter(inv)]


def _not_from_a_shared_letter(invitation) -> bool:
    """A seat, office or role, or (catch-up #295, from 0.142 EXP-001) a home
    beyond the letter's: another holder of the shared letter could sign up as
    them and see their other homes, so the board invites them itself."""
    if invitation.letter_lot_id:
        return holds_more_than_the_home(invitation.person_id, {invitation.letter_lot_id})
    return holds_a_seat_office_or_role(invitation.person_id)


def shared_with_a_role(invitation) -> bool:
    """A home letter whose last open owner holds a seat, office or role, or
    owns another home too (catch-up #295), while the home has other owners
    (release 0.142 stand-in SIR-001) or the letter also went to someone who has
    left the deed since: another holder
    of the letter could sign up as them, so the board invites them itself."""
    if not invitation.letter_lot_id or not _not_from_a_shared_letter(invitation):
        return False
    from community.models import Ownership

    code = invitation.token_hash
    with system_access("home letter: other owners"):
        return (
            Ownership.objects.active()
            .filter(lot_id=invitation.letter_lot_id)
            .exclude(person_id=invitation.person_id)
            .exists()
            or Invitation.objects.filter(
                Q(token_hash=code) | Q(past_hashes__contains=[code]),
                channel=InvitationChannel.PAPER,
                letter_lot_id=invitation.letter_lot_id,
            )
            .exclude(person_id=invitation.person_id)
            .exists()
        )


def choices(invitations) -> list[dict]:
    """ "Which owner are you?": the names on the letter, nothing else."""
    return [{"id": inv.pk, "name": inv.person.display_name} for inv in invitations]


def home_label(invitations) -> str:
    inv = next((i for i in invitations if i.letter_lot_id), None)
    if inv is None:
        return ""
    with system_access("home letter: home"):
        return inv.letter_lot.label


def close_letter_siblings(invitation: Invitation, *, request=None) -> int:
    """Inside ``accept_invitation``'s transaction: the letter's other owners'
    invitations close (their code was this one). Returns how many."""
    if invitation.channel != InvitationChannel.PAPER or not invitation.token_hash:
        return 0
    now = timezone.now()
    n = 0
    with system_access("home letter: close the others"):
        others = (
            Invitation.objects.select_for_update()
            .pending()
            .filter(token_hash=invitation.token_hash, channel=InvitationChannel.PAPER)
            .exclude(pk=invitation.pk)
        )
        for other in others:
            other.revoked_at = now
            other.set_token_hash("")
            other.save(update_fields=["revoked_at", "token_hash", "past_hashes"])
            record_event(
                "invite.revoked",
                request=request,
                target=other,
                metadata={"person_id": other.person_id, "reason": "home_code_used"},
            )
            n += 1
    return n


# --- Co-owners ------------------------------------------------------------------------


def _owner_lot_ids(person_id: int) -> set[int]:
    from community.models import Ownership

    with system_access("co-owners: homes"):
        return set(
            Ownership.objects.active().filter(person_id=person_id).values_list("lot_id", flat=True)
        )


def holds_a_seat_office_or_role(person_id: int) -> bool:
    """Any board seat, office or role, now or ever (release 0.142 review
    EXP-001): such a login is never made from a shared home letter or an
    owner's typed address; the board invites them itself."""
    from community.models import BoardSeat, OfficeHolding, RoleAssignment

    with system_access("co-owners: seats, offices and roles"):
        return (
            BoardSeat.objects.filter(person_id=person_id).exists()
            or OfficeHolding.objects.filter(person_id=person_id).exists()
            or RoleAssignment.objects.filter(person_id=person_id).exists()
        )


def _any_home_ids(person_id: int) -> set[int]:
    """Every home whose records this person's login could open: owned now or
    before, or as an account contact (authorized, view-only or tenant), at any
    time (CodeRabbit sweep signin-security F003)."""
    from community.models import AccountContact, Ownership

    with system_access("co-owners: every home tied to the person"):
        owned = set(Ownership.objects.filter(person_id=person_id).values_list("lot_id", flat=True))
        contact = set(
            AccountContact.objects.filter(person_id=person_id).values_list(
                "account__lot_id", flat=True
            )
        )
    return owned | contact


def holds_more_than_the_home(person_id: int, home_ids: set[int]) -> bool:
    """A seat, office or role, or a home beyond ``home_ids`` (owned now or
    before, or as an account contact): an owner's typed address must never make
    that login (release 0.142 review EXP-001; CodeRabbit sweep F003)."""
    if holds_a_seat_office_or_role(person_id):
        return True
    return not _any_home_ids(person_id) <= set(home_ids)


def _own_person(user):
    from community.models import Person

    with system_access("co-owners: the signed-in owner"):
        return Person.objects.filter(user=user).first()


def mask_email(email: str) -> str:
    """ "c•••@example.com": enough for an owner to recognize a co-owner's
    address on record without showing it."""
    local, _, domain = (email or "").partition("@")
    if not local or not domain:
        return ""
    return f"{local[0]}\u2022\u2022\u2022@{domain}"


def co_owners(user) -> list[dict]:
    """The other owners on record of the signed-in owner's homes, for the
    wizard's first step: whether each has a login, an open invitation, and
    an email on record (masked)."""
    from django.core.cache import cache

    from community.models import Ownership

    me = _own_person(user)
    if me is None:
        return []
    lots = _owner_lot_ids(me.pk)
    if not lots:
        return []
    out: dict[int, dict] = {}
    with system_access("co-owners: list"):
        rows = (
            Ownership.objects.active()
            .filter(lot_id__in=lots)
            .exclude(person_id=me.pk)
            .select_related("person", "lot")
            .order_by("lot_id", "start_date", "pk")
        )
        for row in rows:
            person = row.person
            if person.pk in out:
                continue
            open_inv = (
                Invitation.objects.pending()
                .filter(person=person)
                .exclude(token_hash="")  # nosec B106 - an empty hash, not a password
                .order_by("-created_at")
                .first()
            )
            # An owner's invitation still waiting for the worker's send counts too, so
            # the badge never differs from a taken address's (catch-up #325).
            queued = (
                open_inv is None
                and Invitation.objects.pending()
                .filter(person=person, token_hash="", invited_by__isnull=False)  # nosec B106
                .exists()
            )
            on_file = normalize_email_address(person.email or "")
            out[person.pk] = {
                "person_id": person.pk,
                "name": person.display_name,
                "home": row.lot.label,
                "has_login": person.user_id is not None,
                "invited": open_inv is not None or queued or bool(cache.get(_taken_key(person.pk))),
                "email_on_file": bool(on_file),
                "masked": mask_email(on_file),
                # Never an owner's to invite: the wizard says so instead of an Invite button
                # that is always refused (stand-in SIR-517; the same checks as the invite).
                "board_invites": holds_a_seat_office_or_role(person.pk)
                or (not on_file and holds_more_than_the_home(person.pk, lots)),
            }
    return list(out.values())


def _sent_today(user) -> int:
    since = timezone.now() - datetime.timedelta(days=1)
    with system_access("co-owner invitations: limit"):
        made = Invitation.objects.filter(invited_by=user, created_at__gte=since).count()
    return made + _taken_tries_today(user)


def _taken_key(person_id: int) -> str:
    # Per invited owner, as a real invitation shows "Invited" to every owner of the home.
    return f"coowner-taken:{person_id}"


def _mark_taken_try(user, person) -> None:
    """An invitation answered as sent to an address that has a login
    (catch-up #310): the wizard's "Invited" badge shows as long as a real
    invitation would last, and it counts as one of the day's invitations."""
    from django.conf import settings
    from django.core.cache import cache

    cache.set(_taken_key(person.pk), True, timeout=settings.INVITE_TTL_HOURS * 3600)
    # Each try's own time, counted over a rolling day like real invitations' created_at
    # (catch-up #325). Written under the owner's login row lock (invite_co_owner).
    now = time.time()
    cache.set(_tries_key(user), [*_taken_try_times(user, now), now], timeout=DAY_SECONDS + 60)


def _tries_key(user) -> str:
    return f"coowner-taken-tries:{user.pk}"


def _taken_try_times(user, now: float) -> list[float]:
    from django.core.cache import cache

    held = cache.get(_tries_key(user))
    if not isinstance(held, list):
        return []
    return [t for t in held if isinstance(t, int | float) and now - DAY_SECONDS < t <= now]


def _taken_tries_today(user) -> int:
    return len(_taken_try_times(user, time.time()))


def invite_co_owner(user, person_id: int, *, email: str = "", request=None) -> Invitation | None:
    """An owner on the deed invites another owner of the same home who has
    no login, by email only. The address on record when there is one (a
    typed one is ignored then); otherwise the typed one."""
    from core import policy, rate_limit

    policy.require(user, "coowner.invite")
    me = _own_person(user)
    if me is None:
        raise HomeSignupError("Only an owner can invite a co-owner.")
    # Counted before the invitation's transaction, so a refused try still counts.
    if rate_limit.over(f"coowner-try:{user.pk}", COOWNER_TRIES_PER_DAY, window=DAY_SECONDS):
        raise HomeSignupError("You've tried several invitations today. Try again tomorrow.")
    shared = _owner_lot_ids(me.pk) & _owner_lot_ids(int(person_id))
    if not shared or int(person_id) == me.pk:
        raise HomeSignupError("You can invite only the other owners of your home.")
    # One owner's invitations are counted and made one at a time (the login
    # row is the lock), so parallel requests can't pass the daily limit.
    with transaction.atomic():
        User.objects.select_for_update().filter(pk=user.pk).first()
        return _invite_co_owner_locked(user, me, person_id, email=email, request=request)


def _board_letter_open(person) -> bool:
    """An open invitation the board sent (a link or a printed letter): an
    owner's invitation would revoke it, so it is left alone."""
    with system_access("co-owner invitation: the board's"):
        return (
            Invitation.objects.pending()
            .filter(person=person, invited_by__isnull=True)
            .exclude(channel=InvitationChannel.COOWNER)
            .exists()
        )


def _invite_co_owner_locked(user, me, person_id, *, email: str, request) -> Invitation | None:
    from community.models import Person
    from core import policy

    if _sent_today(user) >= COOWNER_INVITES_PER_DAY:
        raise HomeSignupError("You've sent several invitations today. Try again tomorrow.")
    with system_access("co-owner invitation: invitee"):
        person = Person.objects.get(pk=int(person_id))
    if person.user_id is not None:
        raise HomeSignupError(f"{person.display_name} already has an account.")
    if _board_letter_open(person):
        raise HomeSignupError(
            f"The board has already sent {person.display_name} an invitation. "
            "They can use that one."
        )
    from accounts import rollout

    if rollout.signups_closed():
        # The message hold would drop it (D-GOLIVE-FIXES): never called sent.
        raise HomeSignupError(
            "Invitations can't go out until the board opens sign-ups. Try again then."
        )
    on_file = normalize_email_address(person.email or "")
    if holds_a_seat_office_or_role(person.pk):
        # Never an owner's to start, whichever address it goes to: a seat, office
        # or role holder's login is the board's to invite (catch-up #323 SEC-002).
        raise HomeSignupError(
            f"The board needs to invite {person.display_name} itself. "
            "Use Tell the board to ask them."
        )
    if on_file:
        invitation = services.create_invitation(
            person=person, actor=policy.SYSTEM, request=request, send_email=False
        )
    else:
        typed = normalize_email_address(email or "")
        from django import forms

        try:
            typed = forms.EmailField(max_length=254).clean(typed)
        except forms.ValidationError:
            typed = ""
        if not typed:
            raise HomeSignupError("Enter their email address.")
        if holds_more_than_the_home(person.pk, _owner_lot_ids(me.pk)):
            raise HomeSignupError(
                f"The board needs to invite {person.display_name} itself. "
                "Use Tell the board to ask them."
            )
        if typed == normalize_email_address(user.email):
            raise HomeSignupError(OWN_ADDRESS)
        if User.objects.filter(email=typed).exists():
            # The page answers as if it were sent (catch-up #310): whether an
            # address has a login is never told. No invitation is made; the
            # address's holder is told someone tried it. The wizard shows
            # "Invited" for as long as an invitation would, and the try counts
            # toward the day's invitations, like a real one.
            _tell_taken_address(typed)
            _mark_taken_try(user, person)
            # The board hears of it as of any typed address (masked), so it can
            # invite the owner itself (stand-in round 6 SIR-001).
            _tell_board_of_typed_address(person, typed, taken=True)
            # Audited like a real invitation, never with the address (#323 BUG-002).
            record_event(
                "invite.coowner_taken_address",
                actor=user,
                request=request,
                target=person,
                metadata={"person_id": person.pk},
            )
            return None
        invitation = _create_coowner_invitation(person, typed, request=request)
        _tell_board_of_typed_address(person, typed)
    with system_access("co-owner invitation: sender"):
        Invitation.objects.filter(pk=invitation.pk).update(invited_by=user)
    record_event(
        "invite.coowner_sent",
        actor=user,
        request=request,
        target=invitation,
        metadata={"person_id": person.pk, "on_file": bool(on_file)},
    )
    services._enqueue_send(invitation)
    return invitation


def _tell_taken_address(email: str) -> None:
    """An owner typed an address that already has a login: its holder hears
    of it after the commit (never a link or code), at most
    TAKEN_NOTICES_PER_ADDRESS a day whoever tries it (catch-up #323 EXP-002)."""
    import hashlib
    import hmac

    from django.core.mail import send_mail

    from core import rate_limit
    from core.email import signin_mail

    # Keyed, so the cache never holds a reversible hash of the address (stand-in SIR-514).
    digest = hmac.new(settings.SECRET_KEY.encode(), email.encode(), hashlib.sha256).hexdigest()
    if rate_limit.over(f"coowner-taken-to:{digest}", TAKEN_NOTICES_PER_ADDRESS, window=DAY_SECONDS):
        return

    def go():
        try:
            with signin_mail():
                send_mail(
                    subject="Someone tried to invite this address",
                    message=(
                        "An owner tried to invite a co-owner to the owner portal at this email "
                        "address. It already belongs to an account, so no invitation was sent "
                        "and nothing changed. If you expected it, sign in with your existing "
                        "account. If not, you can ignore this email."
                    ),
                    from_email=None,
                    recipient_list=[email],
                )
        except Exception:
            logger.warning("co-owner taken-address notice not sent", exc_info=False)

    transaction.on_commit(go)


def _create_coowner_invitation(person, email: str, *, request=None) -> Invitation:
    from datetime import timedelta

    from core.demo_mode import refuse_real_target

    refuse_real_target(person_id=person.pk, error=HomeSignupError)
    now = timezone.now()
    with transaction.atomic(), system_access("co-owner invitation"):
        for old in Invitation.objects.select_for_update().filter(person=person).pending():
            old.revoked_at = now
            old.save(update_fields=["revoked_at"])
        invitation = Invitation.objects.create(
            person=person,
            email=email,
            expires_at=now + timedelta(hours=settings.INVITE_TTL_HOURS),
            channel=InvitationChannel.COOWNER,
        )
        record_event(
            "invite.created",
            request=request,
            target=invitation,
            metadata={"person_id": person.pk, "setup_again": False, "channel": "coowner"},
        )
    return invitation


def _tell_board_of_typed_address(person, typed: str, *, taken: bool = False) -> None:
    """An owner typed the co-owner's address (none on record): the board is
    told at once, with the address masked, so a login set up at an address
    the co-owner doesn't hold is caught (catch-up #294 SIR-001; insider-only,
    D-OWNER-SETUP)."""
    from core.delayed import tell_board

    if taken:
        # No invitation was made: the address already has a login (release 0.145
        # review SIR-501), so there is nothing to revoke.
        tell_board(
            "An owner tried to invite a co-owner at an address they typed",
            f"An owner of {person.display_name}'s home tried to invite them, as they have no "
            f"email on record, at {mask_email(typed)}. That address already has a login, so no "
            "invitation was made. Check with the home's owners which address the co-owner "
            "uses before inviting them from their person page.",
            reverse("person_detail", args=[person.pk]),
        )
        return
    tell_board(
        "An owner invited a co-owner at an address they typed",
        f"An owner invited {person.display_name}, who has no email on record, at "
        f"{mask_email(typed)}. If that isn't their address, revoke the invitation or "
        "suspend the login from their person page.",
        reverse("person_detail", args=[person.pk]),
    )


def ask_board_to_add_owner(user, *, words: str, request=None) -> None:
    """A co-owner the board has not recorded: the owner asks the board, who
    checks the deed and records them (never added by the owner). At most
    ASK_BOARD_PER_DAY a day per login (catch-up #294 SIR-003, #295 SEC-003)."""
    from core import policy, rate_limit
    from core.delayed import tell_board

    policy.require(user, "owner_setup.use")
    me = _own_person(user)
    if me is None:
        raise HomeSignupError("Only an owner can ask for this.")
    if rate_limit.over(f"coowner-ask:{user.pk}", ASK_BOARD_PER_DAY, window=DAY_SECONDS):
        raise HomeSignupError("You've told the board several times today. Try again tomorrow.")
    record_event(
        "coowner.add_requested",
        actor=user,
        request=request,
        metadata={"person_id": me.pk},
    )
    tell_board(
        "An owner asked to add a co-owner",
        "An owner who just set up their account says another owner of their home is "
        "missing from the records. Please check the deed and record them, then invite "
        "them from the roll-out.\n\nWhat they wrote: " + (words or "").strip()[:300],
        reverse("person_detail", args=[me.pk]),
    )


# --- "Your account was activated" and "This wasn't me" -----------------------------------


def not_me_token(user) -> str:
    return signing.TimestampSigner(salt=NOT_ME_SALT).sign(f"{user.pk}.{user.session_generation}")


def not_me_url(user) -> str:
    return settings.PORTAL_BASE_URL + reverse("signup_not_me", args=[not_me_token(user)])


def _not_me_value(token: str) -> tuple[int, int] | None:
    try:
        value = signing.TimestampSigner(salt=NOT_ME_SALT).unsign(
            token[:200], max_age=datetime.timedelta(days=NOT_ME_DAYS)
        )
        pk, generation = (int(x) for x in value.split("."))
    except (signing.BadSignature, ValueError):
        return None
    return pk, generation


def not_me_good(user, generation: int, *, since=None) -> bool:
    """Whether the login is still as a "This wasn't me" link found it (``since``: when).
    Pressing "Sign out my other devices" there never ends the link: whoever took the
    login could stop its owner."""
    from audit.models import AuditEvent

    more = user.session_generation - generation
    if more <= 0:
        return more == 0
    pressed = AuditEvent.objects.filter(action="auth.other_devices_signed_out", actor=user)
    if since is not None:
        pressed = pressed.filter(occurred_at__gte=since)
    return more <= pressed.count()


def user_for_not_me(token: str):
    """The login a "This wasn't me" link is for, or None (bad, old or for a
    login already signed out everywhere since)."""
    value = _not_me_value(token)
    if value is None:
        return None
    user = User.objects.filter(pk=value[0]).first()
    if user is None or not not_me_good(user, value[1]):
        return None
    return user


def queue_set_up_notice(user) -> None:
    """Queue "Your account was activated" to the new login's address once the
    sign-up commits (a retried job, so a mail outage doesn't lose it)."""
    from accounts.tasks import send_signup_notice

    user_id = user.pk
    transaction.on_commit(lambda: send_signup_notice.defer(user_id=user_id))


def send_set_up_notice_by_id(user_id: int) -> bool:
    user = User.objects.filter(pk=user_id, is_active=True).first()
    if user is None:
        return False
    send_set_up_notice(user, to=[user.email])
    return True


def send_set_up_notice(user, *, to: list[str], quiet: bool = False) -> None:
    """The notice with the "This wasn't me" link, to ``to``. Raises on a mail
    failure (the queued job retries) unless ``quiet``."""
    from django.core.mail import send_mail

    from core.email import signin_mail

    url = not_me_url(user)
    body = (
        f"An account for the {settings.SITE_NAME} owner portal was just activated with this "
        "email address.\n\n"
        "If this was you, there's nothing to do.\n\n"
        "If it wasn't you, open this link to lock the account at once; the board will be "
        f"told and will help you activate it again:\n{url}\n\n"
        f"The link works for {NOT_ME_DAYS} days."
    )
    try:
        with signin_mail():
            send_mail(
                subject=f"Your {settings.SITE_NAME} account was activated",
                message=body,
                from_email=None,
                recipient_list=to,
            )
    except Exception as exc:
        logger.warning("signup.notice_failed", extra={"exc_type": type(exc).__name__})
        if not quiet:
            raise


def _not_me_reported(user, generation: int) -> bool:
    """The board was already told of a "This wasn't me" from this same link
    (the login and its session generation; a later set-up email's link is
    reported again)."""
    from audit.models import AuditEvent

    return AuditEvent.objects.filter(
        action="login.not_me", metadata__user_id=user.pk, metadata__generation=generation
    ).exists()


def lock_not_me(token: str, *, request=None) -> bool | None:
    """ "This wasn't me": suspend the login at once (reason: it may be
    compromised), sign it out everywhere and tell the board. Only a
    homeowner-side login; a board or staff login is reported to the board
    instead. Returns whether it was locked, or None when the link is no
    longer good (checked again under the lock, so two clicks lock once)."""
    from accounts import suspension
    from accounts.models import LoginEventKind, LoginReason, LoginStatusEvent
    from core.delayed import tell_board

    value = _not_me_value(token)
    if value is None:
        return None
    with transaction.atomic():
        locked = User.objects.select_for_update().filter(pk=value[0]).first()
        if locked is None or not not_me_good(locked, value[1]):
            return None
        state = suspension.state_of(locked)
        staff = suspension.is_staff_login(locked)
        done = False
        if locked.is_active and not state.suspended and not state.removed and not staff:
            LoginStatusEvent.objects.create(
                subject=locked,
                kind=LoginEventKind.SUSPENDED,
                reason=LoginReason.COMPROMISED,
                note="Locked from the 'This wasn't me' link in the set-up email.",
                emergency=False,
                by=None,
                at=timezone.now(),
                switched_off=True,
            )
            locked.is_active = False
            locked.session_generation += 1
            locked.save(update_fields=["is_active", "session_generation"])
            done = True
        elif _not_me_reported(locked, value[1]):
            # Not locked and the board was already told: the link stays
            # harmless, never a way to email the board again (catch-up #295
            # BUG-005).
            return False
        record_event(
            "login.not_me",
            request=request,
            target=locked,
            metadata={"user_id": locked.pk, "locked": done, "generation": value[1]},
        )
        from community.models import Person

        with system_access("not me: whose login"):
            person = Person.objects.filter(user=locked).first()
        tell_board(
            "Someone said a new account wasn't theirs",
            'The set-up email of a new account was answered with "This wasn\'t me". '
            + (
                "The account is locked (suspended). Check with the owner, then lift the "
                "suspension or end the login, and send them a new invitation."
                if done
                else "It was not locked automatically (a board or staff login, or already "
                "switched off). Please check it now."
            ),
            reverse("person_detail", args=[person.pk]) if person else "",
        )
    return done


# --- "Activate my account" from a statement's pay code (D-PAY-CODE) -------------------------

PAY_CODE_SIGNUPS_PER_DAY = 5


class PayCodeSignup:
    """What "Activate my account" did: ``emailed``, the address on file (shown
    masked) the invitation went to."""

    def __init__(self, *, emailed: str = ""):
        self.emailed = emailed


def start_from_pay_code(lot_id: int, person_id: int, allowed_ids, *, request=None):
    """The owner picked their name on the pay page's "Activate my account". Only
    owners on record of the pay code's home with no login and an email on file
    (``allowed_ids``): the usual emailed invitation to that address, never
    shown in full. Whoever holds a statement never chooses an address (release
    0.146 review SIR-001/EXP-001: statements are printed by the board and the
    manager, so a code holder could otherwise sign an owner up as themselves);
    an owner with no email on file asks the board for an invitation letter."""
    from community.models import Person

    if int(person_id) not in {int(i) for i in allowed_ids}:
        raise HomeSignupError("Pick your name from the list.")
    with system_access("pay code sign-up: person"):
        person = Person.objects.get(pk=int(person_id))
    if holds_a_seat_office_or_role(person.pk):
        # Never the login of a board seat, office or role from a code: the
        # board invites them itself (CLM-009, catch-up #328).
        raise HomeSignupError("The board needs to invite you itself. Please ask the board.")
    on_file = normalize_email_address(person.email or "")
    if not on_file:
        raise HomeSignupError(
            "We don't have an email address for you yet. Ask the board for an invitation."
        )
    # The home's day count, the invitation and its record are one step under
    # the home's lock, so parallel requests can't pass the limit, and only a
    # sign-up that started counts (catch-up #328, SIR-003/SIR-007).
    with transaction.atomic():
        lock("pay_code_signup", int(lot_id))
        _start_from_pay_code_locked(lot_id, person, request=request)
    return PayCodeSignup(emailed=mask_email(on_file))


def _start_from_pay_code_locked(lot_id: int, person, *, request=None) -> None:
    from audit.models import AuditEvent
    from core.policy import SYSTEM

    since = timezone.now() - datetime.timedelta(days=1)
    with system_access("pay code sign-ups today"):
        started = AuditEvent.objects.filter(
            action="pay_code.signup_started", occurred_at__gte=since, metadata__lot_id=lot_id
        ).count()
    if started >= PAY_CODE_SIGNUPS_PER_DAY:
        raise HomeSignupError(
            "Account activation was started several times for this home today. Try tomorrow."
        )
    # A new invitation cancels the pending ones: whoever holds a statement
    # must never cancel the owner's own letter or email (release 0.146 review
    # SIR-002). The pending one still works. Checked under the person's lock
    # inside create_invitation, so one the board makes at the same moment is
    # kept too (catch-up #331).
    try:
        services.create_invitation(person=person, actor=SYSTEM, request=request, keep_pending=True)
    except services.InvitationError as exc:
        # The pending-invitation refusal is the owner's to read; any other says only to
        # ask the board, never what it found about an address (stand-in SIR-523; it is
        # never "Pick your name" either, catch-up #328 SIR-003).
        if str(exc) == services.PENDING_KEPT:
            raise HomeSignupError(str(exc)) from exc
        raise HomeSignupError(
            "We couldn't send an invitation from here. Please ask the board."
        ) from exc
    record_event(
        "pay_code.signup_started",
        request=request,
        metadata={"lot_id": lot_id, "person_id": person.pk},
    )
