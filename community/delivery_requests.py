"""The board records an owner's request for email, or for mail again
(D-NOLOGIN, owner 2026-12-17).

The owner's words: "Statements mailed because a home owes money stay free,
and notices, letters and newsletters ... should only be sent by mail if the
HO hasn't opted for email. The drive is to send as little as possible
through the postal service"; "owners need to exist in the portal, whether
they choose to create a login is their choice"; "the board should be able
to elect to move them to email if they ask the board, but don't want an
account."

So an owner on the deed without a login can ask the board (in writing, by
email, by phone, in person or at a meeting) for notices, statements and
letters by email at the email on record, and later for mail again. Email
notice needs the owner's consent (68 Pa.C.S. § 5308(c); D44), so the board
records the request (``DeliveryRequest``: when and how they asked, a note),
and the outcome (``DeliveryRequestDecision``), both append-only.

* Board only (``person.manage``), never one's own record or household
  (D65); never someone with a login (their choice is theirs, on My
  profile); a fresh passkey or app check, as every staff change to someone
  else's contact details (0.59.0).
* Who approves follows the Approval rules row ``community.delivery_request``
  (D181): by default one board member at Medium and Low (completed at once,
  audited by name and emailed to the board), a board member who did not
  record it at High; setup mode and the sole board member as other rows.
  A request waiting for a second board member is in My items.
* Applying it sets the person's one delivery choice
  (``ContactProfile.electronic_notice_consent`` with the time and wording
  version), exactly as their own answer on My profile would, and emails a
  confirmation to the email on record. Audit carries ids and the choice,
  never the address.
"""

from __future__ import annotations

import datetime

from django.conf import settings
from django.db import transaction
from django.urls import reverse
from django.utils import timezone

from audit.services import record_event
from community.models import (
    DeliveryChoice,
    DeliveryOutcome,
    DeliveryRequest,
    DeliveryRequestDecision,
    Ownership,
    Person,
)
from community.services import CommunityError
from core import conflicts, policy
from core.locks import lock
from core.scoping import system_access

RULE = "community.delivery_request"  # its approval rule (D181, core.approval_rules)
PERMISSION = "person.manage"


class DeliveryError(CommunityError):
    """A refusal with a message safe to show."""


def _is_owner(person) -> bool:
    with system_access("delivery request: owner on the deed"):
        return Ownership.objects.active().filter(person_id=person.pk).exists()


def _waiting(person) -> DeliveryRequest | None:
    with system_access("delivery request: waiting"):
        return (
            DeliveryRequest.objects.filter(person_id=person.pk, decision__isnull=True)
            .order_by("-recorded_at", "-id")
            .first()
        )


def refusal(actor, person) -> str:
    """Why the board cannot record a request for ``person`` ("" when it can)."""
    if person.user_id:
        return (
            "They have a login: they choose email or mail themselves on My profile "
            "(Notices, statements and letters)."
        )
    if person.merged_into_id:
        return "This record is merged into another; use the kept record."
    if conflicts.own_matter(actor, person) or conflicts.shares_a_home(actor, person):
        return "This person shares a home with you: another board member records their request."
    if not _is_owner(person):
        return "Only an owner on the deed can ask for notices by email here."
    return ""


def _refuse_own(actor, person, request):
    if actor is not policy.SYSTEM and (
        conflicts.own_matter(actor, person) or conflicts.shares_a_home(actor, person)
    ):
        conflicts.audit_refusal(
            actor, person, area="person", action="delivery_request", request=request
        )
        raise DeliveryError(
            "This person shares a home with you: another board member records their request."
        )


def _fresh(actor, request):
    """The rule's fresh check, for everybody (off at Medium and Low since
    D-SIMPLER: the owner is emailed a confirmation and can change it back)."""
    from community import services
    from core import approval_rules

    if actor is not policy.SYSTEM:
        # The page sends the person to the check for this error.
        approval_rules.require_fresh(RULE, request, error=services.StaffFreshCheckNeeded)


