"""Invitations (decision D4: an invitation grants nothing; it only links a
login to an existing Person, whose records decide what they can do)."""

from __future__ import annotations

import hashlib
import hmac
import secrets
from datetime import timedelta

from allauth.account.models import EmailAddress
from django.conf import settings
from django.contrib.auth.password_validation import validate_password
from django.db import transaction
from django.db.models import F, Q
from django.http import HttpRequest
from django.urls import reverse
from django.utils import timezone

from accounts.models import Invitation, InvitationChannel, User, normalize_email_address
from audit.models import Channel
from audit.services import record_event
from community import services as community
from community.models import Person
from core.policy import SYSTEM, require
from core.scoping import system_access


class InvitationError(ValueError):
    """Safe to show to the user."""


# A login stuck without a passkey or app for this long shows on the board's
# My items (D59).
STUCK_WITHOUT_AUTHENTICATOR_DAYS = 7


def setup_again_refusal(person: Person) -> str | None:
    """Why a person who already has a login cannot be sent a new setup link,
    or None when they can (D59).

    Only a login that has *never* had a passkey or authenticator app: the
    first setup link was the only thing that let them in, and a new one is no
    weaker. Anyone who ever enrolled, went through an assisted reset, or has
    any self-service account recovery on record (D58, open, finished,
    cancelled or expired), needs the two-board-member reset instead (D5): one
    board member and the mailbox must never be enough to replace a lost
    authenticator, and the two repair paths never overlap.
    """
    from accounts.auth import has_strong_authenticator
    from accounts.models import MfaReset
    from accounts.recovery import has_recovery_on_record
    from audit.models import AuditEvent

    with system_access("setup link check"):
        user = User.objects.filter(pk=person.user_id).first()
        if user is None:
            return "This person has no login yet: send an ordinary invitation."
        if not user.is_active:
            return "This login is switched off."
        if has_strong_authenticator(user):
            return "This person already has a passkey or authenticator app."
        from accounts.signin_email import BOARD_DAYS, changed_by_board_lately

        if changed_by_board_lately(user):  # D-SIGNIN-EMAIL: one person never does both
            return (
                f"The board changed this login's sign-in email in the last {BOARD_DAYS} days. "
                "Start a sign-in reset instead; another board member approves it."
            )
        from accounts.models import PhoneSignIn

        if PhoneSignIn.objects.unscoped("setup link check").filter(user=user).exists():
            return "This person already signs in with codes by phone."
        if (
            MfaReset.objects.unscoped("setup link check").filter(subject=user).exists()
            or has_recovery_on_record(user)
            or AuditEvent.objects.filter(
                action__in=("mfa.authenticator_added", "phone_signin.number_set"), actor=user
            ).exists()
        ):
            return "This login has had a passkey or app before. Start a sign-in reset instead."
        if normalize_email_address(person.email or "") != user.email:
            return (
                "The login's email differs from the person's record. Start a sign-in reset instead."
            )
    return None


def stuck_logins(older_than_days: int = STUCK_WITHOUT_AUTHENTICATOR_DAYS) -> list[Person]:
    """People whose login has had no passkey or app for ``older_than_days``,
    with no open setup link or reset waiting (board only: the caller checks).
    A homeowner-side login that signs in with codes by phone (D164) is not
    stuck while those codes work for it (``phone_signin.working_user_ids``);
    a board or staff login always needs a passkey or app."""
    from allauth.mfa.models import Authenticator

    from accounts.models import MfaReset

    now = timezone.now()
    cutoff = now - timedelta(days=older_than_days)
    with system_access("stuck logins"):
        enrolled = Authenticator.objects.filter(
            type__in=[Authenticator.Type.TOTP, Authenticator.Type.WEBAUTHN]
        ).values("user_id")
        # An open setup link, or one accepted within the period, is still in hand.
        open_links = (
            Invitation.objects.pending() | Invitation.objects.filter(accepted_at__gt=cutoff)
        ).values("person_id")
        open_resets = (
            MfaReset.objects.unscoped("stuck logins")
            .filter(cancelled_at__isnull=True, code_used_at__isnull=True)
            # One that ran out unused helps nobody: still waiting, or its code still works.
            .filter(
                Q(code_expires_at__gt=now)
                | Q(code_expires_at__isnull=True, request_expires_at__gt=now)
            )
            .values("subject_id")
        )
        found = list(
            Person.objects.filter(
                user__isnull=False, user__is_active=True, user__date_joined__lte=cutoff
            )
            .exclude(user_id__in=enrolled)
            .exclude(pk__in=open_links)
            .exclude(user_id__in=open_resets)
            .order_by("display_name")
        )
    if not found:
        return found
    from accounts import phone_signin

    by_phone = phone_signin.working_user_ids(p.user_id for p in found)
    return [p for p in found if p.user_id not in by_phone]


def _hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def _actor_user(actor):
    return None if actor is SYSTEM else actor


def _enqueue_send(invitation: Invitation, *, reminder: bool = False) -> None:
    from accounts.tasks import send_invitation

    invitation_id = invitation.pk
    if reminder:
        transaction.on_commit(
            lambda: send_invitation.defer(invitation_id=invitation_id, reminder=True)
        )
    else:
        transaction.on_commit(lambda: send_invitation.defer(invitation_id=invitation_id))


SIGNUPS_CLOSED_WHY = (
    "Owner sign-ups are still closed, so invitations to owners can't go out. Open sign-ups "
    "first (Settings, Pre-launch message hold), then send them."
)
SIGNUPS_CLOSED = f"Nothing was sent. {SIGNUPS_CLOSED_WHY}"


class SignupsClosed(InvitationError):
    """The pre-launch message hold would stop this invitation's email."""


def _refuse_while_closed(email: str) -> None:
    from comms import mailhold

    if mailhold.invitation_held(email):
        raise SignupsClosed(SIGNUPS_CLOSED)


