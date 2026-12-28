"""Event RSVPs and volunteer sign-ups on the community calendar.

The only supported way to change answers, slots and sign-ups. Every function
checks permission itself and locks what it changes.

* The board or manager turns RSVPs on for an event: an optional headcount
  cap (people going, guests included), guests each person may bring, a
  deadline (default: when the event starts) and an optional reminder email
  the day before for people going.
* Owners, household members and tenants who can see the event answer
  Going / Maybe / Not going, one answer per person, changeable until the
  deadline. Past the deadline nothing changes; at the cap "Going" is refused.
* Volunteer slots ("Bring a dessert") each have a capacity. Sign-ups lock
  the slot row, so concurrent sign-ups never overfill it.
* Other owners see counts only. Names, guests and the CSV export are for the
  board (``event.rsvp_names``). Former owners (read-only logins) cannot answer.
* RSVPs are not legal records: answers are changed in place, with history.
"""

from __future__ import annotations

import contextlib
import datetime
from dataclasses import dataclass

from django.conf import settings
from django.core.exceptions import PermissionDenied
from django.db import IntegrityError, transaction
from django.urls import reverse
from django.utils import timezone
from django.utils.crypto import salted_hmac

from audit.services import record_event
from comms.models import (
    RSVP_EXTRA_MAX,
    Event,
    EventRsvp,
    EventRsvpHousehold,
    RsvpAnswer,
    VolunteerSignup,
    VolunteerSlot,
)
from core import policy
from core.policy import SYSTEM, require
from core.scoping import system_access
from core.site_name import short_name
from core.text import single_line

MAX_GUESTS_LIMIT = 20
MAX_SLOTS_PER_EVENT = 50


class RsvpError(ValueError):
    """An answer or sign-up that breaks a rule. The message is safe to show."""


def _user(actor):
    return None if actor is SYSTEM else actor


def _refuse_read_only(actor) -> None:
    from community.services import _refuse_read_only

    _refuse_read_only(actor)


def _person_id(actor) -> int:
    person_id = policy.roles_for(actor).person_id
    if person_id is None:
        raise PermissionDenied("no_person")
    return person_id


def _visible_event(event: Event, actor) -> Event:
    """The event as this person may see it, locked for the change."""
    found = Event.objects.for_user(actor).select_for_update().filter(pk=event.pk).first()
    if found is None:
        raise PermissionDenied("event_not_visible")
    return found


def _check_open(event: Event) -> None:
    if event.cancelled:
        raise RsvpError("This event was canceled.")
    if timezone.now() >= event.answers_close_at:
        when = timezone.localtime(event.answers_close_at)
        raise RsvpError(
            f"Answers closed on {when:%b} {when.day}, {when:%Y} at "
            f"{when.strftime('%I:%M %p').lstrip('0')}."
        )


# --- Setting up an event (board or manager) ----------------------------------------


def can_manage(actor, event: Event) -> bool:
    """The board or manager (event.rsvp_manage), or, for a Social event a
    committee runs, that committee's members (comms.social, 0.72.0)."""
    if actor is SYSTEM or policy.can(actor, "event.rsvp_manage"):
        return True
    from comms import social

    return social.can_manage_event(actor, event)


def _require_manage(actor, event: Event) -> None:
    if actor is SYSTEM or policy.can(actor, "event.rsvp_manage"):
        require(actor, "event.rsvp_manage")
        return
    from comms import social

    if not social.can_manage_event(actor, event):
        raise PermissionDenied("event.rsvp_manage")
    _refuse_read_only(actor)


def can_see_names(user, event: Event) -> bool:
    from comms import social

    return social.can_see_names(user, event)


def save_settings(
    event: Event,
    *,
    enabled: bool,
    cap: int | None = None,
    max_guests: int = 0,
    deadline=None,
    remind: bool = False,
    actor,
    request=None,
) -> Event:
    _require_manage(actor, event)
    if cap is not None and not 1 <= cap <= 10_000:
        raise RsvpError("The headcount limit must be between 1 and 10,000, or left empty.")
    if not 0 <= (max_guests or 0) <= MAX_GUESTS_LIMIT:
        raise RsvpError(f"Guests each person may bring: 0 to {MAX_GUESTS_LIMIT}.")
    with transaction.atomic():
        event = Event.objects.select_for_update().get(pk=event.pk)
        if event.cancelled:
            raise RsvpError("This event was canceled.")
        if deadline is not None and deadline > event.starts_at:
            raise RsvpError("The RSVP deadline cannot be after the event starts.")
        if remind and not event.rsvp_remind:
            event.rsvp_reminded_at = None
        event.rsvp_enabled = bool(enabled)
        event.rsvp_cap = cap
        event.rsvp_max_guests = max_guests or 0
        event.rsvp_deadline = deadline
        event.rsvp_remind = bool(remind)
        event.save(
            update_fields=[
                "rsvp_enabled",
                "rsvp_cap",
                "rsvp_max_guests",
                "rsvp_deadline",
                "rsvp_remind",
                "rsvp_reminded_at",
            ]
        )
        record_event(
            "event.rsvp_settings_saved",
            actor=_user(actor),
            request=request,
            target=event,
            metadata={
                "enabled": event.rsvp_enabled,
                "cap": event.rsvp_cap,
                "max_guests": event.rsvp_max_guests,
                "remind": event.rsvp_remind,
            },
        )
    return event


def add_slot(event: Event, *, title: str, capacity: int, actor, request=None) -> VolunteerSlot:
    _require_manage(actor, event)
    title = single_line(title)[:200]
    if not title:
        raise RsvpError("Say what the volunteers will do.")
    if not 1 <= int(capacity or 0) <= 500:
        raise RsvpError("Each slot needs room for 1 to 500 people.")
    with transaction.atomic():
        event = Event.objects.select_for_update().get(pk=event.pk)
        if event.cancelled:
            raise RsvpError("This event was canceled.")
        if VolunteerSlot.objects.filter(event=event, removed=False).count() >= MAX_SLOTS_PER_EVENT:
            raise RsvpError(f"{MAX_SLOTS_PER_EVENT} slots is the most for one event.")
        slot = VolunteerSlot.objects.create(
            event=event, title=title, capacity=int(capacity), created_by=_user(actor)
        )
        record_event(
            "event.slot_added",
            actor=_user(actor),
            request=request,
            target=slot,
            metadata={"event_id": event.pk, "capacity": slot.capacity},
        )
    return slot


