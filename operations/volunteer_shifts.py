"""Volunteer shifts on a set date (D-VOLUNTEER-KINDS, owner 2026-12-22).

The second kind of volunteer activity: a clean-up day with shifts, each with
a time and a number of places. The rules are the owner's for turns
(D-VOLUNTEER), where they fit:

* the activity's committee, or the board, runs it: adds, changes and cancels
  shifts, puts people on and takes them off, files what was done;
* volunteering needs a login and the newest volunteer terms;
* people leave freely until ``back_out_hours`` (48) before the shift; after
  that they tell the runners, who take them off. There are no swaps: a shift
  has several places, so moving is leaving one and joining another;
* a shift still short close to its day: the backup list is asked, then the
  committee covers it. No paid vendor.

A calendar event keeps its own sign-ups for things to bring or do at a party
(``comms.rsvp``). A shift activity may name the event it belongs to, so each
page links to the other and nobody signs up twice. Audit events carry ids,
dates and counts only.
"""

from __future__ import annotations

import datetime

from django.db import transaction
from django.http import Http404
from django.utils import timezone

from audit.services import record_event
from core import policy, reminders
from core.locks import lock
from core.scoping import system_access
from operations import volunteering as vol
from operations.tasks import send_volunteer_replaced
from operations.volunteering import VolunteerError
from operations.volunteering_models import (
    ActivityKind,
    ActivityState,
    VolunteerActivity,
    VolunteerShift,
    VolunteerShiftPlace,
    VolunteerWorkRecord,
)

MAX_SHIFTS = 60  # not canceled, in one activity
MAX_PEOPLE = 100
LABEL_MAX = 120
SHIFT_FIELDS = ("day", "start_time", "end_time", "label", "people_needed")


# --- Reading -----------------------------------------------------------------------------------


def _moment(day, time) -> datetime.datetime:
    return timezone.make_aware(datetime.datetime.combine(day, time))


def starts_at(shift) -> datetime.datetime:
    return _moment(shift.day, shift.start_time)


def ends_at(shift) -> datetime.datetime:
    return _moment(shift.day, shift.end_time)


def leave_until(shift) -> datetime.datetime:
    return starts_at(shift) - datetime.timedelta(hours=shift.activity.back_out_hours)


def clock(time) -> str:
    """9:00 AM"""
    return time.strftime("%I:%M %p").lstrip("0")


def when(shift) -> str:
    """Sat Apr 17, 9:00 AM to 11:00 AM"""
    d = shift.day
    return f"{d:%a} {d:%b} {d.day}, {clock(shift.start_time)} to {clock(shift.end_time)}"


def shifts(activity) -> list[VolunteerShift]:
    return list(
        VolunteerShift.objects.filter(activity=activity)
        .select_related("activity", "activity__committee")
        .order_by("day", "start_time", "id")
    )


def shift_for(user, pk) -> VolunteerShift:
    """One shift of an activity ``user`` may see, or 404."""
    shift = (
        VolunteerShift.objects.select_related("activity", "activity__committee")
        .filter(pk=pk)
        .first()
    )
    if shift is None:
        raise Http404
    vol.activity_for(user, shift.activity_id)
    return shift


def _on(shift_ids) -> dict[int, list[VolunteerShiftPlace]]:
    """Who is on each shift now."""
    out: dict[int, list] = {}
    with system_access("volunteering: who is on each shift, shown by the names rule"):
        rows = VolunteerShiftPlace.objects.filter(
            shift_id__in=list(shift_ids), left_at__isnull=True
        ).select_related("person__user")
        for row in rows:
            out.setdefault(row.shift_id, []).append(row)
    return out


def people_on(shift) -> list[VolunteerShiftPlace]:
    return _on([shift.pk]).get(shift.pk, [])


def _filling(places) -> list[VolunteerShiftPlace]:
    """The places taken by people who still take part: someone who sold or lost
    their login is not coming, so their place is open to someone else."""
    return [p for p in places if vol._person_takes_part(p.person)]


