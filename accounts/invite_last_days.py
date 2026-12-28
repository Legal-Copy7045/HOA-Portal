"""One reminder before an emailed invitation runs out (#655, D-PRACTICE-YEAR).

An invitation's link lasts ``settings.INVITE_TTL_HOURS`` (7 days), and the board first
hears of owners who haven't signed up after 14, when every link is dead. In a link's last
two days the portal emails the invitee once, by itself, the roll-out's gentle reminder
with a fresh link. It invites nobody: the board chose who is invited, and the address is
the one on the record.

Never to somebody who has a login (they email themselves a link), to a bouncing address,
for a printed letter, or twice for one invitation. The daily cap
(``invitations.daily_cap``) counts these emails with the board's own.
"""

from __future__ import annotations

import datetime

from django.conf import settings
from django.db.models import Q
from django.utils import timezone

from accounts.models import Invitation, InvitationChannel
from core.scoping import system_access

LAST_DAYS = datetime.timedelta(days=2)
# Whoever first opened the link lately may be signing up: a new link would end the one in
# use. Later openings are not recorded; the new link is in their mailbox at once.
JUST_OPENED = datetime.timedelta(days=1)


def due(now=None) -> list[Invitation]:
    """The open emailed invitations in their last days, soonest to run out first."""
    now = now or timezone.now()
    ahead = min(LAST_DAYS, datetime.timedelta(hours=settings.INVITE_TTL_HOURS) / 2)
    with system_access("invitations about to run out"):
        found = list(
            Invitation.objects.pending()
            .filter(
                channel=InvitationChannel.EMAIL,
                expires_at__gt=now,
                expires_at__lte=now + ahead,
                sent_at__isnull=False,
                reminded_at__isnull=True,
                person__user__isnull=True,
            )
            .filter(Q(opened_at__isnull=True) | Q(opened_at__lte=now - JUST_OPENED))
            .select_related("person")
            .order_by("expires_at", "id")
        )
        return _still_theirs(found)


def _still_theirs(found) -> list[Invitation]:
    """Those a new link may go to today: not after a sale, to a bouncing address,
    to one another account signs in with, or while the message hold would drop it."""
    from accounts import services
    from comms import bounces

    left = _left_every_home([inv.person_id for inv in found])
    return [
        inv
        for inv in found
        if inv.person_id not in left
        and _passes_the_hold(inv)
        and not services.email_taken(inv)  # another account uses it now (#822)
        and inv.email.lower() not in {b["address"].lower() for b in bounces.bouncing(inv.person)}
    ]


def _left_every_home(person_ids) -> set[int]:
    """Those who were on record for a home and no longer are for any (a sale). Whoever the
    board invited without a home stays, and a buyer whose closing day is still to come."""
    from community.models import AccountContact, Ownership

    been: set[int] = set()
    now: set[int] = set()
    for model in (Ownership, AccountContact):
        been |= set(
            model.objects.filter(person_id__in=person_ids).values_list("person_id", flat=True)
        )
        now |= set(
            model.objects.filter(person_id__in=person_ids)
            .filter(Q(end_date__isnull=True) | Q(end_date__gt=timezone.localdate()))
            .values_list("person_id", flat=True)
        )
    return been - now


def _passes_the_hold(invitation) -> bool:
    """The pre-launch message hold drops emails to anyone it doesn't let through: a new
    link would end the working one and never arrive."""
    from comms import mailhold

    return not mailhold.invitation_held(invitation.email)


def _never_went(now) -> list[Invitation]:
    """Reminders whose email failed (the mail service was down): the old link has ended
    and no new one went out."""
    with system_access("invitation reminders that never went"):
        return _still_theirs(
            list(
                Invitation.objects.pending()
                .filter(
                    channel=InvitationChannel.EMAIL,
                    expires_at__gt=now,
                    token_hash="",  # nosec B106 - no link sent yet, not a secret
                    reminded_at__lt=now - datetime.timedelta(hours=1),
                    person__user__isnull=True,
                )
                .select_related("person")
            )
        )


def send(now=None) -> int:
    """Email the reminders that are due; how many went. One over the daily cap has the
    next day's run too, and one whose email failed is sent again the next day."""
    from accounts import rollout, services
    from core.policy import SYSTEM

    now = now or timezone.now()
    for invitation in _never_went(now)[: rollout.remaining_today(now)]:
        services.enqueue_reminder(invitation)
    items = due(now)
    if not items:
        return 0
    return rollout.send_capped(items, actor=SYSTEM, reminder=True).sent
