"""Volunteering (D-VOLUNTEER, owner 2026-12-18, optional feature "volunteering").

Activities of every kind, the terms, and jobs neighbors share by taking
turns (lawn care first). Shifts on a set date are in
``operations.volunteer_shifts``, help when needed in
``operations.volunteer_calls`` and their work record in
``operations.volunteer_work`` (D-VOLUNTEER-KINDS). Services take an explicit ``actor`` and call
``core.policy.require()``; audit events carry ids and dates only.

Who does what (owner's decisions 2026-12-18):

* the committee named on an activity runs it (its active members; the
  board too). An activity with no committee is run by the board. Runners
  write the title, subtitle and "what the job is", open and close it,
  assign or clear a turn, and cover a turn nobody takes. Nothing here
  spends money: a committee approves no spending;
* volunteering needs a login: owners, household members and tenants take
  part, after accepting the newest volunteer terms (typed name, 18 or
  older);
* a volunteer backs out freely until ``back_out_hours`` (48) before their
  turn starts; after that only a swap or the committee changes it;
* a swap request ends unanswered ``swap_hours`` (24) before the asker's
  turn starts; nothing changes until someone accepts;
* an open or missed turn: the backup list is asked, then the committee
  covers it (no paid vendor). The board is told when nothing has been
  marked done for ``safety_net_days``.

Neighbors see a first name and initial for who holds a week, and only
once they have accepted the terms themselves (they may need to swap);
everyone else sees "Taken". Runners, the board, the manager and the
auditor see full names.
"""

from __future__ import annotations

import datetime
import logging
import re
from contextvars import ContextVar

from django.conf import settings
from django.core.exceptions import PermissionDenied
from django.db import IntegrityError, transaction
from django.db.models import Count, Q
from django.urls import reverse
from django.utils import timezone

from audit.services import record_event
from core import policy, reminders
from core.policy import SYSTEM
from core.scoping import system_access
from operations.volunteering_models import (
    ActivityKind,
    ActivityState,
    GrassHeight,
    SwapState,
    TurnAction,
    VolunteerActivity,
    VolunteerBackup,
    VolunteerDone,
    VolunteerNotice,
    VolunteerShift,
    VolunteerSwap,
    VolunteerTerms,
    VolunteerTermsAcceptance,
    VolunteerTurn,
    VolunteerTurnChange,
)

logger = logging.getLogger(__name__)
FEATURE = "volunteering"
MAX_TURNS = 120  # a season of at most 120 turns (two years of weeks)
MAX_PHOTOS = 4
NOTE_MAX = 200
DONE_NOTE_MAX = 1000
TITLE_MAX = 120
SUBTITLE_MAX = 200
JOB_MAX = 3000
PLACES_MAX = 300


class VolunteerError(ValueError):
    """A step that breaks a rule. The message is safe to show."""


# --- Small helpers -----------------------------------------------------------------------------


def _user(actor):
    return None if actor is SYSTEM else actor


def _refuse_read_only(actor) -> None:
    from community.services import _refuse_read_only

    _refuse_read_only(actor)


def _text(value: str, limit: int, what: str, *, required=False, one_line=True) -> str:
    value = re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]", "", value or "").replace("\r\n", "\n")
    value = re.sub(r"\s+", " ", value).strip() if one_line else value.strip()
    if required and not value:
        raise VolunteerError(f"Add {what}.")
    if len(value) > limit:
        raise VolunteerError(f"Keep {what} to {limit:,} characters or fewer.")
    return value


def person_id(user) -> int | None:
    if user is SYSTEM or user is None or not user.is_authenticated:
        return None
    return policy.roles_for(user).person_id


def short_name(person) -> str:
    """First name and the last name's initial ("Taylor B.")."""
    if person is None:
        return ""
    words = (person.display_name or "").split()
    if not words:
        return "A neighbor"
    if len(words) == 1:
        return words[0]
    return f"{words[0]} {words[-1][0]}."


def starts_at(turn: VolunteerTurn) -> datetime.datetime:
    """The turn begins at the start of its first day, community time."""
    return timezone.make_aware(datetime.datetime.combine(turn.starts_on, datetime.time.min))


def back_out_until(turn: VolunteerTurn, activity: VolunteerActivity) -> datetime.datetime:
    return starts_at(turn) - datetime.timedelta(hours=activity.back_out_hours)


def swap_until(turn: VolunteerTurn, activity: VolunteerActivity) -> datetime.datetime:
    return starts_at(turn) - datetime.timedelta(hours=activity.swap_hours)


def link(name: str, *args) -> str:
    return settings.PORTAL_BASE_URL + reverse(name, args=args)


# --- Who may do what ---------------------------------------------------------------------------


def runs(user, activity: VolunteerActivity) -> bool:
    """``user`` runs this activity: an active member of its committee (while
    the committee is active), or the board. No committee: the board."""
    if user is SYSTEM:
        return True
    if not policy.can(user, "volunteer.run"):
        return False
    if policy.can(user, "committee.manage"):  # the board
        return True
    committee = activity.committee
    if committee is None or not committee.active:
        return False
    return committee.pk in policy.roles_for(user).committee_ids


def require_runs(user, activity: VolunteerActivity) -> None:
    policy.require(user, "volunteer.run")
    if not runs(user, activity):
        raise PermissionDenied("volunteer.run")


def sees_board_side(user, activity: VolunteerActivity) -> bool:
    """The board side of an activity: who holds each turn by full name, the
    backup list, the change log. The board, the manager, the auditor and
    the activity's own committee."""
    if user is SYSTEM:
        return True
    if not policy.can(user, "volunteer.view_all"):
        return False
    if policy.can(user, "lot.view_all"):  # board, manager, auditor
        return True
    return runs(user, activity)


def runnable_committees(user):
    """Committees ``user`` may create an activity for (the board: all active)."""
    from governance.models import Committee

    if user is SYSTEM or policy.can(user, "committee.manage"):
        return list(Committee.objects.filter(active=True))
    ids = policy.roles_for(user).committee_ids
    return list(Committee.objects.filter(active=True, pk__in=ids))


def can_take_part(user) -> bool:
    return user is not SYSTEM and policy.can(user, "volunteer.take_part")


def activities_for(user):
    """The activities ``user`` may open: open and closed ones for everyone
    with community pages; drafts only for those who run them (or the board
    side)."""
    policy.require(user, "volunteer.view")
    rows = list(VolunteerActivity.objects.select_related("committee"))
    return [a for a in rows if a.state != ActivityState.DRAFT or sees_board_side(user, a)]


def activity_for(user, pk) -> VolunteerActivity:
    """One activity, or 404 (``Http404``) when ``user`` may not see it."""
    from django.http import Http404

    activity = VolunteerActivity.objects.select_related("committee").filter(pk=pk).first()
    if activity is None or not policy.can(user, "volunteer.view"):
        raise Http404
    if activity.state == ActivityState.DRAFT and not sees_board_side(user, activity):
        raise Http404
    return activity


def board_activities_for(user):
    """The activities on the board's page: all of them for the board, the
    manager and the auditor; a committee member's own committees' ones."""
    policy.require(user, "volunteer.view_all")
    rows = list(VolunteerActivity.objects.select_related("committee"))
    return [a for a in rows if sees_board_side(user, a)]


def turn_for(user, pk) -> VolunteerTurn:
    from django.http import Http404

    with system_access("volunteering: a turn of an activity the reader may see"):
        turn = VolunteerTurn.objects.select_related("activity", "holder").filter(pk=pk).first()
    if turn is None:
        raise Http404
    activity_for(user, turn.activity_id)
    return turn


# --- Terms -------------------------------------------------------------------------------------


def current_terms() -> VolunteerTerms | None:
    return VolunteerTerms.objects.order_by("-version").first()


def accepted(user, terms: VolunteerTerms | None = None):
    """``user``'s acceptance of the terms in force (or ``terms``), or None."""
    pid = person_id(user)
    terms = terms or current_terms()
    if pid is None or terms is None:
        return None
    with system_access("volunteering: the reader's own terms acceptance"):
        return (
            VolunteerTermsAcceptance.objects.filter(person_id=pid, terms=terms)
            .order_by("-at")
            .first()
        )


def _person_accepted(pid: int) -> bool:
    terms = current_terms()
    if terms is None:
        return False
    with system_access("volunteering: has this person accepted the terms"):
        return VolunteerTermsAcceptance.objects.filter(person_id=pid, terms=terms).exists()