def _make_room(shift, actor, request) -> None:
    """Someone took the place of a person who can no longer volunteer (a login
    on hold): that earlier sign-up ends, or lifting the hold would fill the
    shift twice. Nothing ends once it started: it says who was down for it.
    Each is audited, and told: they may still think they are expected (#580)."""
    if starts_at(shift) <= timezone.now():
        return
    places = people_on(shift)
    here = {p.pk for p in _filling(places)}
    over = len(places) - shift.people_needed
    for place in [p for p in places if p.pk not in here][: max(over, 0)]:
        _end(place, actor)
        _audit("volunteer.shift_place_ended", shift, actor, request)
        # Kept with the change itself: a worker that stops can't lose it (#622).
        send_volunteer_replaced.defer(kind="shift", record_id=shift.pk, person_id=place.person_id)


def summary(activities) -> dict[int, dict]:
    """For lists: the coming shifts of each activity and their places."""
    now = timezone.now()
    coming = [
        s
        for s in VolunteerShift.objects.filter(
            activity__in=list(activities), canceled_at__isnull=True
        ).select_related("activity")
        if starts_at(s) > now
    ]
    on = _on(s.pk for s in coming)
    out: dict[int, dict] = {}
    for s in coming:
        row = out.setdefault(
            s.activity_id, {"shifts": 0, "taken": 0, "needed": 0, "left": 0, "first": s.day}
        )
        taken = len(_filling(on.get(s.pk, [])))
        row["left"] += max(s.people_needed - taken, 0)
        row["shifts"] += 1
        row["taken"] += taken
        row["needed"] += s.people_needed
        row["first"] = min(row["first"], s.day)
    return out


def shift_rows(activity, user) -> list[dict]:
    """Every shift with what ``user`` may see of it and do with it."""
    now = timezone.now()
    rows = shifts(activity)
    on = _on(s.pk for s in rows)
    records = {
        r.shift_id: r for r in VolunteerWorkRecord.objects.filter(shift__in=[s.pk for s in rows])
    }
    pid = vol.person_id(user)
    board_side = vol.sees_board_side(user, activity)
    names = vol.names_for(user, activity)
    can = vol.can_take_part(user) and activity.state == ActivityState.OPEN
    out = []
    for s in rows:
        places = on.get(s.pk, [])
        mine = next((p for p in places if pid is not None and p.person_id == pid), None)
        started = starts_at(s) <= now
        # Ahead, only who can still come; afterwards, everyone who was down for it.
        here = places if started or s.canceled_at else _filling(places)
        left = max(s.people_needed - len(here), 0)
        record = records.get(s.pk)
        if s.canceled_at:
            state = "canceled"
        elif record is not None:
            state = "recorded"
        elif started:
            state = "over" if ends_at(s) <= now else "now"
        elif left:
            state = "open"
        else:
            state = "full"
        ahead = state in ("open", "full")
        out.append(
            {
                "shift": s,
                "state": state,
                "places": places if board_side else [],
                "gone": {p.person_id for p in places} - {p.person_id for p in here},
                "names": [vol.shown_name(p.person, pid, board_side) for p in here] if names else [],
                "taken": len(here),
                "left": left,
                "mine": mine,
                "record": record,
                "can_join": can and state == "open" and mine is None,
                "can_leave": mine is not None and ahead and now < leave_until(s),
                "can_ask_off": mine is not None
                and ahead
                and now >= leave_until(s)
                and mine.asked_off_at is None,
                "leave_until": leave_until(s),
                "can_record": started and state in ("now", "over"),
                "ahead": ahead,
            }
        )
    return out


def my_shifts(user) -> list[VolunteerShiftPlace]:
    """The reader's own coming shifts, soonest first."""
    pid = vol.person_id(user)
    if pid is None:
        return []
    now = timezone.now()
    rows = (
        VolunteerShiftPlace.objects.for_user(user)
        .filter(person_id=pid, left_at__isnull=True, shift__canceled_at__isnull=True)
        .filter(shift__day__gte=timezone.localdate())
        .select_related("shift", "shift__activity")
    )
    ahead = [p for p in rows if ends_at(p.shift) > now]
    return sorted(ahead, key=lambda p: starts_at(p.shift))


# --- Running it --------------------------------------------------------------------------------


