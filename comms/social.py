"""The social committee (owner 2026-12-04, 0.72.0).

A committee whose kind is *social* runs its own community events, without
board sign-off:

* its active members create, change and cancel the committee's events
  (category Social, open to everyone who sees the calendar), set the RSVP
  limit, guests, deadline and volunteer slots (``comms.rsvp`` asks
  ``can_manage_event``), see who answered, and publish announcements about
  those events (no board sign-off; emailed under the committee's sender
  name, ``governance.committee_settings.from_address``);
* each event has a bring list: residents sign themselves up to bring
  something; a member of the committee running the event may add a line
  for an owner who told them by word of mouth, recorded and shown as
  "added by" that member; the person named may change or remove their own
  line, the committee's members any line. Audited with ids only;
* replies to the committee's emails go to that person's conversation with
  the committee (thread kind ``committee_mail``), never the board's;
* the committee approves no spending. Every contract or purchase the
  association pays for goes to the board through the existing paths
  (expense claims, invoices); nothing here moves money.

Never: another committee's members, non-members, or former owners (their
committee roles end with the home, ``core.policy._committees``). Out of
scope is 404 (``PermissionDenied`` from a service becomes 404 in the views).
"""

from __future__ import annotations

import datetime
from dataclasses import dataclass

from django.conf import settings
from django.core.exceptions import PermissionDenied
from django.db import IntegrityError, models, transaction
from django.http import Http404
from django.urls import reverse
from django.utils import timezone

from audit.services import record_event
from comms.models import (
    Announcement,
    Audience,
    BringAssignment,
    BringItem,
    BringWant,
    Event,
    EventCategory,
)
from core import policy
from core.policy import SYSTEM
from core.scoping import system_access
from core.text import single_line

TITLE_MAX = 200
LOCATION_MAX = 200
DESCRIPTION_MAX = 4000
ANNOUNCEMENT_BODY_MAX = 5000
BRING_ITEM_MAX = 80
BRING_NOTE_MAX = 200
BRING_LINES_PER_EVENT = 300
BRING_LINES_PER_PERSON = 10
WANTS_PER_EVENT = 60
ANNOUNCE_VISIBLE_WORDS = (
    "An announcement goes to everyone, so it can only be about an event everyone can see. "
    "Change the event first and choose Everyone in the community under Who sees it."
)
WANT_QUANTITY_MAX = 999


class SocialError(ValueError):
    """A step that breaks a rule. The message is safe to show."""


def _user(actor):
    return None if actor is SYSTEM else actor


def _refuse_read_only(actor) -> None:
    from community.services import _refuse_read_only

    _refuse_read_only(actor)


def _text(value: str, limit: int, what: str, *, required: bool = False, one_line=True) -> str:
    value = single_line(value or "") if one_line else (value or "").strip()
    if required and not value:
        raise SocialError(f"Add {what}.")
    if len(value) > limit:
        raise SocialError(f"Keep {what} to {limit:,} characters or fewer.")
    return value


# --- Who may run what -------------------------------------------------------------------------


def runs(user, committee) -> bool:
    """``user`` runs this social committee's events: an active member of
    this active social committee, or the board (committee.manage)."""
    from governance.services import is_committee_member

    if user is SYSTEM:
        return True
    if committee is None or not committee.active or not committee.is_social:
        return False
    if not policy.can(user, "social.event_manage"):
        return False
    return is_committee_member(user, committee) or policy.can(user, "committee.manage")


def is_member_of(user, committee) -> bool:
    """An active member of this committee (the board as such is not)."""
    if user is SYSTEM or committee is None:
        return False
    return committee.pk in policy.roles_for(user).committee_ids


def event_committee(event: Event):
    """The committee behind an event: the one hosting a community event, or
    the one a committee-only event (made on the committee's page before
    0.73.0) belongs to."""
    if event.hosted_by_id is not None:
        return event.hosted_by
    if event.committee_id is not None:
        return event.committee
    return None


def can_manage_event(user, event: Event) -> bool:
    committee = event_committee(event)
    return committee is not None and runs(user, committee)


def can_see_names(user, event: Event) -> bool:
    """Who answered: the board (event.rsvp_names), and the members of the
    committee running the event."""
    if policy.can(user, "event.rsvp_names"):
        return True
    return (
        event.hosted_by_id is not None
        and policy.can(user, "social.rsvp_names")
        and is_member_of(user, event.hosted_by)
    )


def require_runs(user, committee) -> None:
    if not runs(user, committee):
        raise PermissionDenied("committee")


def social_committees_for(user) -> list:
    """The social committees whose events this person runs."""
    from governance.models import Committee, CommitteeKind

    rows = Committee.objects.filter(active=True, kind=CommitteeKind.SOCIAL)
    return [c for c in rows if runs(user, c)]


# --- Events -----------------------------------------------------------------------------------


def _times(starts_at, ends_at) -> None:
    if starts_at is None:
        raise SocialError("Enter a date and time.")
    if ends_at is not None and ends_at < starts_at:
        raise SocialError("An event cannot end before it starts.")


def create_event(
    committee,
    *,
    title: str,
    starts_at,
    ends_at=None,
    location: str = "",
    description: str = "",
    join_url: str = "",
    committee_only: bool = False,
    actor,
    request=None,
) -> Event:
    """A Social event the committee runs: on everyone's calendar, or (with
    ``committee_only``) shown to the committee's members alone."""
    require_runs(actor, committee)
    _refuse_read_only(actor)
    title = _text(title, TITLE_MAX, "a title", required=True)
    location = _text(location, LOCATION_MAX, "the place")
    join_url = _join_url(join_url)
    description = _text(description, DESCRIPTION_MAX, "the description", one_line=False)
    _times(starts_at, ends_at)
    if starts_at <= timezone.now():
        raise SocialError("Choose a time in the future.")
    event = Event.objects.create(
        title=title,
        starts_at=starts_at,
        ends_at=ends_at,
        location=location,
        description=description,
        join_url=join_url,
        audience=Audience.COMMITTEE if committee_only else Audience.MEMBERS,
        committee=committee if committee_only else None,
        category=EventCategory.SOCIAL,
        hosted_by=committee,
        created_by=actor,
    )
    record_event(
        "event.created",
        actor=_user(actor),
        request=request,
        target=event,
        metadata={
            "audience": event.audience,
            "category": "social",
            "committee_id": committee.pk,
        },
    )
    return event


def _join_url(value: str) -> str:
    from django.core.exceptions import ValidationError

    from comms.calendar_links import clean_join_url

    try:
        return clean_join_url(value or "")
    except ValidationError as exc:
        raise SocialError(" ".join(exc.messages)) from exc


EDITABLE = (
    "title",
    "starts_at",
    "ends_at",
    "location",
    "description",
    "join_url",
    "committee_only",
)