def remove_slot(slot: VolunteerSlot, *, actor, request=None) -> VolunteerSlot:
    """Hide a slot. Its sign-ups stay in the database as a record."""
    _require_manage(actor, slot.event)
    with transaction.atomic():
        slot = VolunteerSlot.objects.select_for_update().get(pk=slot.pk)
        if slot.removed:
            raise RsvpError("That slot was already removed.")
        slot.removed = True
        slot.save(update_fields=["removed"])
        record_event(
            "event.slot_removed",
            actor=_user(actor),
            request=request,
            target=slot,
            metadata={"event_id": slot.event_id},
        )
    return slot


# --- Answering ---------------------------------------------------------------------


def _going_total(event: Event) -> int:
    return tally(event)["going"]


def answer(event: Event, *, answer: str, guests: int = 0, actor, request=None) -> EventRsvp:
    """Record or change this person's own answer (the single-person path the
    demo data and older callers use; the event page saves the household's
    RSVP through ``save_household``). Guests count only with Going."""
    _refuse_read_only(actor)
    require(actor, "event.rsvp")
    if answer not in RsvpAnswer.values:
        raise RsvpError("Choose Going, Maybe or Not going.")
    try:
        guests = int(guests or 0)
    except (TypeError, ValueError) as exc:
        raise RsvpError("Enter the number of guests as a whole number.") from exc
    if answer != RsvpAnswer.GOING:
        guests = 0
    person_id = _person_id(actor)
    with transaction.atomic():
        # Locking the event serializes answers, so the cap holds under load.
        event = _visible_event(event, actor)
        if not event.rsvp_enabled:
            raise RsvpError("This event is not taking RSVPs.")
        _check_open(event)
        if guests < 0:
            raise RsvpError("Guests cannot be negative.")
        if guests > event.rsvp_max_guests:
            if event.rsvp_max_guests == 0:
                raise RsvpError("This event is for residents only; guests are not included.")
            raise RsvpError(
                f"Each person may bring up to {event.rsvp_max_guests} "
                f"guest{'s' if event.rsvp_max_guests != 1 else ''}."
            )
        row = (
            EventRsvp.objects.unscoped("own rsvp").filter(event=event, person_id=person_id).first()
        )
        before = _going_total(event) if event.rsvp_cap is not None else 0
        if row is None:
            row = EventRsvp(event=event, person_id=person_id)
        row.answer = answer
        row.guests = guests
        row.updated_at = timezone.now()
        row.changed_by = _user(actor)
        row.save()
        if answer == RsvpAnswer.GOING and event.rsvp_cap is not None:
            after = _going_total(event)
            if after > event.rsvp_cap and after > before:
                # Undo this answer (the transaction rolls back) with a plain refusal.
                room = max(event.rsvp_cap - (after - 1 - guests), 0)
                if room == 0:
                    raise RsvpError("This event is full. You can still answer Maybe.")
                raise RsvpError(
                    f"Only {room} place{'s' if room != 1 else ''} left, counting you and "
                    "your guests."
                )
        # Every change is audited (found by the simulation, 0.47.0): the answer
        # and head count only, never who else is going.
        record_event(
            "event.rsvp_answered",
            actor=_user(actor),
            request=request,
            target=event,
            metadata={"answer": answer, "guests": guests},
        )
    return row


def own_answer(event: Event, user) -> EventRsvp | None:
    person_id = policy.roles_for(user).person_id
    if person_id is None:
        return None
    return EventRsvp.objects.for_user(user).filter(event=event, person_id=person_id).first()


# --- Households (owner 2026-12-05, 0.77.0) -----------------------------------------------------
#
# A household is the people who share a home's account and may see it: the
# owners on the deed with the account's household members (the owners'
# side), or that home's tenants (the tenants' side). Anyone in it with a
# login may answer for the others, and they may change it back; the other
# adult is emailed when their answer is changed for them. Since the owner request
# of 2026-12-07 the household lists everyone on the deed and the
# account's authorized contacts whatever their ownership type, with or
# without a login (someone without one is answered for by the others).
# Guests and family who are not on the home's record are numbers only
# ("Adults and teens", "Kids 5-12", "Under 5"), never names or ages.
# Nobody answers for another household.

EXTRA_FIELDS = (
    ("adults", "Adults and teens"),
    ("kids", "Kids 5\u201312"),
    ("under5", "Under 5"),
)


@dataclass
class Member:
    person_id: int
    name: str
    user: object | None
    is_me: bool
    may_answer: bool
    row: EventRsvp | None = None
    # Owner 2026-12-07: someone in the home without a portal login
    # (or whose login cannot be used) is still listed and answered for by
    # the others; "why_not" says why someone listed cannot be answered for.
    has_login: bool = True
    why_not: str = ""

    @property
    def answer(self) -> str:
        return self.row.answer if self.row else ""


@dataclass
class Household:
    lot_id: int
    tenant: bool
    label: str
    members: list[Member]
    extras: EventRsvpHousehold | None = None

    @property
    def key(self) -> str:
        return household_key(self.lot_id, self.tenant)

    @property
    def answering(self) -> list[Member]:
        """The people in the home the viewer may answer for (themselves
        first): everyone connected to the home who may come to the event,
        whatever their ownership type and whether or not they have a login
        (owner 2026-12-07)."""
        return sorted(
            (m for m in self.members if m.may_answer),
            key=lambda m: (not m.is_me, m.name, m.person_id),
        )

    @property
    def not_answering(self) -> list[Member]:
        """People of the home who are listed but cannot be answered for
        here (for example a login that is suspended, or a committee-only
        event they are not invited to); the reason shown is the same for
        all (``CANNOT_ANSWER``)."""
        return sorted(
            (m for m in self.members if not m.may_answer),
            key=lambda m: (m.name, m.person_id),
        )

    @property
    def with_logins(self) -> list[Member]:
        """The people answered for who have a login of their own (the
        "other adult" emailed when their answer is changed for them)."""
        return [m for m in self.answering if m.has_login]