def _clean(values: dict, *, on: int = 0) -> dict:
    day, start, end = values.get("day"), values.get("start_time"), values.get("end_time")
    if not day or not start or not end:
        raise VolunteerError("Choose the day, the start time and the end time.")
    if end <= start:
        raise VolunteerError("A shift ends after it starts, on the same day.")
    if _moment(day, start) <= timezone.now():
        raise VolunteerError("Choose a time that is still ahead.")
    if day > timezone.localdate() + datetime.timedelta(days=730):
        raise VolunteerError("Choose a day in the next two years.")
    people = int(values.get("people_needed") or 0)
    if not 1 <= people <= MAX_PEOPLE:
        raise VolunteerError(f"A shift needs 1 to {MAX_PEOPLE} people.")
    if people < on:
        raise VolunteerError(f"{on} people are on this shift already. Take someone off first.")
    return {
        "day": day,
        "start_time": start,
        "end_time": end,
        "label": vol._text(values.get("label"), LABEL_MAX, "what this shift does"),
        "people_needed": people,
    }


def _locked(shift) -> VolunteerShift:
    """The shift's row locked: every change to who is on it waits here."""
    return (
        VolunteerShift.objects.select_for_update(of=("self",))
        .select_related("activity", "activity__committee")
        .get(pk=shift.pk)
    )


def _refuse_if_over(shift, what: str) -> None:
    if shift.canceled_at:
        raise VolunteerError("This shift was canceled.")
    if VolunteerWorkRecord.objects.filter(shift=shift).exists():
        raise VolunteerError(f"What was done on this shift is recorded, so {what}.")


def add_shift(activity, *, values: dict, actor, request=None) -> VolunteerShift:
    vol.require_runs(actor, activity)
    vol._refuse_read_only(actor)
    with transaction.atomic():
        activity = VolunteerActivity.objects.select_for_update().get(pk=activity.pk)
        vol.require_runs(actor, activity)
        if activity.kind != ActivityKind.SHIFTS:
            raise VolunteerError("This activity has no shifts.")
        live = VolunteerShift.objects.filter(activity=activity, canceled_at__isnull=True).count()
        if live >= MAX_SHIFTS:
            raise VolunteerError(f"An activity has at most {MAX_SHIFTS} shifts.")
        shift = VolunteerShift.objects.create(activity=activity, created_by=actor, **_clean(values))
    _audit("volunteer.shift_added", shift, actor, request, people_needed=shift.people_needed)
    return shift


def edit_shift(shift, *, values: dict, actor, request=None) -> VolunteerShift:
    """Change a coming shift. The people on it are told when its time or
    what it does changes."""
    vol.require_runs(actor, shift.activity)
    vol._refuse_read_only(actor)
    with transaction.atomic():
        shift = _locked(shift)
        vol.require_runs(actor, shift.activity)
        _refuse_if_over(shift, "it can't change")
        if starts_at(shift) <= timezone.now():
            raise VolunteerError("This shift has started, so it can't change.")
        on = people_on(shift)
        clean = _clean(values, on=len(_filling(on)))
        changed = [k for k in SHIFT_FIELDS if getattr(shift, k) != clean[k]]
        before = when(shift)
        moved = bool({"day", "start_time", "end_time"} & set(changed))
        for key in changed:
            setattr(shift, key, clean[key])
        if moved:
            _refuse_moved_clash(shift, on)
        if changed:
            shift.save(update_fields=changed)
        for place in on if moved else ():
            if place.asked_off_at is not None:  # that answer was about the old time
                place.asked_off_at = None
                place.save(update_fields=["asked_off_at"])
        if set(changed) - {"people_needed"} and on:
            ids = [p.person_id for p in on]
            transaction.on_commit(lambda: _tell_changed(shift, ids, before))
    if changed:
        _audit("volunteer.shift_changed", shift, actor, request, fields=",".join(changed))
    return shift


def _refuse_moved_clash(shift, on) -> None:
    """The people on a moved shift are on no other shift at its new time."""
    for place in sorted(on, key=lambda p: p.person_id):
        _person_lock(shift.activity_id, place.person_id)
        for other in _others(shift, place.person_id):
            if other.pk != shift.pk and _overlap(shift, other):
                raise VolunteerError(
                    f"{place.person.display_name} is on another shift at that time "
                    f"({when(other)}). Take them off one of them first."
                )


def cancel_shift(shift, *, note="", actor, request=None) -> VolunteerShift:
    vol.require_runs(actor, shift.activity)
    vol._refuse_read_only(actor)
    note = vol._text(note, vol.NOTE_MAX, "the reason")
    with transaction.atomic():
        shift = _locked(shift)
        vol.require_runs(actor, shift.activity)
        _refuse_if_over(shift, "it can't be canceled")
        ids = [p.person_id for p in people_on(shift)]
        shift.canceled_at = timezone.now()
        shift.cancel_note = note
        shift.save(update_fields=["canceled_at", "cancel_note"])
        if ids and ends_at(shift) > timezone.now():
            transaction.on_commit(lambda: _tell_canceled(shift, ids))
    _audit("volunteer.shift_canceled", shift, actor, request, people=len(ids))
    return shift