def update_event(event: Event, *, actor, request=None, **fields) -> Event:
    """Change a Social event (title, times, place, description) until it
    starts. Audited with the names of the fields changed."""
    unknown = set(fields) - set(EDITABLE)
    if unknown:
        raise SocialError("Unknown field.")
    with transaction.atomic():
        event = Event.objects.select_for_update().get(pk=event.pk)
        if not can_manage_event(actor, event):
            raise PermissionDenied("event")
        _refuse_read_only(actor)
        if event.cancelled:
            raise SocialError("This event was canceled.")
        if event.starts_at <= timezone.now():
            raise SocialError("This event has started; it can no longer be changed.")
        committee = event_committee(event)
        was = (event.starts_at, event.location)
        clean = {
            "join_url": _join_url,
            "committee_only": bool,
            "title": lambda v: _text(v, TITLE_MAX, "a title", required=True),
            "location": lambda v: _text(v, LOCATION_MAX, "the place"),
            "description": lambda v: _text(v, DESCRIPTION_MAX, "the description", one_line=False),
            "starts_at": lambda v: v,
            "ends_at": lambda v: v,
        }
        changed = []
        for name, value in fields.items():
            value = clean[name](value)
            if name == "committee_only":
                if (event.audience == Audience.COMMITTEE) != value:
                    event.audience = Audience.COMMITTEE if value else Audience.MEMBERS
                    event.committee = committee if value else None
                    changed += ["audience", "committee"]
            elif getattr(event, name) != value:
                setattr(event, name, value)
                changed.append(name)
        # An event made on the committee's page before 0.73.0 becomes one the
        # committee hosts: it gets the bring list and the rest.
        if event.hosted_by_id is None:
            event.hosted_by = committee
            event.category = EventCategory.SOCIAL
            changed += ["hosted_by", "category"]
        _times(event.starts_at, event.ends_at)
        if "starts_at" in changed and event.starts_at <= timezone.now():
            raise SocialError("Choose a time in the future.")
        if event.rsvp_deadline and event.rsvp_deadline > event.starts_at:
            event.rsvp_deadline = None
            changed.append("rsvp_deadline")
        if changed:
            event.save(update_fields=changed)
            record_event(
                "event.changed",
                actor=_user(actor),
                request=request,
                target=event,
                metadata={
                    "fields": " ".join(sorted(set(changed))),
                    "committee_id": event.hosted_by_id,
                },
            )
            from comms.rsvp import tell_going_changed

            tell_going_changed(event, changed, was)
    return event


def cancel_event(event: Event, *, actor, request=None) -> Event:
    """Cancel a Social event; people going are told by email."""
    with transaction.atomic():
        event = Event.objects.select_for_update().get(pk=event.pk)
        if not can_manage_event(actor, event):
            raise PermissionDenied("event")
        _refuse_read_only(actor)
        if event.cancelled:
            raise SocialError("Already canceled.")
        event.cancelled = True
        event.save(update_fields=["cancelled"])
        record_event(
            "event.cancelled",
            actor=_user(actor),
            request=request,
            target=event,
            metadata={"committee_id": event.hosted_by_id},
        )
        _tell_going_cancelled(event)
        # Its common-area bookings are flagged for the board, never removed.
        from community.reservations import flag_event_cancelled

        flag_event_cancelled(event, request=request)
        from operations.volunteer_shifts import event_canceled

        # The runners of its volunteer shifts are told (D-VOLUNTEER-KINDS).
        transaction.on_commit(lambda: event_canceled(event))
    return event


def _tell_going_cancelled(event: Event) -> None:
    from comms.rsvp import _going, is_over, when_words

    if is_over(event):
        return
    emails, no_login = _going(event)
    if not emails and not no_login:
        return
    from core.site_name import short_name

    committee = event_committee(event)  # also a committee-only event from before 0.73.0
    link = settings.PORTAL_BASE_URL + reverse("event_detail", args=[event.pk])
    subject = f"[{short_name()}] Canceled: {single_line(event.title)}"[:200]
    body = (
        f"The {committee.name} committee has canceled {single_line(event.title)}, "
        "an event you said you were going to. We're sorry for the change.\n\n"
        f"See the details (sign in first):\n{link}\n\n-- \n"
        f"{settings.SITE_NAME}"
    )
    _send_from_committee(committee, [(e, None) for e in emails], subject, body)
    _send_from_committee(
        committee,
        [(e, None) for e in no_login],
        subject,
        f"The {committee.name} committee has canceled {single_line(event.title)} on "
        f"{when_words(event)}. Someone in your home said you were going. We're sorry for the "
        f"change.\n\n-- \n{settings.SITE_NAME}",
    )


def hosted_events(committee, *, upcoming_only: bool = True):
    # Events it hosts, and its committee-only events made before 0.73.0.
    rows = Event.objects.filter(models.Q(hosted_by=committee) | models.Q(committee=committee))
    if upcoming_only:
        rows = rows.filter(starts_at__gte=timezone.now() - datetime.timedelta(hours=6))
    return rows.order_by("starts_at", "id")


# --- Bring list -------------------------------------------------------------------------------


@dataclass
class BringRow:
    line: BringItem
    who: str
    added_by: str  # "" when the person wrote it themselves
    mine: bool
    can_change: bool
    changed_by: str = ""  # a committee member changed it after it was written
    # A line the committee asked a home to bring (owner 2026-12-07), shown
    # only to that home and to the committee: "asked" or "accepted" ("" for
    # everyone else, who see the line like any other). ``ours``: the line
    # was asked of the viewer's own home; ``can_answer``: Accept / Decline.
    asked: str = ""
    ours: bool = False
    can_answer: bool = False


def _visible_event(event: Event, actor) -> Event:
    found = Event.objects.for_user(actor).select_for_update().filter(pk=event.pk).first()
    if found is None or found.hosted_by_id is None:
        raise PermissionDenied("event")
    return found


def bring_open(event: Event) -> bool:
    return not event.cancelled and timezone.now() < event.starts_at


def _check_open(event: Event) -> None:
    if event.cancelled:
        raise SocialError("This event was canceled.")
    if timezone.now() >= event.starts_at:
        raise SocialError("The event has started; the bring list is closed.")


def _own_person_id(actor) -> int | None:
    return policy.roles_for(actor).person_id if actor is not SYSTEM else None


def _may_sign_up_self(actor) -> bool:
    return actor is not SYSTEM and policy.can(actor, "event.bring")


def may_add_for_others(actor, event: Event) -> bool:
    """A member of the committee running this event (never another
    committee's, never the board as such)."""
    return (
        event.hosted_by_id is not None
        and event.hosted_by.active
        and policy.can(actor, "event.bring_for_others")
        and is_member_of(actor, event.hosted_by)
    )


def owners_to_name(event: Event, actor) -> list:
    """The people a committee member may name on a line: current owners
    (names and homes are public within the community, D96), nobody else."""
    from community.models import Ownership, Person

    if not may_add_for_others(actor, event):
        return []
    with system_access("bring list: current owners"):
        ids = Ownership.objects.active().values_list("person_id", flat=True)
        people = Person.objects.filter(pk__in=list(ids), merged_into__isnull=True)
        if event.audience == Audience.COMMITTEE:
            people = people.filter(pk__in=_member_person_ids(event))
        return list(people.order_by("display_name", "pk"))


def _member_person_ids(event: Event) -> list[int]:
    """The people who can see a committee-only event: its committee's current members."""
    from governance.services import committee_members

    committee = event_committee(event)
    return [m.person_id for m in committee_members(committee)] if committee else []


def _current_owner(person_id: int) -> bool:
    from community.models import Ownership

    with system_access("bring list: is a current owner"):
        return Ownership.objects.active().filter(person_id=person_id).exists()