def enqueue_reminder(invitation: Invitation) -> None:
    """Send a reminder's email again: the first try failed, so nobody has its link. Audited,
    so it counts toward the day's cap (``rollout.sent_today``, #760)."""
    record_event(
        "invite.resent",
        target=invitation,
        channel=Channel.WORKER,
        metadata={"person_id": invitation.person_id, "reminder": True},
    )
    _enqueue_send(invitation, reminder=True)


MERGED_AWAY = "This record was merged into another one. Open the kept record and invite it there."
PENDING_KEPT = "An invitation is already waiting for you. Use it, or ask the board for a new one."


def create_invitation(
    *,
    person: Person,
    actor,
    request: HttpRequest | None = None,
    send_email: bool = True,
    channel: str = InvitationChannel.EMAIL,
    keep_pending: bool = False,
    by_worker: bool = False,
) -> Invitation:
    """A new invitation for ``person``; it cancels their pending ones, unless
    ``keep_pending``: then a pending one refuses the new one (checked under the
    person's lock, which every invitation made here takes, so one made a moment ago by
    the board is never cancelled; catch-up #331)."""
    if actor is not SYSTEM:
        require(actor, "invite.send")
    if channel not in InvitationChannel.values:
        raise InvitationError("Unknown way to send an invitation.")
    paper = channel == InvitationChannel.PAPER
    # Demo mode (D97; review SEC-002, 0.45.0): a persona invites demo people only.
    from core.demo_mode import refuse_real_target

    refuse_real_target(person_id=person.pk, error=InvitationError)
    if person.merged_into_id:
        # Full review 1228 A1: a login on a merged-away record would own nothing.
        raise InvitationError(MERGED_AWAY)
    # Always the address on the person's record: an invitation can never be
    # pointed at someone else's mailbox (security review 2026-11, finding A1).
    # A printed letter (roll-out, feature paper_invitations) goes to the
    # postal address on the record instead; the owner then confirms an
    # address of their own before choosing a password.
    email = normalize_email_address(person.email or "")
    if not email and not paper:
        raise InvitationError("Add an email address to this person's record before inviting them.")
    setup_again = person.user_id is not None
    if paper:
        from core import features

        if not features.enabled("paper_invitations"):
            raise InvitationError("Printed invitation letters are switched off.")
        if setup_again:
            raise InvitationError(
                "This person already has a login; a letter is only for a first sign-up."
            )
    elif setup_again:
        # D59: a new setup link, only for a login that never finished setting up.
        refusal = setup_again_refusal(person)
        if refusal:
            raise InvitationError(refusal)
    elif User.objects.filter(email=email).exists():
        raise InvitationError("That email address already belongs to a login.")
    if send_email and not paper:
        _refuse_while_closed(email)
    now = timezone.now()
    with transaction.atomic(), system_access("create_invitation"):
        from core.locks import lock

        lock(Person, person.pk)
        if keep_pending and Invitation.objects.filter(person=person).pending().exists():
            raise InvitationError(PENDING_KEPT)
        for old in Invitation.objects.select_for_update().filter(person=person).pending():
            old.revoked_at = now
            old.revoked_by = _actor_user(actor)
            old.save(update_fields=["revoked_at", "revoked_by"])
        if paper:
            from community.rules import rule

            expires_at = now + timedelta(days=int(rule("invitations.letter_days") or 30))
        else:
            expires_at = now + timedelta(hours=settings.INVITE_TTL_HOURS)
        invitation = Invitation.objects.create(
            person=person,
            email=email,
            created_by=_actor_user(actor),
            expires_at=expires_at,
            channel=channel,
        )
        record_event(
            "invite.created",
            actor=_actor_user(actor),
            request=request,
            target=invitation,
            metadata={"person_id": person.pk, "setup_again": setup_again, "channel": channel},
            channel=Channel.WORKER if by_worker else Channel.WEB if request else Channel.CLI,
        )
        if send_email and not paper:
            _enqueue_send(invitation)
    return invitation


def resend_invitation(
    invitation: Invitation, *, actor, request=None, reminder: bool = False
) -> Invitation:
    """A new link by email; the old one stops working at once. ``reminder``
    (the roll-out's gentle reminder) sends the shorter reminder text."""
    require(actor, "invite.resend")
    with transaction.atomic(), system_access("resend_invitation"):
        invitation = Invitation.objects.select_for_update().get(pk=invitation.pk)
        if invitation.accepted_at or invitation.revoked_at:
            raise InvitationError("Only an open invitation can be re-sent.")
        if invitation.channel == InvitationChannel.PAPER:
            raise InvitationError(
                "This invitation was a printed letter: print a new letter from the roll-out."
            )
        if not _matches_record(invitation):
            raise InvitationError(
                "This invitation is not for the address on the person's record. "
                "Revoke it and invite again."
            )
        if email_taken(invitation):
            raise InvitationError(EMAIL_TAKEN)
        _refuse_while_closed(invitation.email)
        invitation.expires_at = timezone.now() + timedelta(hours=settings.INVITE_TTL_HOURS)
        # The old link stops working now, not when the worker sends the new one.
        invitation.set_token_hash("")
        fields = ["expires_at", "token_hash", "past_hashes"]
        if reminder:
            invitation.reminded_at = timezone.now()
            fields.append("reminded_at")
        invitation.save(update_fields=fields)
        record_event(
            "invite.resent",
            actor=_actor_user(actor),
            request=request,
            target=invitation,
            metadata={"person_id": invitation.person_id, "reminder": reminder},
        )
        _enqueue_send(invitation, reminder=reminder)
    return invitation