# --- Joining and leaving -----------------------------------------------------------------------


def _person_lock(activity_id, pid) -> None:
    """One person's sign-ups for one activity are counted one at a time."""
    lock("volunteer_shift_person", f"{activity_id}:{pid}")


def _others(shift, pid) -> list[VolunteerShift]:
    """Every live shift of the activity this person is on, ``shift`` included."""
    with system_access("volunteering: this person's shifts of the activity"):
        return [
            p.shift
            for p in VolunteerShiftPlace.objects.filter(
                shift__activity_id=shift.activity_id,
                shift__canceled_at__isnull=True,
                person_id=pid,
                left_at__isnull=True,
            ).select_related("shift")
        ]


def _overlap(a, b) -> bool:
    return a.day == b.day and a.start_time < b.end_time and b.start_time < a.end_time


def _refuse_clash(shift, pid, *, own: bool) -> None:
    """The same person is never on a shift twice, nor on two at one time."""
    who = "You are" if own else "They are"
    others = _others(shift, pid)
    if any(s.pk == shift.pk for s in others):
        raise VolunteerError(f"{who} on this shift already.")
    for s in others:
        if _overlap(s, shift):
            raise VolunteerError(f"{who} on another shift at that time ({when(s)}).")


def _refuse_over_share(shift, pid, *, own: bool) -> None:
    activity = shift.activity
    if not activity.fair_share_max:
        return
    if activity.fair_share_until and timezone.localdate() > activity.fair_share_until:
        return
    with system_access("volunteering: how many shifts this volunteer has"):
        held = VolunteerShiftPlace.objects.filter(
            shift__activity=activity,
            shift__canceled_at__isnull=True,
            person_id=pid,
            left_at__isnull=True,
        ).count()
    if held >= activity.fair_share_max:
        raise VolunteerError(
            f"Everyone can take up to {activity.fair_share_max} "
            f"shift{'' if activity.fair_share_max == 1 else 's'}, so that the work is shared."
            if own
            else "They have their fair share of shifts already."
        )


def _would_refuse(shift, pid) -> bool:
    """Whether ``join`` would refuse this person: another shift at that time,
    or their fair share."""
    try:
        _refuse_clash(shift, pid, own=True)
        _refuse_over_share(shift, pid, own=True)
    except VolunteerError:
        return True
    return False


def join(shift, *, actor, request=None) -> VolunteerShiftPlace:
    """Take a place on a coming shift of an open activity."""
    pid = vol._ready_volunteer(actor)
    with transaction.atomic():
        shift = _locked(shift)
        if shift.activity.state != ActivityState.OPEN:
            raise VolunteerError("Sign-up is closed for this activity.")
        _refuse_if_over(shift, "it's closed")
        if starts_at(shift) <= timezone.now():
            raise VolunteerError("This shift has started.")
        _person_lock(shift.activity_id, pid)
        _refuse_clash(shift, pid, own=True)
        if len(_filling(people_on(shift))) >= shift.people_needed:
            raise VolunteerError("Someone took the last place a moment ago. Choose another shift.")
        _refuse_over_share(shift, pid, own=True)
        place = VolunteerShiftPlace.objects.create(shift=shift, person_id=pid, added_by=actor)
        _make_room(shift, actor, request)
    _audit("volunteer.shift_joined", shift, actor, request)
    return place


def _end(place, actor) -> None:
    place.left_at = timezone.now()
    place.left_by = actor
    place.save(update_fields=["left_at", "left_by"])


def _own_place(shift, pid) -> VolunteerShiftPlace:
    """Their place on the shift now. Someone who was never on it gets a 404."""
    place = next((p for p in people_on(shift) if pid is not None and p.person_id == pid), None)
    if place is None:
        with system_access("volunteering: whether the person was on this shift before"):
            was_on = VolunteerShiftPlace.objects.filter(shift=shift, person_id=pid).exists()
        if not was_on:
            raise Http404
        raise VolunteerError("You are not on this shift any more.")
    return place