def add_bring_item(
    event: Event,
    *,
    item: str = "",
    note: str = "",
    person=None,
    want: BringWant | None = None,
    quantity: int = 1,
    actor,
    request=None,
) -> BringItem:
    """Put a line on the bring list. Without ``person`` (or naming oneself):
    the actor signs themselves up. Naming someone else: only a member of the
    committee running the event, for a current owner; shown as "added by"
    that member."""
    if actor is SYSTEM:
        raise PermissionDenied("bring")
    if want is None:
        item = _text(item, BRING_ITEM_MAX, "what you are bringing", required=True)
        _check_quantity(quantity)
    note = _text(note, BRING_NOTE_MAX, "the note")
    own = _own_person_id(actor)
    for_other = person is not None and person.pk != own
    with transaction.atomic():
        event = _visible_event(event, actor)
        _refuse_read_only(actor)
        if for_other:
            if not may_add_for_others(actor, event):
                raise PermissionDenied("bring_for_others")
            if not _current_owner(person.pk):
                raise SocialError("Choose a current owner.")
            if event.audience == Audience.COMMITTEE and person.pk not in _member_person_ids(event):
                raise SocialError(
                    "Only the committee's members can see this event, so only they can be added."
                )
            person_id = person.pk
        else:
            if not _may_sign_up_self(actor) or own is None:
                raise PermissionDenied("bring")
            person_id = own
        _check_open(event)
        with system_access("bring list limits"):
            if want is not None:
                want = _open_want(event, want.pk, quantity)
                item = want.item
                # Signing up for more of an item one already brings adds to
                # that line (one row per person on the sheet, 0.77.0).
                same = BringItem.objects.filter(
                    event=event, want=want, person_id=person_id, removed=False
                ).first()
                if same is not None:
                    same.quantity += quantity
                    if note and not same.note:
                        same.note = note
                    same.updated_at = timezone.now()
                    if for_other:
                        same.changed_by = actor
                    same.save(update_fields=["quantity", "note", "updated_at", "changed_by"])
                    record_event(
                        "event.bring_changed",
                        actor=actor,
                        request=request,
                        target=event,
                        metadata={
                            "line_id": same.pk,
                            "fields": "quantity",
                            "by_committee": for_other,
                        },
                    )
                    return same
            lines = BringItem.objects.filter(event=event, removed=False)
            if lines.count() >= BRING_LINES_PER_EVENT:
                raise SocialError(f"{BRING_LINES_PER_EVENT} lines is the most for one event.")
            if lines.filter(person_id=person_id).count() >= BRING_LINES_PER_PERSON:
                raise SocialError(
                    f"{BRING_LINES_PER_PERSON} lines is the most for one person on this list."
                )
            line = BringItem.objects.create(
                event=event,
                person_id=person_id,
                item=item,
                note=note,
                added_by=actor,
                want=want,
                quantity=quantity,
            )
        record_event(
            "event.bring_added",
            actor=actor,
            request=request,
            target=event,
            metadata={"line_id": line.pk, "for_someone_else": for_other}
            | ({"want_id": want.pk} if want is not None else {}),
        )
    return line


def _locked_line(line: BringItem) -> BringItem:
    with system_access("bring list: lock line"):
        return BringItem.objects.select_for_update().select_related("event").get(pk=line.pk)


def _own_line(actor, line: BringItem) -> bool:
    """The actor's own line: they are the person named and may sign up. A
    line the committee asked of a home is theirs only while they still own
    that home (0.82.0 review R-3: a sale ends it, the seller included)."""
    if line.person_id != _own_person_id(actor) or not _may_sign_up_self(actor):
        return False
    return not line.assigned_lot_id or _owns(line.person_id, line.assigned_lot_id)


def can_change_line(
    actor, line: BringItem, event: Event | None = None, *, _memo: dict | None = None
) -> bool:
    """The person named on the line (their own), or a member of the
    committee running the event (any line)."""
    if actor is SYSTEM:
        return False
    event = event or line.event
    if line.removed or not bring_open(event):
        return False
    if _own_line(actor, line):
        return True
    if household_may_answer(actor, line, _memo=_memo):
        return True
    return may_add_for_others(actor, event)


def _check_change(actor, line: BringItem, event: Event) -> bool:
    """True when a committee member changes someone else's line."""
    if line.removed:
        raise SocialError("That line was already removed.")
    if _own_line(actor, line) or household_may_answer(actor, line):
        return False
    if may_add_for_others(actor, event):
        return True
    raise PermissionDenied("bring_line")


def change_bring_item(
    line: BringItem, *, item: str, note: str = "", quantity: int | None = None, actor, request=None
):
    item = _text(item, BRING_ITEM_MAX, "what you are bringing", required=True)
    note = _text(note, BRING_NOTE_MAX, "the note")
    with transaction.atomic():
        event = _visible_event(line.event, actor)  # the event first, then the line
        line = _locked_line(line)
        _refuse_read_only(actor)
        by_committee = _check_change(actor, line, event)
        _check_open(event)
        if line.want_id is not None:
            item = line.want.item  # a line for a wanted item keeps the committee's wording
            if quantity is not None and quantity != line.quantity:
                _open_want(event, line.want_id, quantity, excluding=line.pk)
        elif quantity is not None:
            _check_quantity(quantity)  # "something else": how many, no limit to check against
        pairs = [("item", item), ("note", note)]
        if quantity is not None:
            pairs.append(("quantity", quantity))
        changed = [f for f, v in pairs if getattr(line, f) != v]
        if not changed:
            return line
        line.item, line.note, line.updated_at = item, note, timezone.now()
        if quantity is not None:
            line.quantity = quantity
        # A committee member's change is shown as theirs, and so is a change
        # by someone else in the home the line was asked of; the person's own
        # change makes the line theirs again.
        by_household = not by_committee and line.person_id != _own_person_id(actor)
        line.changed_by = actor if (by_committee or by_household) else None
        # The home changing what it was asked to bring has answered: accepted.
        if line.assignment == BringAssignment.ASKED and not by_committee:
            line.assignment = BringAssignment.ACCEPTED
        with system_access("bring list: change line"):
            line.save(
                update_fields=["item", "note", "quantity", "updated_at", "changed_by", "assignment"]
            )
        record_event(
            "event.bring_changed",
            actor=actor,
            request=request,
            target=event,
            metadata={
                "line_id": line.pk,
                "fields": " ".join(changed),
                "by_committee": by_committee,
            }
            | ({"by_household": True} if by_household else {}),
        )
    return line


def remove_bring_item(line: BringItem, *, actor, request=None) -> BringItem:
    with transaction.atomic():
        event = _visible_event(line.event, actor)  # the event first, then the line
        line = _locked_line(line)
        _refuse_read_only(actor)
        by_committee = _check_change(actor, line, event)
        _check_open(event)
        if line.assigned_lot_id and not by_committee:
            # The home taking off a line the committee asked of it declines it.
            return _decline(line, event, actor=actor, request=request)
        line.removed, line.updated_at = True, timezone.now()
        with system_access("bring list: remove line"):
            line.save(update_fields=["removed", "updated_at"])
        record_event(
            "event.bring_removed",
            actor=actor,
            request=request,
            target=event,
            metadata={"line_id": line.pk, "by_committee": by_committee},
        )
    return line