def household_key(lot_id: int, tenant: bool) -> str:
    return f"{int(lot_id)}-{'t' if tenant else 'o'}"


def _parse_key(value) -> tuple[int, bool] | None:
    text = str(value or "")
    lot, _, side = text.partition("-")
    if not lot.isdigit() or side not in ("o", "t") or len(lot) > 9:
        return None
    return int(lot), side == "t"


def _household_person_ids(lot_id: int, tenant: bool) -> list[int]:
    """Who is in the household today (read with the system's access, like
    ``core.policy`` reads roles): the owners on the deed and the open
    account's household members, or the open account's tenants."""
    from community.models import AccountContact, ContactKind, Ownership, open_account_q

    with system_access("rsvp household members"):
        contacts = AccountContact.objects.active().filter(open_account_q(), account__lot_id=lot_id)
        if tenant:
            return sorted(
                set(contacts.filter(kind=ContactKind.TENANT).values_list("person_id", flat=True))
            )
        owners = (
            Ownership.objects.active().filter(lot_id=lot_id).values_list("person_id", flat=True)
        )
        authorized = contacts.filter(kind=ContactKind.AUTHORIZED).values_list(
            "person_id", flat=True
        )
        return sorted(set(owners) | set(authorized))


def _household_since(lot_id: int, tenant: bool):
    """The day the household as it is today began: the open account's
    opening (accounts are per ownership period) for the owners' side, the
    earliest current tenant's start for the tenants' side. None when there
    is no current household. A household's saved counts and answers from
    before that day belong to the people who lived there before (0.77.0
    review R-1: a sale or a new tenancy starts fresh)."""
    from community.models import Account, AccountContact, ContactKind

    with system_access("rsvp household start"):
        account = Account.objects.active().filter(lot_id=lot_id).order_by("-opened_on").first()
        if account is None:
            return None
        if not tenant:
            return account.opened_on
        starts = (
            AccountContact.objects.active()
            .filter(account=account, kind=ContactKind.TENANT)
            .values_list("start_date", flat=True)
        )
        return min(starts, default=None)


def _current(stamp, since) -> bool:
    """A household row saved on or after the household began."""
    return since is not None and stamp is not None and timezone.localdate(stamp) >= since


def _lot_label(lot_id: int, tenant: bool) -> str:
    from community.models import Lot

    # Homes and their addresses are public within the community (D96).
    with system_access("rsvp household label"):
        lot = Lot.objects.filter(pk=lot_id).only("street_address", "number").first()
    label = (lot.street_address or f"Lot {lot.number}") if lot else "A home"
    return f"{label} (tenants)" if tenant else label


def _may_answer(user, event: Event) -> bool:
    """A login that may RSVP and can see this event."""
    if user is None or not user.is_active:
        return False
    if not policy.can(user, "event.rsvp"):
        return False
    from community.services import _refuse_read_only

    try:
        _refuse_read_only(user)
    except PermissionDenied:
        return False
    return Event.objects.for_user(user).filter(pk=event.pk).exists()


def _invited_without_login(person_id: int, event: Event) -> bool:
    """Someone in the home without a usable login is invited when everyone
    in the community sees the event, or, for a committee-only event, when
    they are a current member of that committee. Never a board-only event
    (only the board, manager and auditor see those)."""
    from comms.models import Audience

    if event.audience == Audience.MEMBERS:
        return True
    if event.audience == Audience.COMMITTEE and event.committee_id:
        from governance.services import committee_members

        with system_access("rsvp household: committee members"):
            return any(m.person_id == person_id for m in committee_members(event.committee))
    return False


# Why someone in the home is listed but not answerable: the same words
# whatever the reason (a suspended login, or an event they don't see).
CANNOT_ANSWER = "can't be answered for here"


def _member_for(p, event: Event, me: int) -> tuple[bool, bool, str]:
    """(has_login, may_answer, why_not) for one person of the household.
    Ownership type (sole, joint, trust, entity) plays no part: everyone on
    the deed and the account's authorized contacts are the household."""
    if p.pk == me:
        return True, True, ""
    if p.user is not None:
        if not p.user.is_active:
            # The board switched the login off: nobody answers in its name.
            # One neutral reason for every case (0.82.0 review R-4): the
            # household is never told of a board access decision.
            return True, False, CANNOT_ANSWER
        if _may_answer(p.user, event):
            return True, True, ""
        return True, False, CANNOT_ANSWER
    if _invited_without_login(p.pk, event):
        return False, True, ""
    return False, False, CANNOT_ANSWER


def households_for(user, event: Event) -> list[Household]:
    """The households this person answers with for this event: the homes
    they own or are a household member of (owners' side), and the homes
    they rent (tenants' side). Only for someone who may RSVP."""
    from community.models import Person

    if user is SYSTEM or not policy.can(user, "event.rsvp"):
        return []
    roles = policy.roles_for(user)
    me = roles.person_id
    if me is None:
        return []
    keys = [(lot, False) for lot in sorted(roles.owned_lot_ids | roles.authorized_lot_ids)]
    keys += [(lot, True) for lot in sorted(roles.tenant_lot_ids)]
    out = []
    for lot_id, tenant in keys:
        ids = _household_person_ids(lot_id, tenant)
        if me not in ids:
            continue
        with system_access("rsvp household members"):
            people = list(
                Person.objects.filter(pk__in=ids, merged_into__isnull=True).select_related("user")
            )
            rows = {
                r.person_id: r
                for r in EventRsvp.objects.filter(event=event, person_id__in=ids).select_related(
                    "changed_by"
                )
            }
            extras = EventRsvpHousehold.objects.filter(
                event=event, lot_id=lot_id, tenant=tenant
            ).first()
        if extras is not None and not _current(extras.updated_at, _household_since(lot_id, tenant)):
            extras = None  # the people who lived here before: start fresh (R-1)
        members = []
        for p in people:
            has_login, may, why_not = _member_for(p, event, me)
            members.append(
                Member(
                    person_id=p.pk,
                    name=p.display_name,
                    user=p.user,
                    is_me=p.pk == me,
                    may_answer=may,
                    row=rows.get(p.pk),
                    has_login=has_login,
                    why_not=why_not,
                )
            )
        out.append(Household(lot_id, tenant, _lot_label(lot_id, tenant), members, extras))
    return out