def revoke_invitation(invitation: Invitation, *, actor, request=None) -> Invitation:
    require(actor, "invite.revoke")
    with transaction.atomic(), system_access("revoke_invitation"):
        invitation = Invitation.objects.select_for_update().get(pk=invitation.pk)
        if invitation.accepted_at or invitation.revoked_at:
            raise InvitationError("This invitation is already closed.")
        invitation.revoked_at = timezone.now()
        invitation.revoked_by = actor
        invitation.set_token_hash("")
        invitation.save(update_fields=["revoked_at", "revoked_by", "token_hash", "past_hashes"])
        record_event(
            "invite.revoked",
            actor=actor,
            request=request,
            target=invitation,
            metadata={"person_id": invitation.person_id},
        )
    return invitation


def revoke_for_new_address(person: Person, *, actor, request=None) -> int:
    """The board set or changed the email on the record of someone who has
    not signed up (D54 addendum, owner 2026-12-07): every open emailed
    invitation stops working at once, so a link sent to the old address can
    never be used. Called by ``community.services.set_email_by_board`` inside
    its transaction (it holds the permission check). A printed letter is
    left open: it went to the postal address, not to an email, and its
    sign-up confirms an address of the owner's own. Returns how many were
    revoked; each is audited ``invite.revoked`` with ids and the reason."""
    now = timezone.now()
    count = 0
    with transaction.atomic(), system_access("invitations: email on record changed"):
        open_ = (
            Invitation.objects.select_for_update()
            .filter(person=person, channel=InvitationChannel.EMAIL)
            .pending()
        )
        for invitation in open_:
            invitation.revoked_at = now
            invitation.revoked_by = _actor_user(actor)
            invitation.set_token_hash("")
            invitation.save(update_fields=["revoked_at", "revoked_by", "token_hash", "past_hashes"])
            record_event(
                "invite.revoked",
                actor=_actor_user(actor),
                request=request,
                target=invitation,
                metadata={"person_id": person.pk, "reason": "email_changed"},
            )
            count += 1
    return count


def move_or_close_for_merge(dup: Person, keeper: Person, *, actor, request=None) -> list[dict]:
    """Two records of one person were merged (full review 1228 A1): no open invitation
    stays on the record merged away, where a sign-up would make a login that owns
    nothing and block the kept record's address. Every channel (emailed, a home's
    letter code, a co-owner's). The newest one follows the kept record when that
    record has no login and no open invitation of its own and the invitation is good
    for it (an emailed one: the same address, on no login); every other one is closed.
    Called by ``community.merges`` inside its transaction, after the contact details
    were copied. Returns the moved ones for the merge's list (``kind`` "invitation")."""
    now = timezone.now()
    moved: list[dict] = []
    with transaction.atomic(), system_access("invitations: two records merged"):
        keeper = Person.objects.get(pk=keeper.pk)
        on_file = normalize_email_address(keeper.email or "")
        free = (
            keeper.user_id is None
            and not Invitation.objects.filter(person=keeper).pending().exists()
        )
        open_ = Invitation.objects.select_for_update().filter(person=dup).pending()
        for invitation in open_.order_by("-created_at", "-pk"):
            if invitation.channel == InvitationChannel.PAPER:
                good = invitation.letter_lot_id is None or _owns(
                    keeper.pk, invitation.letter_lot_id
                )
            elif invitation.channel == InvitationChannel.COOWNER:
                good = on_file in ("", invitation.email)
            else:
                good = on_file == invitation.email
            if invitation.channel != InvitationChannel.PAPER and good:
                good = not User.objects.filter(email=invitation.email).exists()
            if free and good:
                invitation.person = keeper
                invitation.save(update_fields=["person"])
                record_event(
                    "invite.moved",
                    actor=_actor_user(actor),
                    request=request,
                    target=invitation,
                    metadata={"person_id": keeper.pk, "from_person_id": dup.pk},
                )
                moved.append({"kind": "invitation", "from": invitation.pk, "to": invitation.pk})
                free = False
                continue
            invitation.revoked_at = now
            invitation.revoked_by = _actor_user(actor)
            fields = ["revoked_at", "revoked_by"]
            if invitation.channel != InvitationChannel.PAPER:
                # A letter's hash stays: it ties one mailed letter's owners together.
                invitation.set_token_hash("")
                fields += ["token_hash", "past_hashes"]
            invitation.save(update_fields=fields)
            record_event(
                "invite.revoked",
                actor=_actor_user(actor),
                request=request,
                target=invitation,
                metadata={"person_id": dup.pk, "reason": "merged"},
            )
    return moved


def close_moved_for_unmerge(invitation_id: int, keeper: Person, *, actor, request=None) -> bool:
    """The merge that moved this invitation to the kept record is undone: if it is
    still open there it is closed (the board invites again from the right record)."""
    with transaction.atomic(), system_access("invitations: a merge undone"):
        invitation = (
            Invitation.objects.select_for_update()
            .filter(pk=invitation_id, person=keeper)
            .pending()
            .first()
        )
        if invitation is None:
            return False
        invitation.revoked_at = timezone.now()
        invitation.revoked_by = _actor_user(actor)
        fields = ["revoked_at", "revoked_by"]
        if invitation.channel != InvitationChannel.PAPER:
            invitation.set_token_hash("")
            fields += ["token_hash", "past_hashes"]
        invitation.save(update_fields=fields)
        record_event(
            "invite.revoked",
            actor=_actor_user(actor),
            request=request,
            target=invitation,
            metadata={"person_id": keeper.pk, "reason": "merge_undone"},
        )
    return True


def close_letters_of_ended_owner(person_id: int, lot_id: int, *, actor, request=None) -> int:
    """The person is off the deed of ``lot_id`` (issue #676 1b): the printed letters
    made for that home stop working for them. Called by ``community.services
    .end_ownership`` inside its transaction. Returns how many were closed."""
    now = timezone.now()
    count = 0
    with transaction.atomic(), system_access("printed invitations: the ownership ended"):
        open_ = (
            Invitation.objects.select_for_update()
            .filter(person_id=person_id, channel=InvitationChannel.PAPER, letter_lot_id=lot_id)
            .pending()
        )
        for invitation in open_:
            invitation.revoked_at = now
            invitation.revoked_by = _actor_user(actor)
            # The hash stays: it ties one mailed letter's owners together, and a
            # closed invitation opens nothing (accounts.rollout._letter_under_way).
            invitation.save(update_fields=["revoked_at", "revoked_by"])
            record_event(
                "invite.revoked",
                actor=_actor_user(actor),
                request=request,
                target=invitation,
                metadata={"person_id": person_id, "reason": "ownership_ended"},
            )
            count += 1
    return count


