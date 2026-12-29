"""Volunteer help when needed (D-VOLUNTEER-KINDS, owner 2026-12-22).

The third kind of volunteer activity: a list of neighbors who don't mind
being asked. When something comes up (a storm drain to clear) the committee
running the activity, or the board, asks the list; each helper answers "I can
help" or "Not this time", and once enough are coming nobody else is taken on.

* Joining the list needs a login and the newest volunteer terms, like every
  volunteer activity. The list is the activity's ``VolunteerBackup`` rows.
* What a request says can name a home, so only the list, the people who
  answered and the board side read it; other neighbors see only that the list
  exists and how many are on it.
* A helper may change their answer until the day has passed or the work is
  recorded: requests come
  at short notice, so there is no back-out deadline. The people running it are
  told at once when someone who was coming no longer is.
* Still short the day before: the helpers who have not answered are asked
  again and the runners told; a committee member covers it. No paid vendor.
* An activity may ask by itself after heavy rain (``rain_helpers``), using the
  rain watch's own amounts (``operations.rain_watch``).
"""

from __future__ import annotations

import datetime

from django.core.exceptions import PermissionDenied
from django.db import IntegrityError, transaction
from django.db.models import Count, Q
from django.http import Http404
from django.utils import timezone

from audit.services import record_event
from core import policy, reminders
from core.policy import SYSTEM
from core.scoping import system_access
from operations import volunteering as vol
from operations.tasks import send_volunteer_replaced
from operations.volunteer_shifts import clock
from operations.volunteering import VolunteerError
from operations.volunteering_models import (
    ActivityKind,
    ActivityState,
    CallState,
    VolunteerActivity,
    VolunteerBackup,
    VolunteerCall,
    VolunteerCallAnswer,
    VolunteerNotice,
    VolunteerWorkHelper,
)

MAX_OPEN = 10  # requests waiting at once in one activity
MAX_HELPERS = 50
WHAT_MAX = 200
DETAILS_MAX = 1000
PLACE_MAX = 200


# --- Reading -----------------------------------------------------------------------------------


def when(call) -> str:
    d = call.needed_on
    at = f", {clock(call.needed_time)}" if call.needed_time else ""
    return f"{d:%a} {d:%b} {d.day}{at}"


def helpers(activity) -> list:
    """The people on the list who may still volunteer: the only ones asked.
    When newer terms were adopted they are asked all the same, and accept them
    before they say yes."""
    return [b.person for b in vol.backups(activity) if vol._person_takes_part(b.person)]


def _answers(call) -> list[VolunteerCallAnswer]:
    with system_access("volunteering: the answers to one call, shown by the names rule"):
        return list(VolunteerCallAnswer.objects.filter(call=call).select_related("person__user"))


def coming(call, answers=None) -> list[VolunteerCallAnswer]:
    """Who said yes and may still volunteer (someone who moved away is not coming)."""
    answers = _answers(call) if answers is None else answers
    return [a for a in answers if a.coming and vol._person_takes_part(a.person)]


def may_read(user, call, *, board_side: bool | None = None) -> bool:
    """The list, whoever answered or helped, and the board side read a call.
    Joining the list opens the requests still waiting, not the closed ones from
    before: what they say can name a home."""
    if board_side is None:
        board_side = vol.sees_board_side(user, call.activity)
    if board_side:
        return True
    pid = vol.person_id(user)
    if pid is None or not vol.can_take_part(user):
        return False
    joined = vol.on_list_since(user, call.activity)
    if joined is not None and (call.state == CallState.OPEN or call.created_at >= joined):
        return True
    return (
        VolunteerCallAnswer.objects.for_user(user).filter(call=call, person_id=pid).exists()
        # Recorded as a helper by the committee, without an answer of their own.
        or VolunteerWorkHelper.objects.for_user(user)
        .filter(record__call=call, person_id=pid)
        .exists()
    )


def call_for(user, pk) -> VolunteerCall:
    """One request, for the list, whoever answered it and the board side; or 404."""
    call = (
        VolunteerCall.objects.select_related("activity", "activity__committee")
        .filter(pk=pk)
        .first()
    )
    if call is None:
        raise Http404
    activity = vol.activity_for(user, call.activity_id)
    if not may_read(user, call, board_side=vol.sees_board_side(user, activity)):
        raise Http404
    return call