# --- Asking a home to bring something (owner 2026-12-07) -------------------------------------
#
# A member of the committee running the event (whoever may already put a
# line on the list for someone else, ``may_add_for_others``) asks a home to
# bring an item: one of its current owners is named on the line, and the
# line belongs to that home (``BringItem.assigned_lot``). The person named is
# emailed (their routine-update choice: at once or in the weekly digest) and
# the home sees it in My items and on the event page, where anyone in the
# home's household (its current owners and authorized contacts, whatever the
# ownership type) accepts, changes or declines it. Declining takes the line
# off the list (it stays as a record) and emails the committee's members.
# The list itself shows the line like any other ("Added by" the member);
# only the home and the committee see that it was asked and where the answer
# stands. Audited with ids only.


def _lot_label(lot) -> str:
    return lot.street_address or f"Lot {lot.number}"


def homes_to_ask(event: Event, actor) -> list[tuple[str, str]]:
    """("<person id>-<lot id>", "Name · home") for each current owner of each
    home invited to the event (names and homes are public within the
    community, D96): everyone for a community event, the committee's members
    for a committee-only one. Empty for anyone not on the running
    committee."""
    from community.models import Ownership

    if not may_add_for_others(actor, event):
        return []
    own = _own_person_id(actor)
    with system_access("bring list: homes to ask"):
        rows = (
            Ownership.objects.active()
            .filter(person__merged_into__isnull=True)
            .select_related("person", "lot")
            .order_by("lot__number", "person__display_name", "pk")
        )
        if event.audience == Audience.COMMITTEE:
            rows = rows.filter(person_id__in=_member_person_ids(event))
        rows = list(rows)
    return [
        (f"{o.person_id}-{o.lot_id}", f"{o.person.display_name} · {_lot_label(o.lot)}")
        for o in rows
        if o.person_id != own
    ]


def _owns(person_id: int, lot_id: int) -> bool:
    from community.models import Ownership

    with system_access("bring list: owner of the home"):
        return Ownership.objects.active().filter(person_id=person_id, lot_id=lot_id).exists()


def household_may_answer(actor, line: BringItem, *, _memo: dict | None = None) -> bool:
    """Someone who may answer a line the committee asked a home to bring:
    the person named, or anyone in that home's household (its current
    owners and authorized contacts) who may sign up themselves, while the
    person named still owns the home (a sale ends the ask for the new
    owners). Never another home."""
    if actor is SYSTEM or not line.assigned_lot_id or line.removed:
        return False
    if not _may_sign_up_self(actor):
        return False
    own = _own_person_id(actor)
    if own is None:
        return False
    memo = _memo if _memo is not None else {}
    # The person named must still own the home (0.82.0 review R-3): after a
    # sale nobody answers, the seller included.
    owns_key = ("owns", line.person_id, line.assigned_lot_id)
    if owns_key not in memo:
        memo[owns_key] = _owns(line.person_id, line.assigned_lot_id)
    if not memo[owns_key]:
        return False
    roles = policy.roles_for(actor)
    if line.assigned_lot_id not in (roles.owned_lot_ids | roles.authorized_lot_ids):
        return line.person_id == own
    from comms.rsvp import _household_person_ids

    if line.assigned_lot_id not in memo:
        memo[line.assigned_lot_id] = set(_household_person_ids(line.assigned_lot_id, False))
    people = memo[line.assigned_lot_id]
    return line.person_id in people and own in people


def assign_bring_item(
    event: Event,
    *,
    person_id: int,
    lot_id: int,
    item: str = "",
    want: BringWant | None = None,
    quantity: int = 1,
    note: str = "",
    actor,
    request=None,
) -> BringItem:
    """A committee member asks a home to bring something: a wanted item
    (up to what is still wanted) or something else. The line names one of
    the home's current owners and waits for the home's answer."""
    if actor is SYSTEM:
        raise PermissionDenied("bring_assign")
    if want is None:
        item = _text(item, BRING_ITEM_MAX, "what to bring", required=True)
        _check_quantity(quantity)
    note = _text(note, BRING_NOTE_MAX, "the note")
    with transaction.atomic():
        event = _visible_event(event, actor)
        _refuse_read_only(actor)
        if not may_add_for_others(actor, event):
            raise PermissionDenied("bring_assign")
        if person_id == _own_person_id(actor):
            raise SocialError("To bring it yourself, use I'll bring.")
        if not _owns(person_id, lot_id):
            raise SocialError("Choose a home and one of its current owners.")
        if event.audience == Audience.COMMITTEE and person_id not in _member_person_ids(event):
            raise SocialError(
                "Only the committee's members can see this event, so only they can be asked."
            )
        _check_open(event)
        with system_access("bring list: ask a home"):
            if want is not None:
                want = _open_want(event, want.pk, quantity)
                item = want.item
            lines = BringItem.objects.filter(event=event, removed=False)
            if lines.count() >= BRING_LINES_PER_EVENT:
                raise SocialError(f"{BRING_LINES_PER_EVENT} lines is the most for one event.")
            if lines.filter(person_id=person_id).count() >= BRING_LINES_PER_PERSON:
                raise SocialError(
                    f"{BRING_LINES_PER_PERSON} lines is the most for one person on this list."
                )
            line = BringItem.objects.create(
                event=event,
                person_id=person_id,
                item=item,
                note=note,
                added_by=actor,
                want=want,
                quantity=quantity,
                assignment=BringAssignment.ASKED,
                assigned_lot_id=lot_id,
            )
        record_event(
            "event.bring_assigned",
            actor=actor,
            request=request,
            target=event,
            # Ids and a count only: never the item, the note or a name.
            metadata={
                "line_id": line.pk,
                "lot_id": lot_id,
                "person_id": person_id,
                "quantity": quantity,
                "committee_id": event.hosted_by_id,
            }
            | ({"want_id": want.pk} if want is not None else {}),
        )
        _tell_asked(line, event)
    return line


def _event_link(event: Event) -> str:
    return settings.PORTAL_BASE_URL + reverse("event_detail", args=[event.pk]) + "#bring"


def _when(event: Event) -> str:
    return timezone.localtime(event.starts_at).strftime("%A, %B %-d at %-I:%M %p")


def _tell_asked(line: BringItem, event: Event) -> None:
    """Email the person named (their routine-update choice), or, when they
    have no login, the others in the home who have one and can see the
    event (0.82.0 review R-2: never someone a committee-only event is
    hidden from). What, for which event, and the link to accept, change or
    decline: nothing else."""
    from accounts.models import User
    from comms.notify import send_update
    from comms.rsvp import _household_person_ids
    from core.site_name import short_name

    with system_access("bring list: who to tell"):
        named = User.objects.filter(person__pk=line.person_id, is_active=True).first()
        if named is not None and named.email:
            emails = [named.email]
        else:
            ids = _household_person_ids(line.assigned_lot_id, False)
            others = list(User.objects.filter(person__pk__in=ids, is_active=True).exclude(email=""))
            emails = [
                u.email for u in others if Event.objects.for_user(u).filter(pk=event.pk).exists()
            ]
    if not emails:
        return
    title = single_line(event.title)
    committee = single_line(event.hosted_by.name) if event.hosted_by_id else "The committee"
    what = f"{line.quantity} x {line.item}" if line.quantity > 1 else line.item
    link = _event_link(event)
    send_update(
        emails,
        subject=f"[{short_name()}] Asked to bring something: {title}"[:200],
        body=(
            f"The {committee} committee would love your household to bring {what} to {title} "
            f"on {_when(event)}.\n\n"
            'You can say yes, change it or say no under "What to bring" on the event\'s '
            f"page (sign in first):\n{link}\n\n-- \n{settings.SITE_NAME}"
        ),
        link=link,
    )