def close_invitations_of_called_off_sale(person_id: int, *, actor, request=None) -> int:
    """The sale to this person was called off (``community.sale_change``): their
    emailed invitation stops working, unless they have another home or role."""
    from community.models import AccountContact, Ownership
    from community.services import positions_held

    now = timezone.now()
    count = 0
    with transaction.atomic(), system_access("invitations: the sale was called off"):
        person = Person.objects.get(pk=person_id)
        others = (
            Ownership.objects.filter(person=person)
            .exclude(end_date=F("start_date"))
            .exclude(end_date__lte=timezone.localdate())
            .exists()
            or AccountContact.objects.filter(person=person).active().exists()
            or positions_held(person)
        )
        if others:
            return 0
        for invitation in (
            Invitation.objects.select_for_update()
            .filter(person=person, channel=InvitationChannel.EMAIL)
            .pending()
        ):
            invitation.revoked_at = now
            invitation.revoked_by = _actor_user(actor)
            invitation.set_token_hash("")
            invitation.save(update_fields=["revoked_at", "revoked_by", "token_hash", "past_hashes"])
            record_event(
                "invite.revoked",
                actor=_actor_user(actor),
                request=request,
                target=invitation,
                metadata={"person_id": person_id, "reason": "sale_called_off"},
            )
            count += 1
    return count


def email_on_a_login(email: str) -> bool:
    """Whether ``email`` is a login's address (its own or a further address
    on it), any case."""
    email = normalize_email_address(email)
    if not email:
        return False
    with system_access("email on a login"):
        return (
            User.objects.filter(email__iexact=email).exists()
            or EmailAddress.objects.filter(email__iexact=email).exists()
        )


def send_invitation_email(invitation_id: int, reminder: bool = False) -> bool:
    """Worker side: mint a fresh token, store its hash, email the link.

    The raw token exists only in memory here and in the email itself.
    ``reminder`` sends the roll-out's shorter reminder.
    """
    token = secrets.token_urlsafe(32)
    with transaction.atomic(), system_access("send_invitation_email"):
        invitation = Invitation.objects.select_for_update().filter(pk=invitation_id).first()
        if invitation is None or invitation.status not in ("queued", "pending"):
            return False
        if invitation.channel not in (InvitationChannel.EMAIL, InvitationChannel.COOWNER):
            return False
        if invitation.token_hash:
            # Every send first clears the old link, so this one went meanwhile (queued twice,
            # or the board sent it again after a failed try): that link stays good (#766).
            return False
        if reminder and email_taken(invitation):
            return False  # its link could never be used (D-SHARED-INBOX, #822)
        from comms import mailhold

        if mailhold.invitation_held(invitation.email):
            # Sign-ups closed since it was queued: canceled, so the person shows as not
            # invited and is invited again later, instead of a lost email shown as sent.
            invitation.revoked_at = timezone.now()
            invitation.set_token_hash("")
            invitation.save(update_fields=["revoked_at", "token_hash", "past_hashes"])
            record_event(
                "invite.revoked",
                target=invitation,
                channel=Channel.WORKER,
                metadata={"person_id": invitation.person_id, "reason": "signups_closed"},
            )
            return False
        invitation.set_token_hash(_hash(token))
        invitation.sent_at = timezone.now()
        invitation.send_count += 1
        invitation.save(update_fields=["token_hash", "past_hashes", "sent_at", "send_count"])
        link = settings.PORTAL_BASE_URL + reverse("invite_landing", args=[token])
        # The invitation (owner 2026-12-08, B084, D157 amended): the welcome
        # letter for an owner, the household letter for someone at a home, a
        # short invitation for anyone else; the reminder is short too. Each
        # with an "Activate your account" button and a "why you got this"
        # line (accounts.invite_email).
        from accounts import invite_email
        from core.email import signin_mail

        with system_access("invitation email: the invitee's record"):
            person = Person.objects.filter(pk=invitation.person_id).first()
            # The co-owner who asked for it (D-OWNER-SETUP), so it isn't taken for spam (#668).
            invited_by = (
                Person.objects.filter(user_id=invitation.invited_by_id)
                .values_list("display_name", flat=True)
                .first()
                if invitation.invited_by_id
                else ""
            )
        message = invite_email.message(
            person=person,
            to=invitation.email,
            link=link,
            expires_at=invitation.expires_at,
            reminder=reminder,
            invited_by=invited_by or "",
        )
        with signin_mail():  # EXP-005: a setup link, never to the tester who caused it
            message.send()
        record_event(
            "invite.sent",
            target=invitation,
            channel=Channel.WORKER,
            metadata={
                "person_id": invitation.person_id,
                "send_count": invitation.send_count,
                "reminder": reminder,
            },
        )
    return True


def _matches_record(invitation: Invitation) -> bool:
    with system_access("invitation address check"):
        person = (
            Person.objects.filter(pk=invitation.person_id)
            .only("email", "user_id", "merged_into_id")
            .first()
        )
    # A record merged into another never signs up (full review 1228 A1).
    if person is None or person.merged_into_id:
        return False
    if invitation.channel == InvitationChannel.PAPER:
        # A printed letter went to the postal address on the record; it is
        # good for a first sign-up only, while the feature is on.
        from core import features

        if person.user_id is not None or not features.enabled("paper_invitations"):
            return False
        # Good for the home it was made for only while they own it (#676 1b): a
        # sale planned for a later day, or two records merged, ends it as well.
        return invitation.letter_lot_id is None or _owns(person.pk, invitation.letter_lot_id)
    if invitation.channel == InvitationChannel.COOWNER:
        # D-OWNER-SETUP: typed by a co-owner because the record had no email;
        # good for a first sign-up while the record still has none (or this one).
        on_file = normalize_email_address(person.email or "")
        return person.user_id is None and on_file in ("", invitation.email)
    on_file = normalize_email_address(person.email or "")
    return bool(on_file) and invitation.email == on_file