def accept_terms(*, typed_name: str, adult: bool, agree: bool, actor, version=None, request=None):
    policy.require(actor, "volunteer.take_part")
    _refuse_read_only(actor)
    pid = person_id(actor)
    if pid is None:
        raise PermissionDenied("volunteer.take_part")
    terms = current_terms()
    if terms is None:
        raise VolunteerError("The volunteer terms are not set up yet. Ask the board.")
    if version is not None and str(version) != str(terms.version):
        # The board adopted newer terms while the form was open: a signature
        # binds only to the terms the person read.
        raise VolunteerError("The volunteer terms changed. Read the new terms and sign again.")
    if not agree:
        raise VolunteerError("Check the box to accept the terms.")
    if not adult:
        raise VolunteerError("Volunteers must be 18 or older.")
    typed = _text(typed_name, 120, "your full name", required=True)
    if len(typed) < 3:
        raise VolunteerError("Type your full name as your signature.")
    existing = accepted(actor, terms)
    if existing is not None:
        return existing
    row = VolunteerTermsAcceptance.objects.create(
        terms=terms, person_id=pid, user=actor, typed_name=typed
    )
    record_event(
        "volunteer.terms_accepted",
        actor=actor,
        request=request,
        target=row,
        metadata={"terms_version": terms.version},
    )
    return row


def adopt_terms(*, title: str, summary: str, body: str, actor, request=None) -> VolunteerTerms:
    """A new version of the terms (the board). Everyone accepts it again
    before their next sign-up; turns they already hold stay theirs."""
    policy.require(actor, "volunteer.terms_adopt")
    title = _text(title, 200, "a title", required=True)
    summary = _text(summary, 3000, "the summary", required=True, one_line=False)
    body = _text(body, 30000, "the terms", required=True, one_line=False)
    with transaction.atomic():
        from core.locks import lock

        lock("operations_volunteerterms", 1)
        latest = current_terms()
        version = (latest.version if latest else 0) + 1
        terms = VolunteerTerms.objects.create(
            version=version, title=title, summary=summary, body=body, adopted_by=_user(actor)
        )
    record_event(
        "volunteer.terms_adopted",
        actor=actor,
        request=request,
        target=terms,
        metadata={"terms_version": version},
    )
    return terms


# --- Activities --------------------------------------------------------------------------------

ACTIVITY_FIELDS = (
    "title",
    "subtitle",
    "job_text",
    "places",
    "committee",
    "season_start",
    "season_end",
    "turn_days",
    "fair_share_max",
    "fair_share_until",
    "back_out_hours",
    "swap_hours",
    "open_alert_days",
    "late_days",
    "photo_required",
    "show_names",
    "safety_net_days",
    "event",
    "rain_helpers",
)
# What each kind asks for (D-VOLUNTEER-KINDS); a field its kind has no use for keeps
# the value below, whatever was sent. The kind is chosen once, at the start.
ONLY_FOR = {
    "season_start": (ActivityKind.TURNS,),
    "season_end": (ActivityKind.TURNS,),
    "turn_days": (ActivityKind.TURNS,),
    "swap_hours": (ActivityKind.TURNS,),
    "safety_net_days": (ActivityKind.TURNS,),
    "fair_share_max": (ActivityKind.TURNS, ActivityKind.SHIFTS),
    "fair_share_until": (ActivityKind.TURNS, ActivityKind.SHIFTS),
    "back_out_hours": (ActivityKind.TURNS, ActivityKind.SHIFTS),
    "open_alert_days": (ActivityKind.TURNS, ActivityKind.SHIFTS),
    "event": (ActivityKind.SHIFTS,),
    "rain_helpers": (ActivityKind.ON_CALL,),
}
UNUSED = {"turn_days": 7, "swap_hours": 24, "back_out_hours": 48, "open_alert_days": 4}
FIXED_ONCE_OPEN = ("season_start", "season_end", "turn_days")