def answer_assignment(line: BringItem, *, accept: bool, actor, request=None) -> BringItem:
    """The home answers what the committee asked it to bring: accept, or
    decline (the line comes off the list and the committee is told)."""
    with transaction.atomic():
        event = _visible_event(line.event, actor)  # the event first, then the line
        line = _locked_line(line)
        _refuse_read_only(actor)
        if not household_may_answer(actor, line):
            raise PermissionDenied("bring_assignment")
        if line.assignment not in (BringAssignment.ASKED, BringAssignment.ACCEPTED):
            raise SocialError("This was already answered.")
        _check_open(event)
        if not accept:
            return _decline(line, event, actor=actor, request=request)
        if line.assignment == BringAssignment.ACCEPTED:
            return line
        line.assignment, line.updated_at = BringAssignment.ACCEPTED, timezone.now()
        with system_access("bring list: accept"):
            line.save(update_fields=["assignment", "updated_at"])
        record_event(
            "event.bring_assignment_accepted",
            actor=actor,
            request=request,
            target=event,
            metadata={
                "line_id": line.pk,
                "lot_id": line.assigned_lot_id,
                "by_person_named": line.person_id == _own_person_id(actor),
            },
        )
    return line


def _decline(line: BringItem, event: Event, *, actor, request=None) -> BringItem:
    """Inside the caller's transaction, the line locked: decline it."""
    line.assignment = BringAssignment.DECLINED
    line.removed, line.updated_at = True, timezone.now()
    with system_access("bring list: decline"):
        line.save(update_fields=["assignment", "removed", "updated_at"])
    record_event(
        "event.bring_assignment_declined",
        actor=actor,
        request=request,
        target=event,
        metadata={
            "line_id": line.pk,
            "lot_id": line.assigned_lot_id,
            "by_person_named": line.person_id == _own_person_id(actor),
        },
    )
    _tell_declined(line, event, actor)
    return line


def _tell_declined(line: BringItem, event: Event, actor) -> None:
    """Email the members of the committee running the event (routine-update
    choice) that a home declined: the item, the home, the event and a link."""
    from comms.notify import send_update
    from core.site_name import short_name
    from governance.services import committee_members

    committee = event.hosted_by
    if committee is None:
        return
    with system_access("bring list: tell the committee"):
        members = committee_members(committee)
        emails = sorted(
            {
                m.person.user.email
                for m in members
                if m.person.user_id
                and m.person.user.is_active
                and m.person.user.email
                and m.person.user_id != getattr(actor, "pk", None)
            }
        )
        from community.models import Lot

        lot = Lot.objects.filter(pk=line.assigned_lot_id).first()
    if not emails:
        return
    title = single_line(event.title)
    home = _lot_label(lot) if lot else "A home"
    what = f"{line.quantity} x {line.item}" if line.quantity > 1 else line.item
    link = _event_link(event)
    send_update(
        emails,
        subject=f"[{short_name()}] Declined on the bring list: {title}"[:200],
        body=(
            f"{home} can't bring {what} to {title} on {_when(event)}, which your committee "
            "had asked of them. It is off the list, so you may want to ask someone else. "
            f"Open the event's page (sign in first):\n{link}\n\n-- \n{settings.SITE_NAME}"
        ),
        link=link,
    )


def assignment_items(user) -> list:
    """My items (the in-portal notice): each line the committee asked this
    person's home to bring that is still waiting for an answer, on an
    upcoming event they can see. One query."""
    from community.models import Ownership
    from core.my_items import Item

    if user is SYSTEM or not policy.can(user, "event.bring"):
        return []
    roles = policy.roles_for(user)
    own = roles.person_id
    if own is None:
        return []
    lots = roles.owned_lot_ids | roles.authorized_lot_ids
    still_owner = Ownership.objects.active().filter(
        person_id=models.OuterRef("person_id"), lot_id=models.OuterRef("assigned_lot_id")
    )
    with system_access("my items: bring list asks"):
        rows = list(
            BringItem.objects.filter(
                assignment=BringAssignment.ASKED,
                removed=False,
                event__cancelled=False,
                event__starts_at__gt=timezone.now(),
                event__in=Event.objects.for_user(user).values("pk"),
            )
            .filter(models.Q(person_id=own) | models.Q(assigned_lot_id__in=lots))
            .filter(models.Exists(still_owner))
            .select_related("event")
            .order_by("event__starts_at", "id")
        )
    out = []
    for line in rows:
        what = f"{line.item} x{line.quantity}" if line.quantity > 1 else line.item
        start = timezone.localtime(line.event.starts_at)
        out.append(
            Item(
                "My home",
                f"Asked to bring: {what}",
                f"{single_line(line.event.title)} · {start:%b %-d} · accept, change or decline",
                reverse("event_detail", args=[line.event_id]) + "#bring",
                "warning",
                start.date(),
                icon="calendar",
            )
        )
    return out


# --- Items the committee wants brought ("Chairs x10") ------------------------------------------


def _claimed(want_id: int, *, excluding: int | None = None) -> int:
    from django.db.models import Sum

    with system_access("bring list: claimed"):
        rows = BringItem.objects.filter(want_id=want_id, removed=False)
        if excluding is not None:
            rows = rows.exclude(pk=excluding)
        return rows.aggregate(n=Sum("quantity"))["n"] or 0


def _check_quantity(quantity: int) -> None:
    if not 1 <= quantity <= WANT_QUANTITY_MAX:
        raise SocialError(f"Choose how many, from 1 to {WANT_QUANTITY_MAX}.")


def _open_want(event: Event, want_id: int, quantity: int, *, excluding: int | None = None):
    """The wanted item, locked, when ``quantity`` more of it is still needed
    (``excluding`` a line being changed); else a plain-words refusal."""
    want = BringWant.objects.select_for_update().filter(pk=want_id, event=event).first()
    if want is None or want.removed:
        raise SocialError("That item is no longer on the list.")
    if not 1 <= quantity <= WANT_QUANTITY_MAX:
        raise SocialError(f"How many: 1 to {WANT_QUANTITY_MAX}.")
    left = want.needed - _claimed(want.pk, excluding=excluding)
    if quantity > left:
        raise SocialError(
            "Everything wanted of this item is already taken."
            if left <= 0
            else f"Only {left} more of {want.item} {'is' if left == 1 else 'are'} still wanted."
        )
    return want


def _manage_wants(actor, event: Event) -> None:
    if not can_manage_event(actor, event):
        raise PermissionDenied("wants")
    _refuse_read_only(actor)