def _owns(person_id: int, lot_id: int) -> bool:
    from community.models import Ownership

    with system_access("invitation: still an owner"):
        return Ownership.objects.active().filter(person_id=person_id, lot_id=lot_id).exists()


def matches_record(invitation: Invitation) -> bool:
    """Still addressed to the email on the person's record (not changed since)."""
    return _matches_record(invitation)


EMAIL_TAKEN = (
    "This email already signs in to another account. Add the owner's own email to their "
    "record, or send them a printed letter."
)


def email_taken(invitation: Invitation) -> bool:
    """A first sign-up whose address already signs in to someone else's account: it can
    never be accepted (D-SHARED-INBOX)."""
    with system_access("invitation: address in use"):
        person = invitation.person
        return person.user_id is None and User.objects.filter(email=invitation.email).exists()


def token_hash(token: str) -> str:
    return _hash(token)


def find_open_invitation(token: str) -> Invitation | None:
    if not token or len(token) > 100:
        return None
    with system_access("find_open_invitation"):
        rows = list(Invitation.objects.filter(token_hash=_hash(token)).pending())
    # A home's owners share one letter's code: one of them who has left the deed must not
    # stop it for the owner who stays (#676 1b).
    return next((inv for inv in rows if _matches_record(inv)), rows[0] if rows else None)


def mark_opened(invitation: Invitation, request=None) -> None:
    """The roll-out's "Opened": the first time the link (or the letter's
    code) is used in a browser. Ids only in the audit."""
    with transaction.atomic(), system_access("invitation opened"):
        updated = Invitation.objects.filter(pk=invitation.pk, opened_at__isnull=True).update(
            opened_at=timezone.now()
        )
        if updated:
            record_event(
                "invite.opened",
                request=request,
                target=invitation,
                metadata={"person_id": invitation.person_id, "channel": invitation.channel},
            )


def accept_invitation(
    invitation: Invitation,
    *,
    password: str | None = None,
    request=None,
    email: str = "",
    token_hash: str | None = None,
) -> User:
    """``email``: only for a printed letter, the address the owner confirmed
    with an emailed code during sign-up (never a second factor).

    ``password`` is optional (passwordless sign-up, owner 2026-12-19, D-OWNER-SETUP):
    without one the login gets no usable password and signs in with a
    passkey alone, or an emailed sign-in code followed by an authenticator app or
    (homeowners, D164) a text code. The emailed link or code is never the
    second check: the guided setup still requires a passkey, app or phone.

    ``token_hash``: the hash of the link or code that started this sign-up;
    it is checked again on the locked row, so a code resent or used by
    another owner of the home in the meantime is refused."""
    with transaction.atomic(), system_access("accept_invitation"):
        if token_hash:
            # One letter per home (D-OWNER-SETUP): every owner's row on the
            # code is locked in one order (by id) before this one, so two
            # owners accepting at once never wait on each other in a cycle.
            list(
                Invitation.objects.select_for_update()
                .filter(token_hash=token_hash)
                .order_by("pk")
                .values_list("pk", flat=True)
            )
        invitation = Invitation.objects.select_for_update().get(pk=invitation.pk)
        if invitation.status != "pending" or not _matches_record(invitation):
            raise InvitationError("This invitation is no longer valid.")
        if token_hash is not None and not hmac.compare_digest(
            invitation.token_hash or "", token_hash
        ):
            raise InvitationError("This invitation is no longer valid.")
        person = Person.objects.select_for_update().get(pk=invitation.person_id)
        # Checked again on the locked row (CodeRabbit sweep): a board email
        # correction committed between the first check and this lock must
        # still refuse the invitation.
        if not _matches_record(invitation):
            raise InvitationError("This invitation is no longer valid.")
        setup_again = person.user_id is not None
        paper = invitation.channel == InvitationChannel.PAPER
        coowner = invitation.channel == InvitationChannel.COOWNER
        record_email = normalize_email_address(person.email or "")
        if coowner:
            # The emailed link proved the mailbox the co-owner typed.
            if setup_again or email or User.objects.filter(email=invitation.email).exists():
                raise InvitationError("This invitation is no longer valid.")
            # Checked again at acceptance (release 0.142 stand-in SIR-006): the
            # inviter still shares a home with them, and they have gained no
            # seat, office, role or other home since the link was sent.
            from accounts import home_signup

            inviter = (
                Person.objects.filter(user_id=invitation.invited_by_id).first()
                if invitation.invited_by_id
                else None
            )
            shared = home_signup._owner_lot_ids(inviter.pk) if inviter else set()
            if not shared & home_signup._owner_lot_ids(
                person.pk
            ) or home_signup.holds_more_than_the_home(person.pk, shared):
                raise InvitationError("This invitation is no longer valid.")
            community.set_email_from_signup(person, invitation.email, request=request)
        elif paper:
            from accounts import home_signup

            email = normalize_email_address(email or "")
            if setup_again or not email:
                raise InvitationError("This invitation is no longer valid.")
            # A shared home letter never signs up a seat, office or role holder
            # (release 0.142 review EXP-001, stand-in SIR-006), checked here too.
            if home_signup.shared_with_a_role(invitation):
                raise InvitationError("This invitation is no longer valid.")
            if User.objects.filter(email=email).exists():
                raise InvitationError("That email address already belongs to a login.")
            invitation.email = email
            community.set_email_from_signup(person, email, request=request)
        elif email:
            raise InvitationError("This invitation is no longer valid.")
        if setup_again:
            # D59: a new setup link for a login that never finished setting
            # up. Checked again here: the login may have enrolled, or been
            # through a reset, since the link was sent.
            if setup_again_refusal(person):
                raise InvitationError("This invitation is no longer valid.")
            user = User.objects.select_for_update().get(pk=person.user_id)
            if password is not None:
                validate_password(password, user)
                user.set_password(password)
            else:
                # Passwordless this time: a password set during an earlier,
                # unfinished acceptance must not stay usable (catch-up #295
                # BUG-003).
                user.set_unusable_password()
            # Any other half-finished session of this login ends now.
            user.session_generation += 1
            user.save(update_fields=["password", "session_generation"])
        else:
            if User.objects.filter(email=invitation.email).exists():
                raise InvitationError("That email address already belongs to a login.")
            user = User(email=invitation.email)
            if password is None:
                user.set_unusable_password()
            else:
                validate_password(password, user)
                user.set_password(password)
            user.save()
            EmailAddress.objects.create(user=user, email=user.email, verified=True, primary=True)
            community.link_login(person, user, actor=SYSTEM, request=request)
        # One letter per home (D-OWNER-SETUP): the others on it close now.
        from accounts import home_signup

        home_signup.close_letter_siblings(invitation, request=request)
        invitation.accepted_at = timezone.now()
        invitation.accepted_user = user
        invitation.set_token_hash("")
        invitation.save(
            update_fields=["accepted_at", "accepted_user", "token_hash", "past_hashes", "email"]
        )
        record_event(
            "invite.accepted",
            actor=user,
            request=request,
            target=invitation,
            metadata={
                "person_id": invitation.person_id,
                "setup_again": setup_again,
                "channel": invitation.channel,
                "password": password is not None,
                # Who printed the letter, for a sign-up from a printed letter (BUG-004).
                **({"printed_by": invitation.created_by_id} if paper else {}),
            },
        )
        if paper:
            _tell_board_paper_signup(invitation)
        if coowner:
            _tell_board_coowner_signup(invitation)
        if not (paper or coowner or setup_again):
            _tell_board_first_email_signup(invitation)
        if not setup_again:
            # "Your account was activated", with "This wasn't me" (D-OWNER-SETUP);
            # also to an older address on the record that this sign-up replaced.
            # The login's own copy is a queued, retried job (ids only); the copy
            # to the replaced address is sent once, at commit.
            new_user, old = user, (record_email if record_email != user.email else "")
            home_signup.queue_set_up_notice(new_user)
            if old:
                transaction.on_commit(
                    lambda: home_signup.send_set_up_notice(new_user, to=[old], quiet=True)
                )
    return user