def _count(value, label: str) -> int:
    try:
        number = int(value or 0)
    except (TypeError, ValueError) as exc:
        raise RsvpError(f"{label}: enter a number from 0 to {RSVP_EXTRA_MAX}.") from exc
    if not 0 <= number <= RSVP_EXTRA_MAX:
        raise RsvpError(f"{label}: enter a number from 0 to {RSVP_EXTRA_MAX}.")
    return number


def save_household(
    event: Event,
    *,
    household: str,
    answers: dict,
    adults=0,
    kids=0,
    under5=0,
    actor,
    request=None,
) -> Household:
    """Save the household's RSVP: each listed person's answer (only people
    in the actor's own household who have a login and can see the event)
    and the counts of people coming who are not in the portal. Anything
    else is refused as out of scope (the view turns it into a 404)."""
    _refuse_read_only(actor)
    require(actor, "event.rsvp")
    me = _person_id(actor)
    counts_in = {
        "adults": _count(adults, EXTRA_FIELDS[0][1]),
        "kids": _count(kids, EXTRA_FIELDS[1][1]),
        "under5": _count(under5, EXTRA_FIELDS[2][1]),
    }
    clean = {}
    for person_id, value in (answers or {}).items():
        if value in (None, ""):
            continue
        if value not in RsvpAnswer.values:
            raise RsvpError("Choose Going, Maybe or Not going.")
        clean[int(person_id)] = value
    parsed = _parse_key(household)
    if parsed is None:
        raise PermissionDenied("household")
    changed_for_others = []
    with transaction.atomic():
        # Locking the event serializes answers, so the cap holds under load.
        event = _visible_event(event, actor)
        if not event.rsvp_enabled:
            raise RsvpError("This event is not taking RSVPs.")
        _check_open(event)
        found = next((h for h in households_for(actor, event) if h.key == household), None)
        if found is None:
            raise PermissionDenied("household")
        allowed = {m.person_id: m for m in found.answering}
        if any(pid not in allowed for pid in clean):
            raise PermissionDenied("household_member")
        if not clean and not any(m.row for m in found.answering):
            raise RsvpError("Choose Going, Maybe or Not going.")
        before = tally(event)
        now = timezone.now()
        with system_access("save household rsvp"):
            for member in found.answering:
                row = member.row
                value = clean.get(member.person_id)
                if row is None and value is None:
                    continue
                if row is None:
                    row = EventRsvp(event=event, person_id=member.person_id)
                changed = value is not None and row.answer != value
                tag = (
                    row.household_lot_id != found.lot_id
                    or row.household_tenant != found.tenant
                    or row.guests
                )
                if row.pk and not changed and not tag:
                    continue
                if value is not None:
                    row.answer = value
                # Guests from before 0.77.0 now live in the household's counts.
                row.guests = 0
                row.household_lot_id, row.household_tenant = found.lot_id, found.tenant
                if changed or row.pk is None:
                    row.updated_at, row.changed_by = now, _user(actor)
                    if member.person_id != me:
                        changed_for_others.append((member, row.answer))
                row.save()
            extras = found.extras
            if extras is None and any(counts_in.values()):
                # The home's one row may hold the counts of the people who
                # lived here before: used again, from zero, never shown.
                extras = EventRsvpHousehold.objects.filter(
                    event=event, lot_id=found.lot_id, tenant=found.tenant
                ).first() or EventRsvpHousehold(
                    event=event, lot_id=found.lot_id, tenant=found.tenant
                )
                for field_name, _label in EXTRA_FIELDS:
                    setattr(extras, field_name, 0)
            if extras is not None and any(getattr(extras, f) != v for f, v in counts_in.items()):
                for field_name, value in counts_in.items():
                    setattr(extras, field_name, value)
                extras.updated_at, extras.changed_by = now, _user(actor)
                extras.save()
        after = tally(event)
        after_mine = _household_people(after, found)
        if (
            event.rsvp_cap is not None
            and after["going"] > event.rsvp_cap
            and after["going"] > before["going"]
        ):
            room = max(event.rsvp_cap - (after["going"] - after_mine), 0)
            if room == 0:
                raise RsvpError("This event is full. You can still answer Maybe.")
            raise RsvpError(
                f"Only {room} place{'s' if room != 1 else ''} left, counting everyone in your "
                "household who is going."
            )
        mine_now = next(h for h in after["households"] if h["key"] == found.key)
        record_event(
            "event.rsvp_household_saved",
            actor=_user(actor),
            request=request,
            target=event,
            # Counts only: never who, never names.
            metadata={
                "going": mine_now["going_people"],
                "maybe": mine_now["maybe_people"],
                "not_going": mine_now["not_going"],
                "adults": counts_in["adults"],
                "kids": counts_in["kids"],
                "under5": counts_in["under5"],
                "for_others": len(changed_for_others),
            },
        )
        _tell_changed(event, actor, changed_for_others)
    return found


def cancel_household(event: Event, *, household: str, actor, request=None) -> Household:
    """ "Cancel our RSVP": everyone in the household who answered becomes Not
    going, and the household's counts go back to zero."""
    found = next((h for h in households_for(actor, event) if h.key == household), None)
    if found is None:
        raise PermissionDenied("household")
    answers = {m.person_id: RsvpAnswer.NOT_GOING for m in found.answering if m.row}
    if not answers:
        raise RsvpError("There is no RSVP to cancel.")
    return save_household(event, household=household, answers=answers, actor=actor, request=request)


def _household_people(result: dict, household: Household) -> int:
    """People going that this household adds to the head count."""
    for row in result["households"]:
        if row["key"] == household.key:
            return row["going_people"]
    return 0


def _tell_changed(event: Event, actor, changed: list) -> None:
    """Email the other adult whose answer was changed for them (after the
    change commits; weekly-digest choices honoured). The event's title, the
    new answer, who changed it and a link: nothing else."""
    if not changed:
        return
    from comms.notify import send_update
    from core.people import known_name

    link = settings.PORTAL_BASE_URL + reverse("event_detail", args=[event.pk]) + "#rsvp"
    title = single_line(event.title)
    full = known_name(actor)
    first = full.split(" ")[0] if full else ""
    who = f"{first} from your household" if first else "Someone in your household"
    for member, value in changed:
        email = getattr(member.user, "email", "")
        if not email:
            continue
        label = RsvpAnswer(value).label
        send_update(
            [email],
            subject=f"[{short_name()}] Your RSVP for {title} was changed"[:200],
            body=(
                f"{who} changed your RSVP for {title} to {label}.\n\n"
                f"To see it or change it back, sign in and open the event:\n{link}\n\n"
                f"-- \n{settings.SITE_NAME}"
            ),
            link=link,
        )