def record(
    person: Person,
    *,
    choice: str,
    asked_on: datetime.date,
    how: str,
    note: str,
    actor,
    request=None,
) -> DeliveryRequest:
    """Record the owner's request. Applied at once when the approval rule
    lets this board member complete it alone; otherwise it waits in My items
    for another board member."""
    from core import approval_rules

    policy.require(actor, PERMISSION)
    _refuse_own(actor, person, request)
    why = refusal(actor, person)
    if why:
        raise DeliveryError(why)
    if choice not in DeliveryChoice.values:
        raise DeliveryError("Choose email or mail.")
    note = (note or "").strip()[:500]
    if len(note) < 3:
        raise DeliveryError(
            "Say how you know they asked (for example: their signed form, filed in Documents)."
        )
    if asked_on > timezone.localdate():
        raise DeliveryError("The date they asked can't be in the future.")
    email = (person.email or "").strip().lower()
    if choice == DeliveryChoice.EMAIL and not email:
        raise DeliveryError("Save their email under Email on record first.")
    _fresh(actor, request)
    with transaction.atomic(), system_access("delivery request: record"):
        lock(Person, person.pk)
        # Aikido PR 224: check again on the record as it is now, under the
        # lock (a login linked meanwhile, a merge, a new address).
        person = Person.objects.select_related("user").get(pk=person.pk)
        why = refusal(actor, person)
        if why:
            raise DeliveryError(why)
        if choice == DeliveryChoice.EMAIL and (person.email or "").strip().lower() != email:
            raise DeliveryError("The email on record just changed: check it and record again.")
        if _waiting(person) is not None:
            raise DeliveryError(
                "A request for this person is already waiting: approve or refuse it first."
            )
        req = DeliveryRequest.objects.create(
            person=person,
            choice=choice,
            email=email if choice == DeliveryChoice.EMAIL else "",
            asked_on=asked_on,
            how=how,
            note=note,
            recorded_by=actor,
        )
        record_event(
            "person.delivery_request_recorded",
            actor=actor,
            request=request,
            target=req,
            metadata={"person_id": person.pk, "request_id": req.pk, "choice": choice},
        )
        conflicts.record_own_step(
            actor,
            person,
            area="person",
            action="delivery_request",
            request=request,
            household=True,
        )
        alone = approval_rules.alone(RULE, actor, request, started_at=req.recorded_at)
        if alone and choice == DeliveryChoice.EMAIL and _set_the_email_lately(actor, person):
            # Release review BUG-001: whoever just put this address on record
            # never also moves the owner to email there alone.
            alone = ""
        if alone:
            approval_rules.record_alone(RULE, actor, request, PERMISSION, req, basis=alone)
            _apply(req, actor=actor, request=request, alone=alone)
    return req


SET_EMAIL_WINDOW = datetime.timedelta(days=30)


def _set_the_email_lately(actor, person) -> bool:
    """Whether ``actor`` set this person's email on record in the last 30
    days (its audit event ``person.email_set_by_board`` is the record)."""
    from audit.models import AuditEvent

    return AuditEvent.objects.filter(
        action="person.email_set_by_board",
        actor_id=getattr(actor, "pk", None),
        target_type=Person._meta.label_lower,
        target_id=str(person.pk),
        occurred_at__gte=timezone.now() - SET_EMAIL_WINDOW,
    ).exists()