def _tell_board_coowner_signup(invitation: Invitation) -> None:
    """A login made from a co-owner's invitation to an address the co-owner
    typed (D-OWNER-SETUP): the board is told, as for a printed letter."""
    from django.urls import reverse

    from core.delayed import tell_board

    tell_board(
        "A login was set up from a co-owner's invitation",
        "An owner set up their login from an invitation their co-owner sent to an email "
        "address the co-owner typed (the board had none on record). It is now the email on "
        "their record. Please check with the owner that it was them; if it wasn't, end the "
        "login on the person's page.",
        reverse("person_detail", args=[invitation.person_id]),
    )


# How long after a board member records an owner's first email its sign-up is told
# to the whole board (issue #676 point 2).
FIRST_EMAIL_WINDOW = timedelta(days=30)


def _first_email_set_by(person_id: int):
    """When a board member recorded an email in the last 30 days for someone who had
    none: the login of whoever recorded the one on record now, else None. An email that
    replaced an owner's own isn't meant: the older address is told of the sign-up. Nor is
    one from the register import or a merge of two records: by design (D-LETTER-TENANT)."""
    from audit.models import AuditEvent

    events = list(
        AuditEvent.objects.filter(
            action="person.email_set_by_board",
            target_type=Person._meta.label_lower,
            target_id=str(person_id),
            occurred_at__gte=timezone.now() - FIRST_EMAIL_WINDOW,
            actor__isnull=False,
        )
        .select_related("actor")
        .order_by("-occurred_at", "-pk")
    )
    first = any(not e.metadata.get("replaced", True) for e in events)
    return events[0].actor if first else None


def _tell_board_first_email_signup(invitation: Invitation) -> None:
    """One board member gave a paper-only owner their first email and the login was
    made there: nobody at an older address can object, so the whole board hears of it
    and who recorded the email (issue #676 point 2). No step for the owner."""
    from django.urls import reverse

    from core.delayed import tell_board
    from core.people import display_name

    setter = _first_email_set_by(invitation.person_id)
    if setter is None:
        return
    with system_access("invitation: who recorded the email"):
        name = display_name(setter)
    tell_board(
        "A login was set up at an email address the board recorded",
        "An owner who had no email on record set up their login at an email address "
        f"{name} recorded in the last 30 days. Please check with the owner that it was "
        "them; if it wasn't, end the login on the person's page.",
        reverse("person_detail", args=[invitation.person_id]),
    )


def _tell_board_paper_signup(invitation: Invitation) -> None:
    """A login made from a printed letter chose its own email address, so
    the whole board is told at once (BUG-004, 0.55.0 full check): one board
    member prints the letters, and anyone holding a letter could sign up as
    that owner. No name or address in the email: a link to the person."""
    from django.urls import reverse

    from core.delayed import tell_board

    when = invitation.created_at.strftime("%b %-d, %Y") if invitation.created_at else ""
    tell_board(
        "A login was set up from a printed invitation letter",
        "An owner set up their login from a printed invitation letter"
        + (f" printed on {when}" if when else "")
        + ". The email address was chosen at sign-up, not taken from the owner's record. "
        "Please check with the owner that it was them; if it wasn't, end the login on the "
        "person's page.",
        reverse("person_detail", args=[invitation.person_id]),
    )