def last_changed(household: Household) -> tuple[str, object] | None:
    """("Name", when) of the latest change to the household's RSVP."""
    from core.people import display_name

    stamps = [(m.row.updated_at, m.row.changed_by) for m in household.members if m.row]
    if household.extras is not None:
        stamps.append((household.extras.updated_at, household.extras.changed_by))
    stamps = [s for s in stamps if s[1] is not None]
    if not stamps:
        return None
    when, user = max(stamps, key=lambda s: s[0])
    return display_name(user), when


def initial_extras(household: Household) -> dict:
    """The counts to show: the household's own, or (before its first save
    since 0.77.0) the guests its people brought, as adults."""
    if household.extras is not None:
        return {f: getattr(household.extras, f) for f, _label in EXTRA_FIELDS}
    guests = sum(m.row.guests for m in household.members if m.row and m.row.answer == "going")
    return {"adults": min(guests, RSVP_EXTRA_MAX), "kids": 0, "under5": 0}


# --- Totals and the head count ------------------------------------------------------------


def _left_before(event: Event, person_ids) -> set[int]:
    """Of these people, those who answered or took a slot for a coming event
    and may no longer answer (they sold their home, or their login is off).
    They can't change the answer themselves, so it stops counting: the places,
    the head count and the slot are free again (#706). An event that has
    started keeps its record as it was. People without a login (answered for
    by their household) are never dropped here."""
    if not person_ids or event.starts_at <= timezone.now():
        return set()
    from accounts.models import User

    with system_access("rsvp: who may still answer"):
        users = list(User.objects.filter(person__in=list(person_ids)).select_related("person"))
        return {
            u.person.pk
            for u in users
            if not (
                u.is_active
                and policy.can(u, "event.rsvp")
                and Event.objects.for_user(u).filter(pk=event.pk).exists()
            )
        }


def tally(event: Event) -> dict:
    """People by answer, and each household's part (the committee's head
    count). A household's people not in the portal count with its answer:
    Going when anyone in it is going, else Maybe when anyone may come.
    Answers from before 0.77.0 without a household are each their own."""
    with system_access("rsvp tally"):
        rows = list(EventRsvp.objects.filter(event=event).select_related("person").order_by("id"))
        extras = {(x.lot_id, x.tenant): x for x in EventRsvpHousehold.objects.filter(event=event)}
    left = _left_before(event, {r.person_id for r in rows})
    rows = [r for r in rows if r.person_id not in left]
    # R-1: answers and counts saved for a home by people who no longer live
    # there are their own (answers) or dropped (counts), never the new
    # household's.
    current: dict = {}

    def _now(lot_id, tenant):
        if (lot_id, tenant) not in current:
            current[(lot_id, tenant)] = (
                set(_household_person_ids(lot_id, tenant)),
                _household_since(lot_id, tenant),
            )
        return current[(lot_id, tenant)]

    extras = {k: x for k, x in extras.items() if _current(x.updated_at, _now(*k)[1])}
    groups: dict = {}
    for r in rows:
        in_household = (
            r.household_lot_id and r.person_id in _now(r.household_lot_id, r.household_tenant)[0]
        )
        key = (
            household_key(r.household_lot_id, r.household_tenant)
            if in_household
            else f"p{r.person_id}"
        )
        group = groups.setdefault(
            key,
            {
                "key": key,
                "lot_id": r.household_lot_id if in_household else None,
                "tenant": r.household_tenant if in_household else False,
                "rows": [],
            },
        )
        group["rows"].append(r)
    for lot_id, tenant in extras:
        groups.setdefault(
            household_key(lot_id, tenant),
            {"key": household_key(lot_id, tenant), "lot_id": lot_id, "tenant": tenant, "rows": []},
        )
    total = {
        "going": 0,
        "adults": 0,
        "kids": 0,
        "under5": 0,
        "maybe": 0,
        "not_going": 0,
        "households": [],
    }
    for group in groups.values():
        answers = [r.answer for r in group["rows"]]
        going = [r for r in group["rows"] if r.answer == RsvpAnswer.GOING]
        maybe = [r for r in group["rows"] if r.answer == RsvpAnswer.MAYBE]
        status = (
            RsvpAnswer.GOING
            if going
            else RsvpAnswer.MAYBE
            if maybe
            else RsvpAnswer.NOT_GOING
            if answers
            else ""
        )
        x = extras.get((group["lot_id"], group["tenant"])) if group["lot_id"] else None
        extra = {f: getattr(x, f) if x else 0 for f, _label in EXTRA_FIELDS}
        guests = sum(r.guests for r in going)
        adults_going = len(going) + guests
        part = {
            "key": group["key"],
            "lot_id": group["lot_id"],
            "tenant": group["tenant"],
            "status": status,
            "names": [r.person.display_name for r in group["rows"]],
            "members": len(group["rows"]),
            "going_count": len(going),
            "not_going": len(answers) - len(going) - len(maybe),
            "going_people": 0,
            "maybe_people": len(maybe),
            "adults": 0,
            "kids": 0,
            "under5": 0,
        }
        if status == RsvpAnswer.GOING:
            part.update(
                adults=adults_going + extra["adults"], kids=extra["kids"], under5=extra["under5"]
            )
            part["going_people"] = part["adults"] + part["kids"] + part["under5"]
        elif status == RsvpAnswer.MAYBE:
            part.update(
                adults=len(maybe) + extra["adults"], kids=extra["kids"], under5=extra["under5"]
            )
            part["maybe_people"] = part["adults"] + part["kids"] + part["under5"]
        part["people"] = part["adults"] + part["kids"] + part["under5"]
        total["going"] += part["going_people"]
        if status == RsvpAnswer.GOING:
            total["adults"] += part["adults"]
            total["kids"] += part["kids"]
            total["under5"] += part["under5"]
            # Someone in a going household who answered Maybe is still a maybe.
            total["maybe"] += len(maybe)
        else:
            total["maybe"] += part["maybe_people"]
        total["not_going"] += part["not_going"]
        if status:
            total["households"].append(part)
    return total