def add_want(event: Event, *, item: str, needed: int = 1, actor, request=None) -> BringWant:
    """The committee asks for an item ("Chairs", 10): residents sign up for
    it from the event page."""
    item = _text(item, BRING_ITEM_MAX, "the item", required=True)
    if not 1 <= needed <= WANT_QUANTITY_MAX:
        raise SocialError(f"How many are wanted: 1 to {WANT_QUANTITY_MAX}.")
    with transaction.atomic():
        event = Event.objects.select_for_update().get(pk=event.pk)
        _manage_wants(actor, event)
        _check_open(event)
        if BringWant.objects.filter(event=event, removed=False).count() >= WANTS_PER_EVENT:
            raise SocialError(f"{WANTS_PER_EVENT} wanted items is the most for one event.")
        want = BringWant.objects.create(event=event, item=item, needed=needed, created_by=actor)
        record_event(
            "event.want_added",
            actor=_user(actor),
            request=request,
            target=event,
            metadata={"want_id": want.pk, "committee_id": event_committee(event).pk},
        )
    return want


def _locked_want(want_id: int, event: Event) -> BringWant:
    found = BringWant.objects.select_for_update().filter(pk=want_id, event=event).first()
    if found is None or found.removed:
        raise SocialError("That item is no longer on the list.")
    return found


def change_want(want: BringWant, *, item: str, needed: int, actor, request=None) -> BringWant:
    item = _text(item, BRING_ITEM_MAX, "the item", required=True)
    if not 1 <= needed <= WANT_QUANTITY_MAX:
        raise SocialError(f"How many are wanted: 1 to {WANT_QUANTITY_MAX}.")
    with transaction.atomic():
        event = Event.objects.select_for_update().get(pk=want.event_id)
        _manage_wants(actor, event)
        _check_open(event)
        want = _locked_want(want.pk, event)
        if needed < _claimed(want.pk):
            raise SocialError(
                f"{_claimed(want.pk)} are already signed up for this item; "
                "ask people to change their lines first."
            )
        changed = [f for f, v in (("item", item), ("needed", needed)) if getattr(want, f) != v]
        if changed:
            want.item, want.needed = item, needed
            want.save(update_fields=["item", "needed"])
            # Lines keep the committee's wording of the item.
            with system_access("bring list: reword lines"):
                BringItem.objects.filter(want=want, removed=False).update(item=item)
            record_event(
                "event.want_changed",
                actor=_user(actor),
                request=request,
                target=event,
                metadata={"want_id": want.pk, "fields": " ".join(changed)},
            )
    return want


def remove_want(want: BringWant, *, actor, request=None) -> BringWant:
    """Take an item off the list. Sign-ups already made stay on the list as
    the people's own lines."""
    with transaction.atomic():
        event = Event.objects.select_for_update().get(pk=want.event_id)
        _manage_wants(actor, event)
        want = _locked_want(want.pk, event)
        want.removed = True
        want.save(update_fields=["removed"])
        with system_access("bring list: detach lines"):
            BringItem.objects.filter(want=want, removed=False).update(want=None)
        record_event(
            "event.want_removed",
            actor=_user(actor),
            request=request,
            target=event,
            metadata={"want_id": want.pk},
        )
    return want


@dataclass
class WantRow:
    want: BringWant
    claimed: int
    left: int
    lines: list  # BringRow, oldest first
    mine: BringItem | None

    @property
    def covered(self) -> bool:
        return self.left == 0

    @property
    def choices(self) -> range:
        """How many one may sign up for: 1 up to what is still needed."""
        return range(1, self.left + 1)


def wants_for(event: Event, user) -> list[WantRow]:
    """What the committee asked for, how much is taken and by whom (names
    and homes are public within the community, D96; owner 2026-12-05: every
    homeowner who can see the event sees the signers' names), for someone
    who can see the event."""
    own = _own_person_id(user)
    rows = []
    with system_access("bring list: wants"):
        wants = list(BringWant.objects.filter(event=event, removed=False).order_by("id"))
        lines = list(
            BringItem.objects.filter(event=event, removed=False, want__isnull=False)
            .select_related("person", "added_by", "changed_by")
            .order_by("created_at", "id")
        )
    shown = _bring_rows(lines, user, event)
    for want in wants:
        mine_lines = [r for r in shown if r.line.want_id == want.pk]
        claimed = sum(r.line.quantity for r in mine_lines)
        rows.append(
            WantRow(
                want=want,
                claimed=claimed,
                left=max(0, want.needed - claimed),
                lines=mine_lines,
                mine=next((r.line for r in mine_lines if r.line.person_id == own), None),
            )
        )
    return rows


def want_for_user(pk: int, user) -> BringWant:
    """A wanted item on an event this person can see; else 404."""
    want = BringWant.objects.select_related("event").filter(pk=pk).first()
    if want is None or want.removed:
        raise Http404
    if not Event.objects.for_user(user).filter(pk=want.event_id).exists():
        raise Http404
    return want


def bring_list(event: Event, user) -> list[BringRow]:
    """The event's bring list for someone who can see the event (the caller
    fetched it through ``Event.objects.for_user``): who brings what, and
    "added by" when a committee member wrote the line for them."""
    with system_access("bring list"):
        lines = list(
            BringItem.objects.filter(event=event, removed=False)
            .select_related("person", "added_by", "changed_by")
            .order_by("created_at", "id")
        )
    return _bring_rows(lines, user, event)


def _bring_rows(lines: list, user, event: Event) -> list[BringRow]:
    from core.people import display_name

    own = _own_person_id(user)
    with system_access("bring list"):
        people_users = {}
        for line in lines:
            people_users.setdefault(line.person_id, line.person.user_id)
    committee = may_add_for_others(user, event) if any(x.assigned_lot_id for x in lines) else False
    memo: dict = {}
    is_open = bring_open(event)
    rows = []
    for line in lines:
        wrote_own = line.added_by_id == people_users.get(line.person_id)
        ours = bool(line.assigned_lot_id) and household_may_answer(user, line, _memo=memo)
        asked = line.assignment if (line.assigned_lot_id and (ours or committee)) else ""
        rows.append(
            BringRow(
                line=line,
                who=line.person.display_name,
                added_by="" if wrote_own else display_name(line.added_by),
                mine=line.person_id == own,
                can_change=can_change_line(user, line, event, _memo=memo),
                changed_by=(
                    display_name(line.changed_by)
                    if line.changed_by_id and line.changed_by_id != people_users.get(line.person_id)
                    else ""
                ),
                asked=asked,
                ours=ours,
                can_answer=ours and is_open and line.assignment == BringAssignment.ASKED,
            )
        )
    return rows


@dataclass
class OtherGroup:
    """Lines for "I'll bring something else" that share a name (owner
    2026-12-08): one item, how many homes bring it, and, for the committee
    running the event and the board only, which home wrote each line."""

    item: str
    rows: list  # BringRow, oldest first
    homes: int
    quantity: int
    notes: list
    mine: bool
    # (BringRow, home label) for each line: filled for the committee and the
    # board, empty for everyone else (who do not see which home added what).
    detail: list

    @property
    def many_homes(self) -> bool:
        return self.homes > 1


def other_key(item: str) -> str:
    """Same name whatever the case or spacing."""
    return " ".join((item or "").split()).casefold()


def _home_keys(person_ids) -> dict:
    """person id -> (lot id, label) of their first current home."""
    from community.models import Ownership

    out: dict = {}
    with system_access("bring list: homes"):
        rows = (
            Ownership.objects.active()
            .filter(person_id__in=list(person_ids))
            .select_related("lot")
            .order_by("lot__number", "pk")
        )
        for o in rows:
            out.setdefault(o.person_id, (o.lot_id, _lot_label(o.lot)))
    return out