def leave(shift, *, actor, request=None) -> bool:
    """Come off a shift. Until ``back_out_hours`` before it: at once, and the
    backup list is told a place opened (True). After that: the runners are
    told and take the person off (False)."""
    policy.require(actor, "volunteer.take_part")
    vol._refuse_read_only(actor)
    pid = vol.person_id(actor)
    with transaction.atomic():
        shift = _locked(shift)
        place = _own_place(shift, pid)
        _refuse_if_over(shift, "it can't change")
        now = timezone.now()
        if starts_at(shift) <= now:
            raise VolunteerError("This shift has started.")
        free = now < leave_until(shift)
        if free:
            _end(place, actor)
            transaction.on_commit(lambda: _tell_backups(shift, but=pid, once_a_day=True))
        elif place.asked_off_at is not None:
            raise VolunteerError("You already told them. They will take you off.")
        else:
            place.asked_off_at = now
            place.save(update_fields=["asked_off_at"])
            transaction.on_commit(lambda: _tell_runners_asked_off(shift))
    _audit("volunteer.shift_left" if free else "volunteer.shift_asked_off", shift, actor, request)
    return free


def add_person(shift, *, person, actor, request=None) -> VolunteerShiftPlace:
    """A runner puts someone who accepted the terms on a shift, also after it
    started (they came without signing up), until the record is filed."""
    with transaction.atomic():
        shift = _locked(shift)
        vol.require_runs(actor, shift.activity)
        vol._refuse_read_only(actor)
        _refuse_if_over(shift, "nobody can be added")
        if shift.activity.state == ActivityState.DRAFT:
            raise VolunteerError("Open the activity first.")
        if not vol._person_accepted(person.pk):
            raise VolunteerError(
                "They have not accepted the volunteer terms yet. Ask them to sign up on the "
                "Volunteer page first."
            )
        if not vol._person_takes_part(person):
            raise VolunteerError("Only owners, household members and tenants volunteer.")
        _person_lock(shift.activity_id, person.pk)
        own = person.pk == vol.person_id(actor)
        _refuse_clash(shift, person.pk, own=own)
        # Once it started, whoever came is added, more than asked for included.
        most = MAX_PEOPLE if starts_at(shift) <= timezone.now() else shift.people_needed
        if len(_filling(people_on(shift))) >= most:
            raise VolunteerError("This shift is full. Change how many people it needs first.")
        if own:  # a runner is a volunteer like any other
            _refuse_over_share(shift, person.pk, own=True)
        place = VolunteerShiftPlace.objects.create(shift=shift, person_id=person.pk, added_by=actor)
        _make_room(shift, actor, request)
        if not own and starts_at(shift) > timezone.now():
            transaction.on_commit(lambda: _tell_added(shift, person.pk))
    _audit("volunteer.shift_person_added", shift, actor, request)
    return place


def take_off(shift, *, person_id: int, actor, request=None) -> None:
    """A runner takes someone off, until the record is filed. They are told."""
    with transaction.atomic():
        shift = _locked(shift)
        vol.require_runs(actor, shift.activity)
        vol._refuse_read_only(actor)
        _refuse_if_over(shift, "nobody can be taken off")
        place = next((p for p in people_on(shift) if p.person_id == person_id), None)
        if place is None:
            raise VolunteerError("They are not on this shift any more.")
        _end(place, actor)
        if starts_at(shift) > timezone.now():
            if person_id != vol.person_id(actor):
                transaction.on_commit(lambda: _tell_taken_off(shift, person_id))
            transaction.on_commit(lambda: _tell_backups(shift, but=person_id, once_a_day=True))
    _audit("volunteer.shift_person_removed", shift, actor, request)


def _audit(name, shift, actor, request, **extra) -> None:
    record_event(
        name,
        actor=actor,
        request=request,
        target=shift,
        metadata={"activity_id": shift.activity_id, "shift_id": shift.pk, **extra},
    )


# --- Emails ------------------------------------------------------------------------------------


def _label(shift) -> str:
    return f" ({shift.label})" if shift.label else ""


def _page(shift) -> str:
    return vol.link("volunteer_activity", shift.activity_id)


def _tell_changed(shift, person_ids, before) -> None:
    url = _page(shift)
    vol._send(
        vol._emails_of(person_ids),
        f"Your shift changed: {shift.activity.title}",
        f"Your shift was {before}. It is now {when(shift)}{_label(shift)}. If you can't make "
        "it, sign in to leave the shift.",
        url,
        {url: "See your shift"},
        time_bound=True,
    )