def head_count(event: Event, user) -> list[dict]:
    """The head count per household for the committee running the event and
    the board (who may see names): its home, answer and people by age."""
    if not can_see_names(user, event):
        require(user, "event.rsvp_names")
    from community.models import Lot

    parts = tally(event)["households"]
    lot_ids = {p["lot_id"] for p in parts if p["lot_id"]}
    with system_access("rsvp head count homes"):  # addresses are public within (D96)
        lots = {lot.pk: lot for lot in Lot.objects.filter(pk__in=lot_ids)}
    order = {RsvpAnswer.GOING: 0, RsvpAnswer.MAYBE: 1, RsvpAnswer.NOT_GOING: 2}
    for p in parts:
        lot = lots.get(p["lot_id"])
        if lot is not None:
            p["label"] = (lot.street_address or f"Lot {lot.number}") + (
                " (tenants)" if p["tenant"] else ""
            )
        else:
            p["label"] = ", ".join(p["names"])
        p["status_label"] = RsvpAnswer(p["status"]).label
        p["partial"] = p["status"] == RsvpAnswer.GOING and 0 < p["going_count"] < p["members"]
    return sorted(parts, key=lambda p: (order.get(p["status"], 3), p["label"].lower()))


# --- Volunteer slots ---------------------------------------------------------------


def sign_up(slot: VolunteerSlot, *, actor, request=None) -> VolunteerSignup:
    _refuse_read_only(actor)
    require(actor, "event.rsvp")
    person_id = _person_id(actor)
    with transaction.atomic():
        # Lock the slot first: two people taking its last place are serialized.
        slot = VolunteerSlot.objects.select_for_update().select_related("event").get(pk=slot.pk)
        event = _visible_event(slot.event, actor)
        if slot.removed:
            raise RsvpError("That slot was removed.")
        _check_open(event)
        with system_access("volunteer slot fill"):
            signups = VolunteerSignup.objects.filter(slot=slot)
            if signups.filter(person_id=person_id).exists():
                raise RsvpError("You are already signed up for this.")
            taken = set(signups.values_list("person_id", flat=True))
            if len(taken - _left_before(event, taken)) >= slot.capacity:
                raise RsvpError("That slot is full.")
        try:
            with transaction.atomic():
                signup = VolunteerSignup.objects.create(slot=slot, person_id=person_id)
        except IntegrityError as exc:
            raise RsvpError("You are already signed up for this.") from exc
        record_event(
            "event.volunteer_signed_up",
            actor=_user(actor),
            request=request,
            target=slot,
            metadata={"event_id": event.pk},
        )
        return signup


def leave(slot: VolunteerSlot, *, actor, request=None) -> None:
    _refuse_read_only(actor)
    require(actor, "event.rsvp")
    person_id = _person_id(actor)
    with transaction.atomic():
        slot = VolunteerSlot.objects.select_for_update().select_related("event").get(pk=slot.pk)
        event = _visible_event(slot.event, actor)
        _check_open(event)
        mine = VolunteerSignup.objects.for_user(actor).filter(slot=slot, person_id=person_id)
        found = mine.first()
        if found is None:
            raise RsvpError("You are not signed up for this.")
        found.delete()
        record_event(
            "event.volunteer_left",
            actor=_user(actor),
            request=request,
            target=slot,
            metadata={"event_id": event.pk},
        )


# --- What people see -----------------------------------------------------------------


@dataclass
class SlotView:
    slot: VolunteerSlot
    filled: int
    mine: bool
    names: list[str] | None = None

    @property
    def full(self) -> bool:
        return self.filled >= self.slot.capacity


def counts(event: Event) -> dict:
    """Counts only (no names): safe for every viewer of the event. People,
    not answers: everyone going plus the people coming with each household
    who are not in the portal (0.77.0)."""
    out = dict(tally(event))
    out.pop("households", None)
    out["headcount"] = out["going"]
    if event.rsvp_cap is not None:
        out["places_left"] = max(event.rsvp_cap - out["going"], 0)
    return out


def slots_for(event: Event, user) -> list[SlotView]:
    person_id = policy.roles_for(user).person_id
    names_ok = can_see_names(user, event)
    slots = list(VolunteerSlot.objects.filter(event=event, removed=False))
    with system_access("volunteer slot fill"):
        signups = list(
            VolunteerSignup.objects.filter(slot__in=slots).select_related("person").order_by("id")
        )
    left = _left_before(event, {s.person_id for s in signups})
    signups = [s for s in signups if s.person_id not in left]
    out = []
    for slot in slots:
        mine = [s for s in signups if s.slot_id == slot.pk]
        out.append(
            SlotView(
                slot=slot,
                filled=len(mine),
                mine=any(s.person_id == person_id for s in mine),
                names=[s.person.display_name for s in mine] if names_ok else None,
            )
        )
    return out


def answers_with_names(event: Event, user) -> list[EventRsvp]:
    """Every answer with the person's name: the board, and the members of
    the committee running a Social event (0.72.0). Only the answers the head
    count counts (``_left_before``)."""
    if not can_see_names(user, event):
        require(user, "event.rsvp_names")
    with system_access("rsvp names for the board"):
        rows = list(
            EventRsvp.objects.filter(event=event)
            .select_related("person")
            .order_by("answer", "person__display_name")
        )
    left = _left_before(event, {r.person_id for r in rows})
    return [r for r in rows if r.person_id not in left]


def export_rows(event: Event, user, request=None) -> tuple[list[str], list[list]]:
    """CSV rows for the board (names, answers, guests, volunteer slots);
    recorded in the audit log by the caller's CSV response."""
    if not can_see_names(user, event):
        require(user, "event.rsvp_names")
    header = ["Type", "Name", "Answer or slot", "Guests", "Updated"]
    rows = []
    for r in answers_with_names(event, user):
        rows.append(
            [
                "RSVP",
                r.person.display_name,
                r.get_answer_display(),
                r.guests,
                timezone.localtime(r.updated_at).strftime("%Y-%m-%d %H:%M"),
            ]
        )
    for view in slots_for(event, user):
        for name in view.names or []:
            rows.append(["Volunteer", name, view.slot.title, "", ""])
    return header, rows