def group_others(rows: list, user, event: Event) -> list[OtherGroup]:
    """Combine same-named lines (no wanted item) into one entry each. Other
    owners see the item and how many homes bring it, never which; the
    committee running the event and the board also see each line's home."""
    names = can_see_names(user, event)
    homes = _home_keys({r.line.person_id for r in rows}) if rows else {}
    groups: dict = {}
    for r in rows:
        groups.setdefault(other_key(r.line.item), []).append(r)
    out = []
    for lines in groups.values():
        keys = set()
        detail = []
        for r in lines:
            lot_id, label = homes.get(r.line.person_id, (None, r.who))
            if r.line.assigned_lot_id:
                lot_id, label = r.line.assigned_lot_id, label if lot_id else r.who
            keys.add(("lot", lot_id) if lot_id else ("person", r.line.person_id))
            # Lines a committee member wrote already read "Added by <name>".
            detail.append((r, label))
        out.append(
            OtherGroup(
                item=lines[0].line.item.strip(),
                rows=lines,
                homes=len(keys),
                quantity=sum(r.line.quantity for r in lines),
                notes=sorted({r.line.note for r in lines if r.line.note}),
                mine=any(r.mine for r in lines),
                detail=detail if names else [],
            )
        )
    return out


def line_for_user(pk: int, user) -> BringItem:
    """A bring-list line on an event this person can see; else 404."""
    with system_access("bring list: line"):
        line = BringItem.objects.select_related("event", "event__hosted_by").filter(pk=pk).first()
    if line is None or line.removed:
        raise Http404
    if not Event.objects.for_user(user).filter(pk=line.event_id).exists():
        raise Http404
    return line


# --- Announcements (no board sign-off) ---------------------------------------------------------


def publish_announcement(
    event: Event, *, title: str, body: str, actor, request=None
) -> Announcement:
    """The committee announces one of its own events to everyone: published
    at once, emailed under the committee's sender name, replies going to
    the committee."""
    if not can_manage_event(actor, event):
        raise PermissionDenied("event")
    if not policy.can(actor, "social.announce"):
        raise PermissionDenied("announce")
    _refuse_read_only(actor)
    if event.hosted_by_id is None:
        raise SocialError("Save the event once with the full form, then you can announce it.")
    if event.audience != Audience.MEMBERS:
        raise SocialError(ANNOUNCE_VISIBLE_WORDS)
    title = _text(title, TITLE_MAX, "a title", required=True)
    body = _text(body, ANNOUNCEMENT_BODY_MAX, "the message", required=True, one_line=False)
    with transaction.atomic():
        announcement = Announcement.objects.create(
            title=title,
            body=body,
            audience=Audience.MEMBERS,
            published_by=actor,
            from_committee=event.hosted_by,
            event=event,
        )
        record_event(
            "announcement.published",
            actor=actor,
            request=request,
            target=announcement,
            metadata={
                "audience": Audience.MEMBERS,
                "urgent": False,
                "expires": False,
                "committee_id": event.hosted_by_id,
                "event_id": event.pk,
            },
        )
        from comms.tasks import email_committee_announcement

        pk = announcement.pk
        transaction.on_commit(lambda: email_committee_announcement.defer(announcement_id=pk))
    return announcement


def committee_recipients() -> list[tuple[str, object]]:
    """(address, person) for everyone who sees community announcements:
    each active login's own address and the extra notice addresses its
    person chose."""
    from accounts.models import User
    from community.models import ContactMethod, ContactMethodKind

    out: list[tuple[str, object]] = []
    seen: set[str] = set()
    with system_access("committee email recipients"):
        users = [
            u
            for u in User.objects.filter(is_active=True).select_related("person")
            if policy.can(u, "announcement.view")
        ]
        for u in users:
            person = getattr(u, "person", None)
            addresses = [u.email]
            if person is not None:
                addresses += list(
                    ContactMethod.objects.filter(
                        person=person, kind=ContactMethodKind.EMAIL, notices=True
                    ).values_list("value", flat=True)
                )
            for address in addresses:
                key = (address or "").strip().lower()
                if key and key not in seen:
                    seen.add(key)
                    out.append((address, person))
    return out


def owners_without_sign_in() -> list[tuple[str, object]]:
    """(address, person) for current owners who chose email and have no working sign-in (a
    login is optional, D-NOLOGIN), with the notice addresses they gave: a link would show
    them nothing."""
    from community.models import ContactProfile, Ownership, Person
    from community.services import email_on_file, notice_emails
    from payments.pay_codes import signed_up

    out: dict[str, tuple[str, object]] = {}
    with system_access("committee email: owners without a sign-in"):
        chose = ContactProfile.objects.filter(electronic_notice_consent=True).values("person_id")
        people = list(
            Person.objects.filter(
                pk__in=Ownership.objects.active().values("person_id"),
            )
            .filter(pk__in=chose)
            .select_related("user")
            .order_by("pk")
        )
        signs_in = signed_up([p.user_id for p in people if p.user_id and p.user.is_active])
        for person in people:
            address = email_on_file(person)  # none while their login is switched off
            if not address or person.user_id in signs_in:
                continue
            for each in (address, *notice_emails(person)):
                out.setdefault(each.strip().lower(), (each, person))
    return list(out.values())


def email_announcement(announcement: Announcement) -> int:
    """Its title and a link, or the whole text to owners who have no sign-in."""
    from core.site_name import short_name

    link = settings.PORTAL_BASE_URL + reverse("announcement_detail", args=[announcement.pk])
    committee = announcement.from_committee
    # Only with the association inbox does a reply reach the committee's
    # conversation; without it a reply goes to the sending address (review
    # CI-014), so the email does not promise it.
    replies = (
        f"Replies to this email go to the {committee.name} committee.\n\n" if _inbox_ready() else ""
    )
    start, end = (
        f"The {committee.name} committee posted an announcement on the "
        f"{settings.SITE_NAME} website:\n\n  {single_line(announcement.title)}\n\n",
        f"{replies}-- \n{settings.SITE_NAME}",
    )
    body = f"{start}Read it here (sign in first):\n{link}\n\n{end}"
    whole = f"{start}{announcement.body}\n\n{end}"
    subject = f"[{short_name()}] {single_line(announcement.title)}"[:200]
    no_sign_in = owners_without_sign_in()
    has_whole = {address.strip().lower() for address, _ in no_sign_in}
    linked = [r for r in committee_recipients() if r[0].strip().lower() not in has_whole]
    return _send_from_committee(committee, linked, subject, body) + _send_from_committee(
        committee, no_sign_in, subject, whole
    )


def _inbox_ready() -> bool:
    from comms import inbox

    return inbox.feature_on() and bool(inbox.configured_reply_address())


def _send_from_committee(committee, recipients, subject: str, body: str) -> int:
    """One email per address, From the committee's sender name (the
    association's own address), each with its own reply address on that
    person's conversation with the committee when the inbox is set up."""
    from django.core.mail import EmailMessage

    from comms import inbox
    from core.email import mail_about
    from governance.committee_settings import from_address

    sender = from_address(committee)
    inbox_ready = _inbox_ready()
    sent = 0
    for address, person in recipients:
        if person is None:
            person = _person_for_address(address)
        reply_to = []
        about = None
        if person is not None:
            conversation = conversation_for(committee, person)
            about = conversation.pk
            if inbox_ready:
                reply = inbox.reply_address(person, "committee_mail", conversation.pk)
                if reply:
                    reply_to = [reply]
        message = EmailMessage(subject, body, sender, [address], reply_to=reply_to or None)
        if about is not None:
            with mail_about(inbox.thread_about("committee_mail"), about):
                message.send(fail_silently=True)
        else:
            message.send(fail_silently=True)
        sent += 1
    return sent