def issue_invitation_link(invitation: Invitation) -> str:
    """CLI only (bootstrap): mint a token and return the link instead of emailing it.

    For the very first account, before email is configured. The operator
    running the command is the person being invited.
    """
    token = secrets.token_urlsafe(32)
    with transaction.atomic(), system_access("issue_invitation_link"):
        invitation = Invitation.objects.select_for_update().get(pk=invitation.pk)
        if invitation.status not in ("queued", "pending"):
            raise InvitationError("This invitation is closed.")
        if invitation.channel != InvitationChannel.EMAIL:
            raise InvitationError("This invitation is a printed letter.")
        invitation.set_token_hash(_hash(token))
        invitation.sent_at = timezone.now()
        invitation.send_count += 1
        invitation.save(update_fields=["token_hash", "past_hashes", "sent_at", "send_count"])
        record_event(
            "invite.link_issued",
            target=invitation,
            channel=Channel.CLI,
            metadata={"person_id": invitation.person_id},
        )
    return settings.PORTAL_BASE_URL + reverse("invite_landing", args=[token])


# --- Bulk onboarding (Milestone 4) ---------------------------------------------------


def onboarding_rows(person_id: int | None = None) -> list[dict]:
    """Every current owner (or the one asked for) with their sign-up status. Board only
    (the view checks invite.send). Invitations still go only to the email on record."""
    from community.models import Ownership

    now = timezone.now()
    with system_access("onboarding status"):
        owners = (
            Ownership.objects.active()
            .select_related("person", "lot")
            .order_by("lot__number", "person__display_name")
        )
        invitations = Invitation.objects.order_by("created_at")
        if person_id is not None:
            owners = owners.filter(person_id=person_id)
            invitations = invitations.filter(person_id=person_id)
        latest = {}
        for inv in invitations:
            latest[inv.person_id] = inv
        from allauth.mfa.models import Authenticator

        enrolled = set(
            Authenticator.objects.filter(
                type__in=[Authenticator.Type.TOTP, Authenticator.Type.WEBAUTHN]
            ).values_list("user_id", flat=True)
        )
        owners = list(owners)
        from accounts import phone_signin

        # D164: working codes by phone are a homeowner-side login's way in.
        enrolled |= phone_signin.working_user_ids(
            o.person.user_id for o in owners if o.person.user_id not in enrolled
        )
        rows, seen = [], set()
        for o in owners:
            person = o.person
            if person.pk in seen:
                continue
            seen.add(person.pk)
            inv = latest.get(person.pk)
            if person.user_id and person.user_id not in enrolled:
                # D59: signed in once but never added a passkey or app, so
                # they cannot get back in. Not "signed up".
                status = "no_authenticator"
            elif person.user_id:
                status = "signed_up"
            elif not person.email:
                status = "no_email"
            elif inv is None or inv.revoked_at:
                status = "not_invited"
            elif inv.accepted_at:
                status = "signed_up"
            elif inv.expires_at <= now:
                status = "expired"
            else:
                status = "invited"
            rows.append({"person": person, "lot": o.lot, "status": status, "invitation": inv})
    return rows


ONBOARDING_LABELS = {
    "signed_up": "Signed up",
    "no_authenticator": "Signed in, no passkey or app yet",
    "invited": "Invitation sent",
    "expired": "Invitation expired",
    "not_invited": "Not invited yet",
    "no_email": "No email on record",
}


def invite_everyone(*, actor, request=None) -> int:
    """Invite every owner with an email who has no login and no live invitation
    (expired ones get a fresh one, and so does an owner whose printed letter was never
    mailed): those the page counts."""
    require(actor, "invite.send")
    from accounts import rollout

    people = [e["person"] for e in rollout.overview().owners if e["can_email"]]
    return rollout.send_capped(people, actor=actor, request=request, reminder=False).sent


def remind_pending(*, actor, older_than_days: int = 3, request=None) -> int:
    """Re-send open invitations nobody has used for a few days (new link)."""
    require(actor, "invite.resend")
    from accounts import rollout

    invitations = [inv for inv in reminder_due(older_than_days) if inv.channel == "email"]
    return rollout.send_capped(invitations, actor=actor, request=request, reminder=True).sent


def reminder_due(older_than_days: int = 3, rows=None) -> list:
    """Open invitations a reminder would go to (the count is shown in the
    confirmation before sending)."""
    cutoff = timezone.now() - timedelta(days=older_than_days)
    return [
        row["invitation"]
        for row in (onboarding_rows() if rows is None else rows)
        if row["status"] == "invited"
        and (row["invitation"].sent_at or row["invitation"].created_at) <= cutoff
    ]


def email_request_row(person_id: int | None) -> dict | None:
    """The onboarding row of a current owner still with no email and no
    login (the letter asking for an email goes only to them), or None."""
    if not person_id:
        return None
    return next((r for r in onboarding_rows(person_id) if r["status"] == "no_email"), None)


EMAIL_REQUEST_REMAIL_DAYS = 30