def going_event_ids(user) -> set[int]:
    person_id = policy.roles_for(user).person_id
    if person_id is None:
        return set()
    return set(
        EventRsvp.objects.for_user(user)
        .filter(person_id=person_id, answer=RsvpAnswer.GOING)
        .values_list("event_id", flat=True)
    )


def my_upcoming(user, limit: int = 4) -> list[Event]:
    """Coming events this person said Going to, or volunteers at ("Events
    I'm going to" on the dashboard)."""
    if not policy.can(user, "event.rsvp"):
        return []
    person_id = policy.roles_for(user).person_id
    if person_id is None:
        return []
    ids = going_event_ids(user)
    ids |= set(
        VolunteerSignup.objects.for_user(user)
        .filter(person_id=person_id, slot__removed=False)
        .values_list("slot__event_id", flat=True)
    )
    return list(
        Event.objects.for_user(user).filter(
            pk__in=ids, cancelled=False, starts_at__gte=timezone.now()
        )[:limit]
    )


# --- Reminder the day before -------------------------------------------------------


def reminder_needed(args, user=None) -> bool:
    """Whether the event still takes place and ``user`` is still going (``core.reminders``)."""
    event = Event.objects.filter(
        pk=args[0], rsvp_enabled=True, cancelled=False, starts_at__gt=timezone.now()
    ).first()
    if event is None:
        return False
    # "home": somebody without a login, whose address may be another person's login.
    return user is None or "home" in args or user.email in _going_emails(event)


def send_reminders(now=None) -> int:
    """Email people going to events that start within a day, once per event,
    through comms.notify.send_update, never held for a weekly summary. The
    email holds the event title and a link only."""
    from comms.notify import send_update
    from core import reminders

    now = now or timezone.now()
    sent = 0
    due = Event.objects.filter(
        rsvp_enabled=True,
        rsvp_remind=True,
        rsvp_reminded_at__isnull=True,
        cancelled=False,
        starts_at__gt=now,
        starts_at__lte=now + timezone.timedelta(days=1),
    )
    for event in due:
        with transaction.atomic():
            event = Event.objects.select_for_update().get(pk=event.pk)
            if event.rsvp_reminded_at is not None:
                continue
            # Canceled, moved or its RSVP switched off since the list was read.
            soon = now < event.starts_at <= now + timezone.timedelta(days=1)
            needed = reminders.ref("event", event.pk)
            if not (soon and event.rsvp_remind and reminders.still(needed)):
                continue
            emails, no_login = _going(event)
            link = settings.PORTAL_BASE_URL + reverse("event_detail", args=[event.pk])
            title = single_line(event.title)
            body = (
                f"A quick reminder: you said you're going to {title} on "
                f"{when_words(event)}.\n\n"
                f"See the details, or change your answer if your plans have changed "
                f"(sign in first):\n{link}\n\n"
                f"-- \n{settings.SITE_NAME}"
            )
            subject = f"[{short_name()}] Reminder: {title}"
            # About tomorrow: a weekly summary would name it after it is over.
            send_update(
                emails,
                subject=subject,
                body=body,
                link=link,
                time_bound=True,
                reminder=needed,
            )
            send_update(
                no_login,
                subject=subject,
                body=(
                    f"A quick reminder: someone in your home said you're going to {title} on "
                    f"{when_words(event)}{at_place(event)}.\n\n-- \n{settings.SITE_NAME}"
                ),
                link=link,
                time_bound=True,
                reminder=reminders.ref("event", event.pk, "home"),
            )
            emails += no_login
            event.rsvp_reminded_at = now
            event.save(update_fields=["rsvp_reminded_at"])
            record_event("event.reminders_sent", target=event, metadata={"recipients": len(emails)})
            sent += len(emails)
    return sent


def when_words(event: Event) -> str:
    when = timezone.localtime(event.starts_at)
    return f"{when:%A, %B} {when.day} at {when.strftime('%I:%M %p').lstrip('0')}"


def at_place(event: Event) -> str:
    place = single_line(event.location)
    return f", at {place}" if place else ""


TELL_AFTER = datetime.timedelta(minutes=10)


def tell_going_changed(event: Event, changed, was) -> bool:
    """Email those going that the event's time or place changed (#687: they
    were only told of a cancellation). An event already reminded about, moved
    to later, is reminded about again; a move to within the next day is its
    own reminder. The caller holds the event's row. ``was``: its time and place before.
    An event that was and is more than a day away is told ``TELL_AFTER`` the first
    change, once: whoever corrects it five times sends one email (#777)."""
    if not {"starts_at", "location"} & set(changed):
        return False
    emails, no_login = _going(event)
    tomorrow = timezone.now() + timezone.timedelta(days=1)
    near = was[0] <= tomorrow
    was = [was[0].isoformat(), _place_mark(was[1])]
    soon = event.starts_at <= tomorrow
    moved = "starts_at" in changed
    if moved:
        told = soon and bool(emails or no_login)
        event.rsvp_reminded_at = timezone.now() if told else None
        event.save(update_fields=["rsvp_reminded_at"])
    if not emails and not no_login:
        return False
    if soon or near:  # people may be about to set out
        if (told_before := _forget_waiting(event)) is not None:  # they are told what is true now
            # What they last knew is from before the change nobody was told of yet (#810).
            was = told_before
            changed = _differs(event, was)
            if not changed:
                if moved:  # nobody was reminded of this day yet
                    event.rsvp_reminded_at = None
                    event.save(update_fields=["rsvp_reminded_at"])
                return False
        transaction.on_commit(lambda: _tell_now(event, changed, was, emails, no_login))
    else:
        _tell_later(event, was)
    return True


def _tell_now(event: Event, changed, was, emails, no_login) -> None:
    """At once; the worker tries again when the mail service took none of it."""
    from core.email import mail_tried

    with mail_tried() as counts:
        _email_change(event, changed, emails, no_login)
    if counts.lost:
        _tell_later(event, was)