def _person_for_address(address: str):
    from accounts.models import User

    with system_access("committee email person"):
        user = User.objects.filter(email__iexact=address).select_related("person").first()
    return getattr(user, "person", None) if user is not None else None


# --- Conversations: replies to the committee's emails ------------------------------------------


def conversation_for(committee, person):
    """The one conversation between ``person`` and ``committee`` (made on
    first use)."""
    from governance.models import CommitteeConversation

    with system_access("committee conversation"):
        found = CommitteeConversation.objects.filter(committee=committee, person=person).first()
        if found is not None:
            return found
        try:
            with transaction.atomic():
                return CommitteeConversation.objects.create(committee=committee, person=person)
        except IntegrityError:
            return CommitteeConversation.objects.get(committee=committee, person=person)


def conversation_for_user(pk: int, user):
    """The conversation, through its scoping: one's own, or one of a
    committee one may open. 404 otherwise."""
    from governance.models import CommitteeConversation
    from governance.services import can_view_committee

    found = (
        CommitteeConversation.objects.for_user(user)
        .select_related("committee", "person")
        .filter(pk=pk)
        .first()
    )
    if found is None:
        raise Http404
    own = found.person_id == policy.roles_for(user).person_id
    if not own and not can_view_committee(user, found.committee):
        raise Http404
    return found


def _side(conversation, user) -> str:
    """'person', 'committee' or ''."""
    from governance.services import can_view_committee

    if user is SYSTEM:
        return "committee"
    if conversation.person_id == policy.roles_for(user).person_id:
        return "person"
    if can_view_committee(user, conversation.committee):
        return "committee"
    return ""


def conversation_access(conversation, user) -> tuple[bool, bool]:
    """(read, post). The person reads and writes their own (not while their
    login is read-only); the committee's members answer (committee.reply);
    the board, manager and auditor read every one, the board answers."""
    side = _side(conversation, user)
    if side == "person":
        groups = policy.roles_for(user).groups
        may = bool(groups & (policy.RESIDENTS | {policy.BOARD}))
        return True, may
    if side == "committee":
        committee = conversation.committee
        post = (
            committee.active
            and policy.can(user, "committee.reply")
            and (is_member_of(user, committee) or policy.can(user, "committee.manage"))
        )
        return True, bool(post)
    return False, False


def committee_voice(committee) -> str:
    """How the committee signs to the person: its sender name, else
    "<name> committee"."""
    return committee.sender_name or f"{committee.name} committee"


def conversation_byline(message, viewer, *, mine: bool) -> dict:
    from core.people import display_name
    from governance.models import CommitteeConversation

    out = {
        "who": "",
        "tag": "",
        "by_email": bool(message.inbound_email_id),
        "email_mark": "",
        "sender": "",
        "added": "",
        "after_closed": False,
    }
    with system_access("conversation byline"):
        conversation = (
            CommitteeConversation.objects.select_related("committee", "person")
            .filter(pk=message.subject_id)
            .first()
        )
    if conversation is None:
        return out
    from_person = message.author_id == conversation.person.user_id
    viewer_side = _side(conversation, viewer) if viewer is not None else ""
    if mine:
        out["who"] = "You"
    elif from_person:
        out["who"] = conversation.person.display_name
    elif viewer_side == "person":
        out["who"] = committee_voice(conversation.committee)
    else:
        out["who"] = display_name(message.author)
        out["tag"] = f"Sent for the {conversation.committee.name} committee"
    return out


def after_conversation_post(conversation, message, *, actor) -> None:
    """Tell the other side (never the text): the person's message goes to
    the committee's members; a committee answer goes to the person, From
    the committee's sender name, with their own reply address."""
    from core.site_name import short_name

    committee = conversation.committee
    link = settings.PORTAL_BASE_URL + reverse("committee_conversation", args=[conversation.pk])
    from_person = actor is not SYSTEM and conversation.person.user_id == actor.pk
    if from_person:
        _notify_members(conversation, exclude=actor)
        return
    user = conversation.person.user if conversation.person.user_id else None
    if user is None or not user.is_active:
        return
    subject = f"[{short_name()}] The {committee.name} committee answered you"[:200]
    body = (
        f"The {committee.name} committee answered your message.\n\n"
        f"Read the answer (sign in first):\n{link}#msg-{message.pk}\n\n-- \n{settings.SITE_NAME}"
    )
    transaction.on_commit(
        lambda: _send_from_committee(committee, [(user.email, conversation.person)], subject, body)
    )


def _notify_members(conversation, *, exclude=None) -> None:
    from comms.threads import _send
    from governance.services import committee_members

    with system_access("committee conversation emails"):
        emails = {
            m.person.user.email
            for m in committee_members(conversation.committee)
            if m.person.user_id and m.person.user.is_active
        }
    if exclude is not None:
        emails.discard(exclude.email)
    _send("committee_mail", conversation, emails, board=False, event="message")


def conversations_of(committee, user) -> list:
    """The committee's conversations, newest message first, for its
    members and the board side."""
    from django.db.models import Max, OuterRef, Subquery

    from comms.models import ThreadMessage
    from governance.models import CommitteeConversation
    from governance.services import can_view_committee

    if not can_view_committee(user, committee):
        raise PermissionDenied("committee")
    with system_access("committee conversations"):
        last = (
            ThreadMessage.objects.filter(subject_kind="committee_mail", subject_id=OuterRef("pk"))
            .values("subject_id")
            .annotate(at=Max("created_at"))
            .values("at")
        )
        rows = (
            CommitteeConversation.objects.filter(committee=committee)
            .annotate(last_at=Subquery(last))
            .filter(last_at__isnull=False)
            .select_related("person")
            .order_by("-last_at", "-pk")
        )
        return list(rows[:200])


# --- Common-area bookings for an event (decision 3) --------------------------------------------


def bookable_events(user) -> list:
    """The upcoming (not canceled) Social events of the committees this
    person may book common areas for: a committee booking names one."""
    committees = bookable_committees(user)
    if not committees:
        return []
    today = timezone.localdate()
    start_of_today = timezone.make_aware(datetime.datetime.combine(today, datetime.time.min))
    rows = Event.objects.filter(
        hosted_by__in=committees, cancelled=False, category=EventCategory.SOCIAL
    ).select_related("hosted_by")
    out = []
    for event in rows.order_by("starts_at", "id"):
        last = event.ends_at or event.starts_at
        if last >= start_of_today:
            out.append(event)
    return out


def bookable_committees(user) -> list:
    """Committees this person may book common areas for: the active social
    committees they are a member of (a committee booking skips the home's
    monthly limit, so only a committee that runs events has one; review
    CI-014)."""
    from governance.models import Committee, CommitteeKind

    ids = policy.roles_for(user).committee_ids if user is not SYSTEM else frozenset()
    return list(
        Committee.objects.filter(pk__in=ids, active=True, kind=CommitteeKind.SOCIAL).order_by(
            "name"
        )
    )