def call_view(call, user) -> dict:
    """What ``user`` (who may read the call) sees and may do."""
    answers = _answers(call)
    yes = coming(call, answers)
    pid = vol.person_id(user)
    mine = next((a for a in answers if pid is not None and a.person_id == pid), None)
    if mine is not None and mine.ended_at is not None:
        mine = None  # a yes others ended is not their "not this time" (#580)
    board_side = vol.sees_board_side(user, call.activity)
    names = vol.names_for(user, call.activity)
    left = max(call.helpers_needed - len(yes), 0)
    live = call.state == CallState.OPEN
    i_come = mine is not None and mine.coming
    on_list = (
        pid is not None and vol.can_take_part(user) and vol.on_backup_list(user, call.activity)
    )
    answerable = live and call.needed_on >= timezone.localdate()
    return {
        "call": call,
        "mine": mine,
        "i_come": i_come,
        "coming": len(yes),
        "left": left,
        "names": [vol.shown_name(a.person, pid, board_side) for a in yes] if names else [],
        "yes": yes if board_side else [],
        "board_side": board_side,
        "can_say_yes": answerable
        and call.activity.state == ActivityState.OPEN
        and on_list
        and not i_come
        and left > 0,
        "can_say_no": answerable and (i_come or (on_list and mine is None)),
        "can_record": live and may_record(user, call, yes),
        "live": live,
    }


def may_record(user, call, yes) -> bool:
    """Who files what was done: the runners; or, from the day itself, a helper
    who said yes and knows who else came: the only one coming, or names are shown."""
    if vol.runs(user, call.activity):
        return True
    if call.needed_on > timezone.localdate():
        return False
    pid = vol.person_id(user)
    return any(a.person_id == pid for a in yes) and (
        vol.names_for(user, call.activity) or len(yes) == 1
    )


def calls(activity, *, live: bool) -> list[VolunteerCall]:
    rows = VolunteerCall.objects.filter(activity=activity).select_related(
        "activity", "activity__committee"
    )
    if live:
        return list(rows.filter(state=CallState.OPEN).order_by("needed_on", "id"))
    return list(rows.exclude(state=CallState.OPEN)[:20])


def waiting_for(user) -> list[dict]:
    """Open requests ``user`` is asked to answer or said yes to, soonest first."""
    pid = vol.person_id(user)
    if pid is None or not vol.can_take_part(user):
        return []
    rows = VolunteerCall.objects.filter(
        state=CallState.OPEN,
        needed_on__gte=timezone.localdate(),
    ).select_related("activity", "activity__committee")
    out = []
    for call in rows.order_by("needed_on", "id"):
        if not may_read(user, call, board_side=False):
            continue
        view = call_view(call, user)
        if view["i_come"] or (view["mine"] is None and view["can_say_yes"]):
            out.append(view)
    return out


def summary(activities) -> dict[int, dict]:
    """For lists: how many are on each list and how many requests wait."""
    ids = [a.pk for a in activities]
    out = {pk: {"helpers": 0, "open": 0} for pk in ids}
    for activity in activities:
        out[activity.pk]["helpers"] = len(vol.backups(activity))
    waiting = (
        VolunteerCall.objects.filter(activity__in=ids)
        .values("activity_id")
        .annotate(n=Count("id", filter=Q(state=CallState.OPEN)))
    )
    for row in waiting:
        out[row["activity_id"]]["open"] = row["n"]
    return out


# --- Asking ------------------------------------------------------------------------------------