def _clean_season(v: dict) -> None:
    start, end = v.get("season_start"), v.get("season_end")
    if not start or not end:
        raise VolunteerError("Choose the first and last day of the season.")
    if end < start:
        raise VolunteerError("The season must end on or after its first day.")
    days = int(v.get("turn_days") or 0)
    if not 1 <= days <= 31:
        raise VolunteerError("A turn lasts 1 to 31 days.")
    if ((end - start).days // days) + 1 > MAX_TURNS:
        raise VolunteerError(f"A season has at most {MAX_TURNS} turns. Shorten it.")


def linkable_events(user):
    """Coming calendar events a shift activity may belong to: every member
    sees the event, so its name on the activity tells nobody anything new."""
    from comms.models import Audience, Event

    return list(
        Event.objects.for_user(user)
        .filter(audience=Audience.MEMBERS, cancelled=False, starts_at__gt=timezone.now())
        .order_by("starts_at")[:60]
    )


def _clean_activity(values: dict, *, actor, kind=ActivityKind.TURNS, current=None) -> dict:
    v = dict(values)
    for key, kinds in ONLY_FOR.items():
        if kind not in kinds:
            v[key] = UNUSED.get(key)
    v["title"] = _text(v.get("title"), TITLE_MAX, "a title", required=True)
    v["subtitle"] = _text(v.get("subtitle"), SUBTITLE_MAX, "the subtitle")
    v["job_text"] = _text(v.get("job_text"), JOB_MAX, "what the job is", one_line=False)
    v["places"] = _text(v.get("places"), PLACES_MAX, "the places")
    if kind == ActivityKind.TURNS:
        _clean_season(v)
    event = v.get("event")
    if (
        event is not None
        and event.pk != getattr(current, "event_id", None)
        and event not in linkable_events(actor)
    ):
        raise VolunteerError("Choose a coming event on the community calendar.")
    if v.get("rain_helpers") is not None and not 1 <= int(v["rain_helpers"]) <= 50:
        raise VolunteerError("Ask for 1 to 50 helpers after heavy rain.")
    committee = v.get("committee")
    if committee is not None:
        if committee not in runnable_committees(actor):
            raise VolunteerError("Choose one of your own active committees.")
    elif not (actor is SYSTEM or policy.can(actor, "committee.manage")):
        raise VolunteerError("Choose the committee that runs it.")
    for key, low, high in (
        ("back_out_hours", 0, 720),
        ("swap_hours", 0, 720),
        ("open_alert_days", 0, 60),
        ("late_days", 0, 30),
    ):
        value = int(v.get(key) or 0)
        if not low <= value <= high:
            raise VolunteerError(f"Choose {low} to {high} for {key.replace('_', ' ')}.")
        v[key] = value
    if v.get("fair_share_max") is not None and not 1 <= int(v["fair_share_max"]) <= MAX_TURNS:
        raise VolunteerError(
            "A fair share is at least one shift."
            if kind == ActivityKind.SHIFTS
            else "A fair share is at least one turn."
        )
    if v.get("safety_net_days") is not None and not 1 <= int(v["safety_net_days"]) <= 365:
        raise VolunteerError("Tell the board after 1 to 365 days without the job done.")
    v["photo_required"] = bool(v.get("photo_required"))
    v["show_names"] = bool(v.get("show_names", True))  # missing: the default, shown
    return {k: v.get(k) for k in ACTIVITY_FIELDS}


def create_activity(*, values: dict, actor, request=None) -> VolunteerActivity:
    policy.require(actor, "volunteer.run")
    _refuse_read_only(actor)
    kind = values.get("kind") or ActivityKind.TURNS
    if kind not in ActivityKind.values:
        raise VolunteerError("Choose the type of activity.")
    clean = _clean_activity(values, actor=actor, kind=kind)
    activity = VolunteerActivity.objects.create(created_by=_user(actor), kind=kind, **clean)
    record_event(
        "volunteer.activity_created",
        actor=actor,
        request=request,
        target=activity,
        metadata={"activity_id": activity.pk, "committee_id": activity.committee_id or 0},
    )
    return activity


def edit_activity(activity, *, values: dict, actor, request=None) -> VolunteerActivity:
    require_runs(actor, activity)
    _refuse_read_only(actor)
    with transaction.atomic():
        activity = VolunteerActivity.objects.select_for_update().get(pk=activity.pk)
        require_runs(actor, activity)
        merged = {k: getattr(activity, k) for k in ACTIVITY_FIELDS} | dict(values)
        if activity.state != ActivityState.DRAFT:
            for key in FIXED_ONCE_OPEN:
                merged[key] = getattr(activity, key)
        clean = _clean_activity(merged, actor=actor, kind=activity.kind, current=activity)
        changed = [k for k in ACTIVITY_FIELDS if getattr(activity, k) != clean[k]]
        for key in changed:
            setattr(activity, key, clean[key])
        if changed:
            activity.save(update_fields=changed)
    if changed:
        record_event(
            "volunteer.activity_changed",
            actor=actor,
            request=request,
            target=activity,
            metadata={"activity_id": activity.pk, "fields": ",".join(changed)[:200]},
        )
    return activity


def _make_turns(activity: VolunteerActivity) -> int:
    day = activity.season_start
    made = 0
    step = datetime.timedelta(days=activity.turn_days)
    while day <= activity.season_end:
        end = min(day + step - datetime.timedelta(days=1), activity.season_end)
        VolunteerTurn.objects.create(activity=activity, starts_on=day, ends_on=end)
        made += 1
        day += step
    return made


def _has_a_shift_ahead(activity) -> bool:
    now = timezone.localtime()
    return (
        VolunteerShift.objects.filter(activity=activity, canceled_at__isnull=True)
        .filter(Q(day__gt=now.date()) | Q(day=now.date(), start_time__gt=now.time()))
        .exists()
    )


def set_state(activity, *, state: str, actor, request=None) -> VolunteerActivity:
    """Open (the turns are made the first time; shifts need one ahead),
    close or reopen."""
    require_runs(actor, activity)
    _refuse_read_only(actor)
    if state not in (ActivityState.OPEN, ActivityState.CLOSED):
        raise VolunteerError("Choose open or closed.")
    with transaction.atomic():
        activity = VolunteerActivity.objects.select_for_update().get(pk=activity.pk)
        require_runs(actor, activity)  # again on the locked row (catch-up #309)
        if activity.state == state:
            return activity
        made = 0
        if state == ActivityState.OPEN and activity.kind == ActivityKind.SHIFTS:
            if not _has_a_shift_ahead(activity):
                raise VolunteerError("Add a shift that is still ahead first.")
        elif state == ActivityState.OPEN and activity.kind == ActivityKind.TURNS:
            with system_access("volunteering: does the activity have its turns yet"):
                has_turns = VolunteerTurn.objects.filter(activity=activity).exists()
            if not has_turns:
                if activity.season_end < timezone.localdate():
                    raise VolunteerError("The season is over. Change its dates first.")
                made = _make_turns(activity)
        previous = activity.state
        activity.state = state
        activity.save(update_fields=["state"])
        # Nobody can take these while it is closed; never live again if it reopens (#482
        # SIR-6003). On opening too: one closed before 0.176.0 may still have some.
        with system_access("volunteering: offers and requests end with sign-up"):
            waiting = VolunteerSwap.objects.filter(turn__activity=activity, state=SwapState.WAITING)
            # The turns first, in id order, as everything that ends a swap locks them (#309).
            turns = {pk for pair in waiting.values_list("turn_id", "target_turn_id") for pk in pair}
            list(
                VolunteerTurn.objects.select_for_update()
                .filter(pk__in=turns - {None})
                .order_by("pk")
                .values_list("pk", flat=True)
            )
            waiting.update(
                state=SwapState.WITHDRAWN,
                decided_at=timezone.now(),
                decided_by=_user(actor),
            )
    record_event(
        "volunteer.activity_state",
        actor=actor,
        request=request,
        target=activity,
        metadata={
            "activity_id": activity.pk,
            "state": state,
            "previous": previous,
            "turns_made": made,
        },
    )
    return activity


# --- Reading an activity's turns ---------------------------------------------------------------


def turns(activity) -> list[VolunteerTurn]:
    with system_access("volunteering: an activity's turns, shown by first name only"):
        return list(
            VolunteerTurn.objects.filter(activity=activity)
            .select_related("holder")
            .order_by("starts_on")
        )


def done_by_turn(activity) -> dict[int, VolunteerDone]:
    with system_access("volunteering: which turns are done"):
        rows = VolunteerDone.objects.filter(turn__activity=activity).select_related("person")
        return {d.turn_id: d for d in rows}


def waiting_offers(activity) -> dict[int, VolunteerSwap]:
    """Open swap offers and trade requests by the asker's turn."""
    now = timezone.now()
    with system_access("volunteering: which turns are offered for a swap"):
        rows = VolunteerSwap.objects.filter(
            turn__activity=activity, state=SwapState.WAITING, ends_at__gt=now
        ).select_related("target_person", "target_turn")
        return {s.turn_id: s for s in rows}


def turn_state(turn, *, done=None, offer=None, today=None) -> str:
    """done, missed, open, offered, this_week, taken, past (closed with nobody)."""
    today = today or timezone.localdate()
    if done is not None:
        return "done"
    if turn.holder_id is None:
        return "missed" if turn.ends_on < today else "open"
    if turn.ends_on < today:
        return "late"
    if offer is not None:
        return "offered"
    if turn.starts_on <= today <= turn.ends_on:
        return "this_week"
    return "taken"


# The season strip's five looks (D-VOLUNTEER-STRIP): each also differs by its border, not only
# its color, so the strip reads in black and white and for color-blind readers.
STRIP = {
    "done": "done",
    "taken": "taken",
    "this_week": "taken",
    "offered": "offered",
    "open": "open",
    "missed": "missed",
    "late": "missed",
}


def season_view(activity, user) -> dict:
    """Everything the activity page shows, in a few queries."""
    today = timezone.localdate()
    rows = turns(activity)
    done = done_by_turn(activity)
    offers = waiting_offers(activity)
    pid = person_id(user)
    board_side = sees_board_side(user, activity)
    names = board_side or (activity.show_names and pid is not None and _person_accepted(pid))
    out = []
    for t in rows:
        state = turn_state(t, done=done.get(t.pk), offer=offers.get(t.pk), today=today)
        mine = pid is not None and t.holder_id == pid
        if t.holder_id is None:
            who = ""
        elif mine:
            who = "You"
        elif board_side:
            who = t.holder.display_name
        elif names:
            who = short_name(t.holder)
        else:
            who = "Taken"
        out.append(
            {
                "turn": t,
                "state": state,
                "mine": mine,
                "who": who,
                "done": done.get(t.pk),
                "offer": offers.get(t.pk),
                "month": t.starts_on.strftime("%B"),
                # The season strip (D-VOLUNTEER-STRIP): one block per turn.
                "strip": STRIP[state],
                "now": t.starts_on <= today <= t.ends_on,
            }
        )
    taken = sum(1 for r in out if r["turn"].holder_id or r["done"])
    open_ahead = [r for r in out if r["state"] == "open"]
    last_done = max((d.done_on for d in done.values()), default=None)
    return {
        "rows": out,
        "taken": taken,
        "total": len(out),
        "open_ahead": open_ahead,
        "next_four": [r for r in out if r["turn"].ends_on >= today][:4],
        "last_done": last_done,
        "missed": [r for r in out if r["state"] in ("missed", "late")],
        "mine": [r for r in out if r["mine"]],
        "board_side": board_side,
    }


def my_turns(user) -> list[VolunteerTurn]:
    pid = person_id(user)
    if pid is None:
        return []
    return list(
        VolunteerTurn.objects.for_user(user)
        .filter(holder_id=pid)
        .select_related("activity")
        .order_by("starts_on")
    )


def answer_until(swap) -> datetime.datetime:
    """Until when a swap can be accepted: the request's own end, or earlier when
    the turn of the person asked comes first."""
    if swap.target_turn_id is None:
        return swap.ends_at
    return min(swap.ends_at, swap_until(swap.target_turn, swap.turn.activity))


def swaps_waiting_for(user) -> list[VolunteerSwap]:
    """Trade requests waiting for ``user``'s answer."""
    pid = person_id(user)
    if pid is None:
        return []
    swaps = list(
        VolunteerSwap.objects.for_user(user)
        .filter(target_person_id=pid, state=SwapState.WAITING, ends_at__gt=timezone.now())
        .select_related("turn", "target_turn", "asker", "turn__activity")
    )
    for s in swaps:
        s.answer_by = answer_until(s)
    return swaps


def changes(activity, limit=12) -> list[VolunteerTurnChange]:
    with system_access("volunteering: the activity's change log (board side)"):
        return list(
            VolunteerTurnChange.objects.filter(turn__activity=activity)
            .select_related("turn", "holder", "previous")
            .order_by("-at", "-id")[:limit]
        )


def volunteers(activity) -> list[tuple]:
    """(person, turns held) for the board side, most first."""
    with system_access("volunteering: who volunteers (board side)"):
        from community.models import Person

        counts = (
            VolunteerTurn.objects.filter(activity=activity, holder__isnull=False)
            .values("holder_id")
            .annotate(n=Count("id"))
        )
        by_id = {c["holder_id"]: c["n"] for c in counts}
        people = Person.objects.filter(pk__in=by_id)
        return sorted(((p, by_id[p.pk]) for p in people), key=lambda x: (-x[1], x[0].display_name))


def backups(activity) -> list[VolunteerBackup]:
    with system_access("volunteering: the backup list (board side, and the count)"):
        return list(
            VolunteerBackup.objects.filter(activity=activity, left_at__isnull=True).select_related(
                "person"
            )
        )


def shown_name(person, viewer_pid, board_side: bool) -> str:
    """A volunteer as this reader sees them (after ``names_for`` said yes)."""
    if viewer_pid is not None and person.pk == viewer_pid:
        return "You"
    return person.display_name if board_side else short_name(person)


def names_for(user, activity) -> bool:
    """Whether ``user`` sees who volunteers (D-VOLUNTEER-NAMES): the board
    side always; a neighbor when the activity shows names and they accepted
    the terms themselves."""
    return sees_board_side(user, activity) or (
        activity.show_names and can_take_part(user) and accepted(user) is not None
    )


def on_list_since(user, activity):
    """When ``user`` joined the activity's list; None when not on it."""
    pid = person_id(user)
    if pid is None:
        return None
    return (
        VolunteerBackup.objects.for_user(user)
        .filter(activity=activity, person_id=pid, left_at__isnull=True)
        .values_list("joined_at", flat=True)
        .first()
    )


def on_backup_list(user, activity) -> bool:
    return on_list_since(user, activity) is not None


def done_log(activity) -> list[VolunteerDone]:
    with system_access("volunteering: the work done log (board side)"):
        return list(
            VolunteerDone.objects.filter(turn__activity=activity)
            .select_related("turn", "person")
            .order_by("-done_on", "-id")
        )


# --- Changing who holds a turn -----------------------------------------------------------------


def _locked_turn(turn) -> VolunteerTurn:
    with system_access("volunteering: lock the turn being changed"):
        return (
            VolunteerTurn.objects.select_for_update(of=("self",))
            .select_related("activity", "activity__committee")
            .get(pk=turn.pk)
        )


def _change(turn, *, action, holder_id, actor, note="", swap=None) -> VolunteerTurnChange:
    previous = turn.holder_id
    turn.holder_id = holder_id
    turn.save(update_fields=["holder"])
    return VolunteerTurnChange.objects.create(
        turn=turn,
        action=action,
        holder_id=holder_id,
        previous_id=previous,
        by=actor,
        note=note[:NOTE_MAX],
        swap=swap,
    )


def _audit_turn(name, turn, actor, request, **extra):
    record_event(
        name,
        actor=actor,
        request=request,
        target=turn,
        metadata={"activity_id": turn.activity_id, "turn_id": turn.pk, **extra},
    )


def _ready_volunteer(actor) -> int:
    policy.require(actor, "volunteer.take_part")
    _refuse_read_only(actor)
    pid = person_id(actor)
    if pid is None:
        raise PermissionDenied("volunteer.take_part")
    if not _person_accepted(pid):
        raise VolunteerError("Accept the volunteer terms first.")
    return pid


def _fair_share_ok(activity, pid, today) -> bool:
    """Whether ``pid`` may hold one more turn. Called inside the change's
    transaction: one volunteer's takes of one activity are counted one at a
    time (an advisory lock per activity and person, taken after the turn's row
    lock), so two takes at once can't pass the limit (catch-up #305 SIR-003, #309)."""
    if not activity.fair_share_max:
        return True
    if activity.fair_share_until and today > activity.fair_share_until:
        return True
    from core.locks import lock

    lock("volunteer_fair_share", f"{activity.pk}:{pid}")
    with system_access("volunteering: how many turns this volunteer holds"):
        held = VolunteerTurn.objects.filter(activity=activity, holder_id=pid).count()
    return held < activity.fair_share_max


def _refuse_if_done(turn) -> None:
    """A turn marked done keeps its holder (catch-up #309)."""
    with system_access("volunteering: is the turn marked done"):
        done = VolunteerDone.objects.filter(turn=turn).exists()
    if done:
        raise VolunteerError("This turn is marked done, so it can't change hands.")


def take(turn, *, actor, request=None) -> VolunteerTurn:
    """Take an open turn of an open activity."""
    pid = _ready_volunteer(actor)
    today = timezone.localdate()
    with transaction.atomic():
        turn = _locked_turn(turn)
        activity = turn.activity
        if activity.state != ActivityState.OPEN:
            raise VolunteerError("Sign-up is closed for this activity.")
        _refuse_if_done(turn)
        if turn.holder_id is not None:
            raise VolunteerError("Someone took this turn a moment ago. Choose another.")
        if turn.ends_on < today:
            raise VolunteerError("This turn is over.")
        if not _fair_share_ok(activity, pid, today):
            until = activity.fair_share_until
            when = f" until {until:%B} {until.day}" if until else ""
            raise VolunteerError(
                f"Everyone can take up to {activity.fair_share_max} turns{when}, so that "
                "the work is shared."
            )
        _change(turn, action=TurnAction.TOOK, holder_id=pid, actor=actor)
    _audit_turn("volunteer.turn_taken", turn, actor, request)
    return turn


def can_back_out(turn, now=None) -> bool:
    now = now or timezone.now()
    return now < back_out_until(turn, turn.activity)


def back_out(turn, *, actor, request=None) -> VolunteerTurn:
    """The holder gives the turn back, until ``back_out_hours`` before it
    starts. The backup list is told the turn is open again."""
    policy.require(actor, "volunteer.take_part")
    _refuse_read_only(actor)
    pid = person_id(actor)
    with transaction.atomic():
        turn = _locked_turn(turn)
        if pid is None or turn.holder_id != pid:
            raise PermissionDenied("volunteer.back_out")
        _refuse_if_done(turn)
        if not can_back_out(turn):
            raise VolunteerError(
                f"Your turn starts within {turn.activity.back_out_hours} hours. Offer a swap "
                "or ask the committee to cover it."
            )
        _change(turn, action=TurnAction.BACKED_OUT, holder_id=None, actor=actor)
        _end_swaps_for(turn, SwapState.WITHDRAWN, actor)
        transaction.on_commit(lambda: _tell_backups_open(turn))
    _audit_turn("volunteer.turn_backed_out", turn, actor, request)
    return turn


def assign(turn, *, person, actor, note="", request=None) -> VolunteerTurn:
    """A runner puts someone on a turn (open or not), or clears it
    (``person`` None). The person must have accepted the terms."""
    note = _text(note, NOTE_MAX, "the note")
    with transaction.atomic():
        turn = _locked_turn(turn)
        require_runs(actor, turn.activity)
        _refuse_read_only(actor)
        if person is not None:
            if not _person_accepted(person.pk):
                raise VolunteerError(
                    "They have not accepted the volunteer terms yet. Ask them to sign up "
                    "on the Volunteer page first."
                )
            if not _person_takes_part(person):
                raise VolunteerError("Only owners, household members and tenants volunteer.")
        if (person.pk if person else None) == turn.holder_id:
            return turn
        _refuse_if_done(turn)
        if person is not None and person.pk == person_id(actor):
            # A runner putting themselves on a turn is a volunteer like any other:
            # an open turn only, within the fair share (catch-up #305 SIR-007).
            if turn.holder_id is not None:
                raise VolunteerError(
                    "Someone holds this turn. Ask them to swap, or ask another runner."
                )
            if not _fair_share_ok(turn.activity, person.pk, timezone.localdate()):
                raise VolunteerError("You hold your fair share of turns already.")
        action = TurnAction.ASSIGNED if person is not None else TurnAction.CLEARED
        _change(
            turn, action=action, holder_id=person.pk if person else None, actor=actor, note=note
        )
        _end_swaps_for(turn, SwapState.WITHDRAWN, actor)
    _audit_turn("volunteer.turn_assigned", turn, actor, request, cleared=person is None)
    if person is not None:
        _tell_assigned(turn, person)
    return turn


def _person_takes_part(person) -> bool:
    user = getattr(person, "user", None)
    return user is not None and user.is_active and policy.can(user, "volunteer.take_part")


def assignable_people(activity) -> list:
    """People a runner may put on a turn: they accepted the terms in force
    and take part (owners, household members, tenants with a login)."""
    from community.models import Person

    terms = current_terms()
    if terms is None:
        return []
    with system_access("volunteering: volunteers a runner may assign"):
        ids = VolunteerTermsAcceptance.objects.filter(terms=terms).values_list(
            "person_id", flat=True
        )
        people = list(Person.objects.filter(pk__in=list(ids)).select_related("user"))
    return sorted(
        (p for p in people if _person_takes_part(p)), key=lambda p: p.display_name.lower()
    )


LEFT_NOTE = "No longer takes part (home sold or login off)"


def release_departed(today=None, *, daily: bool = False) -> int:
    """Open again every coming or running turn whose holder can no longer take
    part (they sold their home, or their login is off): the seller can't back
    out or mark it done, so the week would sit "Taken" until it was missed
    (#706). The backup list is asked as for a back-out and the people who run
    the activity get one line. Called when an ownership ends and by the daily
    run (``daily``), so a sale recorded for a later day is picked up on that day.
    The daily run goes on to say that a turn starting soon is open, so here it
    is not told twice."""
    today = today or timezone.localdate()
    with system_access("volunteering: turns held by people who left"):
        held = list(
            VolunteerTurn.objects.filter(
                holder__isnull=False,
                ends_on__gte=today,
                activity__kind=ActivityKind.TURNS,
                activity__state__in=(ActivityState.OPEN, ActivityState.CLOSED),
            )
            .exclude(pk__in=VolunteerDone.objects.values_list("turn_id", flat=True))
            .select_related("holder__user")
        )
    opened = 0
    for row in held:
        if _person_takes_part(row.holder):
            continue
        with transaction.atomic(), system_access("volunteering: open a turn its holder left"):
            turn = _locked_turn(row)
            if turn.holder_id != row.holder_id:
                continue
            if VolunteerDone.objects.filter(turn_id=turn.pk).exists():
                continue  # marked done at the same moment
            left_user = row.holder.user
            if left_user is not None:
                # The record's "by" is the person whose leaving opened it.
                _change(
                    turn,
                    action=TurnAction.CLEARED,
                    holder_id=None,
                    actor=left_user,
                    note=LEFT_NOTE,
                )
            else:
                turn.holder_id = None
                turn.save(update_fields=["holder"])
            _end_swaps_for(turn, SwapState.WITHDRAWN, SYSTEM)
            soon = 0 <= (turn.starts_on - today).days <= turn.activity.open_alert_days
            asked_next = (  # the daily run goes on to tell about it, unless it once did
                daily
                and soon
                and turn.activity.state == ActivityState.OPEN
                and not VolunteerNotice.objects.filter(
                    activity=turn.activity, turn=turn, kind="open_soon"
                ).exists()
            )
            if not asked_next:
                transaction.on_commit(lambda turn=turn: _tell_holder_left(turn))
        _audit_turn("volunteer.turn_opened_holder_left", turn, None, None)
        opened += 1
    return opened


def _tell_holder_left(turn) -> None:
    activity = turn.activity
    if activity.state == ActivityState.OPEN:
        _tell_backups_open(turn)
    url = link("volunteer_manage", activity.pk)
    _send(
        runner_emails(activity),
        f"A turn is open again: {activity.title}, {_when(turn)}",
        "The volunteer who had this turn no longer takes part (their home was sold or "
        "their login is off), so the turn is open again."
        + (" The backup list was asked." if activity.state == ActivityState.OPEN else "")
        + (
            " If nobody takes it, a committee member covers it."
            if activity.state == ActivityState.OPEN
            else " Sign-up is closed, so assign someone or cover it."
        ),
        url,
        {url: "See the turn"},
    )


# --- Swaps -------------------------------------------------------------------------------------


def _end_swaps_for(turn, state, actor) -> None:
    with system_access("volunteering: swaps that end with the turn's change"):
        VolunteerSwap.objects.filter(
            Q(turn=turn) | Q(target_turn=turn), state=SwapState.WAITING
        ).update(state=state, decided_at=timezone.now(), decided_by=_user(actor))


def ask_swap(turn, *, target_turn=None, note="", actor, request=None) -> VolunteerSwap:
    """The holder asks to trade with ``target_turn`` (its holder answers) or,
    with no target, offers the turn to anyone."""
    policy.require(actor, "volunteer.take_part")
    _refuse_read_only(actor)
    pid = person_id(actor)
    note = _text(note, NOTE_MAX, "the note")
    with transaction.atomic():
        # In turn with sign-up closing (``set_state``), which ends what waits.
        with system_access("volunteering: is sign-up open"):
            activity = VolunteerActivity.objects.select_for_update(no_key=True).get(
                pk=turn.activity_id
            )
        # Both turns in id order, as answer_swap has it: two holders asking for each
        # other's turn never wait on one another (0.163 review SIR-5751).
        locked = {
            pk: _locked_turn(VolunteerTurn(pk=pk))
            for pk in sorted({turn.pk} | ({target_turn.pk} if target_turn is not None else set()))
        }
        turn = locked[turn.pk]
        if pid is None or turn.holder_id != pid:
            raise PermissionDenied("volunteer.swap")
        _refuse_if_done(turn)
        if activity.state != ActivityState.OPEN:
            raise VolunteerError("Sign-up is closed for this activity.")
        ends = swap_until(turn, activity)
        if timezone.now() >= ends:
            raise VolunteerError(
                f"Swap requests close {activity.swap_hours} hours before the turn starts. "
                "Ask the committee to cover it."
            )
        target_person = None
        if target_turn is not None:
            target_turn = locked[target_turn.pk]
            if target_turn.activity_id != activity.pk or target_turn.pk == turn.pk:
                raise VolunteerError("Choose another turn of the same activity.")
            if target_turn.holder_id is None:
                raise VolunteerError("That turn is open: take it instead, then back out of yours.")
            if target_turn.holder_id == pid:
                raise VolunteerError("That turn is already yours.")
            if timezone.now() >= swap_until(target_turn, activity):
                raise VolunteerError("That turn starts too soon to swap.")
            _refuse_if_done(target_turn)  # stand-in SIR-502
            with system_access("volunteering: who holds the turn asked for in a trade"):
                target_person = target_turn.holder
        with system_access("volunteering: one waiting request per turn"):
            if VolunteerSwap.objects.filter(turn=turn, state=SwapState.WAITING).exists():
                raise VolunteerError("You already asked. Withdraw that request first.")
        swap = VolunteerSwap.objects.create(
            turn=turn,
            asker_id=pid,
            target_turn=target_turn,
            target_person=target_person,
            note=note,
            ends_at=ends,
        )
    record_event(
        "volunteer.swap_asked",
        actor=actor,
        request=request,
        target=swap,
        metadata={
            "activity_id": activity.pk,
            "turn_id": turn.pk,
            "swap_id": swap.pk,
            "target_turn_id": target_turn.pk if target_turn else 0,
        },
    )
    if target_person is not None:
        _tell_swap_asked(swap)
    return swap


def swap_for(user, pk) -> VolunteerSwap:
    """A swap the reader is part of (asker or person asked), an open offer
    of an open activity (any volunteer may take it), or the board side."""
    from django.http import Http404

    with system_access("volunteering: a swap request, checked below"):
        swap = (
            VolunteerSwap.objects.select_related("turn", "turn__activity", "target_turn", "asker")
            .filter(pk=pk)
            .first()
        )
    if swap is None:
        raise Http404
    activity = activity_for(user, swap.turn.activity_id)
    pid = person_id(user)
    if pid is not None and pid in (swap.asker_id, swap.target_person_id):
        return swap
    if swap.target_turn_id is None and swap.state == SwapState.WAITING and can_take_part(user):
        return swap
    if sees_board_side(user, activity):
        return swap
    raise Http404


def answer_swap(swap, *, accept: bool, actor, request=None) -> VolunteerSwap:
    """The person asked accepts (the two turns change hands) or declines."""
    pid = _ready_volunteer(actor) if accept else person_id(actor)
    policy.require(actor, "volunteer.take_part")
    _refuse_read_only(actor)
    ended = ""
    with transaction.atomic():
        with system_access("volunteering: the swap being answered"):
            swap = VolunteerSwap.objects.get(pk=swap.pk)
        if swap.target_turn_id is None or pid is None or swap.target_person_id != pid:
            raise PermissionDenied("volunteer.swap_answer")
        # One lock order everywhere (catch-up #309): the turns in id order, then the
        # swap, as assign and back_out lock the turn before ending its swaps.
        if swap.turn_id < swap.target_turn_id:
            turn = _locked_turn(swap.turn)
            theirs = _locked_turn(swap.target_turn)
        else:
            theirs = _locked_turn(swap.target_turn)
            turn = _locked_turn(swap.turn)
        swap = _locked_swap(swap)
        # Checked after the locks, so a deadline that passed while waiting counts.
        if swap.state != SwapState.WAITING or timezone.now() >= swap.ends_at:
            raise VolunteerError("This request has ended.")
        if accept:
            _refuse_if_done(turn)
            _refuse_if_done(theirs)
        if accept and turn.activity.state != ActivityState.OPEN:
            raise VolunteerError("Sign-up is closed for this activity.")
        if not accept:
            _close_swap(swap, SwapState.DECLINED, actor)
        else:
            from community.models import Person

            with system_access("volunteering: does the asker still take part"):
                asker = Person.objects.select_related("user").get(pk=swap.asker_id)
            if turn.holder_id != swap.asker_id or theirs.holder_id != pid:
                ended = "One of the turns changed hands since. Nothing was swapped."
            elif not _person_takes_part(asker):
                # Sold, moved out or lost their login since asking (stand-in SIR-506).
                ended = "Your neighbor can no longer volunteer, so the swap can't go ahead."
            if ended:
                # The request can never go ahead: it ends here, and the refusal is
                # raised after the commit so the close is kept (stand-in SIR-508).
                _close_swap(swap, SwapState.WITHDRAWN, actor)
            else:
                if timezone.now() >= swap_until(theirs, theirs.activity):
                    raise VolunteerError("Your turn starts too soon to swap.")
                if not _person_accepted(swap.asker_id):
                    # Newer terms since the ask: the asker takes no turn until they
                    # accept them (CodeRabbit, PR 306; catch-up #309).
                    raise VolunteerError(
                        "Your neighbor hasn't accepted the latest volunteer terms yet, so the "
                        "swap can't go ahead. Try again once they have."
                    )
                _close_swap(swap, SwapState.ACCEPTED, actor)
                _change(turn, action=TurnAction.SWAPPED, holder_id=pid, actor=actor, swap=swap)
                _change(
                    theirs,
                    action=TurnAction.SWAPPED,
                    holder_id=swap.asker_id,
                    actor=actor,
                    swap=swap,
                )
                _end_other_swaps(swap, actor)
    if ended:
        raise VolunteerError(ended)
    record_event(
        "volunteer.swap_answered",
        actor=actor,
        request=request,
        target=swap,
        metadata={"swap_id": swap.pk, "accepted": bool(accept)},
    )
    _tell_asker(swap, accepted=accept)
    return swap


def take_offer(swap, *, actor, request=None) -> VolunteerSwap:
    """Anyone (not the asker) takes a turn offered to anyone: it becomes theirs."""
    pid = _ready_volunteer(actor)
    today = timezone.localdate()
    ended = False
    with transaction.atomic():
        with system_access("volunteering: the offer being taken"):
            swap = VolunteerSwap.objects.get(pk=swap.pk)
        if swap.target_turn_id is not None:
            raise PermissionDenied("volunteer.offer_take")
        # The turn first, then the swap (one lock order, catch-up #309).
        turn = _locked_turn(swap.turn)
        swap = _locked_swap(swap)
        if swap.state != SwapState.WAITING or timezone.now() >= swap.ends_at:
            raise VolunteerError("Someone took it already, or the offer has ended.")
        if swap.asker_id == pid:
            raise VolunteerError("This is your own offer.")
        _refuse_if_done(turn)
        if turn.activity.state != ActivityState.OPEN:
            raise VolunteerError("Sign-up is closed for this activity.")
        if turn.holder_id != swap.asker_id:
            # Refused after the commit, so the close is kept (as answer_swap, SIR-5753).
            _close_swap(swap, SwapState.WITHDRAWN, actor)
            ended = True
        elif not _fair_share_ok(turn.activity, pid, today):
            raise VolunteerError("You hold your fair share of turns already.")
        else:
            _close_swap(swap, SwapState.ACCEPTED, actor)
            _change(turn, action=TurnAction.OFFER_TAKEN, holder_id=pid, actor=actor, swap=swap)
            _end_other_swaps(swap, actor)
    if ended:
        raise VolunteerError("The turn changed hands since. Nothing was changed.")
    record_event(
        "volunteer.offer_taken",
        actor=actor,
        request=request,
        target=swap,
        metadata={"swap_id": swap.pk, "turn_id": turn.pk},
    )
    _tell_asker(swap, accepted=True)
    return swap


def withdraw_swap(swap, *, actor, request=None) -> VolunteerSwap:
    policy.require(actor, "volunteer.take_part")
    _refuse_read_only(actor)
    pid = person_id(actor)
    with transaction.atomic():
        with system_access("volunteering: the swap being withdrawn"):
            swap = VolunteerSwap.objects.get(pk=swap.pk)
        _locked_turn(swap.turn)  # one lock order: the turn, then the swap (#309)
        swap = _locked_swap(swap)
        if pid is None or swap.asker_id != pid:
            raise PermissionDenied("volunteer.swap_withdraw")
        if swap.state != SwapState.WAITING:
            raise VolunteerError("This request has ended.")
        _close_swap(swap, SwapState.WITHDRAWN, actor)
    record_event(
        "volunteer.swap_withdrawn",
        actor=actor,
        request=request,
        target=swap,
        metadata={"swap_id": swap.pk},
    )
    return swap


def _locked_swap(swap) -> VolunteerSwap:
    with system_access("volunteering: lock the swap"):
        return VolunteerSwap.objects.select_for_update().get(pk=swap.pk)


def _close_swap(swap, state, actor) -> None:
    swap.state = state
    swap.decided_at = timezone.now()
    swap.decided_by = _user(actor)
    swap.save(update_fields=["state", "decided_at", "decided_by"])


def _end_other_swaps(swap, actor) -> None:
    turn_ids = [swap.turn_id] + ([swap.target_turn_id] if swap.target_turn_id else [])
    with system_access("volunteering: other requests on the swapped turns"):
        VolunteerSwap.objects.filter(
            Q(turn_id__in=turn_ids) | Q(target_turn_id__in=turn_ids), state=SwapState.WAITING
        ).exclude(pk=swap.pk).update(
            state=SwapState.WITHDRAWN, decided_at=timezone.now(), decided_by=_user(actor)
        )


def expire_swaps(now=None) -> int:
    now = now or timezone.now()
    with system_access("volunteering: swap requests past their end"):
        return VolunteerSwap.objects.filter(state=SwapState.WAITING, ends_at__lte=now).update(
            state=SwapState.EXPIRED, decided_at=now
        )


# --- Done records ------------------------------------------------------------------------------


def done_for(user, pk) -> VolunteerDone:
    """A done record: its volunteer, or the board side of its activity."""
    from django.http import Http404

    with system_access("volunteering: a done record, checked below"):
        done = VolunteerDone.objects.select_related("turn", "turn__activity").filter(pk=pk).first()
    if done is None:
        raise Http404
    activity = activity_for(user, done.turn.activity_id)
    pid = person_id(user)
    if pid is not None and pid in (done.person_id, done.turn.holder_id):
        return done
    if sees_board_side(user, activity):
        return done
    raise Http404


def _photo(uploaded) -> dict:
    """One photo made safe the vendor reviews' way: the original is scanned,
    re-encoded as JPEG (location and camera details gone) and never kept."""
    from community import vendor_review_photos as vp

    size = getattr(uploaded, "size", 0) or 0
    if size == 0:
        raise VolunteerError("A photo is empty.")
    if size > vp.PHOTO_MAX_BYTES:
        raise VolunteerError(f"Photos must be {vp.PHOTO_MAX_BYTES // (1024 * 1024)} MB or smaller.")
    uploaded.seek(0)
    data = uploaded.read(vp.PHOTO_MAX_BYTES + 1)
    try:
        vp._scan_original(data)
        return vp.reencode(data)
    except vp.PhotoError as exc:
        raise VolunteerError(str(exc)) from exc


def photos_of(done) -> list[dict]:
    """The done record's photos: (full id, thumb id) pairs in upload order."""
    from documents.attachments import attachments_for

    files = list(attachments_for(done).order_by("id"))
    fulls = [f for f in files if f.label == "full"]
    thumbs = [f for f in files if f.label == "thumb"]
    return [
        {"full": f.pk, "thumb": thumbs[i].pk if i < len(thumbs) else f.pk}
        for i, f in enumerate(fulls)
    ]


def mark_done(
    turn,
    *,
    done_on,
    covered=(),
    height="",
    minutes=None,
    note="",
    photos=(),
    actor,
    request=None,
) -> VolunteerDone:
    """The holder (or a runner, covering it) marks the turn done, with at
    least one photo when the activity asks for one."""
    from django.core.files.uploadedfile import SimpleUploadedFile

    from documents import attachments
    from documents.services import DocumentError

    policy.require(actor, "volunteer.view")
    _refuse_read_only(actor)
    pid = person_id(actor)
    note = _text(note, DONE_NOTE_MAX, "the note", one_line=False)
    if height not in GrassHeight.values:
        raise VolunteerError("Choose how tall it was.")
    if minutes is not None and not 0 <= int(minutes) <= 24 * 60:
        raise VolunteerError("Time spent: up to 24 hours.")
    photos = [p for p in photos if p]
    if len(photos) > MAX_PHOTOS:
        raise VolunteerError(f"Up to {MAX_PHOTOS} photos.")
    # Cheap right check before the photo work (scan, re-encode); repeated under the lock.
    with system_access("volunteering: who holds the turn, before reading photos"):
        holder_id = VolunteerTurn.objects.filter(pk=turn.pk).values_list("holder_id", flat=True)
        holder_id = next(iter(holder_id), None)
    if not (pid is not None and holder_id == pid) and not runs(actor, turn.activity):
        raise PermissionDenied("volunteer.done")
    prepared = [_photo(p) for p in photos]  # checked, scanned, location removed
    # Files stored before a failure later in the transaction are removed, so a
    # failed mark leaves no photo behind (catch-up #309).
    stored: list = []
    try:
        with transaction.atomic():
            # Once committed the photos belong to the record: an error in a later
            # on-commit step never removes them (stand-in SIR-002/SIR-501).
            transaction.on_commit(stored.clear)
            turn = _locked_turn(turn)
            activity = turn.activity
            mine = pid is not None and turn.holder_id == pid
            if not mine and not runs(actor, activity):
                raise PermissionDenied("volunteer.done")
            if pid is None:
                raise VolunteerError(
                    "Only a person in the community register can mark a turn done."
                )
            today = timezone.localdate()
            if done_on is None or done_on > today:
                raise VolunteerError("Choose the day it was done (not a future day).")
            if done_on < turn.starts_on - datetime.timedelta(days=3):
                raise VolunteerError("That day is before this turn.")
            if activity.photo_required and not photos:
                raise VolunteerError("Add at least one photo of the finished job.")
            places = activity.places_list()
            covered = [c for c in covered if c in places]
            if places and not covered:
                raise VolunteerError("Check what you covered.")
            with system_access("volunteering: is this turn marked done already"):
                already = VolunteerDone.objects.filter(turn=turn).exists()
            if already:
                raise VolunteerError("This turn is already marked done.")
            try:
                done = VolunteerDone.objects.create(
                    turn=turn,
                    person_id=pid,
                    done_on=done_on,
                    covered=", ".join(covered)[:300],
                    height=height,
                    minutes=minutes,
                    note=note,
                    recorded_by=actor,
                )
            except IntegrityError as exc:  # pragma: no cover - the check above runs under the lock
                raise VolunteerError("This turn is already marked done.") from exc
            # A done turn keeps its holder: its waiting swaps and offers end now
            # (stand-in SIR-501).
            _end_swaps_for(turn, SwapState.WITHDRAWN, actor)
            for made in prepared:
                try:
                    for label in ("full", "thumb"):
                        file = SimpleUploadedFile(
                            f"photo-{label}.jpg", made[label], content_type="image/jpeg"
                        )
                        stored.append(
                            attachments.attach(
                                done, file, actor=actor, label=label, allowed={"jpg"}
                            )
                        )
                except DocumentError as exc:
                    raise VolunteerError(str(exc)) from exc
    except BaseException:
        for attachment in stored:
            try:
                attachment.file.storage.delete(attachment.file.name)
            except Exception:  # cleanup only; the error that matters is re-raised
                logger.warning("volunteer.photo_cleanup_failed")
        raise
    record_event(
        "volunteer.turn_done",
        actor=actor,
        request=request,
        target=done,
        metadata={
            "activity_id": activity.pk,
            "turn_id": turn.pk,
            "covered_by_committee": not mine,
            "photos": len(prepared),
            "height": height or "none",
        },
    )
    if height == GrassHeight.OVER_12 or note:
        _tell_runners_done_note(done, over=height == GrassHeight.OVER_12)
    return done


# --- Backup list -------------------------------------------------------------------------------


def join_backup(activity, *, actor, request=None) -> VolunteerBackup:
    pid = _ready_volunteer(actor)
    with transaction.atomic():
        from core.locks import lock

        lock(VolunteerActivity, activity.pk)
        # The row lock closing takes, so a closing under way is waited for and read.
        activity = VolunteerActivity.objects.select_for_update().get(pk=activity.pk)
        if activity.kind != ActivityKind.TURNS and activity.state != ActivityState.OPEN:
            raise VolunteerError("Sign-up is closed for this activity.")
        with system_access("volunteering: is this person on the backup list"):
            row = VolunteerBackup.objects.filter(
                activity=activity, person_id=pid, left_at__isnull=True
            ).first()
        if row is None:
            row = VolunteerBackup.objects.create(activity=activity, person_id=pid)
    record_event(
        "volunteer.backup_joined",
        actor=actor,
        request=request,
        target=row,
        metadata={"activity_id": activity.pk},
    )
    return row


def leave_backup(activity, *, actor, request=None) -> None:
    policy.require(actor, "volunteer.take_part")
    pid = person_id(actor)
    with system_access("volunteering: the person's own backup list entry"):
        n = VolunteerBackup.objects.filter(
            activity=activity, person_id=pid, left_at__isnull=True
        ).update(left_at=timezone.now())
    if n:
        record_event(
            "volunteer.backup_left",
            actor=actor,
            request=request,
            metadata={"activity_id": activity.pk},
        )


# --- Emails ------------------------------------------------------------------------------------


def _emails_of(person_ids, *, also_off: bool = False) -> list[str]:
    """``also_off``: also of people whose login is off (what they signed up for ended)."""
    from community.models import Person

    with system_access("volunteering: who to email"):
        people = Person.objects.filter(pk__in=list(person_ids), user__isnull=False)
        if not also_off:
            people = people.filter(user__is_active=True)
        return [e for e in people.values_list("user__email", flat=True) if e]


def runner_emails(activity) -> list[str]:
    """The activity's committee members; with no committee, the board."""
    if activity.committee_id is None or not activity.committee.active:
        from community.services import board_emails

        return board_emails()
    with system_access("volunteering: the committee members who run it"):
        # Only members who still own a home or sit on the board (#706).
        return _emails_of(policy.serving_committee_people(activity.committee_id))


def _when(turn) -> str:
    a, b = turn.starts_on, turn.ends_on
    if a == b:
        return f"{a:%a} {a:%b} {a.day}"
    return f"{a:%b} {a.day} to {b:%b} {b.day}"


def _moment(at) -> str:
    at = timezone.localtime(at)
    return f"{at:%a} {at:%b} {at.day}, {at:%-I:%M %p}"


def _send(emails, subject, body, url, buttons=None, *, time_bound=False, reminder=""):
    from comms.notify import send_update
    from core.site_name import short_name as site

    parts = [body, url, f"-- \n{settings.SITE_NAME}"]
    send_update(
        emails,
        subject=f"[{site()}] {subject}"[:200],
        body="\n\n".join(p for p in parts if p),
        link=url,
        buttons=buttons,
        # Reminders, and notices of a turn missed or overdue, never wait for a weekly summary.
        time_bound=time_bound or bool(reminder),
        reminder=reminder,
    )


def turn_reminder_needed(args, user=None) -> bool:
    """Whether the turn is still this holder's to do (``core.reminders``): (turn, person)."""
    turn = _turn_to_do(args[0])
    return bool(turn and turn.holder_id == int(args[1]) and turn.ends_on >= timezone.localdate())


def gap_reminder_needed(args, user=None) -> bool:
    """Whether something is still missing (``core.reminders``): ("open", turn) nobody has
    the coming turn, ("missed", turn) it ended and is not marked done, ("quiet", activity,
    day) nothing was marked done since that day."""
    what = args[0]
    if what == "quiet":
        activity = VolunteerActivity.objects.filter(pk=args[1], state__in=RUNNING).first()
        since = datetime.date.fromisoformat(args[2])
        return activity is not None and not any(
            d.done_on > since for d in done_by_turn(activity).values()
        )
    turn = _turn_to_do(args[1])
    if turn is None or what == "missed":
        return turn is not None
    return (
        turn.holder_id is None
        and turn.activity.state == ActivityState.OPEN
        and turn.ends_on >= timezone.localdate()
    )


RUNNING = (ActivityState.OPEN, ActivityState.CLOSED)


def _turn_to_do(turn_id):
    """The turn as it is now, or None: done, gone, or its activity over."""
    with system_access("volunteering: reminder still needed"):
        turn = (
            VolunteerTurn.objects.select_related("activity")
            .filter(pk=turn_id, activity__state__in=RUNNING)
            .first()
        )
    return None if turn is None or turn.pk in done_by_turn(turn.activity) else turn


def _tell_backups_open(turn) -> None:
    rows = backups(turn.activity)
    emails = _emails_of(b.person_id for b in rows if b.person_id != turn.holder_id)
    if not emails:
        return
    url = link("volunteer_activity", turn.activity_id)
    _send(
        emails,
        f"A turn opened up: {turn.activity.title}",
        f"{_when(turn)} has nobody now. You are on the backup list for "
        f"{turn.activity.title}: if you can take it, sign in and choose Take this turn.",
        url,
        {url: "See the open turn"},
        reminder=reminders.ref("volunteer_gap", "open", turn.pk),
    )


def _tell_backups_missed(turn) -> None:
    """A turn that ended without being marked done: the backup list hears of it too, then
    the committee covers it (owner decision; #309). It can't be taken any more, so they
    tell the committee."""
    rows = backups(turn.activity)
    url = link("volunteer_activity", turn.activity_id)
    _send(
        _emails_of(b.person_id for b in rows if b.person_id != turn.holder_id),
        f"Can you help catch up? {turn.activity.title}",
        f"{_when(turn)} has ended and isn't marked done. You are on the backup list for "
        f"{turn.activity.title}: if you can help, tell the committee, so two people don't "
        "do the same work.",
        url,
        {url: "See the activity"},
        reminder=reminders.ref("volunteer_gap", "missed", turn.pk),
    )


def _tell_assigned(turn, person) -> None:
    url = link("volunteer_turn", turn.pk)
    _send(
        _emails_of([person.pk]),
        f"You're down for {turn.activity.title}",
        f"The committee put you down for {_when(turn)}. If you can't do it, sign in to "
        "offer a swap or tell the committee.",
        url,
        {url: "See your turn"},
    )


def _tell_swap_asked(swap) -> None:
    url = link("volunteer_swap", swap.pk)
    _send(
        _emails_of([swap.target_person_id]),
        "A neighbor asks to swap turns",
        f"A neighbor asks to swap their {_when(swap.turn)} for your {_when(swap.target_turn)}. "
        f"Accept by {_moment(answer_until(swap))}. Nothing changes unless you do.",
        url,
        {url: "Answer the request"},
    )


def _tell_asker(swap, *, accepted: bool) -> None:
    url = link("volunteer_activity", swap.turn.activity_id)
    word = "accepted" if accepted else "declined"
    _send(
        _emails_of([swap.asker_id]),
        f"Your swap request was {word}",
        f"Your request about {_when(swap.turn)} was {word}.",
        url,
    )


def _tell_runners_done_note(done, *, over: bool) -> None:
    activity = done.turn.activity
    url = link("volunteer_manage", activity.pk)
    what = "It was over 12 inches before the cut. " if over else ""
    _send(
        runner_emails(activity),
        f"Note on {activity.title}: {_when(done.turn)}",
        f"{what}The volunteer left a note when marking {_when(done.turn)} done. "
        "Sign in to read it.",
        url,
    )


# --- The daily run -----------------------------------------------------------------------------


class _Run:
    """The daily run's notices: each is recorded once its emails were sent, so one the
    mail service failed on is not taken for sent. Everything mailed between two
    ``_once`` calls belongs to the first."""

    def __init__(self):
        self.notice, self.before, self.lost, self.reminder = None, (0, 0), 0, ""

    def start(self, notice, counts, reminder="") -> None:
        self.notice, self.before = notice, (counts.sent, counts.failed)
        self.reminder = reminder

    def settle(self, counts, *, stopped: bool = False) -> None:
        """``stopped``: an error ended the run in the middle of this notice, so it counts
        only when something of it went out."""
        notice, self.notice = self.notice, None
        if notice is None:
            return
        sent, failed = counts.sent - self.before[0], counts.failed - self.before[1]
        if stopped and not sent:
            return
        if failed and not sent:
            self.lost += 1
        elif sent or reminders.still(self.reminder):
            # Not when it stopped being needed just before it went: if the gap opens again,
            # it is sent then (#818).
            _record_notice(*notice)


_run: ContextVar = ContextVar("volunteer_run", default=None)


def _once(activity, turn, kind, reminder="") -> bool:
    """Whether this notice goes now: False when it was already sent, or when the
    ``reminder`` is not needed any more. Recorded here, or by the daily run once its emails
    went."""
    if not reminders.still(reminder):
        return False
    current = _run.get()
    if current is None:
        return _record_notice(activity, turn, kind)
    run, counts = current
    run.settle(counts)
    if VolunteerNotice.objects.filter(activity=activity, turn=turn, kind=kind).exists():
        return False
    run.start((activity, turn, kind), counts, reminder)
    return True


def _told_together(turn) -> bool:
    """The missed turn was told before the backup list and the committee each had
    a record of their own: both were told."""
    return VolunteerNotice.objects.filter(turn=turn, kind="not_done").exists()


def _record_notice(activity, turn, kind) -> bool:
    """Record a notice; False when it was already sent."""
    try:
        with transaction.atomic():
            VolunteerNotice.objects.create(activity=activity, turn=turn, kind=kind)
        return True
    except IntegrityError:
        return False


# A reminder missed on its morning (the server was off or restarting when the
# daily run was due) still goes on the next run, once, while it is of use: the
# week-ahead one for two more days, the day-ahead one on the day itself.
REMINDER_WINDOWS = ((7, 5), (1, 0))


def reminder_due(days_to: int) -> int | None:
    """Which reminder (7 or 1 days ahead) fits ``days_to`` days before the day."""
    for ahead, last in REMINDER_WINDOWS:
        if last <= days_to <= ahead:
            return ahead
    return None


def starts_words(days_to: int) -> str:
    """When it starts in words (today, tomorrow, in a week, in 6 days), by the real distance."""
    if days_to <= 0:
        return "today"
    if days_to == 1:
        return "tomorrow"
    return "in a week" if days_to == 7 else f"in {days_to} days"


def send_reminders(today=None, *, again: bool = False) -> int:
    """The daily run (``again``: a later try the same morning). Raises
    ``MailNotSent`` at its end when the mail service failed for some: those are not
    recorded, so the next try sends only them."""
    from core import locks

    # Two runs at once would both find a notice unsent (#619): the second one stops.
    with locks.held_alone(VolunteerNotice, 0) as mine:
        return _reminder_run(today, again) if mine else 0


def _reminder_run(today, again: bool) -> int:
    from core.email import mail_tried

    run = _Run()
    with mail_tried(again) as counts:
        token = _run.set((run, counts))
        try:
            sent = _send_reminders(today)
        except Exception:
            run.settle(counts, stopped=True)
            raise
        finally:
            _run.reset(token)
        run.settle(counts)
    if run.lost:
        from operations.tasks import MailNotSent

        raise MailNotSent(f"{run.lost} volunteer reminder(s) could not be emailed")
    return sent


def _send_reminders(today=None) -> int:
    """Reminders a week and a day before a turn; the last day if not done;
    the committee when a turn is still open close to its start or not done
    after its end; the board when nothing was done for a long time."""
    today = today or timezone.localdate()
    sent = 0
    expire_swaps()
    release_departed(today, daily=True)
    # Closed sign-up still has its holders' turns to remind about; only open
    # activities invite people to take an open turn.
    for activity in VolunteerActivity.objects.filter(
        kind=ActivityKind.TURNS, state__in=(ActivityState.OPEN, ActivityState.CLOSED)
    ).select_related("committee"):
        done = done_by_turn(activity)
        for turn in turns(activity):
            if turn.pk in done or turn.ends_on < today - datetime.timedelta(days=30):
                continue
            days_to = (turn.starts_on - today).days
            url = link("volunteer_turn", turn.pk)
            open_turn = reminders.ref("volunteer_gap", "open", turn.pk)
            missed_turn = reminders.ref("volunteer_gap", "missed", turn.pk)
            if turn.holder_id is not None:
                theirs = reminders.ref("volunteer_turn", turn.pk, turn.holder_id)
                for ahead, kind in ((7, "week_before"), (1, "day_before")):
                    if reminder_due(days_to) == ahead and _once(activity, turn, kind, theirs):
                        _send(
                            _emails_of([turn.holder_id]),
                            f"Your turn: {activity.title}, {_when(turn)}",
                            f"Your turn starts {starts_words(days_to)}. Mark it "
                            "done with a photo when you finish. "
                            + (
                                "Can't do it? Offer a swap."
                                if activity.state == ActivityState.OPEN
                                else "Can't do it? Tell the committee."
                            ),
                            url,
                            {url: "See your turn"},
                            reminder=theirs,
                        )
                        sent += 1
                if turn.ends_on == today and _once(activity, turn, "last_day", theirs):
                    _send(
                        _emails_of([turn.holder_id]),
                        f"Last day: {activity.title}",
                        "Today is the last day of your turn. If it's done, mark it done "
                        "with a photo.",
                        link("volunteer_done", turn.pk),
                        reminder=theirs,
                    )
                    sent += 1
            elif (
                activity.state == ActivityState.OPEN
                and 0 <= days_to <= activity.open_alert_days
                and _once(activity, turn, "open_soon", open_turn)
            ):
                _tell_backups_open(turn)
                _send(
                    runner_emails(activity),
                    f"Nobody has {_when(turn)}: {activity.title}",
                    "This turn is still open and starts soon. The backup list was asked. "
                    "If nobody takes it, a committee member covers it.",
                    link("volunteer_manage", activity.pk),
                    reminder=open_turn,
                )
                sent += 1
            late = (today - turn.ends_on).days
            # Never on the last day itself, when the holder still has it.
            missed = late >= max(activity.late_days, 1) and not _told_together(turn)
            # Each its own record, so one that failed is tried again.
            if missed and _once(activity, turn, "not_done_backups", missed_turn):
                _tell_backups_missed(turn)
            if missed and _once(activity, turn, "not_done_committee", missed_turn):
                _send(
                    runner_emails(activity),
                    f"Not marked done: {activity.title}, {_when(turn)}",
                    "This turn has ended and isn't marked done. Check it and cover it if needed.",
                    link("volunteer_manage", activity.pk),
                    reminder=missed_turn,
                )
                sent += 1
        # Closed sign-up still runs its season: missed turns and long gaps are told too.
        sent += _safety_net(activity, today, done)
    from operations import volunteer_calls, volunteer_shifts

    sent += volunteer_shifts.send_reminders(today)
    sent += volunteer_calls.send_reminders(today)
    return sent


def _safety_net(activity, today, done) -> int:
    days = activity.safety_net_days
    if not days or today < activity.season_start + datetime.timedelta(days=days):
        return 0
    if today > activity.season_end:
        return 0
    last = max((d.done_on for d in done.values()), default=None)
    if last is not None and (today - last).days < days:
        return 0
    kind = f"safety_net:{(last or activity.season_start).isoformat()}"
    quiet = reminders.ref(
        "volunteer_gap", "quiet", activity.pk, (last or activity.season_start).isoformat()
    )
    if not _once(activity, None, kind, quiet):
        return 0
    from community.services import board_emails

    since = f"since {last:%b} {last.day}" if last else "this season"
    _send(
        board_emails(),
        f"Not done for {days} days: {activity.title}",
        f"Nothing has been marked done {since}. The committee running it was told about "
        "each missed turn.",
        link("volunteer_manage", activity.pk),
        reminder=quiet,
    )
    return 1


# --- Announcements -----------------------------------------------------------------------------


def linkable_activities() -> list[VolunteerActivity]:
    """Activities an announcement may link to: open ones."""
    return list(VolunteerActivity.objects.filter(state=ActivityState.OPEN))


def activities_of_event(event) -> list[VolunteerActivity]:
    """Open activities linked to a calendar event with a place left on a
    coming shift, for the event's page."""
    from operations import volunteer_shifts

    linked = list(VolunteerActivity.objects.filter(state=ActivityState.OPEN, event_id=event.pk))
    places = volunteer_shifts.summary(linked) if linked else {}
    return [a for a in linked if a.pk in places and places[a.pk]["left"]]