def approve(req: DeliveryRequest, *, actor, request=None) -> DeliveryRequestDecision:
    """Another board member applies it (or the one who recorded it, when the
    rule or a fallback lets them)."""
    from core import approval_rules

    policy.require(actor, PERMISSION)
    person = _person(req)
    _refuse_own(actor, person, request)
    alone = ""
    if req.recorded_by_id == actor.pk:
        alone = approval_rules.alone(RULE, actor, request, started_at=req.recorded_at)
        if req.choice == DeliveryChoice.EMAIL and _set_the_email_lately(actor, person):
            # No check helps here, so none is offered.
            raise DeliveryError("You recorded this request; a different board member approves it.")
        if not alone:
            raise DeliveryError(
                approval_rules.refusal(
                    RULE,
                    "You recorded this request; a different board member approves it.",
                    request=request,
                    started_at=req.recorded_at,
                )
            )
    why = refusal(actor, person)
    if why:
        raise DeliveryError(why)
    _fresh(actor, request)
    with transaction.atomic(), system_access("delivery request: approve"):
        lock(Person, person.pk)
        lock(DeliveryRequest, req.pk)
        if DeliveryRequestDecision.objects.filter(request_id=req.pk).exists():
            raise DeliveryError("This request is already decided.")
        # Release review: the email on record may have changed since the
        # request was recorded; approving would then send to an address
        # nobody checked. Refuse; the board records a new request.
        # Its row stays locked, as an email change locks it, until this commits.
        person = (
            Person.objects.select_for_update(of=("self",)).select_related("user").get(pk=person.pk)
        )
        why = refusal(actor, person)  # Aikido PR 224: a login linked meanwhile
        if why:
            raise DeliveryError(why)
        current = person.email or ""
        if req.choice == DeliveryChoice.EMAIL and current.strip().lower() != req.email:
            raise DeliveryError(
                "The email on record changed after this request was recorded: refuse it and "
                "record a new request for the address on record now."
            )
        if alone:
            approval_rules.record_alone(RULE, actor, request, PERMISSION, req, basis=alone)
        return _apply(req, actor=actor, request=request, alone=alone)


def refuse(req: DeliveryRequest, *, note: str, actor, request=None) -> DeliveryRequestDecision:
    """Another board member refuses with a reason; the one who recorded it
    withdraws it."""
    policy.require(actor, PERMISSION)
    note = (note or "").strip()[:500]
    if req.recorded_by_id == actor.pk:
        outcome = DeliveryOutcome.WITHDRAWN
    else:
        _refuse_own(actor, _person(req), request)
        if len(note) < 3:
            raise DeliveryError("Say why the request is refused.")
        outcome = DeliveryOutcome.REFUSED
    with transaction.atomic(), system_access("delivery request: refuse"):
        lock(DeliveryRequest, req.pk)
        if DeliveryRequestDecision.objects.filter(request_id=req.pk).exists():
            raise DeliveryError("This request is already decided.")
        decision = DeliveryRequestDecision.objects.create(
            request=req, outcome=outcome, note=note, decided_by=actor
        )
        record_event(
            "person.delivery_request_decided",
            actor=actor,
            request=request,
            target=req,
            metadata={"person_id": req.person_id, "request_id": req.pk, "outcome": outcome},
        )
    return decision


def _person(req) -> Person:
    with system_access("delivery request: the person"):
        return Person.objects.select_related("user").get(pk=req.person_id)


def _apply(req, *, actor, request, alone="") -> DeliveryRequestDecision:
    """Set the person's one delivery choice, record the decision and email
    the confirmation after commit (in the caller's transaction)."""
    from community.models import ContactProfile
    from community.notices import CONSENT_VERSION

    with system_access("delivery request: apply"):
        profile, _ = ContactProfile.objects.select_for_update().get_or_create(
            person_id=req.person_id
        )
        profile.electronic_notice_consent = req.choice == DeliveryChoice.EMAIL
        profile.consent_changed_at = timezone.now()
        profile.notice_consent_version = CONSENT_VERSION
        profile.delivery_reset_at = None
        profile.save(
            update_fields=[
                "electronic_notice_consent",
                "consent_changed_at",
                "notice_consent_version",
                "delivery_reset_at",
            ]
        )
        decision = DeliveryRequestDecision.objects.create(
            request=req,
            outcome=DeliveryOutcome.APPROVED,
            alone=(alone or "")[:12],
            decided_by=actor,
        )
    record_event(
        "person.delivery_request_decided",
        actor=actor,
        request=request,
        target=req,
        metadata={
            "person_id": req.person_id,
            "request_id": req.pk,
            "outcome": DeliveryOutcome.APPROVED,
            "choice": req.choice,
        },
    )
    _confirm(req)
    return decision