def ask(
    activity,
    *,
    what: str,
    needed_on,
    needed_time=None,
    helpers_needed=1,
    place="",
    details="",
    rain_day=None,
    actor,
    request=None,
) -> VolunteerCall:
    """Ask everyone on the list for help (the runners, or the rain watch)."""
    vol.require_runs(actor, activity)
    if actor is not SYSTEM:
        vol._refuse_read_only(actor)
    what = vol._text(what, WHAT_MAX, "what you need help with", required=True)
    place = vol._text(place, PLACE_MAX, "where")
    details = vol._text(details, DETAILS_MAX, "the details", one_line=False)
    today = timezone.localdate()
    if needed_on is None or not today <= needed_on <= today + datetime.timedelta(days=365):
        raise VolunteerError("Choose the day help is needed: today or later, within a year.")
    if needed_on == today and needed_time and needed_time <= timezone.localtime().time():
        raise VolunteerError("Choose a time that is still ahead.")
    count = int(helpers_needed or 0)
    if not 1 <= count <= MAX_HELPERS:
        raise VolunteerError(f"Ask for 1 to {MAX_HELPERS} helpers.")
    with transaction.atomic():
        activity = VolunteerActivity.objects.select_for_update().get(pk=activity.pk)
        vol.require_runs(actor, activity)
        if activity.kind != ActivityKind.ON_CALL:
            raise VolunteerError("This activity has no list to ask.")
        if activity.state != ActivityState.OPEN:
            raise VolunteerError("Open the activity first, so neighbors can join the list.")
        waiting = VolunteerCall.objects.filter(activity=activity, state=CallState.OPEN).count()
        if waiting >= MAX_OPEN:
            raise VolunteerError(
                f"{MAX_OPEN} requests are open already. Record or cancel one first."
            )
        call = VolunteerCall.objects.create(
            activity=activity,
            what=what,
            details=details,
            place=place,
            needed_on=needed_on,
            needed_time=needed_time,
            helpers_needed=count,
            rain_day=rain_day,
            created_by=vol._user(actor),
        )
        asked = [p.pk for p in helpers(activity)]
        transaction.on_commit(lambda: _tell_asked(call, asked))
    record_event(
        "volunteer.call_opened",
        actor=vol._user(actor),
        request=request,
        target=call,
        metadata={
            "activity_id": activity.pk,
            "call_id": call.pk,
            "helpers_needed": count,
            "asked": len(asked),
            "after_rain": rain_day is not None,
        },
    )
    return call


def rain_ready() -> bool:
    """The rain watch can ask: it has a place to measure and an amount to compare."""
    from core import features, weather
    from operations import rain_watch
    from operations.inspection_models import InspectionPlan

    return (
        features.enabled("inspections")
        and rain_watch.location() is not None
        and weather.configured()
        and InspectionPlan.objects.filter(active=True, rain_hundredths__isnull=False).exists()
    )


def after_rain(day, today=None) -> int:
    """The rain watch measured heavy rain on ``day``: every open activity that
    asks after rain asks its list, once per rainy day, unless a rain request
    for today or later is still open."""
    today = today or timezone.localdate()
    asked = 0
    for activity in VolunteerActivity.objects.filter(
        kind=ActivityKind.ON_CALL, state=ActivityState.OPEN, rain_helpers__isnull=False
    ).select_related("committee"):
        rain = VolunteerCall.objects.filter(activity=activity, rain_day__isnull=False)
        waiting = Q(state=CallState.OPEN, needed_on__gte=today)
        if rain.filter(Q(rain_day=day) | waiting).exists():
            continue
        try:
            with transaction.atomic():
                ask(
                    activity,
                    what=f"Heavy rain on {day:%A}: please help check and clear",
                    needed_on=today + datetime.timedelta(days=1),
                    helpers_needed=activity.rain_helpers,
                    place=activity.places[:PLACE_MAX],
                    details="Sent automatically by the portal's rain watch. Go only when it "
                    "is safe: stay out of moving water.",
                    rain_day=day,
                    actor=SYSTEM,
                )
        except (IntegrityError, VolunteerError):
            continue  # another run asked first, or too many requests are open
        asked += 1
    return asked


# --- Answering ---------------------------------------------------------------------------------


def _locked(call) -> VolunteerCall:
    return (
        VolunteerCall.objects.select_for_update(of=("self",))
        .select_related("activity", "activity__committee")
        .get(pk=call.pk)
    )