def _forget_waiting(event: Event) -> list | None:
    """Drop the email that waits; the time and place its readers last knew, or None."""
    import json

    from django.db import connection

    with connection.cursor() as cursor:
        cursor.execute(
            "DELETE FROM procrastinate_jobs WHERE status = 'todo' AND queueing_lock = %s"
            " RETURNING args",
            [_waiting(event)],
        )
        row = cursor.fetchone()
    args = (json.loads(row[0]) if isinstance(row[0], str) else row[0]) if row else {}
    return args.get("was")


def _waiting(event: Event) -> str:
    return f"event-changed-{event.pk}"


def _place_mark(place: str) -> str:
    """Tells whether the place changed; the place itself (a home, at times) stays out of the
    job, whose arguments the server's log shows when it fails."""
    return salted_hmac("comms.rsvp.place", place or "").hexdigest()


def _tell_later(event: Event, was) -> None:
    from procrastinate.exceptions import AlreadyEnqueued

    from comms.tasks import tell_event_changed

    seconds = int(TELL_AFTER.total_seconds())
    job = tell_event_changed.configure(
        queueing_lock=_waiting(event), schedule_in={"seconds": seconds}
    )
    with contextlib.suppress(AlreadyEnqueued), transaction.atomic():  # one waits already
        job.defer(event_id=event.pk, was=was)


def _differs(event: Event, was: list) -> set[str]:
    """What is no longer as in ``was`` (the time and the place's mark)."""
    return {
        name
        for name, before, now in (
            ("starts_at", datetime.datetime.fromisoformat(was[0]), event.starts_at),
            ("location", was[1], _place_mark(event.location)),
        )
        if before != now
    }


def tell_changed_since(event_id: int, was: list) -> bool:
    """The worker's part of ``_tell_later``: what differs from before the first change."""
    event = Event.objects.filter(pk=event_id, cancelled=False).first()
    if event is None or event.starts_at <= timezone.now():
        return False
    changed = _differs(event, was)
    emails, no_login = _going(event)
    if not changed or not (emails or no_login):
        return False
    _email_change(event, changed, emails, no_login)
    return True


def _email_change(event: Event, changed, emails: list[str], no_login: list[str]) -> None:
    from comms.notify import send_update

    link = settings.PORTAL_BASE_URL + reverse("event_detail", args=[event.pk])
    title = single_line(event.title)
    what = "time" if "starts_at" in changed else "place"
    if {"starts_at", "location"} <= set(changed):
        what = "time and place"
    subject = f"[{short_name()}] New {what}: {title}"[:200]
    now_is = f"It is now {when_words(event)}{at_place(event)}."
    # About a day people planned for: never held for a weekly summary.
    send_update(
        emails,
        subject=subject,
        body=(
            f"The {what} of {title}, an event you said you're going to, has changed. {now_is}\n\n"
            "If you can't come any more, please change your answer (sign in first):\n"
            f"{link}\n\n-- \n{settings.SITE_NAME}"
        ),
        link=link,
        time_bound=True,
    )
    send_update(
        no_login,
        subject=subject,
        body=(
            f"The {what} of {title} has changed. Someone in your home said you're going. "
            f"{now_is}\n\n-- \n{settings.SITE_NAME}"
        ),
        link=link,
        time_bound=True,
    )


def _going(event: Event) -> tuple[list[str], list[str]]:
    """The addresses of those going: with a login, and without one (their home
    answered for them; the email on record, #687)."""
    from community.models import Person
    from community.services import email_on_file

    emails = _going_emails(event)
    with system_access("event reminder recipients without a login"):
        people = Person.objects.filter(
            pk__in=EventRsvp.objects.filter(event=event, answer=RsvpAnswer.GOING).values(
                "person_id"
            ),
            user__isnull=True,
            merged_into__isnull=True,
        )
        homes = _person_ids_with_a_home([p.pk for p in people])
        no_login = {
            email_on_file(p)
            for p in people
            if p.pk in homes and _invited_without_login(p.pk, event)
        }
    return emails, sorted(no_login - {""} - {e.lower() for e in emails})


def _person_ids_with_a_home(person_ids) -> set[int]:
    """Those of ``person_ids`` who still live in or own a home here (the
    caller reads with the system's access): someone who moved away after
    their home answered isn't written to."""
    from community.models import AccountContact, Ownership, open_account_q

    ids = set(
        Ownership.objects.active()
        .filter(person_id__in=person_ids)
        .values_list("person_id", flat=True)
    )
    return ids | set(
        AccountContact.objects.active()
        .filter(open_account_q(), person_id__in=person_ids)
        .values_list("person_id", flat=True)
    )


def is_over(event: Event) -> bool:
    return (event.ends_at or event.starts_at) <= timezone.now()


def tell_going_canceled(event: Event) -> None:
    """The board canceled an event people said they're going to (a
    committee's own is told by ``comms.social``, from the committee)."""
    from comms.notify import send_update

    if is_over(event):  # tidied up afterwards: nobody is still planning to go
        return
    emails, no_login = _going(event)
    link = settings.PORTAL_BASE_URL + reverse("event_detail", args=[event.pk])
    title = single_line(event.title)
    subject = f"[{short_name()}] Canceled: {title}"[:200]
    was = f"{title}, planned for {when_words(event)}, has been canceled."
    send_update(
        emails,
        subject=subject,
        body=(
            f"{was} You said you were going. We're sorry for the change.\n\n"
            f"See the details (sign in first):\n{link}\n\n-- \n{settings.SITE_NAME}"
        ),
        link=link,
        time_bound=True,
    )
    send_update(
        no_login,
        subject=subject,
        body=(
            f"{was} Someone in your home said you were going. We're sorry for the change.\n\n"
            f"-- \n{settings.SITE_NAME}"
        ),
        link=link,
        time_bound=True,
    )


def _going_emails(event: Event) -> list[str]:
    from accounts.models import User

    with system_access("event reminder recipients"):
        person_ids = EventRsvp.objects.filter(event=event, answer=RsvpAnswer.GOING).values_list(
            "person_id", flat=True
        )
        users = User.objects.filter(person__in=list(person_ids), is_active=True)
        # Only people who can still see the event and still may answer.
        return sorted(
            u.email
            for u in users
            if policy.can(u, "event.rsvp")
            and Event.objects.for_user(u).filter(pk=event.pk).exists()
        )