def _tell_canceled(shift, person_ids) -> None:
    why = f" Reason: {shift.cancel_note}" if shift.cancel_note else ""
    vol._send(
        vol._emails_of(person_ids),
        f"Shift canceled: {shift.activity.title}",
        f"The shift on {when(shift)}{_label(shift)} is canceled, so you don't need to come.{why}",
        _page(shift),
        time_bound=True,
    )


def _tell_added(shift, person_id) -> None:
    url = _page(shift)
    vol._send(
        vol._emails_of([person_id]),
        f"You're down for a shift: {shift.activity.title}",
        f"The people running it put you down for {when(shift)}{_label(shift)}. If you can't "
        "make it, sign in to say so.",
        url,
        {url: "See your shift"},
        time_bound=True,
    )


def _tell_taken_off(shift, person_id) -> None:
    vol._send(
        vol._emails_of([person_id]),
        f"You're off a shift: {shift.activity.title}",
        f"You are no longer down for {when(shift)}{_label(shift)}.",
        _page(shift),
        time_bound=True,
    )


def _tell_replaced(shift, person_id) -> None:
    # A later try: too late to say, canceled, or signed up again since.
    if starts_at(shift) <= timezone.now() or shift.canceled_at is not None:
        return
    if any(p.person_id == person_id for p in _filling(people_on(shift))):
        return
    vol._send(
        vol._emails_of([person_id], also_off=True),
        f"You're off a shift: {shift.activity.title}",
        f"You were down for {when(shift)}{_label(shift)}. Your login can't take part in "
        "volunteering at the moment, so someone else took your place and you are not expected. "
        "If you have a question about your login, contact the board.",
        "",  # no link: the login may not open the page
        time_bound=True,
    )


def _tell_runners_asked_off(shift) -> None:
    url = vol.link("volunteer_manage", shift.activity_id)
    vol._send(
        vol.runner_emails(shift.activity),
        f"Someone can't make a shift: {shift.activity.title}",
        f"A volunteer can't make {when(shift)}{_label(shift)}, and it starts in less than "
        f"{shift.activity.back_out_hours} hours. Sign in to take them off and find someone "
        "else, or cover it.",
        url,
        {url: "See the shift"},
        time_bound=True,
    )


def _tell_backups(shift, *, but=None, once_a_day=False) -> bool:
    """Ask the backup list, less the people already on the shift, the one who
    just left it (``but``) and anyone who could not sign up for it."""
    if shift.activity.state != ActivityState.OPEN:
        return False
    places = people_on(shift)
    on = {p.person_id for p in places}
    if len(_filling(places)) >= shift.people_needed:
        return False
    emails = vol._emails_of(
        b.person_id
        for b in vol.backups(shift.activity)
        if b.person_id not in on
        and b.person_id != but
        and vol._person_takes_part(b.person)
        and not _would_refuse(shift, b.person_id)
    )
    if not emails:
        return False
    today = timezone.localdate().isoformat()
    if once_a_day and not vol._once(shift.activity, None, f"shift_gap:{shift.pk}:{today}"):
        return False
    url = _page(shift)
    vol._send(
        emails,
        f"A shift needs people: {shift.activity.title}",
        f"{when(shift)}{_label(shift)} still needs people. You are on the backup list: if you "
        "can come, sign in and choose Sign up.",
        url,
        {url: "See the shift"},
        time_bound=True,
    )
    return True


def event_canceled(event) -> None:
    """The calendar event was canceled: its shifts go on until the runners
    decide, so they are told. Its name is left out: a committee's own event may
    be one they can't open."""
    from core import features

    if not features.enabled("volunteering"):
        return
    for activity in VolunteerActivity.objects.filter(
        event=event, state__in=(ActivityState.OPEN, ActivityState.CLOSED)
    ).select_related("committee"):
        if activity.pk not in summary([activity]):
            continue  # no shift ahead
        url = vol.link("volunteer_manage", activity.pk)
        vol._send(
            vol.runner_emails(activity),
            f"Event canceled: check the shifts of {activity.title}",
            "The calendar event these shifts belong to was canceled. The shifts are still on "
            "and people may be signed up. Cancel or move them if they were for the event.",
            url,
            {url: "See the shifts"},
            time_bound=True,
        )