def answer(call, *, come: bool, actor, request=None) -> VolunteerCallAnswer:
    """A helper says they are coming, or not this time; they may change it
    until the work is recorded."""
    policy.require(actor, "volunteer.take_part")
    vol._refuse_read_only(actor)
    pid = vol._ready_volunteer(actor) if come else vol.person_id(actor)
    if pid is None:
        raise PermissionDenied("volunteer.take_part")
    with transaction.atomic():
        call = _locked(call)
        mine = VolunteerCallAnswer.objects.for_user(actor).filter(call=call, person_id=pid).first()
        if not vol.on_backup_list(actor, call.activity) and (come or mine is None):
            raise PermissionDenied("volunteer.call_answer")
        if call.state != CallState.OPEN:
            raise VolunteerError("This request is closed.")
        if call.needed_on < timezone.localdate():
            raise VolunteerError("The day for this request has passed.")
        was = mine is not None and mine.coming
        if mine is not None and mine.coming == come and mine.ended_at is None:
            return mine
        if come and call.activity.state != ActivityState.OPEN:
            raise VolunteerError("Sign-up is closed for this activity.")
        if come and len(coming(call)) >= call.helpers_needed:
            raise VolunteerError("Enough neighbors are coming already. Thank you!")
        if mine is None:
            mine = VolunteerCallAnswer.objects.create(call=call, person_id=pid, coming=come)
        else:
            mine.coming, mine.at, mine.ended_at = come, timezone.now(), None
            mine.save(update_fields=["coming", "at", "ended_at"])
        if come:
            _make_room(call, actor, request)
        count = len(coming(call))
        if come and count >= call.helpers_needed:
            transaction.on_commit(lambda: _tell_runners_enough(call))
        elif was and not come:
            transaction.on_commit(lambda: _tell_runners_dropped(call, pid, count))
    record_event(
        "volunteer.call_answered",
        actor=actor,
        request=request,
        target=call,
        metadata={"activity_id": call.activity_id, "call_id": call.pk, "coming": bool(come)},
    )
    return mine


def _begun(call) -> bool:
    """Its day is over or, today, its time has come; one for today without a time may have been
    done already (#580). Whoever was coming is still to be recorded, so nobody's yes ends."""
    now = timezone.localtime()
    if call.needed_on != now.date():
        return call.needed_on < now.date()
    return call.needed_time is None or call.needed_time <= now.time()


def remove_helper(activity, *, person_id: int, actor, request=None) -> None:
    """The runners take someone off the list (they moved, or asked by phone).
    The person is told, is no longer coming to the open requests, and may join
    again."""
    vol.require_runs(actor, activity)
    vol._refuse_read_only(actor)
    if activity.kind != ActivityKind.ON_CALL:
        raise VolunteerError("This activity has no list to ask.")
    kept_today: list[str] = []
    seen: set[int] = set()

    def end_their_yes() -> None:
        for call in calls(activity, live=True):
            if call.pk in seen:
                continue
            seen.add(call.pk)
            call = _locked(call)
            begun = _begun(call)
            with system_access("volunteering: the answer of someone taken off the list"):
                theirs = VolunteerCallAnswer.objects.filter(
                    call=call, person_id=person_id, coming=True
                )
                if call.state != CallState.OPEN or begun:
                    # Recorded a moment ago, or over: whoever came is still to record.
                    today = call.needed_on == timezone.localdate()
                    if today and call.state == CallState.OPEN and theirs.exists():
                        kept_today.append(when(call))
                    continue
                ended = theirs.update(coming=False, ended_at=timezone.now())
            if ended:
                # As when someone drops out: the runners hear once the place is filled (#609).
                now = int(timezone.now().timestamp())
                vol._record_notice(activity, None, f"call_drop:{call.pk}:off:{now}")

    with transaction.atomic():
        # One removal at a time, and no request opens during it (``ask`` takes this row too).
        # no_key: an answer that holds its request may still file a notice on the activity.
        VolunteerActivity.objects.select_for_update(no_key=True).get(pk=activity.pk)
        # The requests before the person's own rows, as ``answer`` takes them.
        end_their_yes()
        with system_access("volunteering: the runners take someone off the list"):
            n = VolunteerBackup.objects.filter(
                activity=activity, person_id=person_id, left_at__isnull=True
            ).update(left_at=timezone.now())
        if not n:
            raise VolunteerError("They are not on the list any more.")
        end_their_yes()  # a request opened meanwhile (#609)
        if person_id != vol.person_id(actor):
            transaction.on_commit(lambda: _tell_removed(activity, person_id, kept=kept_today))
        record_event(
            "volunteer.backup_removed",
            actor=actor,
            request=request,
            target=activity,
            metadata={"activity_id": activity.pk},
        )


def _make_room(call, actor, request) -> None:
    """Someone took the place of a helper who can no longer volunteer (a login
    on hold): that earlier yes ends, or lifting the hold would count both.
    Each is audited, and told: they may still think they are expected (#580).
    Nothing ends once it began: they may have come."""
    if _begun(call):
        return
    answers = _answers(call)
    here = {a.pk for a in coming(call, answers)}
    gone = [a for a in answers if a.coming and a.pk not in here]
    over = len(here) + len(gone) - call.helpers_needed
    for a in sorted(gone, key=lambda a: a.at)[: max(over, 0)]:
        a.coming, a.ended_at = False, timezone.now()
        a.save(update_fields=["coming", "ended_at"])
        record_event(
            "volunteer.call_answer_ended",
            actor=actor,
            request=request,
            target=call,
            metadata={"activity_id": call.activity_id, "call_id": call.pk},
        )
        # Kept with the change itself: a worker that stops can't lose it (#622).
        send_volunteer_replaced.defer(kind="call", record_id=call.pk, person_id=a.person_id)