def _confirm(req) -> None:
    """Tell the owner by email what the board recorded (both ways)."""
    from comms.notify import send_now
    from community.services import email_on_file

    person = _person(req)
    address = req.email or email_on_file(person)
    if not address:
        return
    when = f"{req.asked_on:%B} {req.asked_on.day}, {req.asked_on.year}"
    if req.choice == DeliveryChoice.EMAIL:
        subject = "Your notices, statements and letters will come by email"
        body = [
            f"As you asked on {when}, the association will send you notices, statements and "
            "letters by email at this address instead of by mail.",
            "",
            "You don't need a portal login for this. If you'd like one later, to see your "
            "account or pay online, ask the association for an invitation.",
            "",
            "To get them by mail again, contact the association.",
        ]
    else:
        subject = "Your notices, statements and letters will come by mail"
        body = [
            f"As you asked on {when}, the association will send you notices, statements and "
            "letters by mail again.",
            "",
            "To switch back to email, contact the association.",
        ]
    body += ["", f"-- \n{settings.SITE_NAME}"]

    def send():
        send_now([address], subject=subject, body="\n".join(body))

    transaction.on_commit(send)


# --- Reading ------------------------------------------------------------------------------------


def card(user, person) -> dict:
    """The person page's "Asked for email or mail" box."""
    with system_access("delivery request: person page"):
        rows = list(
            DeliveryRequest.objects.filter(person_id=person.pk)
            .select_related("decision", "recorded_by", "decision__decided_by")
            .order_by("-recorded_at", "-id")[:5]
        )
    waiting = next((r for r in rows if not hasattr_decision(r)), None)
    blocked = refusal(user, person)
    from core import approval_rules

    return {
        "blocked": blocked,
        "rows": rows,
        "waiting": waiting,
        "may_decide": waiting is not None
        and not (conflicts.own_matter(user, person) or conflicts.shares_a_home(user, person))
        and (
            waiting.recorded_by_id != user.pk
            or approval_rules.starter_could_finish(RULE, user, started_at=waiting.recorded_at)
        ),
        "has_email": bool((person.email or "").strip()),
    }


def hasattr_decision(req) -> bool:
    try:
        return req.decision is not None
    except DeliveryRequestDecision.DoesNotExist:
        return False


def latest_applied(person) -> DeliveryRequest | None:
    """The newest approved request, for "recorded by the board" on the page."""
    with system_access("delivery request: latest"):
        return (
            DeliveryRequest.objects.filter(
                person_id=person.pk, decision__outcome=DeliveryOutcome.APPROVED
            )
            .order_by("-recorded_at", "-id")
            .first()
        )


def board_items(user) -> list:
    """Requests waiting for another board member (My items, D181): never one
    this board member recorded (unless they may finish it alone), nor their
    own household's."""
    from core import approval_rules
    from core.my_items import Item

    if not policy.can(user, PERMISSION):
        return []
    with system_access("delivery requests waiting"):
        rows = list(
            DeliveryRequest.objects.filter(
                decision__isnull=True,
                person__user__isnull=True,
                person__merged_into__isnull=True,
            )
            .select_related("person")
            .order_by("recorded_at", "id")
        )
    out = []
    for req in rows:
        if conflicts.own_matter(user, req.person) or conflicts.shares_a_home(user, req.person):
            continue
        if req.recorded_by_id == user.pk and not approval_rules.starter_could_finish(
            RULE, user, started_at=req.recorded_at
        ):
            continue
        what = "email" if req.choice == DeliveryChoice.EMAIL else "mail"
        out.append(
            Item(
                "People",
                f"{req.person.display_name} asked for notices by {what}",
                "Waiting for a board member's approval",
                reverse("person_detail", args=[req.person_id]) + "#delivery",
                "warning",
            )
        )
    return out