def reminder_needed(args, user=None) -> bool:
    """Whether the shift is still to be reminded about (``core.reminders``): (shift, its
    day, "on" it starts, "short" of people, or "late": nothing recorded)."""
    pk, day, what = args
    shift = (
        VolunteerShift.objects.select_related("activity")
        .filter(pk=pk, day=day, canceled_at__isnull=True, activity__state__in=vol.RUNNING)
        .first()
    )
    if shift is None or VolunteerWorkRecord.objects.filter(shift=shift).exists():
        return False
    if what == "late":
        return True
    if starts_at(shift) <= timezone.now():
        return False
    if what == "on":
        return True
    coming = [
        p for p in people_on(shift) if p.asked_off_at is None and vol._person_takes_part(p.person)
    ]
    return shift.activity.state == ActivityState.OPEN and len(coming) < shift.people_needed


def send_reminders(today) -> int:
    """The daily run: people on a shift a week and a day before; the backup
    list and the runners when a shift is still short; the runners when
    nobody filed what was done."""
    sent = 0
    live = VolunteerShift.objects.filter(
        canceled_at__isnull=True,
        day__gte=today - datetime.timedelta(days=31),
        activity__kind=ActivityKind.SHIFTS,
        activity__state__in=(ActivityState.OPEN, ActivityState.CLOSED),
    ).select_related("activity", "activity__committee")
    live = list(live)
    on = _on(s.pk for s in live)
    recorded = set(
        VolunteerWorkRecord.objects.filter(shift__in=[s.pk for s in live]).values_list(
            "shift_id", flat=True
        )
    )
    for s in live:
        if s.pk in recorded:
            continue
        a = s.activity
        # Someone who can't make it or no longer takes part is not coming.
        people = [
            p
            for p in on.get(s.pk, [])
            if p.asked_off_at is None and vol._person_takes_part(p.person)
        ]
        days_to = (s.day - today).days
        # The day is part of the key: a shift moved to another day reminds again.
        key = f"{s.pk}:{s.day.isoformat()}"
        on_it, short, late = (
            reminders.ref("volunteer_shift", s.pk, s.day.isoformat(), what)
            for what in ("on", "short", "late")
        )
        # A morning's run that was missed is made up on the next (vol.REMINDER_WINDOWS).
        for ahead in (7, 1):
            if (
                vol.reminder_due(days_to) == ahead
                and people
                and starts_at(s) > timezone.now()
                and vol._once(a, None, f"shift_{ahead}d:{key}", on_it)
            ):
                url = _page(s)
                vol._send(
                    vol._emails_of(p.person_id for p in people),
                    f"Your shift is {vol.starts_words(days_to)}: {a.title}",
                    f"{when(s)}{_label(s)}."
                    + (f" Where: {a.places}." if a.places else "")
                    + " If you can't make it, sign in to say so.",
                    url,
                    {url: "See your shift"},
                    time_bound=True,
                    reminder=on_it,
                )
                sent += 1
        if (
            a.state == ActivityState.OPEN
            and 0 <= days_to <= a.open_alert_days
            and starts_at(s) > timezone.now()
            and len(people) < s.people_needed
            and vol._once(a, None, f"shift_short:{key}", short)
        ):
            asked = _tell_backups(s)
            held = any(p.asked_off_at is not None for p in on.get(s.pk, []))
            vol._send(
                vol.runner_emails(a),
                f"Still short of people: {a.title}",
                f"{when(s)}{_label(s)} has {len(people)} of {s.people_needed} people. "
                + ("The backup list was asked. " if asked else "")
                + (
                    "Someone who can't make it still holds a place: take them off to open it. "
                    if held
                    else ""
                )
                + "If nobody signs up, a committee member covers it.",
                vol.link("volunteer_manage", a.pk),
                time_bound=True,
                reminder=short,
            )
            sent += 1
        if -days_to >= max(a.late_days, 1) and vol._once(a, None, f"shift_late:{key}", late):
            vol._send(
                vol.runner_emails(a),
                f"Record what was done: {a.title}",
                f"{when(s)}{_label(s)} is over and nothing is recorded. Sign in to record who "
                "came and what was done, or cancel the shift if it didn't happen.",
                vol.link("volunteer_manage", a.pk),
                time_bound=True,
                reminder=late,
            )
            sent += 1
    return sent