def cancel(call, *, note="", actor, request=None) -> VolunteerCall:
    """The runners call it off; the people who were coming are told."""
    note = vol._text(note, vol.NOTE_MAX, "the reason")
    with transaction.atomic():
        call = _locked(call)
        vol.require_runs(actor, call.activity)
        vol._refuse_read_only(actor)
        if call.state != CallState.OPEN:
            raise VolunteerError("This request is closed.")
        ids = [a.person_id for a in coming(call)]
        close(call, CallState.CANCELED, actor, note=note)
        if call.needed_on >= timezone.localdate():
            transaction.on_commit(lambda: _tell_canceled(call, ids))
    record_event(
        "volunteer.call_canceled",
        actor=actor,
        request=request,
        target=call,
        metadata={"activity_id": call.activity_id, "call_id": call.pk, "people": len(ids)},
    )
    return call


def close(call, state, actor, *, note="") -> None:
    """Under the call's row lock (``cancel`` and ``volunteer_work``)."""
    call.state = state
    call.closed_at = timezone.now()
    call.closed_by = vol._user(actor)
    call.close_note = note
    call.save(update_fields=["state", "closed_at", "closed_by", "close_note"])


# --- Emails ------------------------------------------------------------------------------------


def _tell_asked(call, person_ids, *, again=False) -> None:
    url = vol.link("volunteer_call", call.pk)
    many = "helper" if call.helpers_needed == 1 else "helpers"
    vol._send(
        vol._emails_of(person_ids),
        f"{'Still needed:' if again else 'Can you help?'} {call.activity.title}, {when(call)}",
        f"{call.what}\n\nWhen: {when(call)}\n"
        + (f"Where: {call.place}\n" if call.place else "")
        + f"{call.helpers_needed} {many} needed. Sign in to say whether you can come. You are "
        "asked because you joined this list; you can leave it any time.",
        url,
        {url: "Answer the request"},
        time_bound=True,
    )


def _tell_runners_enough(call) -> None:
    """Once, and once more after each time they were told that someone dropped out."""
    drops = VolunteerNotice.objects.filter(
        activity=call.activity, kind__startswith=f"call_drop:{call.pk}:"
    ).count()
    if vol._once(call.activity, None, f"call_enough:{call.pk}:{drops}"):
        vol._send(
            vol.runner_emails(call.activity),
            f"Enough helpers: {call.activity.title}, {when(call)}",
            f"{call.helpers_needed} of {call.helpers_needed} helpers said they are coming.",
            vol.link("volunteer_call", call.pk),
            time_bound=True,
        )


def _tell_runners_dropped(call, person_id, count) -> None:
    """At most once a day per helper, however often they change their mind."""
    day = timezone.localdate().isoformat()
    if vol._once(call.activity, None, f"call_drop:{call.pk}:{person_id}:{day}"):
        vol._send(
            vol.runner_emails(call.activity),
            f"A helper can't come: {call.activity.title}, {when(call)}",
            f"Someone who was coming no longer can. {count} of {call.helpers_needed} helpers "
            "are coming now.",
            vol.link("volunteer_call", call.pk),
            time_bound=True,
        )


def _tell_canceled(call, person_ids) -> None:
    why = f" Reason: {call.close_note}" if call.close_note else ""
    vol._send(
        vol._emails_of(person_ids),
        f"No longer needed: {call.activity.title}, {when(call)}",
        f"The request for help on {when(call)} is canceled, so you don't need to come.{why}",
        vol.link("volunteer_activity", call.activity_id),
        time_bound=True,
    )


def _tell_replaced(call, person_id) -> None:
    # A later try: too late to say, called off, or coming again since.
    if _begun(call) or call.state != CallState.OPEN:
        return
    if any(a.person_id == person_id for a in coming(call)):
        return
    vol._send(
        vol._emails_of([person_id], also_off=True),
        f"You don't need to come: {call.activity.title}, {when(call)}",
        f"You had said you can help on {when(call)}. Your login can't take part in volunteering "
        "at the moment, so someone else took your place and you are not expected. If you have a "
        "question about your login, contact the board.",
        "",  # no link: the login may not open the page
        time_bound=True,
    )


