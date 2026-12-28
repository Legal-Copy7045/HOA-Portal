"""A new setup link from Can't sign in? (decision D62, amended 2026-12-25).

Someone whose setup link expired, or who never finished setting up, types
their email on a sign-in step. The page answers every address the same way
and does the same work for each (one lookup, one queued job carrying only a
login id, 0 when unknown). The worker decides, and only for a login that may
be sent a new setup link (D59, ``accounts.services.setup_again_refusal``:
never anyone who ever had a passkey, app or phone codes, a reset or a recovery):

* **A homeowner-side login gets the link by email at once** (owner 2026-12-25,
  "Yes, by email"), at the address it confirmed, which must still be the one on
  the record; at most ``SELF_SENDS_PER_DAY`` a day and ``SELF_SENDS_PER_MONTH``
  in 30 days. Audited ``auth.setup_link_self_sent`` (ids only). No weaker than
  the invitation, which that mailbox already opened, and good only while
  nothing is set up.
* **Anyone with a seat, office or staff role** (now or in the last 30 days), or
  past those limits, asks the board as before.

For those, an audit event
``auth.setup_link_requested`` is recorded (ids only). The board's My items
reads those events: "<person> asked for a new setup link", until a new link
is sent, the login no longer qualifies, or ``OPEN_DAYS`` pass.
"""

from __future__ import annotations

import datetime

from django.db import transaction
from django.utils import timezone

from accounts.models import Invitation, User
from audit.models import AuditEvent
from audit.services import record_event
from core.locks import lock
from core.scoping import system_access

ACTION = "auth.setup_link_requested"
# A request nobody acted on leaves My items after this many days.
OPEN_DAYS = 14
SELF_SENT = "auth.setup_link_self_sent"
SELF_SENDS_PER_DAY = 3
SELF_SENDS_PER_MONTH = 6


def _cutoff() -> datetime.datetime:
    return timezone.now() - datetime.timedelta(days=OPEN_DAYS)


def _open_since(person) -> datetime.datetime | None:
    """When this person's newest unanswered request was made, or None."""
    event = (
        AuditEvent.objects.filter(
            action=ACTION, metadata__person_id=person.pk, occurred_at__gte=_cutoff()
        )
        .order_by("-occurred_at")
        .first()
    )
    if event is None:
        return None
    with system_access("setup link requests"):
        answered = Invitation.objects.filter(
            person=person, created_at__gte=event.occurred_at
        ).exists()
    return None if answered else event.occurred_at


def _self_sends_left(user) -> bool:
    now = timezone.now()
    sent = AuditEvent.objects.filter(action=SELF_SENT, metadata__user_id=user.pk)
    return (
        sent.filter(occurred_at__gte=now - datetime.timedelta(days=1)).count() < SELF_SENDS_PER_DAY
        and sent.filter(occurred_at__gte=now - datetime.timedelta(days=30)).count()
        < SELF_SENDS_PER_MONTH
    )


def _send_to_self(user, person) -> bool:
    """Email this login its own new setup link. False when the board has to."""
    from allauth.account.models import EmailAddress

    from accounts import phone_signin
    from accounts.services import InvitationError, create_invitation
    from core.policy import SYSTEM

    if phone_signin.elevated(user):
        return False
    with transaction.atomic():
        # One request at a time per login, so the limits hold. Not the login's row: an
        # acceptance takes the invitation first and the login after it.
        lock("accounts_setup_self_send", user.pk)
        confirmed = EmailAddress.objects.filter(
            user=user, email__iexact=user.email, verified=True
        ).exists()
        if not confirmed or not _self_sends_left(user):
            return False
        try:
            # Checks again that nothing was ever set up (setup_again_refusal), and that
            # the address on the record is the login's own.
            create_invitation(person=person, actor=SYSTEM, by_worker=True)
        except InvitationError:
            return False
        record_event(
            SELF_SENT, target=person, metadata={"person_id": person.pk, "user_id": user.pk}
        )
    return True


def record_request(user_id: int) -> str:
    """The worker's half. Returns what happened (for tests and the job log
    only; never shown to the person who asked)."""
    from accounts.services import setup_again_refusal
    from community.models import Person

    if not user_id:
        return "unknown"
    with system_access("setup link request"):
        user = User.objects.filter(pk=user_id).first()
        person = Person.objects.filter(user_id=user_id).first() if user else None
    if person is None:
        return "unknown"
    if setup_again_refusal(person):
        return "not_eligible"
    if _send_to_self(user, person):
        return "sent"
    if _open_since(person) is not None:
        return "already_open"
    record_event(
        ACTION,
        target=person,
        metadata={"person_id": person.pk, "user_id": user.pk},
    )
    return "recorded"


def open_requests() -> list[tuple]:
    """(person, asked_at) for every request still waiting for the board, newest
    first. Board only: the caller checks ``invite.send``."""
    from accounts.services import setup_again_refusal
    from community.models import Person

    person_ids = []
    for pid in (
        AuditEvent.objects.filter(action=ACTION, occurred_at__gte=_cutoff())
        .order_by("-occurred_at")
        .values_list("metadata__person_id", flat=True)
    ):
        if isinstance(pid, int) and pid not in person_ids:
            person_ids.append(pid)
    if not person_ids:
        return []
    with system_access("setup link requests"):
        people = {p.pk: p for p in Person.objects.filter(pk__in=person_ids)}
    out = []
    for pid in person_ids:
        person = people.get(pid)
        if person is None or setup_again_refusal(person):
            continue
        asked = _open_since(person)
        if asked is not None:
            out.append((person, asked))
    return out