def mail_email_requests(*, actor, request=None) -> dict:
    """Send the letter asking for an email address to every current owner
    without one, by First-Class mail (owner 2026-12-12: every generated
    letter can go through the print-and-mail service): one Paper mail letter
    each (``comms.document_send``, kind ``email_request``), sent at once
    through the chosen service when it is ready, otherwise waiting in Paper
    mail to print. Board (``invite.send``) with ``mail.print``. Counts."""
    from comms import document_send
    from core.policy import require

    require(actor, "invite.send")
    require(actor, "mail.print")
    rows = [r for r in onboarding_rows() if r["status"] == "no_email"]
    if not rows:
        raise InvitationError("Every owner has an email on record.")
    out = {"sent": 0, "waiting": 0, "failed": 0, "test": 0, "skipped": 0, "recent": 0}
    out["mailings"] = []
    # Never a second paid letter to the same owner within a month of the last
    # one (0.101.0 review BUG-003); a letter closed as not sent does not count.
    since = timezone.now() - timedelta(days=EMAIL_REQUEST_REMAIL_DAYS)
    for row in rows:
        if document_send.mailed_since("email_request", row["person"].pk, since):
            out["recent"] += 1
            continue
        try:
            result = document_send.send(
                "email_request",
                str(row["person"].pk),
                channel=document_send.MAIL,
                mail_class=document_send.FIRST_CLASS,
                actor=actor,
                request=request,
                prepared=True,
            )
        except document_send.SendError:
            out["skipped"] += 1
            continue
        out["mailings"].append(result["mailing_id"])
        post = result["post"]
        if post in ("service", "service_queued", "service_sending"):
            out["sent"] += 1
        elif post == "service_test":
            out["test"] += 1
        elif post == "service_failed":
            out["failed"] += 1
        else:
            out["waiting"] += 1
    return out


def email_request_letters_pdf(rows) -> bytes:
    """One printable letter per owner with no email on record, asking them to
    give the board an address, in the house style (0.58.0). No codes or
    links: invitations only ever go to an email on the person's record."""
    from django.utils import timezone

    from community.services import postal_address
    from core import pdf

    paras = []
    for i, row in enumerate(rows):
        if i:
            paras.append(("pagebreak", ""))
        person = row["person"]
        address, _source = postal_address(person, row["lot"])
        lines = [x for x in (address or "").splitlines() if x.strip()]
        paras += [
            *pdf.letter_opening(
                recipient=[pdf.plain(person.display_name), *[pdf.plain(x) for x in lines]],
                date=timezone.localdate(),
                subject=f"{settings.SITE_NAME}: the owners' portal",
                salutation=f"Dear {pdf.plain(person.display_name)},",
            ),
            ("para", f"To the owner of {pdf.plain(row['lot'].label)}"),
            *pdf.paragraphs(
                [
                    f"The association now has a secure online portal at {pdf.portal_address()}, "
                    "where owners see their "
                    "account, documents, notices and meetings, and apply for architectural "
                    "approval.",
                    "We don't have an email address for you. To join, please send the board an "
                    "email address you would like to use (write it below and return this page, "
                    "or tell a board member). We will then email you a personal invitation.",
                ]
            ),
            ("gap", ""),
            ("normal", "Email address: ______________________________________________"),
            ("gap", ""),
            ("normal", "Name: _____________________________  Date: ______________"),
            ("gap", ""),
            *pdf.letter_closing(),
            ("gap", ""),
            ("small", "Your address is used only for association business."),
            # They have no email on record, so no account: the box says to write.
            *pdf.prefer_email_box("email_request", audience=pdf.PE_NO_ACCOUNT),
        ]
    return pdf.render(
        paras or [("normal", "Everyone has an email on record.")], title="Portal letters"
    )


def notify_contact_change(user, what: str, *, also_emails=()) -> bool:
    """D164: a notice to a person who uses sign-in codes by phone that
    their contact or payment details changed (``what``: email,
    contact_phone, payment). Nothing for anyone else. For other apps.
    ``also_emails``: an address as it was before the change (EXP-003)."""
    from accounts.phone_signin import notify_change

    return notify_change(user, what, also_emails=also_emails)


def email_change_needs_fresh(request, user_id) -> bool:
    """EXP-003: a login that uses phone codes changes its own emails only
    after a fresh check (a new code to the current number, or the passkey or
    app). For other apps."""
    from accounts.phone_signin import needs_fresh_for_email

    return needs_fresh_for_email(request, user_id)


def fresh_check_url(request, next_url: str) -> str:
    from accounts.phone_signin import reconfirm_url

    return reconfirm_url(request, next_url)


def signin_phone_number(user) -> str:
    """The number this login's sign-in codes go to now (D164), "" if none.
    For other apps' change notices; never logged."""
    from accounts.phone_signin import method_of

    with system_access("sign-in phone number"):
        row = method_of(user) if user is not None else None
    return row.usable_number() if row is not None else ""


def set_explain_finance_terms(user, on: bool) -> None:
    """ "Explain finance words" on or off for this login (owner 2026-12-02,
    D-TERMS): a display choice of the person's own, on every device. Not
    audited, like the Homeowner / Board Mode switch (D116): it changes what is
    drawn, never what anyone may do."""
    if user is None or not user.is_authenticated:
        raise PermissionError("Sign in first.")
    User.objects.filter(pk=user.pk).update(explain_finance_terms=bool(on))
    user.explain_finance_terms = bool(on)


def set_units(user, temp_unit: str, wind_unit: str) -> None:
    """The weather's units for this login (D-WEATHER-WIDGET): temperature (``f``/``c``) and wind
    (``mph``/``kmh``), independent of each other. A display choice of the person's own, on every
    device; not audited, like Appearance (D182)."""
    if user is None or not user.is_authenticated:
        raise PermissionError("Sign in first.")
    if temp_unit not in ("f", "c") or wind_unit not in ("mph", "kmh"):
        raise ValueError("Choose one of the units shown.")
    User.objects.filter(pk=user.pk).update(temp_unit=temp_unit, wind_unit=wind_unit)
    user.temp_unit, user.wind_unit = temp_unit, wind_unit


def set_inbox_sort(user, sort: str) -> None:
    """The Inbox's sort this login chose last (D-INBOX-SORT), on every device. A display choice
    of the person's own; not audited, like Appearance (D182)."""
    if user is None or not user.is_authenticated:
        raise PermissionError("Sign in first.")
    if sort not in ("oldest", "newest", "due"):
        raise ValueError("Choose one of the orders shown.")
    User.objects.filter(pk=user.pk).update(inbox_sort=sort)
    user.inbox_sort = sort