def _tell_removed(activity, person_id, *, kept=()) -> None:
    url = vol.link("volunteer_activity", activity.pk)
    vol._send(
        vol._emails_of([person_id]),
        f"You're off the list: {activity.title}",
        "The people running it took you off the list, so you won't be asked to help. You are "
        f"still down for {' and '.join(kept)}: tell them if you can't. You are not expected at "
        "any other request. You can join again on its page."
        if kept
        else "The people running it took you off the list, so you won't be asked to help and are "
        "not expected at any request still open. You can join again on its page.",
        url,
        time_bound=True,
    )


def tell_done_early(call, person_ids) -> None:
    """Recorded before or on its day: the others who were coming need not."""
    vol._send(
        vol._emails_of(person_ids),
        f"Already done: {call.activity.title}, {when(call)}",
        f"The help asked for on {when(call)} is recorded as done, so you don't need to come. "
        "Thank you for offering.",
        vol.link("volunteer_call", call.pk),
        time_bound=True,
    )


def reminder_needed(args, user=None) -> bool:
    """Whether the request for help is still open and, for "short", still short of helpers
    (``core.reminders``): (request, "open" or "short")."""
    pk, what = args
    call = VolunteerCall.objects.filter(
        pk=pk, state=CallState.OPEN, activity__state__in=vol.RUNNING
    ).first()
    return call is not None and (what == "open" or len(coming(call)) < call.helpers_needed)


def send_reminders(today) -> int:
    """The daily run: a request still short the day before or on the day asks
    the helpers who have not answered once more and tells the runners; people
    coming tomorrow are reminded; one nobody closed is sent to the runners."""
    sent = 0
    for call in VolunteerCall.objects.filter(
        state=CallState.OPEN,
        needed_on__gte=today - datetime.timedelta(days=31),
        activity__state__in=(ActivityState.OPEN, ActivityState.CLOSED),
    ).select_related("activity", "activity__committee"):
        a = call.activity
        answers = _answers(call)
        yes = [x.person_id for x in coming(call, answers)]
        days_to = (call.needed_on - today).days
        url = vol.link("volunteer_call", call.pk)
        still_open = reminders.ref("volunteer_call", call.pk, "open")
        short = reminders.ref("volunteer_call", call.pk, "short")
        # The day itself too, when the run of the day before was missed,
        # but not once its time has come.
        started = (
            days_to == 0
            and call.needed_time is not None
            and call.needed_time <= timezone.localtime().time()
        )
        if (
            days_to in (0, 1)
            and not started
            and yes
            and vol._once(a, None, f"call_1d:{call.pk}", still_open)
        ):
            vol._send(
                vol._emails_of(yes),
                f"{'Tomorrow' if days_to == 1 else 'Today'}: {a.title}",
                f"You said you can help: {call.what} ({when(call)}). If you can't come after "
                "all, sign in to say so.",
                url,
                {url: "See the request"},
                time_bound=True,
                reminder=still_open,
            )
            sent += 1
        # Asked today already: give people the day to answer first.
        fresh = timezone.localdate(call.created_at) >= today
        if (
            0 <= days_to <= 1
            and not started
            and not fresh
            and len(yes) < call.helpers_needed
            and vol._once(a, None, f"call_short:{call.pk}", short)
        ):
            if a.state == ActivityState.OPEN:
                answered = {x.person_id for x in answers if x.ended_at is None}
                _tell_asked(call, [p.pk for p in helpers(a) if p.pk not in answered], again=True)
            vol._send(
                vol.runner_emails(a),
                f"Still short of helpers: {a.title}, {when(call)}",
                f"{len(yes)} of {call.helpers_needed} helpers are coming. If nobody else "
                "answers, a committee member covers it.",
                url,
                time_bound=True,
                reminder=short,
            )
            sent += 1
        if -days_to >= max(a.late_days, 1) and vol._once(
            a, None, f"call_late:{call.pk}", still_open
        ):
            vol._send(
                vol.runner_emails(a),
                f"Record what was done: {a.title}, {when(call)}",
                "The day of this request has passed and it is still open. Sign in to record "
                "who helped and what was done, or cancel it if it wasn't needed.",
                url,
                time_bound=True,
                reminder=still_open,
            )
            sent += 1
    return sent
